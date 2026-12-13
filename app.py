"""
app.py - TrueUp AI dashboard (Streamlit) over the case database (config.DB_PATH).

    source .venv/bin/activate
    streamlit run app.py

Tabs: Overview · Investigations · Follow-ups · Learnings · Approvals (the human gate) · Calls · Audit trail.
The Approve button is the ONLY path that writes to Tally - it calls pipeline.approve_and_post,
which posts the balanced voucher (or, with TALLY_WRITE_MODE=mock, simulates it) and reads Tally back.
The live Gemini voice call runs in the separate FastAPI app (uvicorn gemini_live:app --port 8000);
its calls, actions, approvals and human reviews land in this same database.
"""
from __future__ import annotations

import json
import os

import streamlit as st

import case_service
import config
import pipeline
import store
from sweep_report import inr

st.set_page_config(page_title="TrueUp AI", page_icon="📞", layout="wide")


def db():
    """A short-lived connection per script run / fragment run (the live-call server writes concurrently)."""
    return store.connect()


def rs(x) -> str:
    return "₹" + inr(x)


# ---- sidebar ----
st.sidebar.title("TrueUp AI")
st.sidebar.caption("Voice-native AR & GST reconciliation · Gemini")
st.sidebar.link_button("▶ Open live Gemini call", os.environ.get("VOICE_URL", "http://localhost:8008"))

if st.sidebar.button("Load demo cases"):
    try:
        loaded = [case_service.start_demo_case(p) for p in ("ar", "gstr2b")]
        st.sidebar.success("Cases ready: " + ", ".join(f"#{r['case_id']} ({r['playbook']}, {r['source']})" for r in loaded))
    except Exception as e:
        st.sidebar.error(f"Could not load demo cases: {e}")

if st.sidebar.button("Reset demo DB"):
    new_path = store.new_db_path()
    case_service.clear_snapshot_cache()
    st.sidebar.success("Now using a fresh database. The old one is kept untouched.")
    st.sidebar.code(new_path)
st.sidebar.caption(f"DB: {store.db_path()}")

try:
    case_service.backfill_followups()
    case_service.backfill_learnings()
except Exception:
    pass
conn = db()
cases = store.list_investigations(conn)

# ---- Follow-ups: what the agent promised to chase, with alerts when they fall due ----
LEVEL_ICON = {"overdue": "🔴", "due_today": "🟠", "soon": "🟡", "scheduled": "🔵", "closed": "⚪"}
LEVEL_TEXT = {"overdue": "OVERDUE", "due_today": "DUE TODAY", "soon": "DUE SOON", "scheduled": "SCHEDULED", "closed": "CLOSED"}


def _due_phrase(f) -> str:
    d = f["days_to_due"]
    return ("overdue by %d day(s)" % -d) if d < 0 else "due today" if d == 0 else "due tomorrow" if d == 1 else "due in %d days" % d


@st.fragment(run_every="3s")
def alert_banner():
    """Shown above every tab: open follow-ups that are due soon / today / overdue."""
    hot = [f for f in case_service.list_followups("open") if f["level"] in ("overdue", "due_today", "soon")]
    for f in hot:
        text = f"{LEVEL_ICON[f['level']]} **{LEVEL_TEXT[f['level']]}** · {f['title']} ({_due_phrase(f)}). See the **Follow-ups** tab."
        (st.error if f["level"] in ("overdue", "due_today") else st.warning)(text)


