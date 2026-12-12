"""
sweep_report.py - the sweep: read Tally, work out what it means, and report.

Three layers, each easy to read on its own:

  READ     (two functions, read-only - nothing is changed in Tally)
    1. read_ar_dues(ledgers)        -> who owes us            (from Sundry Debtors balances)
    2. read_bank_suspense(vouchers) -> money not yet linked   (from Bank Suspense A/c receipts)

  THINK    (pure logic on the two lists above)
    3. match_suspense(...)  -> for each suspense receipt, WHICH party it probably belongs to,
                               with a 0-100 confidence score and a plain-English 'why'.
    4. analyse(...)         -> decide what to DO with each row (call / whatsapp / watch / ...),
                               and why. The actionable ones are the hand-off to the next function.

  REPORT   print all three, and the hand-off the investigator will consume.

The UTR note: on a real read the bank's NEFT/RTGS reference is inside the NARRATION (which sits
on the voucher), so read_bank_suspense reads the narration off the voucher and extract_utr lifts
the reference out of it.

RUN
    python sweep_report.py              # read your real/mock Tally (uses config.py / .env)
    python sweep_report.py --demo       # sample rows, so you can see the whole report offline
    python sweep_report.py --suspense-ledger "Bank Suspense A/c"   --credit-days 15
"""
from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, asdict
from datetime import date, timedelta

DEBTORS_GROUP = "Sundry Debtors"
SUSPENSE_LEDGER = "Bank Suspense A/c"


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def g(row: dict, *keys, default=""):
    """Read the first key that exists. Real Tally sometimes prefixes tags with '@'."""
    for k in keys:
        for variant in (k, "@" + k):
            if variant in row and row[variant] not in (None, ""):
                return row[variant]
    return default


def num(x) -> float:
    try:
        return float(str(x).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def inr(n) -> str:
    """Indian grouping, no paise: 236000 -> '2,36,000'. Accepts numbers or numeric strings."""
    n = int(round(num(n)))
    sign, s = ("-" if n < 0 else ""), str(abs(n))
    if len(s) > 3:
        last3, rest = s[-3:], s[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:]); rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        s = ",".join(groups) + "," + last3
    return sign + s


def parse_date(s) -> date | None:
    s = str(s).strip()
    if len(s) == 8 and s.isdigit():               # Tally's 20261001
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    try:
        return date.fromisoformat(s[:10])         # 2026-10-01
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# READ - FUNCTION 1 : the A/R dues
# ---------------------------------------------------------------------------
def read_ar_dues(ledgers: list[dict]) -> list[dict]:
    """Ledgers under 'Sundry Debtors' with money still owed (Tally shows a Dr balance as negative)."""
    dues = []
    for led in ledgers:
        if g(led, "PARENT") != DEBTORS_GROUP:
            continue
        outstanding = -num(g(led, "CLOSINGBALANCE"))     # Dr (negative in Tally) -> positive owed to us
        if outstanding > 0:
            dues.append({"party": g(led, "NAME", "LANGUAGENAME"), "outstanding": outstanding})
    dues.sort(key=lambda d: d["outstanding"], reverse=True)
    return dues


# ---------------------------------------------------------------------------
# READ - FUNCTION 2 : the bank suspense
# ---------------------------------------------------------------------------
UTR_RE = re.compile(r"[A-Z0-9]{11,}")             # a long alphanumeric run = the bank reference


def extract_utr(narration: str) -> str:
    cands = UTR_RE.findall((narration or "").upper())
    mixed = [c for c in cands if any(ch.isalpha() for ch in c) and any(ch.isdigit() for ch in c)]
    pool = mixed or cands
    return max(pool, key=len) if pool else ""


def suspense_leg(voucher: dict, suspense_ledger: str):
    """
    Return the voucher's leg that hit the suspense ledger, or None.
    The money is on the legs (row['entries']), not at voucher level - and for a Receipt
    the PartyLedgerName is the bank, so we look through the legs for the suspense ledger.
    """
    want = suspense_ledger.strip().lower()
    for e in voucher.get("entries", []):
        if e["ledger"].strip().lower() == want:
            return e
    return None


