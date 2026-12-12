"""
store.py - STEP 1: CFO Pulse's database (one SQLite file).

Everything the system knows lives here: runs, cases, what the agent did, calls,
WhatsApp and email messages, documents, approvals, the audit trail, memory,
contacts on file and settings. The web app only READS this file;
the worker (and your Approve click) WRITE to it.

This step adds helpers for runs, investigations, the audit trail and settings.
Later steps add helpers for agent_steps, calls, messages, attachments, contacts,
approvals and memory - their tables
are created now so you can see the whole design in one place.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

DB_PATH = "cfo_pulse.db"

# The states a case can be in (see "The life of a case" diagram).
STATUSES = ("detected", "investigating", "waiting", "resolved", "escalated")

# ----------------------------------------------------------------------------
# 1. THE TABLES
# "CREATE TABLE IF NOT EXISTS" means: build it the first time, leave it alone after.
# ----------------------------------------------------------------------------
SCHEMA = """
-- One row per run of the worker (a daily sweep + investigate pass).
CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger         TEXT NOT NULL,              -- 'scheduled', 'manual' or 'simulated'
    as_of           TEXT NOT NULL,              -- the business date the run looked at, e.g. 2026-10-24
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL DEFAULT 'running',   -- running / ok / failed
    cases_opened    INTEGER NOT NULL DEFAULT 0,
    steps_taken     INTEGER NOT NULL DEFAULT 0,
    calls_started   INTEGER NOT NULL DEFAULT 0,
    llm_cost_usd    REAL NOT NULL DEFAULT 0,
    error           TEXT
);

-- One row per case, e.g. "Kaveri Auto - INV-1042 overdue, Rs 1L unmatched".
CREATE TABLE IF NOT EXISTS investigations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    playbook        TEXT NOT NULL,              -- 'ar' for now; later 'gstr2b', 'balance_confirm', 'bank_change'
    counterparty    TEXT NOT NULL,
    title           TEXT NOT NULL,
    fingerprint     TEXT NOT NULL UNIQUE,       -- stops the same problem being opened twice
    status          TEXT NOT NULL DEFAULT 'detected',
    amount_at_risk  REAL NOT NULL DEFAULT 0,    -- rupees
    facts_json      TEXT NOT NULL DEFAULT '{}', -- what we know so far, grows over time
    waiting_reason  TEXT,                       -- 'call', 'counterparty', 'approval'
    wait_until      TEXT,                       -- don't look at it again before this date
    root_cause      TEXT,
    root_cause_evidence TEXT,
    opened_on       TEXT NOT NULL,              -- business date
    opened_at       TEXT NOT NULL,              -- wall-clock time
    updated_at      TEXT NOT NULL,
    closed_at       TEXT
);

-- One row per thing the agent did: its reasoning, the tool it chose, the result. (Step 6)
CREATE TABLE IF NOT EXISTS agent_steps (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    investigation_id INTEGER NOT NULL REFERENCES investigations(id),
    run_id           INTEGER REFERENCES runs(id),
    ts               TEXT NOT NULL,
    kind             TEXT NOT NULL,             -- 'thought', 'tool_call', 'tool_result', 'blocked'
    tool             TEXT,
    args_json        TEXT,
    result_json      TEXT,
    cost_usd         REAL NOT NULL DEFAULT 0
);

-- One row per phone call. (Step 7)
CREATE TABLE IF NOT EXISTS calls (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    investigation_id INTEGER NOT NULL REFERENCES investigations(id),
    execution_id     TEXT UNIQUE,               -- Bolna's id for the call
    phone            TEXT NOT NULL,
    purpose          TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'requested',
    requested_at     TEXT NOT NULL,
    finished_at      TEXT,
    duration_s       INTEGER,
    cost             REAL,
    transcript       TEXT,
    recording_url    TEXT,
    extracted_json   TEXT
);

-- One row per WhatsApp message or email, coming in or going out. (Steps 8 and 10)
CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    investigation_id INTEGER REFERENCES investigations(id),  -- empty until matched to a case
    channel          TEXT NOT NULL,             -- 'email' or 'whatsapp'
    direction        TEXT NOT NULL,             -- 'in' or 'out'
    external_id      TEXT UNIQUE,               -- the email Message-ID or WhatsApp message id
    sender           TEXT NOT NULL,
    recipient        TEXT NOT NULL,
    subject          TEXT,
    body             TEXT,
    sender_known     INTEGER NOT NULL DEFAULT 0, -- 1 if the sender matches a contact on file
    status           TEXT NOT NULL DEFAULT 'new', -- new / matched / held / sent / failed
    ts               TEXT NOT NULL
);

