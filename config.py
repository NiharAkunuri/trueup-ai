"""
config.py - reads settings from a file called `.env` (copy `.env.example` to `.env` and fill it in).
Keeping keys in .env means they never get typed into code or pushed to GitHub.
"""
import os
from datetime import date as _date
from pathlib import Path


def load_env(path: str = ".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()

TALLY_HOST = os.environ.get("TALLY_HOST", "localhost")
TALLY_PORT = int(os.environ.get("TALLY_PORT", "9000"))
SELLER_COMPANY = os.environ.get("SELLER_COMPANY", "Peenya Precision Parts Pvt Ltd")
BUYER_COMPANY = os.environ.get("BUYER_COMPANY", "Kaveri Auto Distributors")

MEMORY_DB = os.environ.get("MEMORY_DB", "agent_memory.db")

# ---------------------------------------------------------------------------
# Google Gemini (Vertex AI) — the voice brain + structured extraction.
# These power the hackathon build. The $100 GCP credits fund them.
# Auth: run `gcloud auth application-default login` (no key file needed), OR
# point GOOGLE_APPLICATION_CREDENTIALS at a service-account JSON.
# ---------------------------------------------------------------------------
GOOGLE_GENAI_USE_VERTEXAI = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "true").lower() in ("1", "true", "yes")
GOOGLE_CLOUD_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
GOOGLE_CLOUD_LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
# Live (native-audio, multilingual) model for the voice call. Confirm the current id in
# Vertex Model Garden — ids in the 2.5 family: "gemini-live-2.5-flash" (stable alias) or
# "gemini-live-2.5-flash-native-audio".
GEMINI_LIVE_MODEL = os.environ.get("GEMINI_LIVE_MODEL", "gemini-live-2.5-flash-native-audio")
# Text model for post-call structured extraction (transcript -> JSON).
GEMINI_TEXT_MODEL = os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.5-flash")
# Text models on Vertex are often served from the "global" endpoint, not a region like us-central1
# (the Live model is regional). So extraction uses its own location.
GEMINI_TEXT_LOCATION = os.environ.get("GEMINI_TEXT_LOCATION", "global")
# Prebuilt voice for the agent (e.g. Aoede, Puck, Charon, Kore).
GEMINI_VOICE = os.environ.get("GEMINI_VOICE", "Aoede")

# Mirror the Vertex flags into the environment so the google-genai SDK picks them up
# (the SDK reads these env vars directly when you construct genai.Client()).
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "true" if GOOGLE_GENAI_USE_VERTEXAI else "false")
if GOOGLE_CLOUD_PROJECT:
    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", GOOGLE_CLOUD_PROJECT)
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", GOOGLE_CLOUD_LOCATION)

# ---------------------------------------------------------------------------
# GST / GSTR-2B playbook (judge asked for this alongside AR).
# ---------------------------------------------------------------------------
# Ledger group under which purchase suppliers sit, and the days-before-filing-cutoff
# at which we start chasing a supplier whose invoice is missing from their GSTR-2B.
CREDITORS_GROUP = os.environ.get("CREDITORS_GROUP", "Sundry Creditors")
GST_CHASE_BEFORE_DAYS = int(os.environ.get("GST_CHASE_BEFORE_DAYS", "5"))

# ---------------------------------------------------------------------------
# Demo / sprint settings (TrueUp AI)
# ---------------------------------------------------------------------------
LIVE_TOOLS_ENABLED = os.environ.get("LIVE_TOOLS_ENABLED", "1") == "1"   # in-call tool calling
DB_PATH = os.environ.get("DB_PATH", "cfo_pulse.db")
DEMO_TODAY = os.environ.get("DEMO_TODAY", "2026-12-12")                  # "" -> real today


def demo_today() -> _date:
    return _date.fromisoformat(DEMO_TODAY) if DEMO_TODAY else _date.today()


TALLY_EDU_DATES = os.environ.get("TALLY_EDU_DATES", "1") == "1"          # Educational Tally: 1st/2nd only
DATA_SOURCE = os.environ.get("DATA_SOURCE", "auto")                      # auto | tally | demo
TALLY_WRITE_MODE = os.environ.get("TALLY_WRITE_MODE", "live")            # live | mock
TALLY_TIMEOUT_S = int(os.environ.get("TALLY_TIMEOUT_S", "4"))
GSTR2B_FILE = os.environ.get("GSTR2B_FILE", "data/gstr2b_demo.json")
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://localhost:8501")
