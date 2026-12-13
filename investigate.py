"""
investigate.py - turn the sweep's hand-offs into CALL BRIEFS for Asha (the Gemini Live voice agent).

FLOW
    Tally (ledgers + vouchers)
        -> sweep_report: find A/R dues + bank suspense, match, triage
        -> hand-offs (the rows marked 'call')
        -> for each: read the party's phone/state FROM ITS TALLY LEDGER
                     build the call variables (invoice, amount, suspense ref, objective, opening language)
        -> gemini_live.py turns those variables into Asha's system instruction (prompts.py)

RUN
    python investigate.py        # prints who Asha would call and the brief for each. Dials nobody.

The live call itself runs in gemini_live.py (browser mic <-> Gemini Live). Nothing here places a call.
"""
from __future__ import annotations

import argparse
import re
from datetime import date, datetime

import config
import sweep_report as sw
from tally import TallyClient


# ---------------------------------------------------------------------------
# 1. phone: read it from Tally, make it dialable (E.164)
# ---------------------------------------------------------------------------
def normalize_phone(raw: str, default_cc: str = "91") -> str | None:
    """'98765 43210' / '+91-98765-43210' / '098765...' -> '+919876543210'. None if unusable."""
    if not raw:
        return None
    s = re.sub(r"[^\d+]", "", str(raw))
    if s.startswith("+"):
        digits = s[1:]
    elif s.startswith("00"):
        digits = s[2:]
    else:
        d = re.sub(r"\D", "", s)
        if len(d) == 10:
            digits = default_cc + d
        elif len(d) == 11 and d.startswith("0"):
            digits = default_cc + d[1:]
        else:
            digits = d
    digits = re.sub(r"\D", "", digits)
    e164 = "+" + digits
    return e164 if re.match(r"^\+[1-9]\d{7,14}$", e164) else None


def get_party_phone(tally: TallyClient, party: str) -> str | None:
    """Read the counterparty's Mobile/Phone from its Tally ledger master. None if not set."""
    c = tally.party_contact(party)
    return normalize_phone(c.get("mobile") or c.get("phone") or "")


# ---------------------------------------------------------------------------
# 2. the context the voice agent needs (fills the {{variables}} in Asha's prompt)
# ---------------------------------------------------------------------------
def pick_start_language(party_state: str) -> str:
    """Karnataka -> open in Kannada; otherwise open in Hindi. The agent switches if the party prefers."""
    return "Kannada" if "karnataka" in (party_state or "").lower() else "Hindi"


# The opening line Asha speaks. Built per call so it is in the right language from the first word.
# Gemini Live opens the call with this line (see prompts.py).
GREETINGS = {
    "Kannada": ("ನಮಸ್ಕಾರ, ನಾನು {seller} ಅಕೌಂಟ್ಸ್ ವಿಭಾಗದಿಂದ ಆಶಾ ಮಾತನಾಡುತ್ತಿದ್ದೇನೆ. "
                "{party} ಅವರ ಪಾವತಿಗಳನ್ನು ನೋಡಿಕೊಳ್ಳುವವರ ಜೊತೆ ಮಾತನಾಡಬಹುದೇ?"),
    "Hindi": ("नमस्ते, मैं {seller} की अकाउंट्स टीम से आशा बोल रही हूँ। "
              "क्या मेरी बात {party} के पेमेंट्स देखने वाले व्यक्ति से हो सकती है?"),
    "English": ("Hello, this is Asha from {seller}'s accounts team. "
                "May I speak with the person who handles payments for {party}?"),
}


def build_greeting(start_language: str, seller_name: str, party_name: str) -> str:
    template = GREETINGS.get(start_language, GREETINGS["Hindi"])
    return template.format(seller=seller_name or "our", party=party_name)