-- One row per photo or PDF attached to a message, plus what the document reader found. (Step 9)
CREATE TABLE IF NOT EXISTS attachments (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id       INTEGER NOT NULL REFERENCES messages(id),
    filename         TEXT NOT NULL,
    mime_type        TEXT NOT NULL,
    path             TEXT NOT NULL,             -- where the file is saved on disk
    sha256           TEXT NOT NULL,             -- fingerprint of the file, so the same file is never read twice
    doc_type         TEXT,                      -- 'delivery_challan', 'form_16a', 'ledger_statement', ...
    extracted_json   TEXT,                      -- fields the document reader found
    confidence       REAL,                      -- 0 to 1
    review_status    TEXT NOT NULL DEFAULT 'pending'  -- pending / accepted / held / corrected / rejected
);

-- Phone numbers, WhatsApp numbers and emails ON FILE for each counterparty.
-- GUARDRAIL: the agent may only call or message these, and only these senders are trusted.
CREATE TABLE IF NOT EXISTS contacts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    counterparty     TEXT NOT NULL,
    person           TEXT,                      -- e.g. 'Accountant', 'Storekeeper'
    channel          TEXT NOT NULL,             -- 'phone', 'whatsapp' or 'email'
    address          TEXT NOT NULL,             -- +919999999999 or name@example.com
    UNIQUE (channel, address)
);

-- One row per action waiting for a human: a voucher to post, a call to place, a message to send. (Step 11)
CREATE TABLE IF NOT EXISTS approvals (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    investigation_id INTEGER NOT NULL REFERENCES investigations(id),
    kind             TEXT NOT NULL,             -- 'voucher', 'call' or 'message'
    summary          TEXT NOT NULL,
    payload_json     TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',  -- pending / approved / rejected / posted / failed
    created_at       TEXT NOT NULL,
    decided_at       TEXT,
    decided_by       TEXT,
    result_json      TEXT
);

-- The audit trail: one row per thing that happened, by anyone. Can never be changed.
CREATE TABLE IF NOT EXISTS events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ts               TEXT NOT NULL,
    actor            TEXT NOT NULL,             -- 'sweep', 'agent', 'guardrail', 'human', 'executor', 'system'
    action           TEXT NOT NULL,
    investigation_id INTEGER,
    run_id           INTEGER,
    detail_json      TEXT NOT NULL DEFAULT '{}'
);

-- GUARDRAIL: the database itself refuses to edit or delete audit rows.
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'audit trail is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'audit trail is append-only'); END;

-- Durable lessons about a counterparty, e.g. "pays via sister firm". (Step 9)
CREATE TABLE IF NOT EXISTS memory (
    counterparty     TEXT NOT NULL,
    key              TEXT NOT NULL,
    value            TEXT NOT NULL,
    source_investigation INTEGER,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (counterparty, key)
);

-- Switches you control from the web app.
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "agent_enabled": "1",              # the kill switch: "0" stops the agent
    "call_mode": "approval",           # "approval" = you approve each call; "auto" = agent may call contacts on file
    "message_mode": "approval",        # same idea for WhatsApp and email
    "max_steps_per_case_per_run": "8",
    "max_calls_per_day": "10",
    "max_messages_per_day": "20",
    "ocr_min_confidence": "0.80",      # below this, a document is held for your review
    "calling_hours": "09:00-19:00",
    "llm_budget_per_run_usd": "0.50",
}


def now() -> str:
    """Current time with your timezone, e.g. 2026-10-24T21:30:05+05:30."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def connect(path: str = DB_PATH) -> sqlite3.Connection:
    """Open (or create) the database, make sure every table exists, fill default settings."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row          # rows behave like dicts: row["status"]
    conn.execute("PRAGMA foreign_keys = ON")  # REFERENCES above are enforced
    conn.executescript(SCHEMA)
    for key, value in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    return conn


# ----------------------------------------------------------------------------
# 2. THE AUDIT TRAIL - every other helper calls this
# ----------------------------------------------------------------------------
def log_event(conn, actor: str, action: str, detail: dict | None = None,
              investigation_id: int | None = None, run_id: int | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO events(ts, actor, action, investigation_id, run_id, detail_json) VALUES (?,?,?,?,?,?)",
        (now(), actor, action, investigation_id, run_id, json.dumps(detail or {}, ensure_ascii=False, default=str)),
    )
    conn.commit()
    return cur.lastrowid


def events(conn, investigation_id: int | None = None) -> list[dict]:
    sql, args = "SELECT * FROM events", ()
    if investigation_id is not None:
        sql, args = sql + " WHERE investigation_id=?", (investigation_id,)
    rows = conn.execute(sql + " ORDER BY id", args).fetchall()
    return [{**dict(r), "detail": json.loads(r["detail_json"])} for r in rows]


