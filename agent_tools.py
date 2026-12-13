"""
agent_tools.py - the tools Asha (Gemini Live) can call BY VOICE during a call.

    declarations(playbook)       -> the Vertex function declarations handed to LiveConnectConfig(tools=...)
    dispatch(ctx, name, args)    -> runs one tool; returns {"response", "ui", "events"}; NEVER raises

Rules (see docs/CONTRACTS.md section 2):
  * All money is computed with Decimal in Python. The model only reports what the customer said;
    it speaks only numbers these tools return.
  * Nothing here writes to Tally. propose_settlement_voucher only QUEUES an approval for a human.
  * Numeric args may arrive as strings / floats ("1,00,000", "Rs 200", 4720.0) and are coerced.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import config
import sweep_report as sw

TWO = Decimal("0.01")

REASON_CODES = ["bank_account_change", "amount_dispute", "unrecognised_payment",
                "tds_certificate", "gst_no_commitment", "other"]
URGENCIES = ["normal", "high"]

SPOKEN_ACK_BANK = ("I can't change bank details on a call; our finance team will verify through your "
                   "registered contact. Please don't pay to any new account until then.")


@dataclass
class CallContext:
    case_id: int
    call_id: int | None
    playbook: str
    snapshot: dict
    # per-call scratch (not part of the contract): remembers the approval proposed for a terms version
    state: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _cs():
    import case_service  # lazy: owned by another stream, may not exist at import time
    return case_service


def _dec(x, default: Decimal | None = None) -> Decimal:
    """Coerce '1,00,000' / 'Rs 200' / 4720.0 / None to a 2-dp Decimal."""
    if x is None or x == "":
        if default is not None:
            return default
        raise ValueError("missing number")
    if isinstance(x, bool):
        raise ValueError("not a number")
    if isinstance(x, Decimal):
        return x.quantize(TWO)
    s = re.sub(r"[^\d.\-]", "", str(x).replace(",", ""))
    if s in ("", "-", ".", "-."):
        if default is not None:
            return default
        raise ValueError(f"cannot read a number from {x!r}")
    try:
        return Decimal(s).quantize(TWO)
    except InvalidOperation:
        raise ValueError(f"cannot read a number from {x!r}")


def _f(d: Decimal) -> float | int:
    """JSON-friendly number: int when whole, else float with 2 dp."""
    d = Decimal(d).quantize(TWO)
    return int(d) if d == d.to_integral_value() else float(d)


def _inr(d) -> str:
    """Indian digit grouping: 131080 -> '1,31,080' (paise only when present)."""
    d = _dec(d, Decimal("0"))
    whole = abs(d).to_integral_value(rounding="ROUND_DOWN")
    frac = abs(d) - whole
    s = sw.inr(int(whole))
    if frac:
        s += f".{int(frac * 100):02d}"
    return ("-" if d < 0 else "") + s


def _bool(x) -> bool:
    if isinstance(x, str):
        return x.strip().lower() in ("true", "yes", "y", "1", "haan")
    return bool(x)


def _int(x, default=None):
    try:
        return int(Decimal(str(x).strip()))
    except Exception:
        return default


def _parse_date(s) -> date | None:
    if s is None or str(s).strip() == "":
        return None
    if isinstance(s, date):
        return s
    s = str(s).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%d.%m.%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _dtext(d: date | str | None) -> str:
    d = _parse_date(d) if not isinstance(d, date) else d
    return f"{d.day} {d:%B %Y}" if d else ""


def _learning_event(lr: dict | None) -> list:
    """The call page shows a 'learned' card; the dashboard's Learnings tab lists the same row."""
    if not lr or lr.get("action") == "unchanged":
        return []
    return [{"type": "learning", "learning_id": lr["id"], "action": lr["action"], "kind": lr["kind"],
             "label": lr.get("label", ""), "counterparty": lr["counterparty"], "value": lr["value"],
             "effect": lr.get("effect", ""), "dashboard_url": config.DASHBOARD_URL}]


def _followup_event(fu: dict | None) -> list:
    """The call page shows a 'follow-up scheduled' card, and the dashboard raises an alert for the same row."""
    if not fu:
        return []
    return [{"type": "followup", "followup_id": fu["id"], "kind": fu["kind"], "action": fu["action"],
             "due_date": fu["due_date"], "due_text": _dtext(fu["due_date"]), "title": fu["title"],
             "amount": fu.get("amount"), "channel": fu.get("channel"), "status": fu.get("status", "open"),
             "dashboard_url": config.DASHBOARD_URL}]


