"""
investigate.py - take the sweep's hand-offs and place Bolna voice calls. No database.

FLOW
    Tally (ledgers + vouchers)
        -> sweep_report: find A/R dues + bank suspense, match, triage
        -> hand-offs (the rows marked 'call')
        -> for each: read the party's phone FROM ITS TALLY LEDGER
                     build the call context (invoice, amount, suspense ref, objective)
                     place the Bolna call  ->  execution_id  ->  (poll) transcript + extracted data

RUN
    python investigate.py                 # DRY RUN: shows who/what would be called, dials nothing
    python investigate.py --send          # asks you to type CALL, then places REAL calls (uses credits)
    python investigate.py --send --wait   # also polls each call for its transcript + extracted data

SAFETY
    - the number dialled is read from the Tally ledger (book of record), never from the bank narration
    - Bolna refuses any number not in ALLOWED_NUMBERS (your testers only)
    - nothing is dialled unless you pass --send AND type CALL at the prompt
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date, datetime

import config
import sweep_report as sw
from bolna import BolnaClient, BolnaError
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
# 2. the context the voice agent needs (fills the {{variables}} in the Bolna prompt)
# ---------------------------------------------------------------------------
def pick_start_language(party_state: str) -> str:
    """Karnataka -> open in Kannada; otherwise open in Hindi. The agent switches if the party prefers."""
    return "Kannada" if "karnataka" in (party_state or "").lower() else "Hindi"


# The opening line Asha speaks. Built per call so it is in the right language from the first word.
# In Bolna, set the agent's Welcome Message to exactly:  {{greeting}}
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


def place_call(bolna: BolnaClient, phone: str, variables: dict, dry_run: bool = True) -> dict:
    """Dial through Bolna. dry_run=True returns the payload without dialling. Bolna enforces the allow-list."""
    return bolna.start_call(phone, variables, dry_run=dry_run)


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
# 4. run it
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Sweep hand-off -> Bolna call (no database)")
    ap.add_argument("--send", action="store_true", help="place REAL calls (asks for confirmation)")
    ap.add_argument("--wait", action="store_true", help="poll each call for its result")
    ap.add_argument("--from", dest="d_from", default="2026-04-01")
    ap.add_argument("--to", dest="d_to", default=date.today().isoformat())
    ap.add_argument("--suspense-ledger", default="Bank Suspense A/c")
    ap.add_argument("--credit-days", type=int, default=15)
    ap.add_argument("--call-after-days", type=int, default=7)
    a = ap.parse_args()

    # --- read Tally and run the sweep -------------------------------------
    tally = TallyClient(config.SELLER_COMPANY, config.TALLY_HOST, config.TALLY_PORT)
    print("Tally:", tally.ping())
    ledgers = tally.list_ledgers()
    vouchers = tally.list_vouchers(a.d_from, a.d_to)
    handoffs = sweep_handoffs(ledgers, vouchers, date.fromisoformat(a.d_to),
                              a.suspense_ledger, a.credit_days, a.call_after_days)
    if not handoffs:
        print("Sweep found nothing to call.")
        return

    bolna = BolnaClient(config.BOLNA_API_KEY, config.BOLNA_AGENT_ID, config.ALLOWED_NUMBERS)

    # --- resolve phones + context, show the plan -------------------------
    print(f"\nSweep handed off {len(handoffs)} case(s) to call:\n")
    plan = []
    for h in handoffs:
        if h["kind"] == "receivable":
            c = tally.party_contact(h["counterparty"])
            phone = normalize_phone(c.get("mobile") or c.get("phone") or "")
            state, person = c.get("state", ""), c.get("contact_person", "")
        else:
            phone, state, person = None, "", ""
        variables = build_call_variables(h, seller_name=config.SELLER_COMPANY,
                                         party_state=state, contact_person=person)
        plan.append((h, phone, variables))
        print(f"  - {h['counterparty']:<30} {phone or 'NO NUMBER on ledger'}  "
              f"[{state or 'state?'} -> opens in {variables['start_language']}]")
        print(f"      objective: {variables['call_objective']}")

    # --- confirm, then call ----------------------------------------------
    send = a.send
    if send:
        send = input('\nType CALL to place REAL calls now (anything else = dry run): ').strip() == "CALL"
    print("\n>>> PLACING REAL CALLS\n" if send else "\n>>> DRY RUN (nothing dialled)\n")

    for h, phone, variables in plan:
        print(f"[{h['counterparty']}]")
        if not phone:
            print("  SKIP: no phone on the Tally ledger - add 'Mobile no.' on the party ledger.\n")
            continue
        try:
            call = place_call(bolna, phone, variables, dry_run=not send)
        except BolnaError as e:
            print(f"  BLOCKED: {e}\n")
            continue
        if not call.get("sent"):
            print("  payload Bolna would receive:")
            print("  " + json.dumps(call["payload"], ensure_ascii=False) + "\n")
            continue
        exec_id = call.get("execution_id")
        print(f"  call started -> execution_id = {exec_id}")
        if a.wait:
            import time
            print("  waiting for the call to finish...")
            ex = bolna.wait_for_result(exec_id)
            # Post-call extraction can lag a few seconds after the call ends; re-fetch once if empty.
            if not ex.get("extracted_data"):
                time.sleep(12)
                ex = bolna.get_execution(exec_id)
            print("  status    :", ex.get("status"))
            print("  cost      :", ex.get("total_cost"))
            print("  summary   :", ex.get("summary"))
            rec = (ex.get("telephony_data") or {}).get("recording_url")
            if rec:
                print("  recording :", rec)
            print("  transcript:")
            for line in (ex.get("transcript") or "(none)").splitlines():
                print("     ", line)
            print("  extracted_data:")
            print(json.dumps(ex.get("extracted_data") or {}, indent=4, ensure_ascii=False, default=str))
            if not ex.get("extracted_data"):
                print("     (empty -> add extraction templates in the agent's Extractions tab on Bolna)")
        print()


if __name__ == "__main__":
    main()
