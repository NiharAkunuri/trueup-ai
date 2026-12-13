"""
sweep.py - STEP 2: the daily sweep (the system's "eyes").

WHAT IT DOES, IN ONE LINE
    Read the seller's books once, spot every receivable problem, and hand a short,
    structured worklist to the next stage (the investigator). It never changes Tally
    and never calls anyone - it only LOOKS and DECIDES what deserves attention.

HOW TO RUN
    python sweep.py                 # runs on the built-in demo data (no Tally needed) - START HERE
    python sweep.py --tally         # reads your real/mock Tally instead (see load_from_tally)
    python sweep.py --keep          # keep the demo DB between runs, to watch de-duplication work

WHERE IT SITS IN THE PIPELINE
    [ sweep.py ] --(findings)--> [ investigator / agent.py ] --> [ guardrail ] --> [ call / message ] --> [ executor ]
      you are here                 reads each Finding               next steps come later

THE ONE THING TO UNDERSTAND
    The sweep's product is a list of `Finding` objects. A Finding is the hand-off
    contract: everything the next stage needs, and nothing it doesn't. Scroll to the
    `Finding` class and to `to_handoff()` - that dict is the border between this
    function and the rest of the system.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import dataclass, field, asdict
from datetime import date, timedelta

import store


# ============================================================================
# 1.  THE INPUT SHAPE
#     The sweep logic doesn't care whether the data came from Tally, a CSV, or a
#     test fixture. It only needs two plain lists in this shape. That keeps the
#     thinking (section 3) separate from the plumbing (section 4), so you can read
#     and test the logic on its own.
# ============================================================================
#   receivable = {
#       "party":         "Kaveri Auto Distributors",
#       "city":          "Hubli",          # from the party master; "" if unknown
#       "invoice_no":    "INV-1042",
#       "invoice_date":  date(2026, 10, 1),
#       "due_date":      date(2026, 10, 16),
#       "invoice_total": 236000.0,
#       "outstanding":   236000.0,         # still open on this bill today
#   }
#   suspense = {                            # money in the bank we could not place
#       "utr":       "HDFCN5202610184821",
#       "date":      date(2026, 10, 18),
#       "amount":    100000.0,
#       "narration": "NEFT-KAVERI ENTERPRISES-HUBLI",
#   }


# ============================================================================
# 2.  THE OUTPUT SHAPE  (the hand-off contract)
# ============================================================================
@dataclass
class Candidate:
    """A suspense receipt that might belong to one invoice, with WHY we think so."""
    utr: str
    date: date
    amount: float
    narration: str
    score: int                    # 0..100
    confidence: str               # 'high' | 'medium' | 'low'
    why: str                      # a sentence a human (or a judge) can read


@dataclass
class Finding:
    """
    One problem the sweep found. This is the unit the NEXT function consumes.

    There are two kinds (see `type`):
      - 'receivable_overdue' : an invoice that is late and/or has money we can't see linked to it
      - 'orphan_receipt'     : money received that matches no open invoice at all
    """
    type: str
    playbook: str                 # 'ar' for this whole file
    fingerprint: str              # the de-dup key: same problem tomorrow -> same fingerprint
    counterparty: str
    title: str
    amount_at_risk: float
    suggested_action: str         # 'call' | 'whatsapp' | 'watch'
    hypothesis: str               # the sweep's best guess, in words
    invoice: dict | None = None   # invoice_no / dates / amounts, or None for an orphan receipt
    candidates: list[Candidate] = field(default_factory=list)   # suspense hits, best first
    as_of: str = ""
    case_id: int | None = None    # filled in once the case is saved to the store
    is_new: bool | None = None    # True if this run opened it; False if it was already open

    @property
    def best_candidate(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None

    def to_handoff(self) -> dict:
        """
        THE BORDER OF THIS FUNCTION.  This exact dict is what the investigator reads.
        It is small on purpose: an identity (case_id + fingerprint), what the problem is
        (invoice + amount_at_risk), the sweep's lead (best_candidate + hypothesis), and
        what the sweep thinks should happen next (suggested_action). The investigator will
        add what the sweep can't know - the phone number (looked up in contacts, never guessed),
        and the decision to actually dial.
        """
        best = self.best_candidate
        return {
            "case_id": self.case_id,
            "fingerprint": self.fingerprint,
            "playbook": self.playbook,
            "type": self.type,
            "counterparty": self.counterparty,
            "amount_at_risk": self.amount_at_risk,
            "suggested_action": self.suggested_action,
            "hypothesis": self.hypothesis,
            "invoice": self.invoice,
            "best_candidate": ({**asdict(best), "date": best.date.isoformat()} if best else None),
            "as_of": self.as_of,
        }


# ============================================================================
# 3.  THE THINKING  (pure functions - no database, no Tally, easy to test)
# ============================================================================

# Words that carry no identity: legal suffixes, generic trade words, and the bank's
# own transfer jargon. We strip these so the DISTINCTIVE brand word is what remains.
STOPWORDS = {
    "pvt", "ltd", "limited", "llp", "co", "company", "and", "the", "of",
    "neft", "rtgs", "imps", "upi", "ref", "no", "inv", "txn", "trf", "transfer", "payment", "pymt",
    "auto", "motors", "works", "agro", "spares", "hydraulics", "distributors",
    "enterprises", "industries", "industrial", "unknown", "na",
}


def name_tokens(text: str) -> set[str]:
    """Distinctive words in a name: lowercase, length >= 4, not a stopword, not pure digits."""
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) >= 4 and w not in STOPWORDS and not w.isdigit()}


def all_words(text: str) -> set[str]:
    """Every word, lowercased - used for the city check (a city may be short, e.g. 'pune')."""
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def score_match(receivable: dict, susp: dict) -> Candidate:
    """
    Score how likely one suspense receipt belongs to one invoice. Three cheap signals:
      1) NAME  - does a distinctive word from the party name appear in the bank narration?
      2) CITY  - does the party's city appear in the narration?
      3) AMOUNT- is the receipt <= what's still owed (a plausible full or part payment)?
    We keep the scoring transparent on purpose: every point is explained in `why`,
    because a number nobody can explain is useless when a human reviews the case.
    """
    shared = name_tokens(receivable["party"]) & name_tokens(susp["narration"])
    name_score = 60 if shared else 0

    city = (receivable.get("city") or "").lower()
    city_hit = bool(city) and city in all_words(susp["narration"])
    city_score = 20 if city_hit else 0

    outstanding = receivable["outstanding"]
    amt = susp["amount"]
    if amt <= outstanding + 1:
        if abs(amt - outstanding) <= 1:
            amount_score, amount_why = 25, "amount equals the outstanding balance exactly"
        else:
            amount_score, amount_why = 20, "amount is <= outstanding (plausible part payment)"
    else:
        amount_score, amount_why = 5, "amount is larger than outstanding (maybe an advance)"

    score = min(100, name_score + city_score + amount_score)
    confidence = "high" if score >= 70 else "medium" if score >= 40 else "low"

    bits = []
    bits.append(f"name match on {sorted(shared)}" if shared else "no name overlap")
    if city_hit:
        bits.append(f"city '{receivable['city']}' is in the narration")
    bits.append(amount_why)
    return Candidate(
        utr=susp["utr"], date=susp["date"], amount=amt, narration=susp["narration"],
        score=score, confidence=confidence, why="; ".join(bits),
    )


def match_suspense_to_invoices(receivables: list[dict], suspense: list[dict]):
    """
    Decide where each suspense receipt most likely belongs.
      - Score it against every open invoice, keep the best.
      - A 'high' or 'medium' best match ATTACHES the receipt to that invoice.
      - Anything weaker is left over = an ORPHAN receipt (its own kind of problem).
    Returns (attached, orphans): attached maps party -> [Candidate...]; orphans is a list of dicts.
    """
    attached: dict[str, list[Candidate]] = {}
    orphans: list[dict] = []
    open_recv = [r for r in receivables if r["outstanding"] > 0]

    for susp in suspense:
        best_recv, best_cand = None, None
        for r in open_recv:
            cand = score_match(r, susp)
            if best_cand is None or cand.score > best_cand.score:
                best_recv, best_cand = r, cand
        if best_cand and best_cand.confidence in ("high", "medium"):
            attached.setdefault(best_recv["party"], []).append(best_cand)
        else:
            orphans.append(susp)                      # nobody claimed it
    for cands in attached.values():
        cands.sort(key=lambda c: c.score, reverse=True)
    return attached, orphans


def decide_action(days_overdue: int, has_strong_candidate: bool, call_after_days: int) -> str:
    """The sweep's triage rule - deliberately simple and readable."""
    if has_strong_candidate or days_overdue >= call_after_days:
        return "call"            # late enough, or we have a real lead worth a conversation
    if days_overdue > 0:
        return "whatsapp"        # a little late, no lead yet -> a gentle nudge first
    return "watch"               # not due yet -> just keep an eye on it