def build_call_variables(handoff: dict, seller_name: str = "", party_state: str = "",
                         contact_person: str = "") -> dict:
    inv = handoff.get("invoice") or {}
    m = handoff.get("matched_suspense") or {}
    v = {
        "seller_name": seller_name,
        "party_name": handoff["counterparty"],
        "party_state": party_state,
        "contact_person": contact_person,
        "start_language": pick_start_language(party_state),
        "greeting": build_greeting(pick_start_language(party_state), seller_name, handoff["counterparty"]),
        "invoice_no": inv.get("invoice_no", ""),
        "amount_due": f'{handoff["amount_at_risk"]:.0f}',
        "days_overdue": str(inv.get("days_overdue", "")),
        "due_date": inv.get("due_date", ""),
    }
    if m:
        v["suspense_amount"] = f'{m.get("amount", 0):.0f}'
        v["suspense_ref"] = m.get("utr", "")
        v["call_objective"] = (f'Confirm whether the payment of Rs {v["suspense_amount"]} '
                               f'(ref {v["suspense_ref"]}) is for invoice {v["invoice_no"]}, '
                               f'capture any TDS or other deductions they mention, '
                               f'and get a date for the remaining balance.')
    else:
        v["suspense_amount"] = ""
        v["suspense_ref"] = ""
        v["call_objective"] = (f'Ask when invoice {v["invoice_no"]} (Rs {v["amount_due"]}, '
                               f'{v["days_overdue"]} days overdue) will be paid, capture any TDS or '
                               f'deductions they mention, and the reason for the delay.')
    return v


# ---------------------------------------------------------------------------
# 3. the sweep hand-off: run the sweep, keep the 'call' rows
# ---------------------------------------------------------------------------
def sweep_handoffs(ledgers, vouchers, as_of, suspense_ledger, credit_days, call_after_days) -> list[dict]:
    dues = sw.read_ar_dues(ledgers)
    suspense = sw.read_bank_suspense(vouchers, suspense_ledger)
    inv_dates = sw.read_invoice_dates(vouchers, credit_days)
    attach, orphans = sw.match_suspense(dues, suspense)
    actions = sw.analyse(dues, attach, orphans, inv_dates, as_of, call_after_days)
    return [a.to_handoff() for a in actions if a.tag == "call"]


# ---------------------------------------------------------------------------
# 4. run it: print the call brief for each hand-off (no dialling)
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Sweep hand-off -> Asha call briefs (read-only, dials nobody)")
    ap.add_argument("--from", dest="d_from", default="2026-04-01")
    ap.add_argument("--to", dest="d_to", default=date.today().isoformat())
    ap.add_argument("--suspense-ledger", default="Bank Suspense A/c")
    ap.add_argument("--credit-days", type=int, default=15)
    ap.add_argument("--call-after-days", type=int, default=7)
    a = ap.parse_args()

    tally = TallyClient(config.SELLER_COMPANY, config.TALLY_HOST, config.TALLY_PORT)
    print("Tally:", tally.ping())
    ledgers = tally.list_ledgers()
    vouchers = tally.list_vouchers(a.d_from, a.d_to)
    handoffs = sweep_handoffs(ledgers, vouchers, date.fromisoformat(a.d_to),
                              a.suspense_ledger, a.credit_days, a.call_after_days)
    if not handoffs:
        print("Sweep found nothing to call.")
        return

    print(f"\nSweep handed off {len(handoffs)} case(s) for Asha to call:\n")
    for h in handoffs:
        if h["kind"] == "receivable":
            c = tally.party_contact(h["counterparty"])
            phone = normalize_phone(c.get("mobile") or c.get("phone") or "")
            state, person = c.get("state", ""), c.get("contact_person", "")
        else:
            phone, state, person = None, "", ""
        variables = build_call_variables(h, seller_name=config.SELLER_COMPANY,
                                         party_state=state, contact_person=person)
        print(f"  - {h['counterparty']:<30} {phone or 'no number on ledger'}  "
              f"[{state or 'state?'} -> opens in {variables['start_language']}]")
        print(f"      objective: {variables['call_objective']}")
    print("\nStart the live call:  uvicorn gemini_live:app --port 8000   then open http://localhost:8000")


if __name__ == "__main__":
    main()
