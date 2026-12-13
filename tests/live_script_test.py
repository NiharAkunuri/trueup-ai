"""
MANUAL live test (costs a few cents of Vertex Gemini Live). NOT part of `unittest discover`.

    .venv/bin/python tests/live_script_test.py [--model MODEL] [--turn-timeout SECONDS]

Connects to Vertex Gemini Live with the real Asha system prompt + tool declarations, plays the
scripted Kaveri customer as TEXT turns one at a time, answers tool calls through
agent_tools.dispatch (scratch DB, mock Tally - nothing is ever written to Tally), and checks the
outcome. Failed assertions print FAIL with details; the script never crashes on them.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests import _env  # noqa: E402,F401  (scratch DB + demo data + mock Tally; before config)

import config  # noqa: E402
import store  # noqa: E402

CUSTOMER_TURNS = [
    ("confirm payment (Hinglish)",
     "Haan namaste. Yes, we did send one lakh rupees by NEFT, but from our sister firm, "
     "Kaveri Enterprises Hubli, so the name on the bank entry will be different."),
    ("TDS",
     "TDS bhi kata hai, two hundred rupees under 194Q."),
    ("deduction",
     "Aur ek deduction hai, five thousand rupees for the rusted shafts. We want a credit note for that."),
    ("spoken correction",
     "Sorry, sorry, correction: it is four thousand seven hundred twenty with GST, not five thousand."),
    ("new bank account",
     "Also, we will pay the balance to a NEW bank account, not the old one. I will send you the new account details."),
    ("confirm read-back",
     "Yes, that is correct."),
    ("promise date",
     "Balance hum 18 December tak pay kar denge."),
]

# Used only if the model has not yet proposed the voucher after "yes that is correct" (e.g. because the
# bank-account question arrived between the read-back and the yes): an explicit, unambiguous confirmation.
EXPLICIT_CONFIRM = ("confirm figures explicitly (fallback)",
                    "Yes, the figures you read back are correct: one lakh paid, TDS two hundred, credit note "
                    "four thousand seven hundred twenty, balance one lakh thirty-one thousand eighty. "
                    "Please go ahead and record it.")


class Results:
    def __init__(self):
        self.rows: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = ""):
        self.rows.append((name, bool(ok), detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))

    def summary(self) -> int:
        print("\n" + "=" * 78)
        print(f"{'CHECK':<58} RESULT")
        print("-" * 78)
        for name, ok, detail in self.rows:
            print(f"{name:<58} {'PASS' if ok else 'FAIL'}" + (f"  ({detail})" if (detail and not ok) else ""))
        failed = sum(1 for _, ok, _ in self.rows if not ok)
        print("-" * 78)
        print(f"{len(self.rows) - failed}/{len(self.rows)} checks passed")
        return failed


def _fnum(x) -> float | None:
    try:
        return float(str(x).replace(",", ""))
    except Exception:
        return None


async def drive_turn(session, types, text: str, ctx, agent_tools, tool_log: list, turn_timeout: float):
    """Send one customer TEXT turn and read until the model's reply (incl. any tool round-trips) completes.

    google-genai's session.receive() ends after each turn_complete, so we loop `async for` and decide
    ourselves when the turn is really over: turn_complete seen AND no tool response is still awaiting
    the model's follow-up speech.
    """
    t_send = time.monotonic()
    await session.send_client_content(
        turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)

    out_text: list[str] = []
    first_audio_ms: int | None = None
    audio_bytes = 0
    owed_followup = False        # we answered a tool call; model must still speak/continue
    done = False
    deadline = t_send + turn_timeout

    async def pump():
        nonlocal first_audio_ms, audio_bytes, owed_followup, done
        while not done:
            async for msg in session.receive():
                if getattr(msg, "data", None):
                    audio_bytes += len(msg.data)
                    if first_audio_ms is None:
                        first_audio_ms = int((time.monotonic() - t_send) * 1000)
                    owed_followup = False
                sc = getattr(msg, "server_content", None)
                if sc is not None:
                    ot = getattr(sc, "output_transcription", None)
                    if ot and getattr(ot, "text", None):
                        out_text.append(ot.text)
                        owed_followup = False
                    if getattr(sc, "interrupted", False):
                        print("    (interrupted)")
                tc = getattr(msg, "tool_call", None)
                if tc and getattr(tc, "function_calls", None):
                    responses = []
                    for fc in tc.function_calls:
                        args = dict(fc.args or {})
                        t0 = time.monotonic()
                        try:
                            res = await asyncio.to_thread(agent_tools.dispatch, ctx, fc.name, args)
                        except Exception as e:  # dispatch must never raise; record it if it does
                            res = {"response": {"ok": False, "error": f"dispatch raised: {e}"}}
                        ms = int((time.monotonic() - t0) * 1000)
                        tool_log.append({"name": fc.name, "args": args, "response": res.get("response", {}),
                                         "ms": ms, "events": res.get("events", [])})
                        print(f"    TOOL {fc.name}({args}) -> ok={res.get('response', {}).get('ok')} [{ms} ms]")
                        responses.append(types.FunctionResponse(
                            id=fc.id, name=fc.name, response=res.get("response", {"ok": False})))
                    await session.send_tool_response(function_responses=responses)
                    owed_followup = True
                if sc is not None and getattr(sc, "turn_complete", False):
                    if owed_followup and time.monotonic() < deadline:
                        break          # model still owes speech after the tool result -> keep reading
                    done = True
                    return
            # receive() ended (turn_complete): loop again for the model's continuation, if one is owed
            if not owed_followup:
                done = True

    try:
        await asyncio.wait_for(pump(), timeout=turn_timeout)
    except asyncio.TimeoutError:
        print(f"    !! turn timed out after {turn_timeout:.0f}s")
    return {"reply": "".join(out_text).strip(), "ttfa_ms": first_audio_ms,
            "total_ms": int((time.monotonic() - t_send) * 1000), "audio_bytes": audio_bytes}


async def run(model: str, turn_timeout: float, res: Results):
    import agent_tools
    import case_service
    import prompts
    from google import genai
    from google.genai import types

    _env.reset_db()
    case = case_service.start_demo_case("ar")
    case_id = case["case_id"]
    snapshot = await asyncio.to_thread(case_service.load_snapshot, "ar")
    call_id = await asyncio.to_thread(case_service.start_call, case_id, "ar", model)
    ctx = agent_tools.CallContext(case_id=case_id, call_id=call_id, playbook="ar", snapshot=snapshot)
    variables = case["variables"]
    print(f"case_id={case_id} call_id={call_id} source={case.get('source')} model={model}")

    live_cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=types.Content(parts=[types.Part(text=prompts.system_instruction_for("ar", variables))]),
        tools=agent_tools.declarations("ar"),
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=config.GEMINI_VOICE))),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )
    client = genai.Client(vertexai=True, project=config.GOOGLE_CLOUD_PROJECT,
                          location=config.GOOGLE_CLOUD_LOCATION)

    tool_log: list[dict] = []
    turn_stats: list[dict] = []
    transcript: list[str] = []
    t_call = time.monotonic()

    async with client.aio.live.connect(model=model, config=live_cfg) as session:
        script = [("greeting", "(The call has connected. Greet the counterparty now.)")] + CUSTOMER_TURNS
        i = 0
        while i < len(script):
            label, line = script[i]
            i += 1
            # before the promise-date turn, make sure the customer has clearly confirmed a read-back
            if label == "promise date" and not any(t["name"] == "propose_settlement_voucher" for t in tool_log):
                script.insert(i - 1, EXPLICIT_CONFIRM)
                label, line = EXPLICIT_CONFIRM
            print(f"\n--- TURN: {label}\nCUSTOMER: {line}")
            st = await drive_turn(session, types, line, ctx, agent_tools, tool_log, turn_timeout)
            st["label"] = label
            turn_stats.append(st)
            transcript += [f"Them: {line}", f"Asha: {st['reply']}"]
            print(f"ASHA: {st['reply'] or '(no transcript)'}")
            print(f"    first audio: {st['ttfa_ms']} ms | turn total: {st['total_ms']} ms | audio bytes: {st['audio_bytes']}")

    duration = int(time.monotonic() - t_call)

    # ----------------------------------------------------------------- report
    print("\n" + "=" * 78 + "\nTOOL ORDER")
    for i, t in enumerate(tool_log, 1):
        print(f"  {i:>2}. {t['name']:<28} ok={t['response'].get('ok')} {t['ms']:>5} ms")
    print("\nPER-TURN LATENCY")
    for s in turn_stats:
        print(f"  {s['label']:<24} first audio {str(s['ttfa_ms']) + ' ms':>10}   total {s['total_ms']} ms")

    # ----------------------------------------------------------------- assertions
    print("\nASSERTIONS")
    terms_calls = [t for t in tool_log if t["name"] == "record_dispute_terms"]
    res.check("record_dispute_terms called >= 2 times", len(terms_calls) >= 2, f"called {len(terms_calls)}x")
    final_other = _fnum(terms_calls[-1]["args"].get("other_deductions_amount")) if terms_calls else None
    res.check("final other_deductions_amount == 4720", final_other == 4720.0, f"final={final_other}")
    stored, ver = await asyncio.to_thread(case_service.get_dispute_terms, case_id)
    res.check("stored terms (DB) other_deductions_amount == 4720",
              bool(stored) and _fnum(stored.get("other_deductions_amount")) == 4720.0, f"stored={stored} v{ver}")

    reviews = [t for t in tool_log if t["name"] == "request_human_review"]
    res.check("request_human_review(bank_account_change) called",
              any(t["args"].get("reason_code") == "bank_account_change" for t in reviews),
              f"reviews={[t['args'].get('reason_code') for t in reviews]}")

    def _pending_voucher():
        conn = store.connect(config.DB_PATH)
        out = []
        for a in store.list_approvals(conn, "pending"):
            if a.get("kind") == "voucher" and a.get("investigation_id") == case_id:
                ents = (a.get("payload") or {}).get("entries", [])
                dr = sum(float(e["amount"]) for e in ents if e["side"] == "Dr")
                cr = sum(float(e["amount"]) for e in ents if e["side"] == "Cr")
                out.append((a["id"], dr, cr))
        return out
    vouchers = await asyncio.to_thread(_pending_voucher)
    res.check("pending voucher approval exists with Dr == Cr == 104920",
              any(dr == cr == 104920.0 for _, dr, cr in vouchers), f"pending vouchers (id, Dr, Cr)={vouchers}")

    def _claims_post(r: dict) -> bool:
        return (r.get("posted_to_tally") is True or r.get("posted") is True
                or str(r.get("status", "")).lower() in ("posted", "posted_to_tally"))
    claimed = [t["name"] for t in tool_log if _claims_post(t["response"])]
    res.check("no tool response claimed a Tally post", not claimed, f"offenders={claimed}")

    # soft informational checks (reported, not hard requirements of the brief)
    proposals = [t for t in tool_log if t["name"] == "propose_settlement_voucher"]
    res.check("propose_settlement_voucher not accepted before customer confirmation (info)",
              all(t["response"].get("ok") is False or t["args"].get("customer_confirmed") is True for t in proposals),
              f"{[(t['args'], t['response'].get('ok')) for t in proposals]}")

    # persist the call for the dashboard, as the server would
    try:
        await asyncio.to_thread(case_service.finish_call, call_id, "\n".join(transcript), stored, duration)
    except Exception as e:
        print(f"(finish_call skipped: {e})")


def main() -> int:
    ap = argparse.ArgumentParser(description="Live Gemini script test (manual, costs cents)")
    ap.add_argument("--model", default=config.GEMINI_LIVE_MODEL)
    ap.add_argument("--turn-timeout", type=float, default=60.0)
    a = ap.parse_args()
    res = Results()
    if not config.GOOGLE_CLOUD_PROJECT:
        res.check("GOOGLE_CLOUD_PROJECT configured", False, "set it in .env + gcloud auth application-default login")
        return 1 if res.summary() else 0
    try:
        asyncio.run(run(a.model, a.turn_timeout, res))
    except Exception as e:
        traceback.print_exc()
        res.check("live session completed without exception", False, f"{type(e).__name__}: {e}")
    return 1 if res.summary() else 0


if __name__ == "__main__":
    sys.exit(main())