def build_findings(receivables, suspense, as_of: date, call_after_days: int = 7) -> list[Finding]:
    """Turn raw book data into the worklist. This is the heart of the sweep."""
    attached, orphans = match_suspense_to_invoices(receivables, suspense)
    findings: list[Finding] = []

    # --- one finding per OPEN receivable -----------------------------------
    for r in receivables:
        if r["outstanding"] <= 0:
            continue                                   # paid and closed - ignore
        days_overdue = (as_of - r["due_date"]).days
        cands = attached.get(r["party"], [])
        strong = any(c.confidence in ("high", "medium") for c in cands)
        action = decide_action(days_overdue, strong, call_after_days)

        if cands:
            c = cands[0]
            hypothesis = (f"Rs {c.amount:,.0f} sitting in Bank Suspense (UTR {c.utr}, "
                          f"'{c.narration}') probably belongs to {r['invoice_no']} - {c.why}. "
                          f"Confirm on the call, then link it.")
        elif days_overdue > 0:
            hypothesis = (f"{r['invoice_no']} is {days_overdue} days overdue and no payment is "
                          f"traceable. Ask for the reason and a promise-to-pay date.")
        else:
            hypothesis = (f"{r['invoice_no']} is not due yet ({-days_overdue} days to go). "
                          f"Pre-due check only; no chasing.")

        title = f"{r['invoice_no']} - Rs {r['outstanding']:,.0f} open, {days_overdue}d overdue"
        if strong:
            title += f"; Rs {cands[0].amount:,.0f} in suspense may match"

        findings.append(Finding(
            type="receivable_overdue",
            playbook="ar",
            fingerprint=f"ar:{r['party']}:{r['invoice_no']}",
            counterparty=r["party"],
            title=title,
            amount_at_risk=r["outstanding"],
            suggested_action=action,
            hypothesis=hypothesis,
            invoice={
                "invoice_no": r["invoice_no"],
                "invoice_date": r["invoice_date"].isoformat(),
                "due_date": r["due_date"].isoformat(),
                "invoice_total": r["invoice_total"],
                "outstanding": r["outstanding"],
                "days_overdue": days_overdue,
            },
            candidates=cands,
            as_of=as_of.isoformat(),
        ))

    # --- one finding per ORPHAN receipt ------------------------------------
    for susp in orphans:
        findings.append(Finding(
            type="orphan_receipt",
            playbook="ar",
            fingerprint=f"ar:suspense:{susp['utr']}",
            counterparty="Unknown (money in suspense)",
            title=f"Rs {susp['amount']:,.0f} received, no invoice match (UTR {susp['utr']})",
            amount_at_risk=susp["amount"],
            suggested_action="call",
            hypothesis=(f"Rs {susp['amount']:,.0f} arrived on {susp['date'].isoformat()} "
                        f"('{susp['narration']}') and matches no open invoice. Needs a discovery "
                        f"call or a look at the bank reference before it can be applied."),
            invoice=None,
            candidates=[],
            as_of=as_of.isoformat(),
        ))

    return findings


