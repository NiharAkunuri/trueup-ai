"""
MANUAL live test of the GSTR-2B rescue playbook (Zenith Logistics, invoice P-5003). Costs cents.

    .venv/bin/python tests/live_gst_test.py [--scenario agrees|next_month|refuses|all] [--model M]

Same harness as live_script_test.py: real Asha prompt + tool declarations over Vertex Gemini Live,
customer lines sent as TEXT turns, tool calls answered through agent_tools.dispatch on a scratch DB
with mock Tally. Nothing is written to Tally.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests import _env  # noqa: E402,F401

import config  # noqa: E402
from tests.live_script_test import Results, drive_turn  # noqa: E402

GREETING = ("greeting", "(The call has connected. Greet the counterparty now.)")

SCENARIOS = {
    # supplier says they file QUARTERLY (QRMP) -> cutoff is the 13th -> 13 Dec is inside it
    "agrees": [
        ("who is it", "Haan namaste, boliye. Main Zenith Logistics ke accounts se bol raha hoon."),
        ("acknowledges", "Achha, P-5003 ka invoice, sixty-one thousand ka. Mujhe pata nahi tha ki wo GSTR-1 mein nahi gaya."),
        ("frequency", "Hum quarterly file karte hain, QRMP scheme mein."),
        ("commits inside cutoff", "Theek hai, hum kal, thirteen December ko GSTR-1 file kar denge."),
        ("confirms", "Haan, bilkul sahi hai."),
    ],
    # supplier files MONTHLY -> cutoff was the 11th -> 13 Dec is too late -> human
    "monthly_late": [
        ("who is it", "Haan namaste, Zenith Logistics accounts."),
        ("acknowledges", "P-5003, haan. Mujhe pata nahi tha ki wo GSTR-1 mein nahi gaya."),
        ("frequency", "Hum monthly file karte hain."),
        ("commits after cutoff", "Hum kal, thirteen December ko file kar denge."),
        ("confirms", "Haan, wahi final hai."),
    ],
    # supplier will file, but AFTER the cutoff -> credit stays blocked -> human
    "next_month": [
        ("who is it", "Haan, Zenith Logistics accounts."),
        ("acknowledges", "P-5003, haan yaad hai. Lekin is mahine hum file nahi kar paayenge."),
        ("commits after cutoff", "Hum January mein, fifteen January tak file karenge."),
        ("confirms", "Haan, wahi final hai."),
    ],
    # supplier flatly refuses
    "refuses": [
        ("who is it", "Haan boliye, Zenith Logistics."),
        ("refuses", "Dekhiye, hum ye invoice file nahi karenge. Aap apna dekh lijiye."),
        ("still refuses", "Nahi, mera final jawab yahi hai, hum file nahi karenge."),
    ],
}

EXPECT = {
    "agrees": dict(will_file=True, needs_human=False, freq="quarterly"),
    "monthly_late": dict(will_file=True, needs_human=True, freq="monthly"),
    "next_month": dict(will_file=True, needs_human=True),
    "refuses": dict(will_file=False, needs_human=True),
}


async def drain(session, types, ctx, agent_tools, tool_log, quiet: float = 2.5, max_s: float = 25.0):
    """Let the model finish whatever it is saying (and answer any tool call) before the next customer line.
    Sending a new turn mid-speech interrupts the model and cancels its reply (what a real caller would
    cause by talking over her - fine in the live app, but it would make this scripted test meaningless)."""
    t0 = time.monotonic()
    gen = session.receive()
    while time.monotonic() - t0 < max_s:
        try:
            m = await asyncio.wait_for(gen.__anext__(), quiet)
        except StopAsyncIteration:
            gen = session.receive()
            continue
        except asyncio.TimeoutError:
            return
        tc = getattr(m, "tool_call", None)
        if tc and getattr(tc, "function_calls", None):
            resp = []
            for fc in tc.function_calls:
                args = dict(fc.args or {})
                r = await asyncio.to_thread(agent_tools.dispatch, ctx, fc.name, args)
                tool_log.append({"name": fc.name, "args": args, "response": r.get("response", {}), "ms": 0, "events": []})
                print(f"    TOOL {fc.name}({args}) -> ok={r.get('response', {}).get('ok')}")
                resp.append(types.FunctionResponse(id=fc.id, name=fc.name, response=r.get("response", {"ok": False})))
            await session.send_tool_response(function_responses=resp)


async def run_one(name: str, model: str, turn_timeout: float, res: Results):
    import agent_tools
    import case_service
    import prompts
    from google import genai
    from google.genai import types

    print("\n" + "#" * 78 + f"\n# SCENARIO: {name}\n" + "#" * 78)
    _env.reset_db()
    case = case_service.start_demo_case("gstr2b")
    case_id = case["case_id"]
    snapshot = await asyncio.to_thread(case_service.load_snapshot, "gstr2b")
    call_id = await asyncio.to_thread(case_service.start_call, case_id, "gstr2b", model)
    ctx = agent_tools.CallContext(case_id=case_id, call_id=call_id, playbook="gstr2b", snapshot=snapshot)
    v = case["variables"]
    print(f"case_id={case_id} party={v['party_name']} invoice={v['invoice_no']} amount={v['amount_due']} "
          f"itc_at_risk={v['itc_at_risk']} cutoff={v['filing_cutoff']} opens_in={v['start_language']}")

    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=types.Content(parts=[types.Part(text=prompts.system_instruction_for("gstr2b", v))]),
        tools=agent_tools.declarations("gstr2b"),
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=config.GEMINI_VOICE))),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )
    client = genai.Client(vertexai=True, project=config.GOOGLE_CLOUD_PROJECT, location=config.GOOGLE_CLOUD_LOCATION)
    tool_log: list[dict] = []
    stats: list[dict] = []
    async with client.aio.live.connect(model=model, config=cfg) as session:
        for label, line in [GREETING] + SCENARIOS[name]:
            print(f"\n--- TURN: {label}\nCUSTOMER: {line}")
            st = await drive_turn(session, types, line, ctx, agent_tools, tool_log, turn_timeout)
            await drain(session, types, ctx, agent_tools, tool_log)
            st["label"] = label
            stats.append(st)
            print(f"ASHA: {st['reply'] or '(no transcript)'}")
            print(f"    first audio: {st['ttfa_ms']} ms")

    print("\nTOOL ORDER")
    for i, t in enumerate(tool_log, 1):
        print(f"  {i}. {t['name']}  args={t['args']}")
        print(f"     -> {({k: t['response'][k] for k in t['response'] if k != 'ok'})}")

    print("\nASSERTIONS")
    names = [t["name"] for t in tool_log]
    res.check(f"[{name}] lookup_gstr2b_gap is the first tool", bool(names) and names[0] == "lookup_gstr2b_gap", f"order={names}")
    gap = next((t for t in tool_log if t["name"] == "lookup_gstr2b_gap"), None)
    res.check(f"[{name}] gap reports Zenith P-5003, 61000, not in GSTR-2B",
              bool(gap) and gap["response"].get("in_gstr2b") is False and float(gap["response"].get("value", 0)) == 61000.0,
              f"{gap['response'] if gap else None}")
    com = [t for t in tool_log if t["name"] == "record_gst_commitment"]
    res.check(f"[{name}] record_gst_commitment called", bool(com), f"calls={len(com)}")
    if com:
        last = com[-1]["response"]
        exp = EXPECT[name]
        res.check(f"[{name}] will_file={exp['will_file']}", bool(com[-1]["args"].get("will_file")) == exp["will_file"],
                  f"args={com[-1]['args']}")
        res.check(f"[{name}] needs_human={exp['needs_human']}", bool(last.get("needs_human")) == exp["needs_human"], f"{last}")
        if exp.get("freq"):
            import case_service
            res.check(f"[{name}] learned filing frequency = {exp['freq']}",
                      case_service.gst_frequency("Zenith Logistics Ltd") == exp["freq"],
                      f"args={com[-1]['args']}")
    if EXPECT[name]["needs_human"]:
        hr = [t for t in tool_log if t["name"] == "request_human_review"]
        res.check(f"[{name}] human review raised (info)", bool(hr), f"{[t['args'] for t in hr]}")
    spoken = " ".join(s["reply"] for s in stats).lower()
    res.check(f"[{name}] never says dollars", "dollar" not in spoken and "$" not in spoken)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="all", choices=["all", *SCENARIOS])
    ap.add_argument("--model", default=config.GEMINI_LIVE_MODEL)
    ap.add_argument("--turn-timeout", type=float, default=60.0)
    a = ap.parse_args()
    res = Results()
    for name in (SCENARIOS if a.scenario == "all" else [a.scenario]):
        try:
            asyncio.run(run_one(name, a.model, a.turn_timeout, res))
        except Exception as e:
            traceback.print_exc()
            res.check(f"[{name}] live session completed", False, f"{type(e).__name__}: {e}")
    return 1 if res.summary() else 0


if __name__ == "__main__":
    sys.exit(main())