def read_bank_suspense(vouchers: list[dict], suspense_ledger: str = SUSPENSE_LEDGER) -> list[dict]:
    """
    Receipts with a leg in the Bank Suspense ledger = money banked but not yet linked.
    The amount comes from that leg; the narration (with the UTR) is read off the voucher.
    """
    out = []
    for v in vouchers:
        vtype = g(v, "VOUCHERTYPENAME", "VCHTYPE")
        if vtype and vtype.lower() != "receipt":
            continue
        leg = suspense_leg(v, suspense_ledger)
        if leg is None:
            continue
        narration = g(v, "NARRATION")
        out.append({
            "date": g(v, "DATE"),
            "amount": abs(num(leg["amount"])),          # the suspense leg's amount
            "utr": extract_utr(narration),
            "narration": narration,
            "tally_vch_no": g(v, "VOUCHERNUMBER"),
        })
    out.sort(key=lambda r: str(r["date"]))
    return out


def suspense_ledger_balance(ledgers: list[dict], suspense_ledger: str = SUSPENSE_LEDGER) -> float:
    """The suspense ledger's own closing balance - the authoritative total parked there."""
    want = suspense_ledger.strip().lower()
    for led in ledgers:
        if g(led, "NAME", "LANGUAGENAME").strip().lower() == want:
            return abs(num(g(led, "CLOSINGBALANCE")))
    return 0.0


# ---------------------------------------------------------------------------
# READ (support) : invoice no + due date per party, from the Sales vouchers.
# Lets us age a receivable without a separate bills report. (One open invoice per
# party in the demo; for several, this keeps the most recent - good enough to triage.)
# ---------------------------------------------------------------------------
def read_invoice_dates(vouchers: list[dict], credit_days: int = 15) -> dict[str, dict]:
    out = {}
    for v in vouchers:
        if g(v, "VOUCHERTYPENAME", "VCHTYPE").lower() != "sales":
            continue
        party = g(v, "PARTYLEDGERNAME", "PARTYNAME")
        d = parse_date(g(v, "DATE"))
        if party and d:
            out[party] = {"invoice_no": g(v, "VOUCHERNUMBER"), "invoice_date": d,
                          "due_date": d + timedelta(days=credit_days)}
    return out


# ---------------------------------------------------------------------------
# THINK - FUNCTION 3 : match a suspense receipt to a party, with a confidence score
# ---------------------------------------------------------------------------
STOPWORDS = {
    "pvt", "ltd", "limited", "llp", "co", "company", "and", "the", "of",
    "neft", "rtgs", "imps", "upi", "ref", "no", "txn", "trf", "transfer", "payment", "cr",
    "auto", "motors", "works", "agro", "spares", "hydraulics", "distributors",
    "enterprises", "industries", "industrial", "unknown", "na",
}


def name_tokens(text: str) -> set[str]:
    """Distinctive words in a name: lowercase, length >= 4, not a stopword, not pure digits."""
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(w) >= 4 and w not in STOPWORDS and not w.isdigit()}


def score_suspense(party: str, outstanding: float, susp: dict) -> dict:
    """
    How likely does this suspense receipt belong to this party? Two transparent signals:
      NAME   - a distinctive word from the party name appears in the bank narration.
      AMOUNT - the receipt is <= what the party still owes (a plausible full/part payment).
    Every point is explained in `why`, so a human can sanity-check the match.
    """
    shared = name_tokens(party) & name_tokens(susp["narration"])
    name_score = 60 if shared else 0

    amt, out = susp["amount"], outstanding
    if amt <= out + 1:
        amount_score, amount_why = (25, "amount equals the outstanding exactly") if abs(amt - out) <= 1 \
            else (20, "amount <= outstanding (plausible part-payment)")
    else:
        amount_score, amount_why = 5, "amount > outstanding (maybe an advance)"

    score = min(100, name_score + amount_score)
    confidence = "high" if score >= 70 else "medium" if score >= 40 else "low"
    why = (f"name match on {sorted(shared)}" if shared else "no name overlap") + f"; {amount_why}"
    return {"party": party, "score": score, "confidence": confidence, "why": why}


