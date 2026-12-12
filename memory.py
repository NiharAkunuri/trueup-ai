"""
memory.py - the agent's memory, in ONE SQLite file (built into Python, nothing to install).

Three tables, three kinds of memory:
  cases          -> "what is the state of this problem?"          (INV-1042 with Kaveri: status + facts)
  events         -> "what happened, in order?"                    (calls, transcripts, approvals = audit trail)
  counterparties -> "what do we durably know about this party?"   (Kaveri pays via a sister firm)

`case_context()` turns all of it into plain text you paste into the LLM prompt.
That is all "memory and context" means for an agent: read from the DB before thinking,
write to the DB after learning.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    case_id      TEXT PRIMARY KEY,
    playbook     TEXT NOT NULL,
    counterparty TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'detected',
    facts_json   TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id      TEXT NOT NULL,
    ts           TEXT NOT NULL,
    kind         TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS counterparties (
    name         TEXT NOT NULL,
    key          TEXT NOT NULL,
    value        TEXT NOT NULL,
    source_case  TEXT,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (name, key)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str = "agent_memory.db") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


# ---------------------------------------------------------------- cases
def upsert_case(conn, case_id: str, playbook: str, counterparty: str, status: str | None = None, facts: dict | None = None):
    """Create the case, or update it. New facts are MERGED into the old ones, never replace them."""
    row = conn.execute("SELECT status, facts_json FROM cases WHERE case_id=?", (case_id,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO cases(case_id, playbook, counterparty, status, facts_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (case_id, playbook, counterparty, status or "detected", json.dumps(facts or {}), _now(), _now()),
        )
    else:
        merged = json.loads(row["facts_json"])
        merged.update(facts or {})
        conn.execute(
            "UPDATE cases SET status=?, facts_json=?, updated_at=? WHERE case_id=?",
            (status or row["status"], json.dumps(merged), _now(), case_id),
        )
    conn.commit()


def get_case(conn, case_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["facts"] = json.loads(d.pop("facts_json"))
    return d


# ---------------------------------------------------------------- events
def log_event(conn, case_id: str, kind: str, payload: dict):
    conn.execute(
        "INSERT INTO events(case_id, ts, kind, payload_json) VALUES (?,?,?,?)",
        (case_id, _now(), kind, json.dumps(payload, default=str)),
    )
    conn.commit()


def get_events(conn, case_id: str) -> list[dict]:
    rows = conn.execute("SELECT ts, kind, payload_json FROM events WHERE case_id=? ORDER BY id", (case_id,)).fetchall()
    return [{"ts": r["ts"], "kind": r["kind"], "payload": json.loads(r["payload_json"])} for r in rows]


# ---------------------------------------------------------------- counterparties
def remember(conn, counterparty: str, key: str, value: str, source_case: str | None = None):
    conn.execute(
        "INSERT INTO counterparties(name, key, value, source_case, updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(name, key) DO UPDATE SET value=excluded.value, source_case=excluded.source_case, updated_at=excluded.updated_at",
        (counterparty, key, value, source_case, _now()),
    )
    conn.commit()


def recall(conn, counterparty: str) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM counterparties WHERE name=?", (counterparty,)).fetchall()
    return {r["key"]: r["value"] for r in rows}


# ---------------------------------------------------------------- context for the LLM
def case_context(conn, case_id: str) -> str:
    case = get_case(conn, case_id)
    if case is None:
        return f"No prior record for case {case_id}."
    lines = [
        f"CASE {case['case_id']} ({case['playbook']}) with {case['counterparty']} - status: {case['status']}",
        "Known facts: " + json.dumps(case["facts"], ensure_ascii=False),
    ]
    prof = recall(conn, case["counterparty"])
    if prof:
        lines.append("What we know about this counterparty from past cases:")
        lines += [f"  - {k}: {v}" for k, v in prof.items()]
    events = get_events(conn, case_id)[-8:]  # last few events only, to keep the prompt short
    if events:
        lines.append("Recent history:")
        lines += [f"  - {e['ts']} {e['kind']}: {json.dumps(e['payload'], ensure_ascii=False)[:200]}" for e in events]
    return "\n".join(lines)