@st.fragment(run_every="3s")
def followups_view():
    rows = case_service.list_followups()
    if not rows:
        st.info("No follow-ups yet. When Asha schedules one on a call, or a supplier commits to file, it appears here "
                "and raises an alert as the date approaches.")
        return
    st.caption(f"Alerts are measured against **{config.demo_today().isoformat()}**. "
               "A follow-up is closed when a human marks it done, GSTR-2B shows the invoice, or it is escalated.")
    for f in rows:
        icon, lvl = LEVEL_ICON[f["level"]], LEVEL_TEXT[f["level"]]
        kind = "GSTR-1 filing promise" if f["kind"] == "gst_filing" else "Payment promise"
        with st.expander(f"{icon} {lvl} · {f['counterparty']} · {kind} · {f['due_date']}", expanded=f["status"] == "open"):
            st.write(f["title"])
            src = f"call {f['call_id']}" if f["call_id"] else "agent"
            st.caption(f"**Due** {f['due_date']}" + (f" ({_due_phrase(f)})" if f["status"] == "open" else "")
                       + f"  ·  **Case** #{f['investigation_id']}  ·  **Source** {src}  ·  **Status** {f['status'].upper()}")
            if f.get("closed_note"):
                st.caption(f"Closed by {f['closed_by']}: {f['closed_note']}")
            if f["status"] == "open":
                b1, b2, b3 = st.columns(3)
                if f["kind"] == "gst_filing" and b1.button("Re-check GSTR-2B", key=f"rc{f['id']}"):
                    res = case_service.recheck_followup(f["id"])
                    (st.success if res.get("filed") else st.warning)(res["message"])
                if b2.button("Mark done", key=f"dn{f['id']}"):
                    case_service.complete_followup(f["id"], "human", "marked done on the dashboard")
                    st.rerun(scope="fragment")
                if b3.button("Not kept → escalate to human", key=f"es{f['id']}"):
                    rid = case_service.escalate_followup(f["id"])
                    st.warning(f"Human review #{rid} raised (see Approvals).")


# ---- Learnings: what the agent picked up on calls, and where it is used ----
@st.fragment(run_every="3s")
def learnings_view():
    rows = case_service.list_learnings()
    st.caption("Lessons Asha picks up on calls. Each one is **applied** later: a learned payer name tags matching bank "
               "receipts to the right customer, and a learned filing frequency sets a supplier's GSTR-1 cutoff. "
               "You can switch any of them off.")
    if not rows:
        st.info("Nothing learned yet. Run a call: when a customer says they pay through a sister firm, or a supplier says "
                "whether they file monthly or quarterly, it shows up here.")
    for r in rows:
        on = bool(r["active"])
        icon = "🧠" if on else "⚪"
        with st.expander(f"{icon} {r['counterparty']} · {r['label']} · {r['value']}" + ("" if on else "  (switched off)"),
                         expanded=on):
            st.write(f"**What we learned:** {r['counterparty']} → *{r['value']}*")
            st.write(f"**What it does:** {r['effect']}")
            src = f"case #{r['source_case']}" if r["source_case"] else "agent"
            if r.get("source_call"):
                src += f", call {r['source_call']}"
            st.caption(f"**Learned from** {src} on {r['created_at'][:16].replace('T', ' ')}  ·  "
                       f"**Used** {r['times_applied']} time(s)"
                       + (f", last {r['last_applied_at'][:16].replace('T', ' ')}" if r["last_applied_at"] else ""))
            if on and st.button("Switch off", key=f"lroff{r['id']}"):
                case_service.set_learning_active(r["id"], False)
                st.rerun(scope="fragment")
            if not on and st.button("Switch on", key=f"lron{r['id']}"):
                case_service.set_learning_active(r["id"], True)
                st.rerun(scope="fragment")


def narration_tester():
    st.markdown("#### Try it: a new bank receipt arrives")
    st.caption("Type what a bank narration might say. We show how the sweep would treat it **without** and **with** the learnings.")
    c1, c2 = st.columns([3, 1])
    narr = c1.text_input("Bank narration", value="UPI-HUBLI TRADERS-REF 4421", key="tn_narr")
    amt = c2.number_input("Amount (₹)", min_value=1.0, value=50000.0, step=1000.0, key="tn_amt")
    if st.button("Check", key="tn_go"):
        try:
            res = case_service.test_narration(narr, amt)
        except Exception as e:
            st.error(f"Could not run the check: {e}")
            return
        w, l = res["without"], res["with_learnings"]
        st.write(f"Against **{res['party']}**'s pending invoice {res['invoice_no']} (₹{inr(res['outstanding'])} outstanding):")
        a, b = st.columns(2)
        a.metric("Without learnings", w["confidence"].upper(), f"score {w['score']}", delta_color="off")
        b.metric("With learnings", l["confidence"].upper(), f"score {l['score']}", delta_color="off")
        (st.success if res["tagged"] else st.warning)(
            (f"Tagged to {res['party']}: " if res["tagged"] else "Not tagged, stays in Bank Suspense: ") + l["why"])