def match_suspense(dues: list[dict], suspense: list[dict]):
    """
    For every suspense receipt, pick its best-scoring party. A 'high'/'medium' score ATTACHES it
    to that party; anything weaker is an ORPHAN (money we can't place).
    Returns (attach, orphans): attach maps party -> the winning receipt (with score/why on it);
    each receipt also gets _party/_confidence/_score/_why stamped on it for the report.
    """
    attach: dict[str, dict] = {}
    orphans: list[dict] = []
    for susp in suspense:
        best = None
        for d in dues:
            s = score_suspense(d["party"], d["outstanding"], susp)
            if best is None or s["score"] > best["score"]:
                best = s
        susp["_party"] = best["party"] if best else ""
        susp["_confidence"] = best["confidence"] if best else "low"
        susp["_score"] = best["score"] if best else 0
        susp["_why"] = best["why"] if best else "no parties to match against"

        if best and best["confidence"] in ("high", "medium"):
            if best["party"] not in attach or susp["amount"] > attach[best["party"]]["amount"]:
                attach[best["party"]] = {**susp, **best}
        else:
            orphans.append(susp)
    return attach, orphans


# ---------------------------------------------------------------------------
# THINK - FUNCTION 4 : decide what to DO, and why.  This produces the hand-off.
# ---------------------------------------------------------------------------
@dataclass
class Action:
    kind: str                 # 'receivable' | 'orphan_receipt'
    tag: str                  # 'call' | 'whatsapp' | 'watch' | 'review'
    counterparty: str
    amount_at_risk: float
    confidence: str           # 'high'/'medium'/'low' for a match, else 'n/a'
    reason: str               # why this action - the sentence a human (or judge) reads
    invoice: dict | None = None
    matched_suspense: dict | None = None

    @property
    def actionable(self) -> bool:
        return self.tag in ("call", "whatsapp")

    def to_handoff(self) -> dict:
        """EXACTLY what the next function (the investigator) receives for this row."""
        return {
            "kind": self.kind,
            "suggested_action": self.tag,
            "counterparty": self.counterparty,
            "amount_at_risk": self.amount_at_risk,
            "confidence": self.confidence,
            "reason": self.reason,
            "invoice": self.invoice,
            "matched_suspense": self.matched_suspense,
        }


def analyse(dues, attach, orphans, inv_dates, as_of: date, call_after_days: int = 7) -> list[Action]:
    actions: list[Action] = []

    # one decision per party that owes us
    for d in dues:
        party, outstanding = d["party"], d["outstanding"]
        inv = inv_dates.get(party)
        days_overdue = (as_of - inv["due_date"]).days if inv else None
        cand = attach.get(party)
        invoice = None
        if inv:
            invoice = {"invoice_no": inv["invoice_no"], "invoice_date": inv["invoice_date"].isoformat(),
                       "due_date": inv["due_date"].isoformat(), "days_overdue": days_overdue}

        if cand:                                   # money is sitting in suspense that looks like theirs
            od = f", and it's {days_overdue}d overdue" if (days_overdue and days_overdue > 0) else ""
            reason = (f"Rs {inr(cand['amount'])} in suspense (UTR {cand['utr'] or 'n/a'}) is probably "
                      f"this party's payment - {cand['why']}{od}. Call to confirm, then link it.")
            matched = {k: cand[k] for k in ("utr", "amount", "narration", "score", "confidence", "why")}
            actions.append(Action("receivable", "call", party, outstanding, cand["confidence"], reason, invoice, matched))
        elif days_overdue is not None and days_overdue >= call_after_days:
            reason = f"{inv['invoice_no']} is {days_overdue}d overdue and no payment is traceable. Ask for a promise-to-pay."
            actions.append(Action("receivable", "call", party, outstanding, "n/a", reason, invoice))
        elif days_overdue is not None and days_overdue > 0:
            reason = f"{inv['invoice_no']} is {days_overdue}d overdue (only just). Send a WhatsApp nudge before calling."
            actions.append(Action("receivable", "whatsapp", party, outstanding, "n/a", reason, invoice))
        elif days_overdue is not None:
            reason = f"{inv['invoice_no']} is not due yet ({-days_overdue}d to go). Watch only."
            actions.append(Action("receivable", "watch", party, outstanding, "n/a", reason, invoice))
        else:
            reason = "No due date found (no Sales voucher read for this party). Needs ageing before chasing."
            actions.append(Action("receivable", "review", party, outstanding, "n/a", reason, invoice))

    # one decision per orphan receipt
    for susp in orphans:
        reason = (f"Rs {inr(susp['amount'])} received ('{susp['narration']}') - no party name matched it. "
                  f"Needs a discovery call or a look at the bank reference before it can be applied.")
        matched = {"utr": susp["utr"], "amount": susp["amount"], "narration": susp["narration"]}
        actions.append(Action("orphan_receipt", "call", "Unknown (money in suspense)",
                              susp["amount"], susp["_confidence"], reason, None, matched))
    return actions


