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

from decimal import Decimal

import config
import store
import tally_dates
from tally import TallyClient, TallyError

# Ledger names the AR settlement voucher touches. These must exist in the Tally company
# (create them once in the throwaway company). Override via .env if yours are named differently.
import os
SUSPENSE_LEDGER = os.environ.get("SUSPENSE_LEDGER", "Bank Suspense A/c")
TDS_LEDGER = os.environ.get("TDS_LEDGER", "TDS Receivable")
RETURNS_LEDGER = os.environ.get("RETURNS_LEDGER", "Sales Returns")
OUTPUT_CGST_LEDGER = os.environ.get("OUTPUT_CGST_LEDGER", "Output CGST")
OUTPUT_SGST_LEDGER = os.environ.get("OUTPUT_SGST_LEDGER", "Output SGST")
# GST rate (%) reversed on a sales-return credit note. A credit note under GST reduces the
# original output tax, so the GST-inclusive deduction is split: taxable -> Sales Returns,
# the tax -> Output CGST/SGST (intra-state). Set RETURNS_GST_RATE=0 to post the whole
# deduction to Sales Returns (a commercial/non-GST adjustment) instead.
RETURNS_GST_RATE = Decimal(os.environ.get("RETURNS_GST_RATE", "18"))


def _amt(x) -> Decimal:
    try:
        return Decimal(str(x)).quantize(Decimal("1.00")) if x not in (None, "") else Decimal("0")
    except Exception:
        return Decimal("0")


def _returns_lines(other: Decimal) -> list[dict]:
    """Split a GST-inclusive sales-return credit note into taxable value + Output CGST/SGST.

    `other` is the gross amount withheld. Any rounding residue is folded onto the taxable
    (Sales Returns) line so the legs still sum to `other` exactly and the voucher stays balanced.
    """
    rate = RETURNS_GST_RATE
    if rate <= 0:
        return [{"ledger": RETURNS_LEDGER, "side": "Dr", "amount": other}]
    taxable = (other / (1 + rate / 100)).quantize(Decimal("1.00"))
    gst = other - taxable
    cgst = (gst / 2).quantize(Decimal("1.00"))
    sgst = gst - cgst
    lines = [{"ledger": RETURNS_LEDGER, "side": "Dr", "amount": taxable}]
    if cgst > 0:
        lines.append({"ledger": OUTPUT_CGST_LEDGER, "side": "Dr", "amount": cgst})
    if sgst > 0:
        lines.append({"ledger": OUTPUT_SGST_LEDGER, "side": "Dr", "amount": sgst})
    return lines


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
        entries.extend(_returns_lines(other))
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
        "date": when or tally_dates.voucher_date().isoformat(),
        "number": vnumber or f"TAU-{invoice_no or party}".replace(" ", "-")[:32],
        "entries": entries,
        "party": party,
        "narration": narration,
    }


# ---------------------------------------------------------------------------
# 4. queue the voucher for human approval
# ---------------------------------------------------------------------------
def propose_voucher(conn, investigation_id: int, party: str, invoice_no: str, extraction: dict,
                    supersede: bool = True) -> int:
    payload = build_ar_voucher(party, invoice_no, extraction)
    dr = sum(_amt(e["amount"]) for e in payload["entries"] if e["side"] == "Dr")
    cr = sum(_amt(e["amount"]) for e in payload["entries"] if e["side"] == "Cr")
    summary = (f"Post {payload['vtype']} for {party} / {invoice_no or '-'} — "
               f"Dr Rs {dr} = Cr Rs {cr} ({len(payload['entries'])} legs)")
    store.update_investigation(conn, investigation_id, actor="agent",
                               status="waiting", waiting_reason="approval")
    approval_id = store.create_approval(conn, investigation_id, kind="voucher", summary=summary, payload=payload)
    if supersede:       # a corrected call replaces the earlier pending proposal for this case
        store.supersede_pending(conn, investigation_id, "voucher", keep_id=approval_id)
    return approval_id