# ---- Daily Log: a short, dated diary of what the agent learned, one line each ----
def _learning_short(r) -> str:
    k, cp, v = r["kind"], r["counterparty"], r["value"]
    if k == "payer_alias":
        return f"**{cp}** pays under another name — '{v}'"
    if k == "gst_filing_frequency":
        return f"**{cp}** files GSTR-1 **{v}**"
    return f"**{cp}** — {r['label']}: {v}"


@st.fragment(run_every="3s")
def daily_learnings_view():
    st.caption("A short diary of what Asha learned, by day (newest first). One line each; full detail and the on/off "
               "switches live in the **Learnings** tab.")
    rows = case_service.list_learnings()
    if not rows:
        st.info("Nothing learned yet. Each call teaches Asha a thing or two — a customer's paying name, a supplier's "
                "filing frequency — and it lands here, dated, one line each.")
        return
    by_day: dict[str, list] = {}
    for r in sorted(rows, key=lambda x: x["created_at"], reverse=True):
        by_day.setdefault(r["created_at"][:10], []).append(r)
    for day, items in by_day.items():
        st.markdown(f"**{day}**  ·  {len(items)} learned")
        for r in items:
            on = bool(r["active"])
            icon = "🧠" if on else "⚪"
            line = f"{icon} `{r['created_at'][11:16]}`  {_learning_short(r)}"
            if not on:
                line += "  _(switched off)_"
            st.markdown(line)
        st.divider()


alert_banner()

tab_over, tab_cases, tab_fu, tab_learn, tab_daily, tab_appr, tab_calls, tab_audit = st.tabs(
    ["Overview", "Investigations", "Follow-ups", "Learnings", "Daily Log", "Approvals", "Calls", "Audit trail"]
)

# ---- Overview ----
with tab_over:
    mode = config.TALLY_WRITE_MODE
    last_source = next((c["facts"].get("source") for c in reversed(cases) if c["facts"].get("source")), None)
    banner = (f"Tally write mode: **{mode.upper()}**"
              + (" - approvals are simulated, nothing reaches Tally" if mode == "mock" else " - Approve posts to Tally for real")
              + f"  |  Data source: **{config.DATA_SOURCE}**" + (f" (last load: {last_source})" if last_source else "")
              + f"  |  As of **{config.demo_today().isoformat()}**")
    (st.warning if mode == "mock" else st.success)(banner)

    pending = [a for a in store.list_approvals(conn) if a["status"] == "pending"]
    at_risk = sum(c["amount_at_risk"] for c in cases if c["status"] != "resolved")
    resolved = [c for c in cases if c["status"] == "resolved"]
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Open cases", len([c for c in cases if c["status"] != "resolved"]))
    c2.metric("₹ at risk", inr(at_risk))
    c3.metric("Pending approvals", len(pending))
    c4.metric("Open follow-ups", len([f for f in case_service.list_followups("open")]))
    c5.metric("Resolved", len(resolved))
    st.caption("Cases are opened by the sweep; voice calls add facts; vouchers post only after you Approve.")

# ---- Investigations ----
with tab_cases:
    if not cases:
        st.info("No cases yet. Use **Load demo cases** in the sidebar, or run the sweep against Tally.")
    for c in cases:
        with st.expander(f"#{c['id']} · {c['title']} · {c['status'].upper()} · {rs(c['amount_at_risk'])}"):
            st.write(f"**Playbook:** {c['playbook']}  |  **Counterparty:** {c['counterparty']}"
                     + (f"  |  **Follow-up:** {c['wait_until']}" if c.get("wait_until") else ""))
            if c.get("root_cause"):
                st.success(f"Root cause: {c['root_cause']} — {c.get('root_cause_evidence','')}")
            st.json(c["facts"], expanded=False)


