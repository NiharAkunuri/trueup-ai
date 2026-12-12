"""
config.py - reads settings from a file called `.env` (copy `.env.example` to `.env` and fill it in).
Keeping keys in .env means they never get typed into code or pushed to GitHub.
"""
import os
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
SELLER_COMPANY = os.environ.get("SELLER_COMPANY", "Peenya Precision Parts")
BUYER_COMPANY = os.environ.get("BUYER_COMPANY", "Kaveri Auto Distributors")

BOLNA_API_KEY = os.environ.get("BOLNA_API_KEY", "")
BOLNA_AGENT_ID = os.environ.get("BOLNA_AGENT_ID", "")
# Comma-separated E.164 numbers of YOUR TESTERS. The code refuses to dial anything else.
ALLOWED_NUMBERS = [n.strip() for n in os.environ.get("ALLOWED_NUMBERS", "").split(",") if n.strip()]

MEMORY_DB = os.environ.get("MEMORY_DB", "agent_memory.db")