def _ok(response: dict, title: str, summary: str, severity: str = "info", events: list | None = None) -> dict:
    response = {"ok": True, **response}
    return {"response": response, "ui": {"title": title, "summary": summary, "severity": severity},
            "events": events or []}


def _err(msg: str, title: str = "Tool error", severity: str = "warn", **extra) -> dict:
    return {"response": {"ok": False, "error": msg, **extra},
            "ui": {"title": title, "summary": msg, "severity": severity}, "events": []}


# --- reading the call's data -------------------------------------------------
def _handoff(ctx: CallContext) -> dict:
    return (ctx.snapshot or {}).get("handoff") or {}


def _party(ctx: CallContext) -> str:
    h = _handoff(ctx)
    inv = (ctx.snapshot or {}).get("invoice") or {}
    return h.get("counterparty") or inv.get("party") or inv.get("counterparty") or config.BUYER_COMPANY


def _invoice(ctx: CallContext) -> dict:
    """Normalised invoice facts for this call (Decimal money). Falls back to the demo scenario."""
    snap = ctx.snapshot or {}
    raw = dict(((snap.get("handoff") or {}).get("invoice")) or {})
    raw.update(snap.get("invoice") or {})
    inv_no = str(raw.get("invoice_no") or raw.get("no") or "")
    base = {}
    try:
        import demo_scenario as ds
        if not inv_no or inv_no == ds.INVOICE["no"]:
            base = dict(ds.INVOICE)
    except Exception:
        pass
    inv_no = inv_no or str(base.get("no", ""))
    taxable = raw.get("taxable", base.get("taxable"))
    total = raw.get("invoice_total", raw.get("total", base.get("total")))
    outstanding = raw.get("outstanding")
    if outstanding is None:
        outstanding = (_handoff(ctx).get("amount_at_risk") if _handoff(ctx).get("amount_at_risk") else total)
    gst = raw.get("gst")
    if gst is None and total is not None and taxable is not None:
        gst = _dec(total) - _dec(taxable)
    if total is None:
        total = outstanding
    due = raw.get("due_date") or base.get("due")
    due_d = _parse_date(due)
    days = raw.get("days_overdue")
    if days in (None, "") and due_d:
        days = (config.demo_today() - due_d).days
    return {
        "invoice_no": inv_no,
        "party": raw.get("party") or _party(ctx),
        "invoice_date": raw.get("invoice_date") or raw.get("date") or base.get("date") or "",
        "due_date": due_d.isoformat() if due_d else "",
        "days_overdue": _int(days, 0),
        "taxable": _dec(taxable, Decimal("0")),
        "gst": _dec(gst, Decimal("0")),
        "invoice_total": _dec(total, Decimal("0")),
        "outstanding": _dec(outstanding, _dec(total, Decimal("0"))),
    }


def _gst_data(ctx: CallContext) -> dict:
    g = (ctx.snapshot or {}).get("gst") or {}
    if g.get("purchases_in_books"):
        return g
    try:
        import json
        from pathlib import Path
        p = Path(config.GSTR2B_FILE)
        if not p.is_absolute():
            p = Path(__file__).parent / p
        return {**json.loads(p.read_text(encoding="utf-8")), **g}
    except Exception:
        return g


def _gst_gaps(ctx: CallContext) -> tuple[list[dict], dict]:
    g = _gst_data(ctx)
    present = {(str(x.get("gstin", "")).upper(), str(x.get("invoice_no", "")).strip().upper())
               for x in g.get("gstr2b_present", [])}
    gaps = [p for p in g.get("purchases_in_books", [])
            if (str(p.get("gstin", "")).upper(), str(p.get("invoice_no", "")).strip().upper()) not in present]
    return gaps, g


# ---------------------------------------------------------------------------
# tool handlers
# ---------------------------------------------------------------------------
def _lookup_invoice(ctx, a):
    inv = _invoice(ctx)
    asked = str(a.get("invoice_no") or "").strip()
    if asked and inv["invoice_no"] and asked.lower().lstrip("#") not in (inv["invoice_no"].lower(), f"inv-{inv['invoice_no']}".lower()):
        return _err(f"No invoice '{asked}' for this customer. The open invoice on this call is {inv['invoice_no']}.",
                    "Invoice lookup", invoice_on_call=inv["invoice_no"])
    resp = {
        "invoice_no": inv["invoice_no"], "party": inv["party"], "invoice_date": inv["invoice_date"],
        "due_date": inv["due_date"], "days_overdue": inv["days_overdue"],
        "taxable": _f(inv["taxable"]), "gst": _f(inv["gst"]),
        "invoice_total": _f(inv["invoice_total"]), "outstanding": _f(inv["outstanding"]),
    }
    return _ok(resp, f"Looked up invoice {inv['invoice_no']}",
               f"{inv['party']}: Rs {_inr(inv['outstanding'])} outstanding, {inv['days_overdue']} days overdue")