# ---- Approvals (the gate) - auto-refreshes while a live call is queueing things ----
def _lines_table(payload: dict) -> list[dict]:
    return [{"Ledger": e["ledger"], "Dr": inr(e["amount"]) if e["side"] == "Dr" else "",
             "Cr": inr(e["amount"]) if e["side"] == "Cr" else ""} for e in payload.get("entries", [])]


def _readback_line(result: dict | None, party: str) -> str:
    rb = (result or {}).get("readback")
    if not rb:
        return ""
    if rb.get("error"):
        return f"Read-back failed: {rb['error']}"
    tag = " (simulated, mock mode)" if (rb.get("simulated") or (result or {}).get("mock")) else ""
    pc, sc = rb.get("party_closing"), rb.get("suspense_closing")
    return (f"Read-back{tag}: voucher {'found' if rb.get('found') else 'NOT found'} · "
            f"{party} closing Dr {rs(pc) if pc is not None else '-'} · "
            f"Bank Suspense closing Cr {rs(sc) if sc is not None else '-'}")


@st.fragment(run_every="3s")
def approvals_view():
    c = db()
    items = store.list_approvals(c)
    cmap = {x["id"]: x for x in store.list_investigations(c)}
    live = [a for a in items if a["status"] == "pending"]
    st.subheader(f"Approvals · {len(live)} pending")
    if not items:
        st.info("No approvals yet. They appear here as soon as a call queues a voucher or asks for human review.")
    for ap in sorted(items, key=lambda a: (a["status"] != "pending", -a["id"])):
        case = cmap.get(ap["investigation_id"], {})
        party = case.get("counterparty", "")
        who = f"case #{ap['investigation_id']} · {party}"
        payload, status, aid = ap["payload"], ap["status"], ap["id"]

        if status == "superseded":      # greyed: replaced by a corrected proposal
            st.caption(f"~~#{aid} · {ap['kind']} · {who} — {ap['summary']}~~  ·  superseded by a corrected proposal")
            continue

        if ap["kind"] == "review":
            urgent = payload.get("urgency") == "high"
            st.markdown(f"**#{aid} · human review{' · HIGH' if urgent else ''}** · {who}")
            st.write(f"**Reason:** `{payload.get('reason_code')}` — {payload.get('summary')}")
            if status == "pending":
                if st.button("✔ Mark verified", key=f"ack{aid}"):
                    pipeline.ack_review(c, aid, "human")
                    st.rerun()
            else:
                st.success(f"Verified ({status}) at {ap.get('decided_at')}")
            st.divider()
            continue

        # voucher
        st.markdown(f"**#{aid} · voucher · {status.upper()}** · {who}")
        st.write(ap["summary"])
        st.table(_lines_table(payload))
        st.caption(f"{payload.get('vtype')} · {payload.get('number')} · {payload.get('date')} — {payload.get('narration')}")
        err_key = f"err{aid}"
        if status == "pending":
            col1, col2, _ = st.columns([2, 1, 4])
            if col1.button("✅ Approve & post to Tally", key=f"ap{aid}"):
                try:
                    result = pipeline.approve_and_post(c, aid)
                    st.session_state[err_key] = "" if result.get("ok") else str(result.get("error") or result.get("line_errors") or result)
                except Exception as e:
                    st.session_state[err_key] = str(e)
                st.rerun()
            if col2.button("✖ Reject", key=f"rj{aid}"):
                pipeline.reject(c, aid)
                st.rerun()
        elif status == "posted":
            res = ap.get("result") or {}
            st.success("✓ Posted" + (" (mock - Tally untouched)" if res.get("mock") else " to Tally")
                       + f" · voucher {payload.get('number')} dated {payload.get('date')}")
            line = _readback_line(res, party)
            if line:
                st.info(line)
        elif status == "failed":
            res = ap.get("result") or {}
            st.error(f"Tally did not accept it: {res.get('error') or res.get('line_errors') or res}")
            if st.button("Retry", key=f"retry{aid}"):
                try:
                    pipeline.approve_and_post(c, aid)
                except Exception as e:
                    st.session_state[err_key] = str(e)
                st.rerun()
        elif status == "rejected":
            st.warning("Rejected")
        if st.session_state.get(err_key):
            st.error("Could not post: " + st.session_state[err_key])
        st.divider()
    c.close()