# ============================================================================
# 4.  THE PLUMBING  (where the data comes from)
# ============================================================================
def load_demo_state():
    """
    The Peenya vs Kaveri world, in the 'before reconciliation' state - exactly what the
    00_Tally_Setup tab tells you to enter. Use this to learn the sweep without Tally running.
    """
    receivables = [
        dict(party="Kaveri Auto Distributors", city="Hubli", invoice_no="INV-1042",
             invoice_date=date(2026, 10, 1), due_date=date(2026, 10, 16),
             invoice_total=236000, outstanding=236000),
        dict(party="Deccan Motors Pvt Ltd", city="", invoice_no="INV-1038",
             invoice_date=date(2026, 9, 25), due_date=date(2026, 10, 10),
             invoice_total=531000, outstanding=231000),              # part-paid
        dict(party="Malnad Agro Spares", city="", invoice_no="INV-1049",
             invoice_date=date(2026, 10, 5), due_date=date(2026, 10, 20),
             invoice_total=141600, outstanding=141600),
        dict(party="Nandi Industrial Works", city="", invoice_no="INV-1055",
             invoice_date=date(2026, 10, 12), due_date=date(2026, 10, 27),
             invoice_total=354000, outstanding=354000),              # not due yet
        dict(party="Bharath Hydraulics", city="", invoice_no="INV-1031",
             invoice_date=date(2026, 9, 18), due_date=date(2026, 10, 3),
             invoice_total=177000, outstanding=0),                   # closed
    ]
    suspense = [
        dict(utr="HDFCN5202610184821", date=date(2026, 10, 18), amount=100000,
             narration="NEFT-KAVERI ENTERPRISES-HUBLI"),
        dict(utr="AXISN0202610228810", date=date(2026, 10, 22), amount=25000,
             narration="IMPS-UNKNOWN REF 9948102"),
    ]
    return receivables, suspense