def _check_suspense(ctx, a):
    amount = _dec(a.get("amount"), Decimal("0"))
    hint = str(a.get("payer_hint") or "")
    hint_tokens = sw.name_tokens(hint) if hint else set()
    out = []
    for s in (ctx.snapshot or {}).get("suspense") or []:
        s_amt = _dec(s.get("amount"), Decimal("0"))
        amt_match = amount > 0 and abs(s_amt - amount) <= Decimal("1")
        narr = " ".join(str(s.get(k, "")) for k in ("narration", "utr"))
        overlap = len(hint_tokens & sw.name_tokens(narr)) if hint_tokens else 0
        if amount > 0 and not amt_match and not overlap:
            continue
        if amt_match and overlap:
            conf, why = "high", "amount and payer name both match the bank narration"
        elif amt_match:
            conf, why = "high" if s.get("_confidence") == "high" else "medium", "amount matches exactly"
        elif overlap:
            conf, why = "medium", "payer name matches the bank narration"
        else:
            conf, why = str(s.get("_confidence") or "low"), "listed in suspense"
        out.append({"utr": s.get("utr", ""), "amount": _f(s_amt), "date": str(s.get("date", "")),
                    "narration": s.get("narration", ""), "confidence": conf,
                    "why": f"{why}; {s['_why']}" if s.get("_why") else why,
                    "_rank": (amt_match, overlap, float(s.get("_score") or 0))})
    out.sort(key=lambda m: m["_rank"], reverse=True)
    for m in out:
        m.pop("_rank")
    best = out[0] if out else None
    summary = (f"Rs {_inr(best['amount'])} in suspense (UTR {best['utr']}) - {best['confidence']} confidence"
               if best else "No matching payment in bank suspense")
    return _ok({"matches": out, "best": best}, "Checked bank suspense", summary,
               "success" if best else "warn")


_TERM_NUMERIC = ("paid_amount", "tds_amount", "other_deductions_amount", "amount_promised")
_TERM_TEXT = ("tds_section", "other_deductions_reason", "payment_reference", "payer_account_name",
              "promise_to_pay_date", "correction_note")