with tab_fu:
    followups_view()

with tab_learn:
    learnings_view()
    narration_tester()

with tab_daily:
    daily_learnings_view()

with tab_appr:
    approvals_view()


# ---- Calls - auto-refreshes so a live call shows up as it happens ----
MONEY = {"paid_amount", "tds_amount", "other_deductions_amount", "amount_promised"}


def _fmt(k, v):
    return inr(v) if k in MONEY and v not in (None, "") else v


def _terms_view(terms: dict | None, history: list[dict]) -> None:
    if not terms:
        st.caption("No dispute terms captured on this case yet.")
        return
    st.markdown(f"**Dispute terms (current: v{history[-1]['version'] if history else 1})**")
    st.table([{"Field": k, "Value": _fmt(k, v)} for k, v in terms.items()])
    if len(history) > 1:
        st.markdown("**History**")
        for h in history:
            ch = h.get("changed_fields") or {}
            if h["version"] == 1:
                st.write("v1 · captured")
            elif not ch:
                st.write(f"v{h['version']} · re-confirmed, no change")
            else:
                diffs = ", ".join(f"`{k}` {_fmt(k, v['from'])} → {_fmt(k, v['to'])}" for k, v in ch.items())
                st.write(f"v{h['version']} · corrected: {diffs}")


@st.fragment(run_every="3s")
def calls_view():
    c = db()
    rows = c.execute("SELECT * FROM calls ORDER BY id DESC").fetchall()
    if not rows:
        st.info("No calls yet. Start one from **Open live Gemini call** in the sidebar.")
    for r in rows:
        case = store.get_investigation(c, r["investigation_id"]) or {}
        facts = case.get("facts", {})
        dur = f" · {r['duration_s']}s" if r["duration_s"] else ""
        with st.expander(f"Call #{r['id']} · case {r['investigation_id']} · {case.get('counterparty','')} · {r['status']}{dur}",
                         expanded=r["status"] == "in_progress"):
            st.write(f"**Phone:** {r['phone']}  |  **Purpose:** {r['purpose']}  |  **Started:** {r['requested_at']}")
            left, right = st.columns(2)
            with left:
                st.markdown("**Transcript**")
                st.text(r["transcript"] or ("(call in progress - transcript saved when it ends)"
                                            if r["status"] == "in_progress" else "(none)"))
            with right:
                _terms_view(facts.get("dispute_terms"), facts.get("dispute_terms_history") or [])
                if facts.get("gst_commitment"):
                    st.markdown("**GST commitment**")
                    st.json(facts["gst_commitment"])
            acts = case_service.call_actions(r["id"])
            st.markdown(f"**Action log** ({len(acts)})")
            if acts:
                st.dataframe(
                    [{"time": a["ts"][11:19], "tool": a["tool"] or a["kind"],
                      "args": json.dumps(a["args"], ensure_ascii=False) if a["args"] else "",
                      "result": json.dumps(a["result"], ensure_ascii=False)[:160] if a["result"] is not None else "",
                      "latency ms": a["latency_ms"]} for a in acts],
                    width="stretch", hide_index=True)
            else:
                st.caption("No tool calls recorded for this call.")
            if r["extracted_json"]:
                with st.expander("Extraction (post-call)"):
                    st.json(json.loads(r["extracted_json"]))
    c.close()


with tab_calls:
    calls_view()

# ---- Audit trail ----
with tab_audit:
    st.caption("Append-only — the database refuses to edit or delete these rows.")
    evs = store.events(conn)
    st.dataframe(
        [{"id": e["id"], "ts": e["ts"], "actor": e["actor"], "action": e["action"],
          "case": e["investigation_id"], "detail": json.dumps(e["detail"], ensure_ascii=False)} for e in reversed(evs)],
        width="stretch", hide_index=True,
    )
conn.close()