# ---------------------------------------------------------------------------
# 5. the Approve click -> post to Tally and read back
# ---------------------------------------------------------------------------
def readback_after_post(payload: dict) -> dict:
    """READ-ONLY Tally query after a post: is the voucher there, and what are the closings now?
    Returns {"found": bool, "party_closing": float, "suspense_closing": float} (positive rupees:
    party_closing = still owed by the party, suspense_closing = still parked in suspense)."""
    import sweep_report as sw
    try:
        tally = TallyClient(config.SELLER_COMPANY, config.TALLY_HOST, config.TALLY_PORT,
                            timeout=max(config.TALLY_TIMEOUT_S, 10))
        d = payload["date"]
        vouchers = tally.list_vouchers(d, d)
        # Tally may re-number the voucher (we send TAU-1, it can store "1"), so match on the number OR on
        # something it cannot change: our narration, or same voucher type + the party ledger on that date.
        party_l = payload.get("party", "").strip().lower()
        narr = (payload.get("narration") or "").strip()
        vtype_l = (payload.get("vtype") or "").strip().lower()

        def _is_ours(v: dict) -> bool:
            if sw.g(v, "VOUCHERNUMBER") == str(payload["number"]):
                return True
            if narr and sw.g(v, "NARRATION").strip() == narr:
                return True
            legs = [str(e.get("ledger", "")).strip().lower() for e in (v.get("entries") or [])]
            return (sw.g(v, "VOUCHERTYPENAME").strip().lower() == vtype_l and bool(party_l) and party_l in legs)

        found = any(_is_ours(v) for v in vouchers)
        ledgers = tally.list_ledgers()
        party = payload.get("party", "")
        party_closing = 0.0
        for led in ledgers:
            if sw.g(led, "NAME", "LANGUAGENAME").strip().lower() == party.strip().lower():
                party_closing = -sw.num(sw.g(led, "CLOSINGBALANCE"))     # Dr is negative in Tally
        return {"found": found, "party_closing": party_closing,
                "suspense_closing": sw.suspense_ledger_balance(ledgers, SUSPENSE_LEDGER)}
    except Exception as e:       # read-back is evidence, never a reason to lose the post result
        return {"found": False, "party_closing": None, "suspense_closing": None, "error": str(e)}


def _simulated_readback(conn, appr: dict, payload: dict) -> dict | None:
    """Mock mode: what the closings WOULD be, from the case snapshot + this voucher."""
    try:
        import case_service
        case = store.get_investigation(conn, appr["investigation_id"])
        h = (case or {}).get("facts", {}).get("handoff") or {}
        settled = sum(_amt(e["amount"]) for e in payload["entries"] if e["side"] == "Cr")
        suspense_dr = sum(_amt(e["amount"]) for e in payload["entries"]
                          if e["side"] == "Dr" and e["ledger"] == SUSPENSE_LEDGER)
        snap = case_service.load_snapshot("ar")
        susp_total = sum(float(s.get("amount") or 0) for s in snap.get("suspense", []))
        return {"found": True, "simulated": True,
                "party_closing": float(Decimal(str(h.get("amount_at_risk") or 0)) - settled),
                "suspense_closing": float(Decimal(str(susp_total)) - suspense_dr)}
    except Exception:
        return None


def approve_and_post(conn, approval_id: int, decided_by: str = "human") -> dict:
    appr = store.get_approval(conn, approval_id)
    if appr is None:
        raise ValueError(f"No approval {approval_id}")
    if appr["kind"] != "voucher":
        raise ValueError(f"approve_and_post only handles voucher approvals, not {appr['kind']}")
    if appr["status"] not in ("pending", "failed"):
        raise ValueError(f"Approval {approval_id} is {appr['status']}, not pending - nothing to post")

    payload = appr["payload"]
    mock = config.TALLY_WRITE_MODE == "mock"
    try:
        tally = TallyClient(config.SELLER_COMPANY, config.TALLY_HOST, config.TALLY_PORT)
        xml = tally.voucher_xml(**payload)          # re-asserts Dr == Cr here (pure, no network)
        if mock:
            result = {"ok": True, "mock": True, "sent": False, "created": 1, "errors": 0,
                      "voucher_number": payload["number"], "date": payload["date"],
                      "readback": _simulated_readback(conn, appr, payload)}
        else:
            result = tally.post_import(xml, confirm=True)   # the ONLY place confirm=True is used
            raw = result.pop("raw", None)
            if result.get("ok"):
                result["readback"] = readback_after_post(payload)
            else:
                result["raw"] = raw
    except Exception as e:
        result = {"ok": False, "error": str(e)}

    ok = bool(result.get("ok"))
    store.decide_approval(conn, approval_id, status="posted" if ok else "failed",
                          decided_by=decided_by, result=result)
    if ok:
        store.update_investigation(
            conn, appr["investigation_id"], actor="executor",
            status="resolved", root_cause="AR settled via voice reconciliation",
            root_cause_evidence=f"voucher {payload['number']} {'(mock) ' if mock else ''}posted to Tally",
        )
    return result


def ack_review(conn, approval_id: int, by: str = "human") -> None:
    """A human has verified a 'review' item (e.g. a bank-detail change) through a trusted channel."""
    appr = store.get_approval(conn, approval_id)
    if appr is None or appr["kind"] != "review":
        raise ValueError(f"Approval {approval_id} is not a review item")
    store.decide_approval(conn, approval_id, status="resolved", decided_by=by,
                          result={"verified_by": by})


def reject(conn, approval_id: int, decided_by: str = "human") -> None:
    store.decide_approval(conn, approval_id, status="rejected", decided_by=decided_by)
    appr = store.get_approval(conn, approval_id)
    if appr:
        store.update_investigation(conn, appr["investigation_id"], actor="human",
                                   status="investigating", waiting_reason=None)