def _record_terms(ctx, a):
    cs = _cs()
    inv = _invoice(ctx)
    if a.get("paid_amount") in (None, ""):
        return _err("paid_amount is required (use 0 if nothing was paid). Send the FULL set of terms.", "Record terms")
    terms: dict = {
        "paid_amount": _dec(a.get("paid_amount")),
        "tds_amount": _dec(a.get("tds_amount"), Decimal("0")),
        "other_deductions_amount": _dec(a.get("other_deductions_amount"), Decimal("0")),
    }
    if a.get("amount_promised") not in (None, ""):
        terms["amount_promised"] = _dec(a.get("amount_promised"))
    for k in _TERM_TEXT:
        v = a.get(k)
        if v not in (None, ""):
            terms[k] = str(v).strip()
    if terms.get("promise_to_pay_date"):
        d = _parse_date(terms["promise_to_pay_date"])
        if d:
            terms["promise_to_pay_date"] = d.isoformat()
    for k in ("paid_amount", "tds_amount", "other_deductions_amount"):
        if terms[k] < 0:
            return _err(f"{k} cannot be negative.", "Record terms")
    stored = {k: (_f(v) if isinstance(v, Decimal) else v) for k, v in terms.items()}
    stored["tds_deducted"] = terms["tds_amount"] > 0
    stored["payment_confirmed"] = terms["paid_amount"] > 0
    stored["payment_for_this_invoice"] = terms["paid_amount"] > 0

    prev, prev_ver = cs.get_dispute_terms(ctx.case_id)
    prev = prev or {}
    if prev and prev == stored:                      # identical re-statement: idempotent, keep the version
        version, changed = prev_ver, {}
    else:
        derived = ("tds_deducted", "payment_confirmed", "payment_for_this_invoice")
        changed = {k: {"from": prev.get(k), "to": v} for k, v in stored.items()
                   if prev and k not in derived and prev.get(k) != v}
        changed.update({k: {"from": v, "to": None} for k, v in prev.items()
                        if prev and k not in stored and k not in derived})
        version = cs.save_dispute_terms(ctx.case_id, stored)

    base = inv["outstanding"] if inv["outstanding"] > 0 else inv["invoice_total"]
    settled = terms["paid_amount"] + terms["tds_amount"] + terms["other_deductions_amount"]
    balance_after = base - settled

    warnings = []
    section = (terms.get("tds_section") or "").upper().replace(" ", "")
    if terms["tds_amount"] > 0 and inv["taxable"] > 0 and (not section or "194Q" in section):
        expected = (inv["taxable"] * Decimal("0.001")).quantize(TWO)
        if terms["tds_amount"] != expected:
            warnings.append(f"TDS under 194Q is normally 0.1% of the taxable value, i.e. Rs {_inr(expected)}; "
                            f"customer said Rs {_inr(terms['tds_amount'])}. Recorded as stated, provisional until Form 16A.")
    if balance_after < 0:
        warnings.append(f"Settled amount exceeds the outstanding by Rs {_inr(-balance_after)}.")
    if "amount_promised" in terms and terms["amount_promised"] != balance_after and balance_after >= 0:
        warnings.append(f"Promised Rs {_inr(terms['amount_promised'])} does not equal the balance after "
                        f"these terms, Rs {_inr(balance_after)}.")
    if terms["paid_amount"] > 0 and (ctx.snapshot or {}).get("suspense"):
        sus = [_dec(s.get("amount"), Decimal("0")) for s in ctx.snapshot["suspense"]]
        if terms["paid_amount"] not in sus:
            warnings.append("Paid amount does not match any payment sitting in bank suspense.")
    try:
        import pipeline
        pipeline.build_ar_voucher(_party(ctx), inv["invoice_no"], stored)
    except Exception as e:
        warnings.append(f"Cannot build a voucher from these terms yet: {e}")

    learn_ev: list = []
    if terms.get("payer_account_name"):
        try:
            learn_ev = _learning_event(cs.learn(_party(ctx), "payer_alias", terms["payer_account_name"],
                                                ctx.case_id, ctx.call_id))
        except Exception:
            pass

    # --- the spoken read-back (template from CONTRACTS.md) ---
    bits = []
    if terms["paid_amount"] > 0:
        s = f"payment of Rs {_inr(terms['paid_amount'])}"
        if terms.get("payer_account_name"):
            s += f" from {terms['payer_account_name']}"
        s += f" against invoice {inv['invoice_no']}"
        bits.append(s)
    if terms["tds_amount"] > 0:
        bits.append(f"TDS under {terms.get('tds_section') or '194Q'} Rs {_inr(terms['tds_amount'])}")
    if terms["other_deductions_amount"] > 0:
        s = f"credit note Rs {_inr(terms['other_deductions_amount'])}"
        if terms.get("other_deductions_reason"):
            s += f" for {terms['other_deductions_reason']}"
        bits.append(s)
    text = "Let me confirm: " + "; ".join(bits) if bits else "Let me confirm: no payment or deductions so far"
    text += f". That settles Rs {_inr(settled)} of Rs {_inr(base)}, leaving Rs {_inr(balance_after)}"
    pd = terms.get("promise_to_pay_date")
    if pd:
        text += f", to be paid by {_dtext(pd)}"
    text += ". Is that correct?"

    resp = {
        "version": version, "terms": stored,
        "computed": {"invoice_total": _f(base), "settled": _f(settled), "balance_after": _f(balance_after)},
        "warnings": warnings, "readback_text": text, "changed_fields": changed,
    }
    note = " (correction)" if changed else ""
    return _ok(resp, f"Recorded terms v{version}{note}",
               f"Paid Rs {_inr(terms['paid_amount'])}, TDS Rs {_inr(terms['tds_amount'])}, "
               f"other Rs {_inr(terms['other_deductions_amount'])} -> balance Rs {_inr(balance_after)}",
               "warn" if warnings else "success", learn_ev)