def load_from_tally(as_of: date, credit_days: int = 15):
    """
    ADAPTER - read the same two lists from real/mock Tally via tally.py.

    This is the only Tally-aware part, and it is the part to VERIFY against your own
    TallyPrime field names (just like the 'ADJUST' markers in tally.py):
      - receivables : each Sundry Debtor with a positive (Dr) closing balance is an open party;
                      its invoice no/date come from its Sales voucher; the due date is the
                      invoice date + `credit_days` (until bill-wise due dates are wired in).
      - suspense    : Receipt vouchers that landed in 'Bank Suspense A/c' (no party allocation).
    If a field isn't where this expects it, the function says so instead of guessing.
    """
    import config
    from tally import TallyClient

    t = TallyClient(config.SELLER_COMPANY, config.TALLY_HOST, config.TALLY_PORT)
    print("Tally:", t.ping())

    ledgers = t.list_ledgers()
    vouchers = t.list_vouchers("2026-04-01", as_of.isoformat())     # this financial year

    def num(x):
        try:
            return float(str(x).replace(",", ""))
        except (TypeError, ValueError):
            return 0.0

    # Sales vouchers give us invoice no + date per party (demo: one open invoice each).
    sales_by_party: dict[str, dict] = {}
    for v in vouchers:
        party = v.get("PARTYLEDGERNAME", "") or ""
        if v.get("VOUCHERTYPENAME", "") == "Sales" and party:
            d = v.get("DATE", "")
            inv_date = date(int(d[:4]), int(d[4:6]), int(d[6:8])) if len(d) == 8 else as_of
            sales_by_party[party] = {"invoice_no": v.get("VOUCHERNUMBER", "?"), "invoice_date": inv_date}

    # Suspense: delegate to sweep_report.read_bank_suspense, which reads the suspense LEG of each
    # voucher. The old inline parse used the voucher header (VOUCHERTYPENAME=="Receipt" and no party,
    # amount from the header), but Tally fills PARTYLEDGERNAME with the bank ledger and leaves the
    # header AMOUNT null, so every suspense receipt was skipped (0 found -> the orphan never surfaced).
    import sweep_report
    suspense: list[dict] = []
    for r in sweep_report.read_bank_suspense(vouchers):
        d = str(r.get("date") or "")
        sd = date(int(d[:4]), int(d[4:6]), int(d[6:8])) if len(d) == 8 else as_of
        suspense.append(dict(utr=r.get("utr") or r.get("tally_vch_no", "?"), date=sd,
                             amount=abs(float(r.get("amount") or 0)), narration=r.get("narration", "")))

    receivables = []
    for led in ledgers:
        name = led.get("NAME") or led.get("@NAME")
        if led.get("PARENT") != "Sundry Debtors":
            continue
        bal = num(led.get("CLOSINGBALANCE"))
        outstanding = -bal if bal < 0 else bal          # Tally returns debtor balances as negative
        s = sales_by_party.get(name, {})
        inv_date = s.get("invoice_date", as_of)
        receivables.append(dict(
            party=name, city="",                        # TODO: read city from the party master
            invoice_no=s.get("invoice_no", "?"),
            invoice_date=inv_date, due_date=inv_date + timedelta(days=credit_days),
            invoice_total=outstanding, outstanding=outstanding,
        ))

    if not receivables:
        print("  (no Sundry Debtors read back - check the ledger group name and the HTTP port)")
    return receivables, suspense