# ---------------------------------------------------------------------------
# GST / GSTR-2B PLAYBOOK : input-tax-credit (ITC) rescue
# A purchase invoice that is NOT in the supplier's GSTR-2B blocks our ITC. Before the monthly
# filing cutoff we call the supplier to get a filing commitment (or hold their payout).
# ---------------------------------------------------------------------------
CREDITORS_GROUP = "Sundry Creditors"


def read_purchase_invoices(vouchers: list[dict]) -> list[dict]:
    """Purchase vouchers -> {supplier, invoice_no, date, amount}. Amount from the supplier leg."""
    out = []
    for v in vouchers:
        if g(v, "VOUCHERTYPENAME", "VCHTYPE").lower() != "purchase":
            continue
        supplier = g(v, "PARTYLEDGERNAME", "PARTYNAME")
        leg = next((e for e in v.get("entries", [])
                    if e["ledger"].strip().lower() == supplier.strip().lower()), None)
        amount = abs(num(leg["amount"])) if leg else 0.0
        out.append({"supplier": supplier, "invoice_no": g(v, "VOUCHERNUMBER"),
                    "date": g(v, "DATE"), "amount": amount})
    return out


def find_itc_gaps(purchases: list[dict], gstr2b_present: set[str]) -> list[dict]:
    """Purchases whose invoice_no is NOT present in the supplier's GSTR-2B upload = ITC at risk."""
    present = {str(x).strip().upper() for x in gstr2b_present}
    return [p for p in purchases if str(p["invoice_no"]).strip().upper() not in present]


def analyse_gst(gaps: list[dict], as_of: date, filing_cutoff: date,
                chase_before_days: int = 5) -> list[Action]:
    """One call Action per ITC gap when the filing cutoff is near (or past)."""
    actions: list[Action] = []
    days_to_cutoff = (filing_cutoff - as_of).days
    for gp in gaps:
        inv = {"invoice_no": gp["invoice_no"], "amount": gp["amount"],
               "filing_cutoff": filing_cutoff.isoformat(), "days_to_cutoff": days_to_cutoff}
        urgency = ("cutoff has passed" if days_to_cutoff < 0
                   else f"{days_to_cutoff}d to the filing cutoff")
        reason = (f"Invoice {gp['invoice_no']} (Rs {inr(gp['amount'])}) from {gp['supplier']} is "
                  f"missing from their GSTR-2B — our ITC is blocked ({urgency}). Call to confirm a "
                  f"filing date, else hold the payout.")
        tag = "call" if days_to_cutoff <= chase_before_days else "watch"
        actions.append(Action("gst_itc", tag, gp["supplier"], gp["amount"], "n/a", reason, inv))
    return actions


def gst_call_objective(invoice_no: str, amount_due: str) -> str:
    return (f"Confirm whether and WHEN supplier will file/amend invoice {invoice_no} "
            f"(Rs {amount_due}) so it appears in our GSTR-2B and unblocks our input tax credit; "
            f"if they will not commit, note that so we can hold the matching payout.")


def demo_gst_data():
    """Purchase vouchers + a GSTR-2B 'present' set where ONE invoice is missing (the gap)."""
    purchases_src = [
        ("20261102", "P-5001", "Surya Components Pvt Ltd", "-118000.00"),
        ("20261104", "P-5002", "Ganga Castings", "-96000.00"),
        ("20261106", "P-5003", "Zenith Logistics Ltd", "-61000.00"),   # <- missing from 2B
    ]
    vouchers = [{"DATE": d, "VOUCHERTYPENAME": "Purchase", "VOUCHERNUMBER": no,
                 "PARTYLEDGERNAME": p, "NARRATION": f"Purchase from {p.split()[0]}",
                 "entries": [{"ledger": p, "amount": a}]}
                for d, no, p, a in purchases_src]
    gstr2b_present = {"P-5001", "P-5002"}          # Zenith's P-5003 has NOT been filed
    filing_cutoff = date(2026, 12, 11)
    return vouchers, gstr2b_present, filing_cutoff


