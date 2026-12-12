"""
app.py - TrueUp AI dashboard (Streamlit) over cfo_pulse.db.

    source .venv/bin/activate
    streamlit run app.py

Tabs: Overview · Investigations · Approvals (the human gate) · Calls · Audit trail.
The Approve button is the ONLY path that writes to Tally — it calls pipeline.approve_and_post,
which posts the balanced voucher with confirm=True and reads Tally back.
The live Gemini voice call runs in the separate FastAPI app (uvicorn gemini_live:app --port 8000).
"""
from __future__ import annotations

import json
from datetime import date

import streamlit as st

import store
import pipeline
from sweep_report import inr

st.set_page_config(page_title="TrueUp AI", page_icon="📞", layout="wide")


@st.cache_resource
def get_conn():
    # check_same_thread off so Streamlit's threads can share the one connection.
    import sqlite3
    conn = sqlite3.connect(store.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(store.SCHEMA)
    for k, v in store.DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
    conn.commit()
    return conn


conn = get_conn()


def seed_demo():
    """Open the AR + GST demo cases and queue one balanced voucher, so the dashboard has content."""
    import sweep_report as sw
    from investigate import build_call_variables  # noqa: F401 (kept for parity)

    as_of = "2026-10-24"
    # AR demo
    ledgers, vouchers = sw.demo_data()
    dues = sw.read_ar_dues(ledgers)
    suspense = sw.read_bank_suspense(vouchers)
    inv_dates = sw.read_invoice_dates(vouchers)
    attach, orphans = sw.match_suspense(dues, suspense)
    actions = sw.analyse(dues, attach, orphans, inv_dates, date(2026, 10, 24))
    kaveri_case = None
    for a in actions:
        if a.actionable:
            cid = pipeline.open_case_from_handoff(conn, a.to_handoff(), as_of)
            if "Kaveri" in a.counterparty:
                kaveri_case = (cid, a.to_handoff())
    # A finished-call extraction for the Kaveri case, then a proposed (balanced) voucher.
    if kaveri_case:
        cid, h = kaveri_case
        extraction = {
            "payment_confirmed": True, "payment_for_this_invoice": True, "paid_amount": 100000,
            "payer_account_name": "Kaveri Enterprises (sister firm)", "payment_reference": "HDFCN5202610184821",
            "tds_deducted": True, "tds_amount": 200, "tds_section": "194Q",
            "other_deductions_amount": 4720, "other_deductions_reason": "20 rusted shafts, credit note",
            "agreed_balance": 131080, "promise_to_pay_date": "2026-10-25", "amount_promised": 131080,
            "language_used": "Hindi", "call_summary": "Confirmed sister-firm payment, 194Q TDS and damage credit note.",
        }
        pipeline.record_call(conn, cid, phone="(browser)", purpose="AR reconciliation",
                             transcript="(demo seeded call)", extracted=extraction)
        inv = (h.get("invoice") or {})
        # only propose if not already pending for this case
        existing = [a for a in store.list_approvals(conn, "pending") if a["investigation_id"] == cid]
        if not existing:
            pipeline.propose_voucher(conn, cid, h["counterparty"], inv.get("invoice_no", ""), extraction)

    # GST demo
    gv, present, cutoff = sw.demo_gst_data()
    purchases = sw.read_purchase_invoices(gv)
    gaps = sw.find_itc_gaps(purchases, present)
    for a in sw.analyse_gst(gaps, as_of=date(2026, 12, 10), filing_cutoff=cutoff):
        if a.actionable:
            pipeline.open_case_from_handoff(conn, a.to_handoff(), as_of)


# ---- sidebar ----
st.sidebar.title("TrueUp AI")
st.sidebar.caption("Voice-native AR & GST reconciliation · Gemini")
st.sidebar.link_button("▶ Open live Gemini call", "http://localhost:8000")
if st.sidebar.button("Seed demo data"):
    seed_demo()
    st.sidebar.success("Demo cases + a pending voucher created.")
st.sidebar.caption(f"DB: {store.DB_PATH}")

cases = store.list_investigations(conn)
approvals_pending = store.list_approvals(conn, "pending")

tab_over, tab_cases, tab_appr, tab_calls, tab_audit = st.tabs(
    ["Overview", "Investigations", f"Approvals ({len(approvals_pending)})", "Calls", "Audit trail"]
)

# ---- Overview ----
with tab_over:
    at_risk = sum(c["amount_at_risk"] for c in cases if c["status"] not in ("resolved",))
    resolved = [c for c in cases if c["status"] == "resolved"]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Open cases", len([c for c in cases if c["status"] != "resolved"]))
    c2.metric("₹ at risk", inr(at_risk))
    c3.metric("Pending approvals", len(approvals_pending))
    c4.metric("Resolved", len(resolved))
    st.caption("Cases are opened by the sweep; voice calls add facts; vouchers post only after you Approve.")

# ---- Investigations ----
with tab_cases:
    if not cases:
        st.info("No cases yet. Use **Seed demo data** in the sidebar, or run the sweep against Tally.")
    for c in cases:
        with st.expander(f"#{c['id']} · {c['title']} · {c['status'].upper()} · ₹{inr(c['amount_at_risk'])}"):
            st.write(f"**Playbook:** {c['playbook']}  |  **Counterparty:** {c['counterparty']}")
            if c.get("root_cause"):
                st.success(f"Root cause: {c['root_cause']} — {c.get('root_cause_evidence','')}")
            st.json(c["facts"])

# ---- Approvals (the gate) ----
with tab_appr:
    if not approvals_pending:
        st.info("No pending approvals.")
    for ap in approvals_pending:
        st.markdown(f"**#{ap['id']} · {ap['kind']}** — {ap['summary']}")
        payload = ap["payload"]
        if ap["kind"] == "voucher":
            rows = [{"Ledger": e["ledger"], "Dr": inr(e["amount"]) if e["side"] == "Dr" else "",
                     "Cr": inr(e["amount"]) if e["side"] == "Cr" else ""} for e in payload["entries"]]
            st.table(rows)
            st.caption(f"{payload['vtype']} · {payload['number']} · {payload['date']} — {payload['narration']}")
        col1, col2, _ = st.columns([1, 1, 4])
        if col1.button("✅ Approve & post to Tally", key=f"ap{ap['id']}"):
            try:
                result = pipeline.approve_and_post(conn, ap["id"])
                if result.get("ok"):
                    st.success(f"Posted to Tally ✓ created={result.get('created')} errors={result.get('errors')}")
                else:
                    st.error(f"Tally did not accept it: {result.get('line_errors') or result}")
            except Exception as e:
                st.error(f"Could not post: {e}")
            st.rerun()
        if col2.button("✖ Reject", key=f"rj{ap['id']}"):
            pipeline.reject(conn, ap["id"])
            st.rerun()
        st.divider()

# ---- Calls ----
with tab_calls:
    rows = conn.execute("SELECT * FROM calls ORDER BY id DESC").fetchall()
    if not rows:
        st.info("No calls yet.")
    for r in rows:
        with st.expander(f"Call #{r['id']} · case {r['investigation_id']} · {r['status']}"):
            st.write(f"**Phone:** {r['phone']}  |  **Purpose:** {r['purpose']}")
            if r["transcript"]:
                st.text(r["transcript"])
            if r["extracted_json"]:
                st.json(json.loads(r["extracted_json"]))

# ---- Audit trail ----
with tab_audit:
    st.caption("Append-only — the database refuses to edit or delete these rows.")
    evs = store.events(conn)
    st.dataframe(
        [{"id": e["id"], "ts": e["ts"], "actor": e["actor"], "action": e["action"],
          "case": e["investigation_id"], "detail": json.dumps(e["detail"], ensure_ascii=False)} for e in evs],
        use_container_width=True, hide_index=True,
    )