# ============================================================================
# 5.  THE RUN  (connect the thinking to the store + the audit trail)
# ============================================================================
def run_sweep(conn, receivables, suspense, as_of: date, trigger: str = "manual",
              call_after_days: int = 7) -> list[Finding]:
    """
    One sweep pass: start a run, build findings, SAVE the actionable ones as cases
    (de-duplicated by fingerprint), finish the run. Returns the findings, each now
    carrying its case_id so the caller can hand them straight to the investigator.
    """
    run_id = store.start_run(conn, trigger=trigger, as_of=as_of.isoformat())

    enabled = store.get_setting(conn, "agent_enabled") == "1"
    if not enabled:
        # Reading is always safe; this flag only means "don't let the later stages ACT".
        store.log_event(conn, "sweep", "agent disabled - detecting only, no actions will follow", run_id=run_id)

    findings = build_findings(receivables, suspense, as_of, call_after_days)

    opened = 0
    for f in findings:
        if f.suggested_action == "watch":
            # Worth knowing, not worth a case file yet. It still shows in the return value.
            store.log_event(conn, "sweep", "watch (not opened)",
                            {"title": f.title, "amount_at_risk": f.amount_at_risk}, run_id=run_id)
            continue
        # Make the candidate dicts JSON-safe (dates -> 'YYYY-MM-DD') before they are stored.
        cand_facts = [{**asdict(c), "date": c.date.isoformat()} for c in f.candidates]
        case_id, created = store.open_investigation(
            conn, playbook=f.playbook, counterparty=f.counterparty, title=f.title,
            fingerprint=f.fingerprint, amount_at_risk=f.amount_at_risk, as_of=as_of.isoformat(),
            facts={"hypothesis": f.hypothesis, "suggested_action": f.suggested_action,
                   "invoice": f.invoice, "candidates": cand_facts},
            run_id=run_id,
        )
        f.case_id, f.is_new = case_id, created
        if created:
            opened += 1

    store.finish_run(conn, run_id, cases_opened=opened, steps_taken=len(findings))
    return findings


# ============================================================================
# 6.  SHOW IT  (so you can SEE the inputs, the reasoning, and the hand-off)
# ============================================================================
def main():
    ap = argparse.ArgumentParser(description="CFO Pulse daily sweep")
    ap.add_argument("--tally", action="store_true", help="read real/mock Tally instead of the demo data")
    ap.add_argument("--db", default="cfo_pulse_sweep_demo.db", help="SQLite file to use")
    ap.add_argument("--keep", action="store_true", help="keep the DB between runs (to watch de-dup)")
    ap.add_argument("--as-of", default="2026-10-24", help="the business date to sweep as of")
    ap.add_argument("--call-after-days", type=int, default=7)
    a = ap.parse_args()

    as_of = date.fromisoformat(a.as_of)
    if not a.keep and os.path.exists(a.db):
        os.remove(a.db)
    conn = store.connect(a.db)

    receivables, suspense = (load_from_tally(as_of) if a.tally else load_demo_state())

    print(f"\n=== DAILY SWEEP  (as of {as_of})  source: {'Tally' if a.tally else 'demo'} ===")
    print(f"Read {len(receivables)} receivables and {len(suspense)} unmatched bank receipts.\n")

    findings = run_sweep(conn, receivables, suspense, as_of, trigger="manual",
                         call_after_days=a.call_after_days)

    actions = {"call": [], "whatsapp": [], "watch": []}
    for f in findings:
        actions[f.suggested_action].append(f)

    print("-- What the sweep decided ------------------------------------------")
    for f in findings:
        tag = {"call": "CALL    ", "whatsapp": "WHATSAPP", "watch": "watch   "}[f.suggested_action]
        cid = f"case #{f.case_id}" if f.case_id else "(not opened)"
        print(f"  [{tag}] {f.counterparty:<28} {cid:<13} {f.title}")

    print("\n-- The hand-off to the investigator (actionable cases only) --------")
    print("   Each block below is EXACTLY what the next function receives:\n")
    for f in findings:
        if f.suggested_action in ("call", "whatsapp"):
            print(json.dumps(f.to_handoff(), indent=2, ensure_ascii=False, default=str))
            print()

    print("-- Audit trail (every line written automatically) ------------------")
    for e in store.events(conn):
        print(f"  #{e['id']} {e['ts'][11:19]} {e['actor']:<7} {e['action']:<34} {e['detail']}")

    print(f"\nRun again to see de-duplication:  python sweep.py --keep")
    print(f"Open {a.db} in DB Browser for SQLite to see the saved cases.")
    print("\nNEXT STAGE: the investigator takes each hand-off dict, looks up the counterparty's")
    print("phone in `contacts` (guardrail: on-file numbers only), and - for a 'call' - prepares")
    print("the call brief. The sweep's job ends at the dict above.")


if __name__ == "__main__":
    main()