# ---------------------------------------------------------------------------
# REPORT
# ---------------------------------------------------------------------------
def report(dues, suspense, actions, as_of: str, susp_balance: float | None = None) -> str:
    action_by_party = {a.counterparty: a.tag for a in actions if a.kind == "receivable"}
    L = [f"\n{'='*86}", f"  CFO PULSE - A/R & BANK SUSPENSE REPORT        as of {as_of}", "="*86]

    # 1) A/R with ageing and the decided action
    L.append("\n  1) ACCOUNTS RECEIVABLE - who owes us")
    L.append(f"     {'Party':<30}{'Outstanding':>14}  {'Due date':<12}{'Overdue':>8}  Action")
    L.append(f"     {'-'*30}{'-'*14:>14}  {'-'*12}{'-'*8:>8}  {'-'*8}")
    for d in dues:
        a = next((x for x in actions if x.kind == "receivable" and x.counterparty == d["party"]), None)
        inv = a.invoice if a else None
        due = inv["due_date"] if inv else "-"
        ov = (f"{inv['days_overdue']}d" if inv and inv["days_overdue"] is not None else "-")
        L.append(f"     {d['party']:<30}{inr(d['outstanding']):>14}  {str(due):<12}{ov:>8}  {action_by_party.get(d['party'],'-').upper()}")
    L.append(f"     {'-'*30}{'-'*14:>14}")
    L.append(f"     {'TOTAL RECEIVABLE':<30}{inr(sum(d['outstanding'] for d in dues)):>14}")

    # 2) suspense with the match + confidence
    L.append("\n  2) BANK SUSPENSE - money received, not yet linked   (with the match this sweep found)")
    L.append(f"     {'Date':<12}{'Amount':>12}  {'UTR':<20}{'Likely belongs to':<28}{'Conf':<11}Narration")
    L.append(f"     {'-'*12}{'-'*12:>12}  {'-'*20}{'-'*28}{'-'*11}{'-'*12}")
    for s in suspense:
        matched = s.get("_confidence") in ("high", "medium")
        who = s.get("_party", "") if matched else "(no confident match)"
        conf = f"{s.get('_confidence','')}({s.get('_score',0)})" if matched else "orphan"
        d = parse_date(s["date"])
        shown = d.isoformat() if d else str(s["date"])
        L.append(f"     {shown:<12}{inr(s['amount']):>12}  {(s['utr'] or '-'):<20}{who:<28}{conf:<11}{s['narration']}")
    L.append(f"     {'-'*12}{'-'*12:>12}")
    detail_total = sum(s["amount"] for s in suspense)
    L.append(f"     {'TOTAL IN SUSPENSE':<12}{inr(detail_total):>12}")
    if susp_balance is not None:
        tick = "OK" if abs(detail_total - susp_balance) <= 1 else "MISMATCH - some suspense money has no voucher detail"
        L.append(f"     (suspense ledger balance in Tally: Rs {inr(susp_balance)}  ->  {tick})")

    # 3) the worklist that goes to the next function
    L.append("\n  3) SINGLED OUT FOR ACTION  ->  this is the hand-off to the investigator")
    handoff = [a for a in actions if a.actionable]
    if not handoff:
        L.append("     (nothing actionable this run)")
    for a in handoff:
        L.append(f"     [{a.tag.upper():<8}] {a.counterparty:<28} Rs {inr(a.amount_at_risk):>10}  conf={a.confidence}")
        L.append(f"                {a.reason}")
    watched = [a for a in actions if not a.actionable]
    if watched:
        L.append("\n     Not acted on (shown for completeness):")
        for a in watched:
            L.append(f"       - {a.counterparty:<28} {a.tag.upper():<8} {a.reason}")

    L.append(f"\n{'='*86}\n")
    return "\n".join(L), handoff


# ---------------------------------------------------------------------------
# where the data comes from
# ---------------------------------------------------------------------------
def get_tally_data(d_from: str, d_to: str):
    import config
    from tally import TallyClient
    t = TallyClient(config.SELLER_COMPANY, config.TALLY_HOST, config.TALLY_PORT)
    print("Tally:", t.ping())
    return t.list_ledgers(), t.list_vouchers(d_from, d_to)


