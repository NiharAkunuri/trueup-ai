"""
case_service.py - the one API the live-call layer (agent_tools.py / gemini_live.py) uses to read
and write cases. Every function opens its own short-lived SQLite connection, so it is safe to call
from worker threads (callers use asyncio.to_thread).  See docs/CONTRACTS.md section 1.

Nothing here ever writes to Tally. Vouchers are only QUEUED for a human (pipeline.approve_and_post).
"""
from __future__ import annotations

import copy
import json
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date

import config
import demo_scenario
import investigate
import pipeline
import store
import sweep_report as sw

_TERMS_LOCK = threading.Lock()   # read-modify-write of facts.dispute_terms (+history) across call threads


@contextmanager
def _db():
    conn = store.connect()       # active DB file (config.DB_PATH, or the fresh file after "Reset demo DB")
    try:
        yield conn
    finally:
        conn.close()


def _as_of() -> date:
    return config.demo_today()


# ---------------------------------------------------------------------------
# 1. SNAPSHOT: what the books say today (Tally read-only, or the seeded demo)
# ---------------------------------------------------------------------------
_SNAP_CACHE: dict = {"t": 0.0, "key": None, "data": None}
_SNAP_LOCK = threading.Lock()
SNAP_TTL_S = 60


def _read_gstr2b_file() -> dict:
    with open(config.GSTR2B_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def _read_tally():
    """(ledgers, vouchers, tally_client) from the real Tally, read-only. Raises on any failure."""
    from tally import TallyClient
    t = TallyClient(config.SELLER_COMPANY, config.TALLY_HOST, config.TALLY_PORT,
                    timeout=config.TALLY_TIMEOUT_S)
    t.ping()
    ledgers = t.list_ledgers()
    vouchers = t.list_vouchers(demo_scenario.FY_FROM, _as_of().isoformat())
    if not any(sw.g(l, "PARENT") == sw.DEBTORS_GROUP for l in ledgers):
        raise RuntimeError("Tally answered but has no Sundry Debtors ledgers")
    return ledgers, vouchers, t


def _party_leg_amount(vouchers: list[dict], party: str, invoice_no: str) -> dict:
    """invoice_total / gst / taxable for this party's Sales voucher, read off its ledger legs."""
    for v in vouchers:
        if sw.g(v, "VOUCHERTYPENAME", "VCHTYPE").lower() != "sales":
            continue
        if sw.g(v, "PARTYLEDGERNAME", "PARTYNAME") != party or sw.g(v, "VOUCHERNUMBER") != invoice_no:
            continue
        legs = v.get("entries", [])
        total = next((abs(sw.num(e["amount"])) for e in legs if e["ledger"].strip().lower() == party.strip().lower()), 0.0)
        gst = sum(abs(sw.num(e["amount"])) for e in legs
                  if any(t in e["ledger"].upper() for t in ("CGST", "SGST", "IGST")))
        if total:
            return {"invoice_total": total, "gst": gst, "taxable": total - gst}
    return {}


def _ar_part(ledgers, vouchers, tally_client=None) -> dict:
    as_of = _as_of()
    dues = sw.read_ar_dues(ledgers)
    suspense = sw.read_bank_suspense(vouchers)
    inv_dates = sw.read_invoice_dates(vouchers, demo_scenario.CREDIT_DAYS)
    attach, orphans = sw.match_suspense(dues, suspense, learned_aliases())
    note_alias_applications(suspense)
    actions = sw.analyse(dues, attach, orphans, inv_dates, as_of)
    receivables = [a for a in actions if a.kind == "receivable" and a.actionable]
    pick = next((a for a in receivables if a.counterparty == demo_scenario.CUSTOMER), None) \
        or next((a for a in receivables if a.matched_suspense), None) \
        or (receivables[0] if receivables else None)
    if pick is None:
        raise RuntimeError("Sweep found no receivable worth calling")
    handoff = json.loads(json.dumps(pick.to_handoff(), default=str))
    inv = handoff.get("invoice") or {}
    invoice = {
        "invoice_no": inv.get("invoice_no", ""), "party": pick.counterparty,
        "invoice_date": inv.get("invoice_date"), "due_date": inv.get("due_date"),
        "days_overdue": inv.get("days_overdue"), "outstanding": pick.amount_at_risk,
    }
    amounts = _party_leg_amount(vouchers, pick.counterparty, invoice["invoice_no"])
    d = demo_scenario.INVOICE
    scripted = pick.counterparty == demo_scenario.CUSTOMER and invoice["invoice_no"] == d["no"]
    if not amounts or (scripted and not amounts.get("gst") and amounts["invoice_total"] == d["total"]):
        if scripted:     # demo fallback / sample rows without tax legs: the scripted invoice
            amounts = {"invoice_total": d["total"], "gst": d["cgst"] + d["sgst"], "taxable": d["taxable"]}
        else:
            tot = pick.amount_at_risk
            amounts = {"invoice_total": tot, "gst": round(tot - tot / 1.18, 2), "taxable": round(tot / 1.18, 2)}
    invoice.update(amounts)
    clean_susp = [{"utr": s["utr"], "amount": s["amount"], "date": str(s.get("date", "")),
                   "narration": s["narration"], "_confidence": s.get("_confidence"),
                   "_score": s.get("_score"), "_why": s.get("_why")} for s in suspense]
    state = ""
    if tally_client is not None:
        try:
            state = tally_client.party_contact(pick.counterparty).get("state", "")
        except Exception:
            state = ""
    elif pick.counterparty == demo_scenario.CUSTOMER:
        state = demo_scenario.CUSTOMER_STATE
    return {"handoff": handoff, "invoice": invoice, "suspense": clean_susp, "party_state": state}


def _gst_part(vouchers, source: str, tally_client=None) -> dict:
    as_of = _as_of()
    f = _read_gstr2b_file()
    cutoff = date.fromisoformat(f["filing_cutoff"])
    present = {str(x["invoice_no"]).strip().upper() for x in f.get("gstr2b_present", [])}
    books = f.get("purchases_in_books", [])
    meta = {b["invoice_no"]: b for b in books}
    if source == "tally":
        purchases = sw.read_purchase_invoices(vouchers)
    else:
        purchases = [{"supplier": b["supplier"], "invoice_no": b["invoice_no"], "date": b["date"],
                      "amount": float(b["value"])} for b in books]
    gaps = sw.find_itc_gaps(purchases, present)
    actions = [a for a in sw.analyse_gst(gaps, as_of, cutoff, config.GST_CHASE_BEFORE_DAYS) if a.actionable]
    if not actions:
        raise RuntimeError("No GSTR-2B gap found to chase")
    handoff = json.loads(json.dumps(actions[0].to_handoff(), default=str))
    gap = []
    for g in gaps:
        b = meta.get(g["invoice_no"], {})
        gap.append({"supplier": g["supplier"], "gstin": b.get("gstin", ""), "invoice_no": g["invoice_no"],
                    "invoice_date": b.get("date") or str(g.get("date", "")), "value": b.get("value", g["amount"]),
                    "itc_at_risk": b.get("itc", 0.0), "in_books": True, "in_gstr2b": False,
                    "return_period": f.get("return_period"), "filing_cutoff": f["filing_cutoff"],
                    "days_to_cutoff": (cutoff - as_of).days})
    first = next((g for g in gap if g["invoice_no"] == handoff["invoice"]["invoice_no"]), None)
    state = "Karnataka" if first and first["gstin"].startswith("29") else ""
    return {"handoff": handoff, "invoice": handoff["invoice"],
            "gst": {**f, "gap": gap}, "party_state": state}


def _build_all() -> dict:
    mode = config.DATA_SOURCE
    ledgers = vouchers = tally_client = None
    source = "demo"
    if mode in ("auto", "tally"):
        try:
            ledgers, vouchers, tally_client = _read_tally()
            source = "tally"
        except Exception as e:
            if mode == "tally":
                raise
            ledgers = vouchers = tally_client = None
            print(f"[case_service] Tally unavailable ({str(e)[:90]}); using demo data")
    if source == "demo":
        ledgers, vouchers = sw.demo_data()
    return {"source": source,
            "ar": _ar_part(ledgers, vouchers, tally_client),
            "gstr2b": _gst_part(vouchers, source, tally_client)}


def load_snapshot(playbook: str) -> dict:
    """{"source","as_of","handoff","invoice","suspense","gst","party_state"} for 'ar' or 'gstr2b' (cached 60 s)."""
    if playbook not in ("ar", "gstr2b"):
        raise ValueError(f"Unknown playbook {playbook!r}")
    key = (config.DATA_SOURCE, config.DEMO_TODAY, config.GSTR2B_FILE)
    with _SNAP_LOCK:
        c = _SNAP_CACHE
        if c["data"] is None or c["key"] != key or time.monotonic() - c["t"] > SNAP_TTL_S:
            c.update(data=_build_all(), key=key, t=time.monotonic())
        data = c["data"]
    part = copy.deepcopy(data[playbook])
    return {"source": data["source"], "as_of": _as_of().isoformat(),
            "handoff": part["handoff"], "invoice": part["invoice"],
            "suspense": part.get("suspense", copy.deepcopy(data["ar"]["suspense"])),
            "gst": part.get("gst") or copy.deepcopy(data["gstr2b"]["gst"]),
            "party_state": part.get("party_state", "")}


def clear_snapshot_cache() -> None:
    with _SNAP_LOCK:
        _SNAP_CACHE.update(t=0.0, data=None, key=None)


# ---------------------------------------------------------------------------
# 2. CASES
# ---------------------------------------------------------------------------
def _memory_notes(party: str) -> str:
    return "; ".join(f"{k}: {v}" for k, v in recall(party).items())


def start_demo_case(playbook: str) -> dict:
    snap = load_snapshot(playbook)
    h = snap["handoff"]
    with _db() as conn:
        case_id = pipeline.open_case_from_handoff(conn, h, as_of=demo_scenario.AS_OF)
        store.update_investigation(conn, case_id, actor="system", facts={"source": snap["source"]})
    v = investigate.build_call_variables(h, seller_name=config.SELLER_COMPANY, party_state=snap["party_state"])
    if playbook == "gstr2b":
        g = next((x for x in snap["gst"]["gap"] if x["invoice_no"] == v["invoice_no"]), {})
        v["call_objective"] = sw.gst_call_objective(v["invoice_no"], v["amount_due"])
        v.update({"playbook": "gstr2b", "gstin": g.get("gstin", ""), "itc_at_risk": str(g.get("itc_at_risk", "")),
                  "return_period": snap["gst"].get("return_period", ""), "filing_cutoff": snap["gst"].get("filing_cutoff", ""),
                  "days_to_cutoff": str(g.get("days_to_cutoff", ""))})
    else:
        v["playbook"] = "ar"
        v["invoice_total"] = f'{snap["invoice"].get("invoice_total", 0):.0f}'
    v["memory_notes"] = _memory_notes(h["counterparty"])
    return {"case_id": case_id, "playbook": playbook, "handoff": h, "variables": v, "source": snap["source"]}


def start_call(case_id: int, playbook: str, model: str) -> int:
    with _db() as conn:
        call_id = store.request_call(conn, case_id, "(browser)", f"{playbook} live call ({model})",
                                     status="in_progress", execution_id=f"live-{uuid.uuid4().hex[:12]}")
        case = store.get_investigation(conn, case_id)
        if case and case["status"] == "detected":
            store.update_investigation(conn, case_id, actor="agent", status="investigating")
    return call_id


def log_step(case_id: int, call_id: int | None, kind: str, tool: str | None, args: dict | None,
             result: dict | None, latency_ms: int | None) -> int:
    with _db() as conn:
        return store.add_agent_step(conn, case_id, kind, tool, args,
                                    {"result": result, "latency_ms": latency_ms, "call_id": call_id})


def get_case(case_id: int) -> dict:
    with _db() as conn:
        case = store.get_investigation(conn, case_id)
        if case is None:
            raise ValueError(f"No case {case_id}")
        case["approvals"] = [a for a in store.list_approvals(conn) if a["investigation_id"] == case_id]
        case["calls"] = [dict(r) for r in conn.execute(
            "SELECT id, status, requested_at, finished_at, duration_s FROM calls WHERE investigation_id=?", (case_id,))]
        return case


# ---------------------------------------------------------------------------
# 3. DISPUTE TERMS (idempotent overwrite + history so a correction shows 5,000 -> 4,720)
# ---------------------------------------------------------------------------
def save_dispute_terms(case_id: int, terms: dict) -> int:
    with _TERMS_LOCK, _db() as conn:
        case = store.get_investigation(conn, case_id)
        if case is None:
            raise ValueError(f"No case {case_id}")
        facts = case["facts"]
        history = list(facts.get("dispute_terms_history") or [])
        prev = facts.get("dispute_terms") or {}
        changed = {k: {"from": prev.get(k), "to": v} for k, v in terms.items() if prev.get(k) != v}
        changed.update({k: {"from": v, "to": None} for k, v in prev.items() if k not in terms})
        version = len(history) + 1
        history.append({"version": version, "ts": store.now(), "terms": terms,
                        "changed_fields": changed if prev else {}})
        store.update_investigation(conn, case_id, actor="agent",
                                   facts={"dispute_terms": terms, "dispute_terms_history": history})
        return version


def get_dispute_terms(case_id: int) -> tuple[dict | None, int]:
    with _db() as conn:
        case = store.get_investigation(conn, case_id)
        if case is None:
            return None, 0
        history = case["facts"].get("dispute_terms_history") or []
        return case["facts"].get("dispute_terms"), (history[-1]["version"] if history else 0)


# ---------------------------------------------------------------------------
# 4. APPROVALS (the human gate) and follow-ups
# ---------------------------------------------------------------------------
def queue_voucher(case_id: int, terms: dict) -> tuple[int, dict]:
    with _db() as conn:
        case = store.get_investigation(conn, case_id)
        if case is None:
            raise ValueError(f"No case {case_id}")
        inv_no = ((case["facts"].get("handoff") or {}).get("invoice") or {}).get("invoice_no", "")
        approval_id = pipeline.propose_voucher(conn, case_id, case["counterparty"], inv_no, terms, supersede=True)
        return approval_id, store.get_approval(conn, approval_id)["payload"]


def queue_review(case_id: int, reason_code: str, summary: str, urgency: str = "normal") -> int:
    with _db() as conn:
        payload = {"reason_code": reason_code, "summary": summary, "urgency": urgency}
        approval_id = store.create_approval(
            conn, case_id, kind="review",
            summary=f"[{urgency}] {reason_code}: {summary}", payload=payload)
        store.log_event(conn, "guardrail", "human review requested",
                        {"approval_id": approval_id, **payload}, investigation_id=case_id)
        case = store.get_investigation(conn, case_id)
        if case and case["status"] not in ("resolved", "escalated"):
            store.update_investigation(conn, case_id, actor="guardrail",
                                       status="waiting", waiting_reason="approval")
        return approval_id


def get_approval(approval_id: int) -> dict | None:
    with _db() as conn:
        return store.get_approval(conn, approval_id)


def _dtext(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b %Y')}"


def _case_invoice_no(case: dict) -> str:
    h = (case.get("facts") or {}).get("handoff") or {}
    return str((h.get("invoice") or {}).get("invoice_no") or "")


def _gst_value_and_itc(invoice_no: str) -> tuple[float | None, float | None]:
    try:
        f = _read_gstr2b_file()
        b = next((x for x in f.get("purchases_in_books", []) if str(x["invoice_no"]) == invoice_no), None)
        return (float(b["value"]), float(b.get("itc") or 0)) if b else (None, None)
    except Exception:
        return None, None


def _followup_title(case: dict, kind: str, amount: float | None, due: str) -> str:
    party, inv = case["counterparty"], _case_invoice_no(case) or "-"
    if kind == "gst_filing":
        _val, itc = _gst_value_and_itc(inv)
        itc_txt = f" Input tax credit of Rs {sw.inr(itc)} stays blocked until it appears in our GSTR-2B." if itc else ""
        return f"{party} promised to file GSTR-1 for invoice {inv} by {_dtext(due)}.{itc_txt}"
    amt = f" Rs {sw.inr(amount)}" if amount else ""
    return f"{party} promised to pay{amt} against invoice {inv} by {_dtext(due)}."


def _upsert_followup(conn, case: dict, kind: str, due: str, amount, channel: str, note: str, call_id) -> dict:
    title = _followup_title(case, kind, amount, due)
    fid, action = store.upsert_followup(conn, case["id"], case["counterparty"], kind, due, title,
                                        amount=amount, channel=channel, note=note, call_id=call_id)
    f = store.get_followup(conn, fid)
    return {"id": fid, "action": action, "kind": kind, "due_date": f["due_date"], "title": f["title"],
            "amount": f["amount"], "channel": f["channel"], "status": f["status"]}


def set_followup(case_id: int, date: str, amount: float, channel: str, note: str,   # noqa: A002
                 kind: str | None = None, call_id: int | None = None) -> dict:
    """Schedule (or update) the follow-up for this case. Returns {id, action, kind, due_date, title, ...}."""
    with _db() as conn:
        case = store.get_investigation(conn, case_id)
        kind = kind or ("gst_filing" if (case or {}).get("playbook") == "gstr2b" else "payment")
        store.update_investigation(
            conn, case_id, actor="agent", status="waiting", waiting_reason="counterparty", wait_until=date,
            facts={"followup": {"date": date, "amount": amount, "channel": channel, "note": note}})
        return _upsert_followup(conn, store.get_investigation(conn, case_id), kind, date, amount, channel, note, call_id)


def save_gst_commitment(case_id: int, data: dict, call_id: int | None = None) -> dict | None:
    """Store the supplier's filing commitment. If they gave a date, it also becomes a visible follow-up
    (returned so the live call can show it); no date / refusal -> None (the human-review path handles it)."""
    with _db() as conn:
        kw = {}
        if data.get("will_file") and data.get("filing_commitment_date"):
            kw = {"status": "waiting", "waiting_reason": "counterparty", "wait_until": data["filing_commitment_date"]}
        store.update_investigation(conn, case_id, actor="agent", facts={"gst_commitment": data}, **kw)
        if data.get("will_file") and data.get("filing_commitment_date"):
            case = store.get_investigation(conn, case_id)
            return _upsert_followup(conn, case, "gst_filing", data["filing_commitment_date"], None, "call",
                                    "Supplier's filing commitment from the call", call_id)
        return None


# ---------------------------------------------------------------------------
# 4b. FOLLOW-UPS: what the dashboard shows as alerts
# ---------------------------------------------------------------------------
def list_followups(status: str | None = None, today: date | None = None) -> list[dict]:
    """Follow-ups with days_to_due and an alert level: overdue | due_today | soon (<=2 days) | scheduled | closed."""
    today = today or _as_of()
    with _db() as conn:
        rows = store.list_followups(conn, status)
    for r in rows:
        days = (date.fromisoformat(r["due_date"]) - today).days
        r["days_to_due"] = days
        r["level"] = ("closed" if r["status"] != "open" else "overdue" if days < 0 else "due_today" if days == 0
                      else "soon" if days <= 2 else "scheduled")
    return rows


def backfill_followups() -> int:
    """Create follow-up rows for cases that already carry a facts.followup (scheduled before this table existed)."""
    n = 0
    with _db() as conn:
        for case in store.list_investigations(conn):
            fu = (case.get("facts") or {}).get("followup")
            if not fu or not fu.get("date"):
                continue
            kind = "gst_filing" if case.get("playbook") == "gstr2b" else "payment"
            if conn.execute("SELECT 1 FROM followups WHERE investigation_id=? AND kind=?", (case["id"], kind)).fetchone():
                continue
            _upsert_followup(conn, case, kind, fu["date"], fu.get("amount"), fu.get("channel") or "call",
                             fu.get("note") or "", None)
            n += 1
    return n


def complete_followup(followup_id: int, by: str = "human", note: str = "") -> None:
    with _db() as conn:
        store.close_followup(conn, followup_id, "done", by, note)


def recheck_followup(followup_id: int) -> dict:
    """For a GST filing promise: look at GSTR-2B again (the seeded file here; the real portal in production).
    Present now -> close as done (credit unblocked). Still missing -> leave open and say so."""
    with _db() as conn:
        f = store.get_followup(conn, followup_id)
        if not f:
            raise ValueError(f"No follow-up {followup_id}")
        case = store.get_investigation(conn, f["investigation_id"])
        inv = _case_invoice_no(case or {})
    if f["kind"] != "gst_filing":
        return {"checked": False, "message": "Only GST filing promises can be re-checked against GSTR-2B."}
    file = _read_gstr2b_file()
    present = {str(x["invoice_no"]).strip().upper() for x in file.get("gstr2b_present", [])}
    if inv.strip().upper() in present:
        complete_followup(followup_id, "system", f"{inv} is now in GSTR-2B - input tax credit unblocked")
        return {"checked": True, "filed": True, "message": f"{inv} now appears in GSTR-2B - credit unblocked."}
    return {"checked": True, "filed": False,
            "message": f"{inv} is STILL missing from GSTR-2B ({file.get('source', 'GSTR-2B')}). Escalate to a human."}


def escalate_followup(followup_id: int, by: str = "human") -> int:
    """The promise was not kept: raise a high-urgency human review and close the follow-up as escalated."""
    with _db() as conn:
        f = store.get_followup(conn, followup_id)
    if not f:
        raise ValueError(f"No follow-up {followup_id}")
    reason = "gst_no_commitment" if f["kind"] == "gst_filing" else "amount_dispute"
    review_id = queue_review(f["investigation_id"], reason, f"Promise not kept: {f['title']}", "high")
    with _db() as conn:
        store.close_followup(conn, followup_id, "escalated", by, f"human review #{review_id}")
    return review_id


# ---------------------------------------------------------------------------
# 5. LEARNINGS  (what the agent picked up on calls, shown on the dashboard, and APPLIED later)
# ---------------------------------------------------------------------------
_MEM_KEY = {"payer_alias": "pays_via", "gst_filing_frequency": "gst_filing_frequency"}
KIND_LABEL = {"payer_alias": "Pays via another name", "gst_filing_frequency": "GST filing frequency"}


def learning_effect(kind: str, party: str, value: str) -> str:
    if kind == "payer_alias":
        return (f"Any bank receipt whose narration mentions '{value}' is tagged to {party}'s pending invoice automatically "
                "(posting to Tally still needs your Approve).")
    if kind == "gst_filing_frequency":
        day = "13th (quarterly / IFF)" if value == "quarterly" else "11th (monthly)"
        return (f"{party} files GSTR-1 {value}: its invoices must be filed by the {day} to reach our GSTR-2B. "
                "Asha no longer asks, and the cutoff is worked out from this.")
    return ""


def learn(counterparty: str, kind: str, value: str, case_id: int, call_id: int | None = None) -> dict:
    """Save a learning (and the short prompt note that Asha sees on the next call)."""
    value = str(value).strip()
    with _db() as conn:
        lid, action = store.upsert_learning(conn, counterparty, kind, value, case_id, call_id)
        if action != "unchanged":
            store.upsert_memory(conn, counterparty, _MEM_KEY.get(kind, kind), value, case_id)
    return {"id": lid, "action": action, "kind": kind, "counterparty": counterparty, "value": value,
            "label": KIND_LABEL.get(kind, kind), "effect": learning_effect(kind, counterparty, value)}


def list_learnings(active_only: bool = False) -> list[dict]:
    with _db() as conn:
        rows = store.list_learnings(conn, active_only)
    for r in rows:
        r["label"] = KIND_LABEL.get(r["kind"], r["kind"])
        r["effect"] = learning_effect(r["kind"], r["counterparty"], r["value"])
    return rows


def set_learning_active(learning_id: int, active: bool, by: str = "human") -> None:
    with _db() as conn:
        store.set_learning_active(conn, learning_id, active, by)


def learned_aliases() -> dict[str, list[dict]]:
    """{party: [{'alias', 'id'}]} for every ACTIVE payer-alias learning (the sweep matches bank narrations with it)."""
    out: dict[str, list[dict]] = {}
    try:
        with _db() as conn:
            for r in store.list_learnings(conn, active_only=True):
                if r["kind"] == "payer_alias":
                    out.setdefault(r["counterparty"], []).append({"alias": r["value"], "id": r["id"]})
    except Exception:
        pass
    return out


def note_alias_applications(suspense: list[dict]) -> None:
    """Count (once per receipt) every time a learned alias tagged a bank receipt."""
    try:
        with _db() as conn:
            for sp in suspense:
                lid = sp.get("_learning_id")
                if lid:
                    store.record_learning_applied(conn, lid, str(sp.get("utr") or sp.get("narration")),
                                                  f"tagged Rs {sw.inr(sp['amount'])} ({sp.get('narration','')[:60]}) to {sp.get('_party','')}")
    except Exception:
        pass


def test_narration(narration: str, amount: float) -> dict:
    """What would the sweep do with a NEW bank receipt like this? Compares matching without and with learnings."""
    inv = load_snapshot("ar")["invoice"]
    party, out = inv.get("party", ""), float(inv.get("outstanding") or 0)
    susp = {"amount": float(amount), "narration": narration}
    without = sw.score_suspense(party, out, dict(susp))
    with_l = sw.score_suspense(party, out, dict(susp), learned_aliases().get(party))
    return {"party": party, "invoice_no": inv.get("invoice_no"), "outstanding": out,
            "without": without, "with_learnings": with_l,
            "tagged": with_l["confidence"] in ("high", "medium"), "learning_id": with_l.get("learning_id")}


def gst_frequency(party: str) -> str | None:
    """'monthly' | 'quarterly' if we learned it on an earlier call (and it is still switched on), else None."""
    try:
        with _db() as conn:
            for r in store.list_learnings(conn, active_only=True):
                if r["kind"] == "gst_filing_frequency" and r["counterparty"] == party:
                    return r["value"] if r["value"] in ("monthly", "quarterly") else None
    except Exception:
        pass
    return None


def gst_cutoff_info(party: str, freq: str | None = None) -> dict:
    """The GSTR-1 cutoff for THIS supplier: 11th if monthly, 13th if quarterly (IFF). Unknown until we learn it."""
    f = _read_gstr2b_file()
    cuts = f.get("filing_cutoffs") or {"monthly": f["filing_cutoff"], "quarterly": f["filing_cutoff"]}
    freq = freq or gst_frequency(party)
    iso = cuts.get(freq) if freq else None
    days = (date.fromisoformat(iso) - _as_of()).days if iso else None
    return {"frequency": freq or "unknown", "filing_cutoff": iso, "days_to_cutoff": days,
            "monthly_cutoff": cuts.get("monthly"), "quarterly_cutoff": cuts.get("quarterly"),
            "return_period": f.get("return_period", "")}


def backfill_learnings() -> int:
    """Turn legacy memory rows (written before the Learnings tab existed) into learnings."""
    n = 0
    try:
        with _db() as conn:
            rows = conn.execute("SELECT counterparty, key, value, source_investigation FROM memory").fetchall()
            for r in rows:
                kind = next((k for k, v in _MEM_KEY.items() if v == r["key"]), None)
                if kind and not conn.execute("SELECT 1 FROM learnings WHERE counterparty=? AND kind=?",
                                             (r["counterparty"], kind)).fetchone():
                    store.upsert_learning(conn, r["counterparty"], kind, r["value"], r["source_investigation"])
                    n += 1
    except Exception:
        pass
    return n


# ---------------------------------------------------------------------------
# 5b. MEMORY (prompt notes)
# ---------------------------------------------------------------------------
def remember(counterparty: str, key: str, value: str, case_id: int) -> None:
    with _db() as conn:
        store.upsert_memory(conn, counterparty, key, value, case_id)


def recall(counterparty: str) -> dict:
    with _db() as conn:
        return store.get_memory(conn, counterparty)


# ---------------------------------------------------------------------------
# 6. CALL LIFECYCLE
# ---------------------------------------------------------------------------
def finish_call(call_id: int, transcript: str, extracted: dict | None, duration_s: int,
                status: str = "completed") -> None:
    with _db() as conn:
        store.finish_call(conn, call_id, status=status, transcript=transcript, extracted=extracted)
        conn.execute("UPDATE calls SET duration_s=? WHERE id=?", (duration_s, call_id))
        conn.commit()
        if extracted:
            row = conn.execute("SELECT investigation_id FROM calls WHERE id=?", (call_id,)).fetchone()
            if row:
                store.update_investigation(conn, row["investigation_id"], actor="agent",
                                           facts={"extraction": extracted})


def call_actions(call_id: int) -> list[dict]:
    """The agent's tool calls for one call, oldest first, with latency_ms."""
    with _db() as conn:
        row = conn.execute("SELECT investigation_id FROM calls WHERE id=?", (call_id,)).fetchone()
        if row is None:
            return []
        out = []
        for s in store.list_agent_steps(conn, row["investigation_id"]):
            res = s.get("result") or {}
            if res.get("call_id") != call_id:
                continue
            out.append({"id": s["id"], "ts": s["ts"], "kind": s["kind"], "tool": s["tool"],
                        "args": s["args"], "result": res.get("result"), "latency_ms": res.get("latency_ms")})
        return out