# ----------------------------------------------------------------------------
# 3. RUNS
# ----------------------------------------------------------------------------
def start_run(conn, trigger: str, as_of: str) -> int:
    cur = conn.execute(
        "INSERT INTO runs(trigger, as_of, started_at) VALUES (?,?,?)", (trigger, as_of, now())
    )
    conn.commit()
    log_event(conn, "system", "run started", {"trigger": trigger, "as_of": as_of}, run_id=cur.lastrowid)
    return cur.lastrowid


RUN_COUNTERS = ("cases_opened", "steps_taken", "calls_started", "llm_cost_usd")


def finish_run(conn, run_id: int, status: str = "ok", error: str | None = None, **counts) -> None:
    """Close a run. counts can include cases_opened=2, steps_taken=14, calls_started=1, llm_cost_usd=0.03."""
    unknown = set(counts) - set(RUN_COUNTERS)
    if unknown:
        raise ValueError(f"Unknown run counters: {unknown}")
    sets = ", ".join(f"{k}=?" for k in counts)
    sql = "UPDATE runs SET finished_at=?, status=?, error=?" + (f", {sets}" if sets else "") + " WHERE id=?"
    conn.execute(sql, (now(), status, error, *counts.values(), run_id))
    conn.commit()
    log_event(conn, "system", "run finished", {"status": status, "error": error, **counts}, run_id=run_id)


