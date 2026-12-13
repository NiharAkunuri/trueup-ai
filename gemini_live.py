"""
gemini_live.py - the VOICE layer, on the Gemini Live API (Vertex AI).

A FastAPI server that bridges a browser (mic + speaker) to a Gemini Live native-audio session:

    browser mic  --PCM16 16kHz-->  this server  --realtime input-->  Gemini Live
    browser spkr <--PCM16 24kHz--  this server  <--audio chunks----  Gemini Live
    transcript (both sides) is streamed to the browser as JSON text frames.

The SAME "Asha" persona (prompts.py) drives the call, in the right language, for either playbook.
This demonstrates the judge's ask: "live multilingual counterparty calls". After the call the
browser POSTs the transcript to /api/extract to get structured dispute terms (extract.py), which
then feed the deterministic voucher builder in tally.py (wired in the dashboard/approvals step).

With config.LIVE_TOOLS_ENABLED the model also CALLS BACKEND TOOLS BY VOICE (agent_tools.py): each call
is streamed to the browser as `action` events with latency, and barge-ins as `interrupted` events.
The WebSocket schema is in docs/CONTRACTS.md section 3.

Run:
    source .venv/bin/activate
    uvicorn gemini_live:app --reload --port 8000
    # open http://localhost:8000

NOTE: the Live API field names below follow Vertex's current google-genai surface; if the SDK
version differs, the spots marked CONFIRM are where to adjust. Needs GCP auth + GOOGLE_CLOUD_PROJECT.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import agent_tools
import config
import prompts

app = FastAPI(title="TrueUp AI — Gemini Live voice")

STATIC_DIR = Path(__file__).parent / "static"
STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

SEND_SAMPLE_RATE = 16000   # browser -> Gemini (what the mic worklet produces)
RECV_SAMPLE_RATE = 24000   # Gemini -> browser (native-audio output rate)


@app.get("/", response_class=HTMLResponse)
def index():
    page = STATIC_DIR / "call.html"
    if page.exists():
        return page.read_text(encoding="utf-8")
    return "<h1>call.html missing</h1>"


@app.get("/api/demo_case")
async def demo_case(playbook: str = "ar"):
    """Open (or re-use) the demo case so the page can start a call immediately.
    Returns {case_id, playbook, variables, source}."""
    import case_service
    try:
        return await asyncio.to_thread(case_service.start_demo_case, (playbook or "ar").lower())
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.post("/api/extract")
async def api_extract(payload: dict):
    """Transcript -> structured dispute terms (Gemini). payload = {playbook, transcript}."""
    import extract
    transcript = payload.get("transcript", "")
    playbook = (payload.get("playbook") or "ar").lower()
    try:
        data = extract.extract_gst(transcript) if playbook in ("gstr2b", "gst") else extract.extract_ar(transcript)
        return {"ok": True, "extracted": data}
    except Exception as e:  # surface config/auth problems to the UI instead of a 500 page
        return JSONResponse({"ok": False, "error": str(e)}, status_code=200)


def _live_config(system_instruction: str, playbook: str = "ar", tools: bool | None = None):
    from google.genai import types
    tools = config.LIVE_TOOLS_ENABLED if tools is None else tools
    kw = {}
    if tools:
        kw["tools"] = agent_tools.declarations(playbook)
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=types.Content(parts=[types.Part(text=system_instruction)]),
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=config.GEMINI_VOICE)
            )
        ),
        # Give us both sides of the conversation as text, for the live transcript + extraction.
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        **kw,
    )


class _EndCall(Exception):
    """The browser sent {"type":"end"}: finish the call cleanly (save, report), do not treat as an error."""


def _merge_transcript(chunks: list[tuple[str, str]]) -> str:
    """[(who, text_chunk)] -> 'Asha: ...\nThem: ...' with consecutive chunks of one speaker joined."""
    lines: list[list[str]] = []
    for who, text in chunks:
        if lines and lines[-1][0] == who:
            lines[-1][1] += text
        else:
            lines.append([who, text])
    return "\n".join(f"{'Asha' if w == 'asha' else 'Them'}: {t.strip()}" for w, t in lines if t.strip())


async def _send(websocket: WebSocket, payload: dict) -> None:
    try:
        await websocket.send_json(payload)
    except Exception:
        pass


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    # First text frame from the browser: {"type":"hello","playbook":..,"case_id":int|null,"variables":{}}
    try:
        hello = await websocket.receive_json()
    except Exception:
        await websocket.close()
        return

    playbook = (hello.get("playbook") or "ar").lower()
    playbook = "gstr2b" if playbook in ("gst", "gstr2b") else "ar"
    variables = dict(hello.get("variables") or {})
    case_id = hello.get("case_id")
    tools_on = bool(config.LIVE_TOOLS_ENABLED)
    model = config.GEMINI_LIVE_MODEL

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        await _send(websocket, {"type": "error", "text": "google-genai not installed (pip install -r requirements.txt)"})
        await websocket.close()
        return

    if config.GOOGLE_GENAI_USE_VERTEXAI and not config.GOOGLE_CLOUD_PROJECT:
        await _send(websocket, {"type": "error", "text": "GOOGLE_CLOUD_PROJECT not set — fill .env and run gcloud auth application-default login"})
        await websocket.close()
        return

    # ---- case + call bookkeeping (case_service) ----
    import case_service
    try:
        source = None
        if case_id is None or not variables:
            demo = await asyncio.to_thread(case_service.start_demo_case, playbook)
            if case_id is None:
                case_id = demo["case_id"]
            variables = {**demo.get("variables", {}), **variables}
            source = demo.get("source")
        case_id = int(case_id)
        snapshot = await asyncio.to_thread(case_service.load_snapshot, playbook)
        source = source or snapshot.get("source") or "demo"
        call_id = await asyncio.to_thread(case_service.start_call, case_id, playbook, model)
    except Exception as e:
        await _send(websocket, {"type": "error", "text": f"could not open the case: {e}"})
        await websocket.close()
        return

    ctx = agent_tools.CallContext(case_id=case_id, call_id=call_id, playbook=playbook, snapshot=snapshot)
    system_instruction = prompts.system_instruction_for(playbook, variables, tools=tools_on)
    await _send(websocket, {"type": "case", "case_id": case_id, "call_id": call_id, "playbook": playbook,
                            "model": model, "source": source, "tools": tools_on,
                            "dashboard_url": config.DASHBOARD_URL})

    t0 = time.monotonic()
    chunks: list[tuple[str, str]] = []
    extracted: dict = {}
    failed = False

    def now_ms() -> int:
        return int((time.monotonic() - t0) * 1000)

    client = genai.Client()

    try:
        async with client.aio.live.connect(model=model, config=_live_config(system_instruction, playbook, tools_on)) as session:
            await _send(websocket, {"type": "status",
                                    "text": f"connected · {playbook} · opening in {variables.get('start_language','')}"})
            # Nudge the model to speak its greeting first.
            await session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text="(The call has connected. Greet the counterparty now.)")])
            )

            async def browser_to_gemini():
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        raise WebSocketDisconnect()
                    if msg.get("bytes") is not None:
                        # Raw PCM16 mono @ 16kHz from the mic worklet.
                        await session.send_realtime_input(
                            audio=types.Blob(data=msg["bytes"], mime_type=f"audio/pcm;rate={SEND_SAMPLE_RATE}")
                        )
                    elif msg.get("text"):
                        try:
                            ctrl = json.loads(msg["text"])
                        except Exception:
                            continue
                        if ctrl.get("type") == "end":
                            raise _EndCall()

            async def handle_tool_call(tool_call):
                responses, finished = [], []
                for fc in (tool_call.function_calls or []):
                    name = fc.name or ""
                    args = dict(fc.args or {})
                    action_id = fc.id or uuid.uuid4().hex[:8]
                    await _send(websocket, {"type": "action", "id": action_id, "phase": "started", "tool": name,
                                            "args": args, "title": f"Calling {name}", "summary": "", "severity": "info",
                                            "ms": None, "result": None})
                    t_start = time.monotonic()
                    out = await asyncio.to_thread(agent_tools.dispatch, ctx, name, args)
                    ms = int((time.monotonic() - t_start) * 1000)
                    response = out.get("response") or {"ok": False, "error": "no response"}
                    if response.get("ok"):
                        if name == "record_dispute_terms":
                            extracted.update(response.get("terms") or {})
                        elif name == "record_gst_commitment":
                            extracted.update({k: args.get(k) for k in
                                              ("will_file", "filing_commitment_date", "mismatch_reason", "gstr1_filed")})
                    try:
                        await asyncio.to_thread(case_service.log_step, case_id, call_id, "tool", name, args, response, ms)
                    except Exception:
                        pass
                    # Always echo the call's id and name back.
                    responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=response))
                    finished.append((action_id, name, args, out, response, ms))
                # Answer the model first so the voice resumes, then tell the browser what happened.
                await session.send_tool_response(function_responses=responses)
                for action_id, name, args, out, response, ms in finished:
                    ok, ui = bool(response.get("ok")), out.get("ui") or {}
                    await _send(websocket, {"type": "action", "id": action_id, "phase": "done" if ok else "error",
                                            "tool": name, "args": args, "title": ui.get("title", name),
                                            "summary": ui.get("summary", response.get("error", "")),
                                            "severity": ui.get("severity", "info" if ok else "warn"),
                                            "ms": ms, "result": response})
                    for ev in out.get("events") or []:
                        await _send(websocket, ev)
                    await _send(websocket, {"type": "latency", "ms": ms, "kind": "tool", "basis": f"{name} dispatch"})

            async def gemini_to_browser():
                t_user = 0.0
                awaiting = False
                empty_passes = 0
                # session.receive() ENDS after every turn_complete -> loop it, or the call goes silent.
                while True:
                    got = False
                    async for message in session.receive():
                        got = True
                        data = getattr(message, "data", None)
                        if data:
                            if awaiting:
                                awaiting = False
                                await _send(websocket, {"type": "latency", "ms": int((time.monotonic() - t_user) * 1000),
                                                        "kind": "turn", "basis": "last user transcript -> first agent audio"})
                            await websocket.send_bytes(data)
                        tc = getattr(message, "tool_call", None)
                        if tc is not None and getattr(tc, "function_calls", None):
                            await handle_tool_call(tc)
                        sc = getattr(message, "server_content", None)
                        if sc is not None:
                            it = getattr(sc, "input_transcription", None)
                            if it and getattr(it, "text", None):
                                t_user, awaiting = time.monotonic(), True
                                chunks.append(("them", it.text))
                                await _send(websocket, {"type": "transcript", "who": "them", "text": it.text, "t_ms": now_ms()})
                            ot = getattr(sc, "output_transcription", None)
                            if ot and getattr(ot, "text", None):
                                chunks.append(("asha", ot.text))
                                await _send(websocket, {"type": "transcript", "who": "asha", "text": ot.text, "t_ms": now_ms()})
                            if getattr(sc, "interrupted", False):
                                awaiting = False
                                await _send(websocket, {"type": "interrupted"})
                            if getattr(sc, "turn_complete", False):
                                await _send(websocket, {"type": "turn_complete"})
                    if got:
                        empty_passes = 0
                    else:  # socket closed under us: do not spin
                        empty_passes += 1
                        if empty_passes >= 20:
                            return
                        await asyncio.sleep(0.05)

            tasks = [asyncio.create_task(browser_to_gemini()), asyncio.create_task(gemini_to_browser())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for t in done:
                exc = t.exception()
                if exc is not None:
                    raise exc

    except (WebSocketDisconnect, _EndCall):
        pass
    except Exception as e:
        failed = True
        await _send(websocket, {"type": "error", "text": str(e)})
    finally:
        await _finish_call(websocket, ctx, playbook, chunks, extracted, time.monotonic() - t0, tools_on, failed)
        try:
            await websocket.close()
        except Exception:
            pass


async def _finish_call(websocket, ctx, playbook, chunks, extracted, duration_s, tools_on, failed):
    """Persist the call; with tools off, fall back to post-call extraction + a queued voucher."""
    import case_service
    transcript = _merge_transcript(chunks)
    if not tools_on and transcript and not failed:
        try:
            import extract
            data = await asyncio.to_thread(extract.extract_gst if playbook == "gstr2b" else extract.extract_ar, transcript)
            extracted = {k: v for k, v in data.items() if v is not None}
            if playbook == "ar" and (data.get("paid_amount") or 0) > 0:
                terms = {k: v for k, v in data.items() if v is not None}
                terms.setdefault("tds_amount", 0)
                terms.setdefault("other_deductions_amount", 0)
                await asyncio.to_thread(case_service.save_dispute_terms, ctx.case_id, terms)
                await asyncio.to_thread(case_service.queue_voucher, ctx.case_id, terms)
        except Exception as e:
            await _send(websocket, {"type": "error", "text": f"post-call extraction failed: {e}"})
    try:
        await asyncio.to_thread(case_service.finish_call, ctx.call_id, transcript, extracted or None,
                                int(duration_s), "failed" if failed and not transcript else "completed")
    except Exception as e:
        await _send(websocket, {"type": "error", "text": f"could not save call: {e}"})
    await _send(websocket, {"type": "call_saved", "call_id": ctx.call_id, "case_id": ctx.case_id,
                            "dashboard_url": config.DASHBOARD_URL})