def _propose_voucher(ctx, a):
    cs = _cs()
    if not _bool(a.get("customer_confirmed")):
        return _err("Refused: the customer has not explicitly confirmed. Read back the terms and wait for a clear "
                    "yes before calling this tool with customer_confirmed=true.", "Voucher proposal refused",
                    needs="explicit_customer_confirmation")
    terms, latest = cs.get_dispute_terms(ctx.case_id)
    if not terms:
        return _err("No dispute terms recorded yet. Call record_dispute_terms first.", "Voucher proposal refused")
    asked = _int(a.get("terms_version"))
    if asked != latest:
        return _err(f"Stale terms_version {a.get('terms_version')}; the latest recorded version is {latest}. "
                    f"Read back the latest terms and get a fresh yes.", "Voucher proposal refused",
                    latest_version=latest)
    cache = ctx.state.setdefault("proposed", {})
    if latest in cache:                                   # model retried: do not queue a duplicate
        return cache[latest]
    inv = _invoice(ctx)
    approval_id, payload = cs.queue_voucher(ctx.case_id, terms)
    lines = [{"ledger": e["ledger"], "side": e["side"], "amount": _f(_dec(e["amount"]))}
             for e in payload.get("entries", [])]
    dr = sum((_dec(e["amount"]) for e in payload.get("entries", []) if e["side"] == "Dr"), Decimal("0"))
    cr = sum((_dec(e["amount"]) for e in payload.get("entries", []) if e["side"] == "Cr"), Decimal("0"))
    base = inv["outstanding"] if inv["outstanding"] > 0 else inv["invoice_total"]
    balance_after = base - cr
    number, vdate = payload.get("number", ""), payload.get("date", "")
    text = (f"Recorded. Voucher {number} for Rs {_inr(cr)} is proposed and waiting for our controller's approval; "
            f"nothing is posted to Tally until it is approved. Rs {_inr(balance_after)} remains due.")
    resp = {
        "approval_id": approval_id, "voucher_number": number, "date": vdate, "lines": lines,
        "dr_total": _f(dr), "cr_total": _f(cr), "balance_after": _f(balance_after),
        "status": "PENDING_HUMAN_APPROVAL", "posted_to_tally": False, "confirmation_text": text,
    }
    ev = {"type": "readback", "approval_id": approval_id, "voucher_number": number, "date": vdate,
          "lines": lines, "dr_total": _f(dr), "cr_total": _f(cr), "text": text,
          "status": "PENDING_HUMAN_APPROVAL"}
    out = _ok(resp, f"Proposed voucher {number}", f"Dr = Cr = Rs {_inr(cr)}; pending human approval - not posted",
              "success", [ev])
    cache[latest] = out
    return out


def _schedule_followup(ctx, a):
    cs = _cs()
    d = _parse_date(a.get("date"))
    if not d:
        return _err(f"Could not read the date {a.get('date')!r}; use YYYY-MM-DD.", "Follow-up")
    amount = _dec(a.get("amount"), Decimal("0") if ctx.playbook == "gstr2b" else None)
    channel = str(a.get("channel") or "call").lower()
    channel = channel if channel in ("call", "whatsapp") else "call"
    note = str(a.get("note") or "")
    terms, _v = cs.get_dispute_terms(ctx.case_id)
    inv = _invoice(ctx)
    base = inv["outstanding"] if inv["outstanding"] > 0 else inv["invoice_total"]
    if terms:
        balance = base - _dec(terms.get("paid_amount"), Decimal("0")) - _dec(terms.get("tds_amount"), Decimal("0")) \
            - _dec(terms.get("other_deductions_amount"), Decimal("0"))
    else:
        balance = base
    matches = True if ctx.playbook == "gstr2b" else amount == balance
    fu = cs.set_followup(ctx.case_id, d.isoformat(), float(amount), channel, note, call_id=ctx.call_id)
    resp = {"date": d.isoformat(), "amount": _f(amount), "channel": channel, "matches_balance": matches,
            "followup_id": fu["id"]}
    if not matches:
        resp["warning"] = f"Committed amount differs from the balance, Rs {_inr(balance)}."
    return _ok(resp, "Follow-up scheduled", f"{channel} on {_dtext(d)} - the team is alerted on that date",
               "success" if matches else "warn", _followup_event(fu))