# ----------------------------------------------------------------------------
# 4. INVESTIGATIONS (cases)
# ----------------------------------------------------------------------------
def open_investigation(conn, playbook: str, counterparty: str, title: str, fingerprint: str,
                       amount_at_risk: float, as_of: str, facts: dict | None = None,
                       run_id: int | None = None) -> tuple[int, bool]:
    """
    Open a case, unless one with the same fingerprint already exists.
    Returns (case_id, created). created=False means "already open - nothing new".
    The fingerprint is how a daily sweep avoids opening INV-1042 again every morning.
    """
    row = conn.execute("SELECT id FROM investigations WHERE fingerprint=?", (fingerprint,)).fetchone()
    if row:
        return row["id"], False
    ts = now()
    cur = conn.execute(
        """INSERT INTO investigations(playbook, counterparty, title, fingerprint, amount_at_risk,
                                      facts_json, opened_on, opened_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (playbook, counterparty, title, fingerprint, amount_at_risk,
         json.dumps(facts or {}, ensure_ascii=False), as_of, ts, ts),
    )
    conn.commit()
    log_event(conn, "sweep", "case opened", {"title": title, "amount_at_risk": amount_at_risk},
              investigation_id=cur.lastrowid, run_id=run_id)
    return cur.lastrowid, True


# Only these columns may be changed through update_investigation.
UPDATABLE = {"status", "amount_at_risk", "waiting_reason", "wait_until", "root_cause", "root_cause_evidence", "title"}


def update_investigation(conn, case_id: int, actor: str = "agent", facts: dict | None = None,
                         run_id: int | None = None, **fields) -> dict:
    """
    Change a case. New facts are MERGED into old facts (nothing is lost).
    Every change is written to the audit trail with before -> after values.
    """
    case = get_investigation(conn, case_id)
    if case is None:
        raise ValueError(f"No investigation {case_id}")
    bad = set(fields) - UPDATABLE
    if bad:
        raise ValueError(f"Can't update {bad}")
    if "status" in fields and fields["status"] not in STATUSES:
        raise ValueError(f"Unknown status {fields['status']!r}; use one of {STATUSES}")

    changes = {k: {"from": case[k], "to": v} for k, v in fields.items() if case[k] != v}
    merged = dict(case["facts"])
    if facts:
        new_facts = {k: v for k, v in facts.items() if merged.get(k) != v}
        if new_facts:
            changes["facts"] = new_facts
        merged.update(facts)
    if not changes:
        return case                      # nothing actually changed: write nothing

    if fields.get("status") in ("resolved", "escalated"):
        fields["closed_at"] = now()
    fields["facts_json"] = json.dumps(merged, ensure_ascii=False)
    fields["updated_at"] = now()
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE investigations SET {sets} WHERE id=?", (*fields.values(), case_id))
    conn.commit()
    log_event(conn, actor, "case updated", changes, investigation_id=case_id, run_id=run_id)
    return get_investigation(conn, case_id)


def get_investigation(conn, case_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM investigations WHERE id=?", (case_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["facts"] = json.loads(d.pop("facts_json"))
    return d


def list_investigations(conn, status: str | None = None) -> list[dict]:
    sql, args = "SELECT id FROM investigations", ()
    if status:
        sql, args = sql + " WHERE status=?", (status,)
    return [get_investigation(conn, r["id"]) for r in conn.execute(sql + " ORDER BY id", args)]


# ----------------------------------------------------------------------------
# 4b. CALLS
# ----------------------------------------------------------------------------
def request_call(conn, investigation_id: int, phone: str, purpose: str,
                 status: str = "requested", execution_id: str | None = None) -> int:
    """Record that a call was requested/placed for a case. Returns the call row id."""
    cur = conn.execute(
        """INSERT INTO calls(investigation_id, execution_id, phone, purpose, status, requested_at)
           VALUES (?,?,?,?,?,?)""",
        (investigation_id, execution_id, phone, purpose, status, now()),
    )
    conn.commit()
    log_event(conn, "agent", "call " + status, {"phone": phone, "purpose": purpose},
              investigation_id=investigation_id)
    return cur.lastrowid


# ----------------------------------------------------------------------------
# 5. SETTINGS
# ----------------------------------------------------------------------------
def get_setting(conn, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        raise KeyError(f"No setting {key!r}")
    return row["value"]


def set_setting(conn, key: str, value, actor: str = "human") -> None:
    old = get_setting(conn, key)
    conn.execute("UPDATE settings SET value=? WHERE key=?", (str(value), key))
    conn.commit()
    log_event(conn, actor, "setting changed", {"key": key, "from": old, "to": str(value)})


# ----------------------------------------------------------------------------
# 6. CALLS (finish) — record a completed call's transcript + extraction
# ----------------------------------------------------------------------------
def finish_call(conn, call_id: int, status: str, transcript: str | None = None,
                extracted: dict | None = None, duration_s: int | None = None,
                cost: float | None = None, recording_url: str | None = None) -> None:
    conn.execute(
        """UPDATE calls SET status=?, finished_at=?, transcript=?, extracted_json=?,
                            duration_s=?, cost=?, recording_url=? WHERE id=?""",
        (status, now(), transcript,
         json.dumps(extracted, ensure_ascii=False, default=str) if extracted is not None else None,
         duration_s, cost, recording_url, call_id),
    )
    conn.commit()
    row = conn.execute("SELECT investigation_id FROM calls WHERE id=?", (call_id,)).fetchone()
    log_event(conn, "agent", "call finished", {"status": status, "cost": cost},
              investigation_id=row["investigation_id"] if row else None)


# ----------------------------------------------------------------------------
# 7. APPROVALS — the human-in-the-loop gate (voucher / call / message)
# ----------------------------------------------------------------------------
def create_approval(conn, investigation_id: int, kind: str, summary: str, payload: dict) -> int:
    """Queue an action for a human to Approve/Reject. Returns the approval id."""
    cur = conn.execute(
        """INSERT INTO approvals(investigation_id, kind, summary, payload_json, created_at)
           VALUES (?,?,?,?,?)""",
        (investigation_id, kind, summary, json.dumps(payload, ensure_ascii=False, default=str), now()),
    )
    conn.commit()
    log_event(conn, "agent", "approval requested", {"kind": kind, "summary": summary},
              investigation_id=investigation_id)
    return cur.lastrowid


def _approval_row(r) -> dict:
    d = dict(r)
    d["payload"] = json.loads(d["payload_json"])
    d["result"] = json.loads(d["result_json"]) if d.get("result_json") else None
    return d


def list_approvals(conn, status: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM approvals", ()
    if status:
        sql, args = sql + " WHERE status=?", (status,)
    return [_approval_row(r) for r in conn.execute(sql + " ORDER BY id DESC", args)]


def get_approval(conn, approval_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
    return _approval_row(r) if r else None


def decide_approval(conn, approval_id: int, status: str, decided_by: str = "human",
                    result: dict | None = None) -> None:
    """Record a human decision (approved/rejected) or the post outcome (posted/failed)."""
    conn.execute(
        "UPDATE approvals SET status=?, decided_at=?, decided_by=?, result_json=? WHERE id=?",
        (status, now(), decided_by,
         json.dumps(result, ensure_ascii=False, default=str) if result is not None else None, approval_id),
    )
    conn.commit()
    row = conn.execute("SELECT investigation_id, kind FROM approvals WHERE id=?", (approval_id,)).fetchone()
    log_event(conn, decided_by, "approval " + status,
              {"approval_id": approval_id, "kind": row["kind"] if row else None, "result": result},
              investigation_id=row["investigation_id"] if row else None)
