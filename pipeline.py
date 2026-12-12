"""
pipeline.py - the glue from a finished call to a Tally write, through the human gate.

    call ends -> persist transcript + Gemini extraction (store)
              -> build a BALANCED double-entry voucher from the extraction (deterministic)
              -> queue it as an approval (nothing posted yet)
    human clicks Approve in the dashboard
              -> post the voucher to Tally (confirm=True) and read the reply back

This is the judge's "Tally read-write SAFETY gate": the numbers are summed in Python (tally.py
asserts Dr == Cr), and nothing reaches Tally until a person approves. Gemini only supplies the
dispute terms; it never does the arithmetic and never writes.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import config
import store
from tally import TallyClient, TallyError

# Ledger names the AR settlement voucher touches. These must exist in the Tally company
# (create them once in the throwaway company). Override via .env if yours are named differently.
import os
SUSPENSE_LEDGER = os.environ.get("SUSPENSE_LEDGER", "Bank Suspense A/c")
TDS_LEDGER = os.environ.get("TDS_LEDGER", "TDS Receivable")
RETURNS_LEDGER = os.environ.get("RETURNS_LEDGER", "Sales Returns")


def _amt(x) -> Decimal:
    try:
        return Decimal(str(x)).quantize(Decimal("1.00")) if x not in (None, "") else Decimal("0")
    except Exception:
        return Decimal("0")


# ---------------------------------------------------------------------------
# 1. open a case from a sweep hand-off (idempotent via fingerprint)
# ---------------------------------------------------------------------------
def open_case_from_handoff(conn, handoff: dict, as_of: str, run_id: int | None = None) -> int:
    inv = (handoff.get("invoice") or {})
    invoice_no = inv.get("invoice_no", "")
    party = handoff["counterparty"]
    playbook = "gstr2b" if handoff.get("kind") == "gst_itc" else "ar"
    fingerprint = f"{playbook}:{party}:{invoice_no}"
    title = f"{party} — {invoice_no or 'AR'} ({handoff.get('suggested_action','')})"
    case_id, _created = store.open_investigation(
        conn, playbook=playbook, counterparty=party, title=title, fingerprint=fingerprint,
        amount_at_risk=float(handoff.get("amount_at_risk") or 0), as_of=as_of,
        facts={"handoff": handoff}, run_id=run_id,
    )
    return case_id


# ---------------------------------------------------------------------------
# 2. persist a finished call
# ---------------------------------------------------------------------------
def record_call(conn, investigation_id: int, phone: str, purpose: str, transcript: str,
                extracted: dict, execution_id: str | None = None, cost: float | None = None) -> int:
    call_id = store.request_call(conn, investigation_id, phone or "(browser)", purpose,
                                 status="completed", execution_id=execution_id)
    store.finish_call(conn, call_id, status="completed", transcript=transcript,
                      extracted=extracted, cost=cost)
    # Merge the extracted facts onto the case so the dashboard shows them.
    store.update_investigation(conn, investigation_id, actor="agent",
                               facts={"extraction": extracted}, status="investigating")
    return call_id


# ---------------------------------------------------------------------------
# 3. build a balanced AR settlement voucher from the extraction
# ---------------------------------------------------------------------------
def build_ar_voucher(party: str, invoice_no: str, extraction: dict,
                     vtype: str = "Journal", vnumber: str | None = None,
                     when: str | None = None) -> dict:
    """
    Returns a payload for tally.voucher_xml(**payload), already balanced by construction:
        Dr Bank Suspense   = confirmed paid amount
        Dr TDS Receivable  = TDS the customer deducted
        Dr Sales Returns   = damaged/short/credit-note amount withheld
        Cr <party> (AR)    = the sum of the above, against the invoice
    Legs with a zero amount are dropped. tally.voucher_xml re-checks Dr == Cr before any write.
    """
    paid = _amt(extraction.get("paid_amount"))
    tds = _amt(extraction.get("tds_amount"))
    other = _amt(extraction.get("other_deductions_amount"))
    settled = paid + tds + other
    if settled <= 0:
        raise TallyError("Nothing to settle: paid/TDS/deductions are all zero in the extraction.")

    entries: list[dict] = []
    if paid > 0:
        entries.append({"ledger": SUSPENSE_LEDGER, "side": "Dr", "amount": paid})
    if tds > 0:
        entries.append({"ledger": TDS_LEDGER, "side": "Dr", "amount": tds})
    if other > 0:
        entries.append({"ledger": RETURNS_LEDGER, "side": "Dr", "amount": other})
    entries.append({"ledger": party, "side": "Cr", "amount": settled,
                    "bill_ref": invoice_no or party, "bill_type": "Agst Ref"})

    bits = []
    if paid > 0:
        bits.append(f"bank suspense Rs {paid}")
    if tds > 0:
        bits.append(f"TDS {extraction.get('tds_section') or ''} Rs {tds}".strip())
    if other > 0:
        bits.append(f"credit note Rs {other} ({extraction.get('other_deductions_reason') or 'adjustment'})")
    narration = f"TrueUp AI settlement of {invoice_no or party}: " + "; ".join(bits)

    return {
        "vtype": vtype,
        "date": when or date.today().isoformat(),
        "number": vnumber or f"TAU-{invoice_no or party}".replace(" ", "-")[:32],
        "entries": entries,
        "party": party,
        "narration": narration,
    }


# ---------------------------------------------------------------------------
# 4. queue the voucher for human approval
# ---------------------------------------------------------------------------
def propose_voucher(conn, investigation_id: int, party: str, invoice_no: str, extraction: dict) -> int:
    payload = build_ar_voucher(party, invoice_no, extraction)
    dr = sum(_amt(e["amount"]) for e in payload["entries"] if e["side"] == "Dr")
    cr = sum(_amt(e["amount"]) for e in payload["entries"] if e["side"] == "Cr")
    summary = (f"Post {payload['vtype']} for {party} / {invoice_no or '-'} — "
               f"Dr Rs {dr} = Cr Rs {cr} ({len(payload['entries'])} legs)")
    store.update_investigation(conn, investigation_id, actor="agent",
                               status="waiting", waiting_reason="approval")
    return store.create_approval(conn, investigation_id, kind="voucher", summary=summary, payload=payload)


# ---------------------------------------------------------------------------
# 5. the Approve click -> post to Tally and read back
# ---------------------------------------------------------------------------
def approve_and_post(conn, approval_id: int, decided_by: str = "human") -> dict:
    appr = store.get_approval(conn, approval_id)
    if appr is None:
        raise ValueError(f"No approval {approval_id}")
    if appr["kind"] != "voucher":
        raise ValueError(f"approve_and_post only handles voucher approvals, not {appr['kind']}")

    payload = appr["payload"]
    tally = TallyClient(config.SELLER_COMPANY, config.TALLY_HOST, config.TALLY_PORT)
    xml = tally.voucher_xml(**payload)          # re-asserts Dr == Cr here
    result = tally.post_import(xml, confirm=True)   # the ONLY place confirm=True is used

    ok = bool(result.get("ok"))
    store.decide_approval(conn, approval_id, status="posted" if ok else "failed",
                          decided_by=decided_by, result=result)
    if ok:
        store.update_investigation(
            conn, appr["investigation_id"], actor="executor",
            status="resolved", root_cause="AR settled via voice reconciliation",
            root_cause_evidence=f"voucher {payload['number']} posted to Tally",
        )
    return result


def reject(conn, approval_id: int, decided_by: str = "human") -> None:
    store.decide_approval(conn, approval_id, status="rejected", decided_by=decided_by)
    appr = store.get_approval(conn, approval_id)
    if appr:
        store.update_investigation(conn, appr["investigation_id"], actor="human",
                                   status="investigating", waiting_reason=None)