def _request_review(ctx, a):
    cs = _cs()
    reason = str(a.get("reason_code") or "other").strip().lower()
    reason = reason if reason in REASON_CODES else "other"
    urgency = str(a.get("urgency") or "normal").lower()
    urgency = urgency if urgency in URGENCIES else "normal"
    summary = str(a.get("summary") or "").strip() or f"Needs human review ({reason})"
    review_id = cs.queue_review(ctx.case_id, reason, summary, urgency)
    ack = SPOKEN_ACK_BANK if reason == "bank_account_change" else (
        "I've flagged this to our finance team and they will follow up with you directly. "
        "I can't agree to anything outside our policy on this call.")
    ev = {"type": "human_review", "review_id": review_id, "reason_code": reason, "summary": summary}
    return _ok({"review_id": review_id, "spoken_ack": ack}, f"Escalated to a human ({reason})", summary,
               "human", [ev])


def _approval_status(ctx, a):
    cs = _cs()
    aid = _int(a.get("approval_id"))
    ap = cs.get_approval(aid) if aid is not None else None
    if not ap:
        return _err(f"No approval with id {a.get('approval_id')}.", "Approval status")
    status = str(ap.get("status", ""))
    res = ap.get("result") or {}
    if status == "posted":
        summ = "Posted to Tally" + (" (mock)" if res.get("mock") else "")
    elif res:
        summ = str(res.get("summary") or res.get("error") or ("ok" if res.get("ok") else "not posted"))[:200]
    else:
        summ = "Waiting for a human decision; nothing posted."
    ev = {"type": "approval_update", "approval_id": aid, "status": status}
    return _ok({"status": status, "posted": status == "posted", "tally_result_summary": summ},
               f"Approval {aid}: {status}", summ, "success" if status == "posted" else "info", [ev])


def _lookup_gst_gap(ctx, a):
    gaps, g = _gst_gaps(ctx)
    asked = str(a.get("invoice_no") or "").strip().upper()
    party = _party(ctx)
    pick = None
    if asked:
        pick = next((p for p in gaps if str(p.get("invoice_no", "")).upper() == asked), None)
        if not pick:
            return _err(f"Invoice {a.get('invoice_no')} is not in the GSTR-2B gap list.", "GSTR-2B gap")
    else:
        pick = next((p for p in gaps if p.get("supplier") == party), gaps[0] if gaps else None)
    if not pick:
        return _err("No missing invoices in GSTR-2B for this period.", "GSTR-2B gap")
    info = _cs().gst_cutoff_info(pick.get("supplier", party))
    freq = info["frequency"]
    cutoff = _parse_date(info["filing_cutoff"])
    days = info["days_to_cutoff"]
    resp = {
        "supplier": pick.get("supplier", ""), "gstin": pick.get("gstin", ""), "invoice_no": pick.get("invoice_no", ""),
        "invoice_date": pick.get("date", ""), "value": _f(_dec(pick.get("value"))),
        "itc_at_risk": _f(_dec(pick.get("itc"), Decimal("0"))), "in_books": True, "in_gstr2b": False,
        "return_period": g.get("return_period", ""), "filing_frequency": freq,
        "filing_cutoff": cutoff.isoformat() if cutoff else "", "days_to_cutoff": days,
    }
    if freq == "unknown":
        resp["ask_filing_frequency"] = True
        resp["cutoff_if_monthly"] = info["monthly_cutoff"]
        resp["cutoff_if_quarterly"] = info["quarterly_cutoff"]
        resp["note"] = ("We do not yet know whether this supplier files GSTR-1 monthly or quarterly. Ask them, then pass "
                        "filing_frequency to record_gst_commitment. Monthly: file by the 11th; quarterly (QRMP): by the 13th.")
        summ = (f"{resp['supplier']}: ITC Rs {_inr(resp['itc_at_risk'])} at risk; filing frequency UNKNOWN "
                f"(cutoff {_dtext(info['monthly_cutoff'])} if monthly, {_dtext(info['quarterly_cutoff'])} if quarterly)")
    else:
        summ = (f"{resp['supplier']}: ITC Rs {_inr(resp['itc_at_risk'])} at risk, files {freq} (remembered), "
                f"{days} day(s) to cutoff")
    return _ok(resp, f"GSTR-2B gap: {resp['invoice_no']}", summ, "warn")