def demo_data():
    """Sample rows shaped like a real read (UTR inside the narration) - for --demo."""
    ledgers = [
        {"PARENT": "Sundry Debtors", "@NAME": "Kaveri Auto Distributors", "CLOSINGBALANCE": "-236000.00"},
        {"PARENT": "Sundry Debtors", "@NAME": "Deccan Motors Pvt Ltd", "CLOSINGBALANCE": "-231000.00"},
        {"PARENT": "Sundry Debtors", "@NAME": "Malnad Agro Spares", "CLOSINGBALANCE": "-141600.00"},
        {"PARENT": "Sundry Debtors", "@NAME": "Nandi Industrial Works", "CLOSINGBALANCE": "-354000.00"},
        {"PARENT": "Sundry Debtors", "@NAME": "Bharath Hydraulics", "CLOSINGBALANCE": "0.00"},
        {"PARENT": "Bank Accounts", "@NAME": "HDFC Bank A/c", "CLOSINGBALANCE": "-125000.00"},
        {"PARENT": "Suspense A/c", "@NAME": "Bank Suspense A/c", "CLOSINGBALANCE": "125000.00"},
    ]
    # Sales vouchers: party is the debtor; the amount sits on the ledger legs ('entries').
    sales = [
        ("20261001", "1", "Kaveri Auto Distributors", "-236000.00"),
        ("20260925", "2", "Deccan Motors Pvt Ltd", "-531000.00"),
        ("20261005", "3", "Malnad Agro Spares", "-141600.00"),
        ("20261012", "4", "Nandi Industrial Works", "-354000.00"),
        ("20260918", "5", "Bharath Hydraulics", "-177000.00"),
    ]
    vouchers = [{"DATE": d, "VOUCHERTYPENAME": "Sales", "VOUCHERNUMBER": no, "PARTYLEDGERNAME": p,
                 "NARRATION": f"Sale to {p.split()[0]}", "entries": [{"ledger": p, "amount": a}]}
                for d, no, p, a in sales]
    # Receipts into Suspense: party is the BANK; the suspense leg carries the amount; UTR in narration.
    vouchers += [
        {"DATE": "20261018", "VOUCHERTYPENAME": "Receipt", "VOUCHERNUMBER": "1",
         "PARTYLEDGERNAME": "HDFC Bank A/c",
         "NARRATION": "NEFT-KAVERI Enterprises-HUBLI; UTR/Ref - HDFCN5202610184821",
         "entries": [{"ledger": "HDFC Bank A/c", "amount": "-100000.00"},
                     {"ledger": "Bank Suspense A/c", "amount": "100000.00"}]},
        {"DATE": "20261022", "VOUCHERTYPENAME": "Receipt", "VOUCHERNUMBER": "2",
         "PARTYLEDGERNAME": "HDFC Bank A/c",
         "NARRATION": "IMPS UNKNOWN REF - 517790948102",
         "entries": [{"ledger": "HDFC Bank A/c", "amount": "-25000.00"},
                     {"ledger": "Bank Suspense A/c", "amount": "25000.00"}]},
    ]
    return ledgers, vouchers


def main():
    ap = argparse.ArgumentParser(description="CFO Pulse - A/R & bank-suspense report (read-only)")
    ap.add_argument("--demo", action="store_true", help="use sample rows instead of reading Tally")
    ap.add_argument("--from", dest="d_from", default="2026-04-01")
    ap.add_argument("--to", dest="d_to", default="2026-10-24")
    ap.add_argument("--suspense-ledger", default=SUSPENSE_LEDGER)
    ap.add_argument("--credit-days", type=int, default=15, help="credit period used to age invoices")
    ap.add_argument("--call-after-days", type=int, default=7)
    ap.add_argument("--save", metavar="FILE", help="also write the report to a text file")
    a = ap.parse_args()

    ledgers, vouchers = (demo_data() if a.demo else get_tally_data(a.d_from, a.d_to))
    as_of = parse_date(a.d_to)

    # READ
    dues = read_ar_dues(ledgers)
    suspense = read_bank_suspense(vouchers, a.suspense_ledger)
    susp_balance = suspense_ledger_balance(ledgers, a.suspense_ledger)
    inv_dates = read_invoice_dates(vouchers, a.credit_days)
    # THINK
    attach, orphans = match_suspense(dues, suspense)
    actions = analyse(dues, attach, orphans, inv_dates, as_of, a.call_after_days)
    # REPORT
    text, handoff = report(dues, suspense, actions, as_of=a.d_to, susp_balance=susp_balance)
    print(text)

    print("  HAND-OFF payload (what the next function actually receives):\n")
    print(json.dumps([a.to_handoff() for a in handoff], indent=2, ensure_ascii=False, default=str))

    if a.save:
        with open(a.save, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"\n(report saved to {a.save})")


if __name__ == "__main__":
    main()
