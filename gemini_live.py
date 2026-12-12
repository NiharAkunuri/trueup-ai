"""
gemini_live.py - the VOICE layer, on Gemini Live instead of Bolna.

A FastAPI server that bridges a browser (mic + speaker) to a Gemini Live native-audio session:

    browser mic  --PCM16 16kHz-->  this server  --realtime input-->  Gemini Live
    browser spkr <--PCM16 24kHz--  this server  <--audio chunks----  Gemini Live
    transcript (both sides) is streamed to the browser as JSON text frames.

The SAME "Asha" persona (prompts.py) drives the call, in the right language, for either playbook.
This demonstrates the judge's ask: "live multilingual counterparty calls". After the call the
browser POSTs the transcript to /api/extract to get structured dispute terms (extract.py), which
then feed the deterministic voucher builder in tally.py (wired in the dashboard/approvals step).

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
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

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
def demo_case(playbook: str = "ar"):
    """Build a demo case's call variables (no Tally needed) so the page can run immediately."""
    import sweep_report as sw
    from investigate import build_call_variables
    from datetime import date

    playbook = (playbook or "ar").lower()

    if playbook in ("gstr2b", "gst"):
        vouchers, present, cutoff = sw.demo_gst_data()
        purchases = sw.read_purchase_invoices(vouchers)
        gaps = sw.find_itc_gaps(purchases, present)
        actions = sw.analyse_gst(gaps, as_of=date(2026, 12, 10), filing_cutoff=cutoff,
                                 chase_before_days=config.GST_CHASE_BEFORE_DAYS)
        handoff = next((a.to_handoff() for a in actions if a.tag == "call"), None)
        if not handoff:
            return JSONResponse({"error": "no demo GST handoff"}, status_code=404)
        variables = build_call_variables(handoff, seller_name=config.SELLER_COMPANY, party_state="Karnataka")
        inv = handoff.get("invoice") or {}
        variables["call_objective"] = sw.gst_call_objective(inv.get("invoice_no", ""), variables["amount_due"])
        return {"playbook": "gstr2b", "variables": variables}

    ledgers, vouchers = sw.demo_data()
    dues = sw.read_ar_dues(ledgers)
    suspense = sw.read_bank_suspense(vouchers)
    inv_dates = sw.read_invoice_dates(vouchers)
    attach, orphans = sw.match_suspense(dues, suspense)
    actions = sw.analyse(dues, attach, orphans, inv_dates, date(2026, 10, 24))
    handoff = next((a.to_handoff() for a in actions if a.tag == "call"), None)
    if not handoff:
        return JSONResponse({"error": "no demo handoff"}, status_code=404)
    variables = build_call_variables(handoff, seller_name=config.SELLER_COMPANY, party_state="Karnataka")
    return {"playbook": "ar", "variables": variables}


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


def _live_config(system_instruction: str):
    from google.genai import types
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
    )


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    # First frame from the browser: {"playbook": "...", "variables": {...}}
    try:
        hello = await websocket.receive_json()
    except Exception:
        await websocket.close()
        return

    playbook = (hello.get("playbook") or "ar").lower()
    variables = hello.get("variables") or {}
    system_instruction = prompts.system_instruction_for(playbook, variables)

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        await websocket.send_json({"type": "error", "text": "google-genai not installed (pip install -r requirements.txt)"})
        await websocket.close()
        return

    if config.GOOGLE_GENAI_USE_VERTEXAI and not config.GOOGLE_CLOUD_PROJECT:
        await websocket.send_json({"type": "error", "text": "GOOGLE_CLOUD_PROJECT not set — fill .env and run gcloud auth application-default login"})
        await websocket.close()
        return

    client = genai.Client()

    try:
        async with client.aio.live.connect(model=config.GEMINI_LIVE_MODEL, config=_live_config(system_instruction)) as session:
            await websocket.send_json({"type": "status", "text": f"connected · {playbook} · opening in {variables.get('start_language','')}"})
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
                        ctrl = json.loads(msg["text"])
                        if ctrl.get("type") == "end":
                            raise WebSocketDisconnect()

            async def gemini_to_browser():
                async for message in session.receive():
                    # Audio out (CONFIRM: on this SDK audio arrives as message.data).
                    data = getattr(message, "data", None)
                    if data:
                        await websocket.send_bytes(data)
                    sc = getattr(message, "server_content", None)
                    if sc is not None:
                        it = getattr(sc, "input_transcription", None)
                        if it and getattr(it, "text", None):
                            await websocket.send_json({"type": "transcript", "who": "them", "text": it.text})
                        ot = getattr(sc, "output_transcription", None)
                        if ot and getattr(ot, "text", None):
                            await websocket.send_json({"type": "transcript", "who": "asha", "text": ot.text})

            await asyncio.gather(browser_to_gemini(), gemini_to_browser())

    except WebSocketDisconnect:
        pass
    except Exception as e:
        try:
            await websocket.send_json({"type": "error", "text": str(e)})
        except Exception:
            pass
    finally:
        try:
            await websocket.close()
        except Exception:
            pass