def _record_gst_commitment(ctx, a):
    cs = _cs()
    will_file = _bool(a.get("will_file"))
    d = _parse_date(a.get("filing_commitment_date"))
    party = _party(ctx)
    freq = str(a.get("filing_frequency") or "").strip().lower()
    freq = {"monthly": "monthly", "quarterly": "quarterly", "qrmp": "quarterly"}.get(freq)
    learn_ev: list = []
    if freq:
        try:
            learn_ev = _learning_event(cs.learn(party, "gst_filing_frequency", freq, ctx.case_id, ctx.call_id))
        except Exception:
            pass
    info = cs.gst_cutoff_info(party, freq)
    cutoff = _parse_date(info["filing_cutoff"])
    known = cutoff is not None
    within = bool(d and cutoff and d <= cutoff) if (will_file and known) else False
    needs_human = (not will_file) or bool(d and cutoff and d > cutoff)
    data = {"will_file": will_file, "filing_commitment_date": d.isoformat() if d else None,
            "mismatch_reason": a.get("mismatch_reason"), "gstr1_filed": None if a.get("gstr1_filed") is None
            else _bool(a.get("gstr1_filed")), "filing_frequency": info["frequency"],
            "filing_cutoff": info["filing_cutoff"], "within_cutoff": within, "needs_human": needs_human}
    fu = cs.save_gst_commitment(ctx.case_id, data, call_id=ctx.call_id)
    if not will_file:
        nxt = "No commitment: escalate to a human and consider holding the supplier's payout."
    elif not known:
        nxt = ("Filing frequency still unknown: ask whether they file GSTR-1 monthly or quarterly, then call this tool again "
               "with filing_frequency.")
    elif needs_human:
        nxt = (f"Commitment is after the {info['frequency']} filing cutoff ({_dtext(cutoff)}): the invoice will miss this "
               "month's GSTR-2B and the credit slips to next month. Escalate to a human.")
    elif not d:
        nxt = "Ask for the exact date they will file or amend."
    else:
        nxt = f"Confirm the date {_dtext(d)} and follow up on it."
    resp = {"within_cutoff": within, "needs_human": needs_human, "recommended_next": nxt,
            "filing_frequency": info["frequency"], "filing_cutoff": info["filing_cutoff"] or ""}
    if freq and learn_ev:
        resp["learned"] = f"Noted: {party} files GSTR-1 {freq}."
    return _ok(resp, "GST commitment recorded",
               (f"Will file by {_dtext(d)}" if will_file and d else "Will not commit") + f" - {nxt}",
               "human" if needs_human else "success", _followup_event(fu) + learn_ev)


_HANDLERS = {
    "lookup_invoice": _lookup_invoice,
    "check_suspense_payment": _check_suspense,
    "record_dispute_terms": _record_terms,
    "propose_settlement_voucher": _propose_voucher,
    "schedule_followup": _schedule_followup,
    "request_human_review": _request_review,
    "get_approval_status": _approval_status,
    "lookup_gstr2b_gap": _lookup_gst_gap,
    "record_gst_commitment": _record_gst_commitment,
}


def dispatch(ctx: CallContext, name: str, args: dict) -> dict:
    """Run one tool. NEVER raises: failures come back as response={'ok': False, 'error': ...}."""
    try:
        fn = _HANDLERS.get(name)
        if fn is None:
            return _err(f"Unknown tool {name!r}.", "Unknown tool")
        out = fn(ctx, dict(args or {}))
        out["response"].setdefault("ok", True)
        return out
    except Exception as e:  # noqa: BLE001 - a tool failure must never kill the live call
        return _err(f"{type(e).__name__}: {e}", f"{name} failed")


# ---------------------------------------------------------------------------
# declarations (Vertex Schema dicts, UPPERCASE types)
# ---------------------------------------------------------------------------
def _S(desc, typ="STRING", **kw):
    return {"type": typ, "description": desc, **kw}


