"""Test environment: MUST be imported before `config` (sets scratch DB, demo data, mock Tally writes).

Never touches a real Tally: TALLY_WRITE_MODE=mock and DATA_SOURCE=demo.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_DB = "/tmp/trueup_test.db"

os.environ["DB_PATH"] = TEST_DB
os.environ["DATA_SOURCE"] = "demo"
os.environ["TALLY_WRITE_MODE"] = "mock"
os.environ["TALLY_EDU_DATES"] = "1"
os.environ["DEMO_TODAY"] = "2026-12-12"
os.environ["LIVE_TOOLS_ENABLED"] = "1"
os.environ["TALLY_TIMEOUT_S"] = "1"


def reset_db() -> None:
    """Delete the scratch DB (and sqlite side files) so every scenario starts clean."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(TEST_DB + suffix)
        except FileNotFoundError:
            pass


reset_db()