_DECLS = {
    "lookup_invoice": {
        "description": "Look up the invoice this call is about (party, dates, taxable, GST, total, outstanding, days overdue). Call this FIRST.",
        "parameters": {"type": "OBJECT", "properties": {"invoice_no": _S("Invoice number, e.g. '1'")}, "required": []},
    },
    "check_suspense_payment": {
        "description": "Find payments in our bank-suspense account matching an amount and/or payer name the customer mentions.",
        "parameters": {"type": "OBJECT", "properties": {
            "amount": _S("Amount in rupees the customer says they paid", "NUMBER"),
            "payer_hint": _S("Name the money was sent from, if said (e.g. a sister firm)")},
            "required": []},
    },
    "record_dispute_terms": {
        "description": ("Record the customer's stated payment terms. Call it whenever the customer states ANY figure or "
                        "CORRECTS one, always with the FULL current set of terms (a later call overwrites the earlier one). "
                        "Returns the version, computed balance and a readback_text to say aloud."),
        "parameters": {"type": "OBJECT", "properties": {
            "paid_amount": _S("Rupees the customer actually paid (0 if none)", "NUMBER"),
            "tds_amount": _S("TDS rupees deducted (0 if none)", "NUMBER"),
            "other_deductions_amount": _S("Credit note / damaged goods / short supply / rate difference rupees withheld (0 if none)", "NUMBER"),
            "tds_section": _S("TDS section if stated, e.g. 194Q"),
            "other_deductions_reason": _S("Reason for the other deduction, e.g. '20 rusted shafts'"),
            "payment_reference": _S("UTR / reference the customer quoted"),
            "payer_account_name": _S("Name of the account the money was sent from"),
            "promise_to_pay_date": _S("Date the customer promises the balance, YYYY-MM-DD"),
            "amount_promised": _S("Rupees the customer promises to pay on that date", "NUMBER"),
            "correction_note": _S("If this corrects an earlier figure, say what changed")},
            "required": ["paid_amount", "tds_amount", "other_deductions_amount"]},
    },
    "propose_settlement_voucher": {
        "description": ("Queue the settlement journal for human approval. ONLY after reading back the latest terms and hearing an "
                        "explicit yes. Never posts to Tally."),
        "parameters": {"type": "OBJECT", "properties": {
            "customer_confirmed": _S("True only if the customer explicitly said yes to the latest read-back", "BOOLEAN"),
            "terms_version": _S("The version returned by the latest record_dispute_terms call", "INTEGER")},
            "required": ["customer_confirmed", "terms_version"]},
    },
    "schedule_followup": {
        "description": "Schedule the follow-up on the customer's payment promise.",
        "parameters": {"type": "OBJECT", "properties": {
            "date": _S("Promised date, YYYY-MM-DD"),
            "amount": _S("Rupees promised", "NUMBER"),
            "channel": _S("call or whatsapp", enum=["call", "whatsapp"]),
            "note": _S("Short note")},
            "required": ["date", "amount"]},
    },
    "request_human_review": {
        "description": "Escalate to a human: bank-account changes, anything outside policy, disputes you cannot resolve.",
        "parameters": {"type": "OBJECT", "properties": {
            "reason_code": _S("Why", enum=REASON_CODES),
            "summary": _S("One or two sentences for the reviewer"),
            "urgency": _S("normal or high", enum=URGENCIES)},
            "required": ["reason_code", "summary"]},
    },
    "get_approval_status": {
        "description": "Check whether a proposed voucher has been approved/posted by the controller.",
        "parameters": {"type": "OBJECT", "properties": {"approval_id": _S("Approval id from propose_settlement_voucher", "INTEGER")},
                       "required": ["approval_id"]},
    },
    "lookup_gstr2b_gap": {
        "description": "Look up the purchase invoice missing from the supplier's GSTR-2B: ITC at risk and days to the filing cutoff. Call this FIRST.",
        "parameters": {"type": "OBJECT", "properties": {"invoice_no": _S("Purchase invoice number, e.g. 'P-5003'")}, "required": []},
    },
    "record_gst_commitment": {
        "description": "Record whether and when the supplier will file/amend so the invoice reaches our GSTR-2B.",
        "parameters": {"type": "OBJECT", "properties": {
            "will_file": _S("True if the supplier commits to file/amend", "BOOLEAN"),
            "filing_commitment_date": _S("Date they will file/amend, YYYY-MM-DD"),
            "mismatch_reason": _S("GSTIN mismatch / rate mismatch / amendment pending / not filed / other"),
            "gstr1_filed": _S("Whether GSTR-1 for the period is filed", "BOOLEAN"),
            "filing_frequency": _S("How the supplier files GSTR-1: monthly or quarterly (QRMP). Ask if lookup says unknown.",
                                   enum=["monthly", "quarterly"])},
            "required": ["will_file"]},
    },
}

_AR_TOOLS = ["lookup_invoice", "check_suspense_payment", "record_dispute_terms", "propose_settlement_voucher",
             "schedule_followup", "request_human_review", "get_approval_status"]
_GST_TOOLS = ["lookup_gstr2b_gap", "record_gst_commitment", "schedule_followup", "request_human_review",
              "get_approval_status"]


def declarations(playbook: str) -> list[dict]:
    """[{'function_declarations': [...]}] for LiveConnectConfig(tools=...)."""
    names = _GST_TOOLS if (playbook or "ar").lower() in ("gstr2b", "gst") else _AR_TOOLS
    return [{"function_declarations": [{"name": n, **_DECLS[n]} for n in names]}]
