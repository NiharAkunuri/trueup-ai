"""
seed_tally.py - put the TrueUp AI demo books into a THROWAWAY TallyPrime company.

It builds the 13 ledgers and 7 vouchers (V1-V7) described in demo_scenario.py / docs/CONTRACTS.md s.4:
  V1/V2 sales invoices (Kaveri, Malnad), V3/V4 bank receipts parked in Bank Suspense,
  V5/V6/V7 purchase invoices (Surya, Ganga, Zenith - the GST/GSTR-2B case).
Every voucher narration ends with a tag  [TRUEUP-SEED:Vn]  so re-running is idempotent
(anything already in Tally - ledger by name, voucher by tag - is skipped).

MODES
  python seed_tally.py                    DRY RUN (default): prints the plan + sample XML, sends NOTHING.
  python seed_tally.py --check            read-only: which ledgers / seed tags already exist in Tally.
  python seed_tally.py --post             WRITES to Tally. Refuses unless the company is exactly
                                          "Peenya Precision Parts Pvt Ltd"; shows company+host and makes you
                                          type SEED before anything is sent.
  --host H --port P                       override TALLY_HOST/TALLY_PORT from .env (e.g. a local mock_tally.py).

PREREQUISITE (done by hand in TallyPrime, Educational mode): create the company "Peenya Precision Parts Pvt Ltd",
financial year from 1-Apr-2026, state Karnataka, bill-wise ON. Educational Tally only accepts voucher dates on the
1st or 2nd of a month - every date below is checked with tally_dates.is_edu_allowed.
"""
from __future__ import annotations

import argparse
import calendar
import re
import sys
from datetime import date
from decimal import Decimal
from xml.sax.saxutils import escape

import config
import demo_scenario as ds
import tally_dates
from tally import TallyClient, TallyError, tally_date

REQUIRED_COMPANY = "Peenya Precision Parts Pvt Ltd"
TAG_RE = re.compile(r"\[TRUEUP-SEED:(V\d+)\]")
GST_GROUP = "Duties & Taxes"

# Why each ledger exists (plain English, for the dry-run table).
LEDGER_WHY = {
    "Kaveri Auto Distributors": "the overdue customer (invoice 1, 25 days late)",
    "Malnad Agro Spares": "second customer, not yet due -> agent only WATCHES",
    "HDFC Bank A/c": "our bank; receipts land here",
    "Bank Suspense A/c": "parking ledger for receipts nobody has matched yet",
    "Sales": "sales revenue (taxable value of invoices 1 and 2)",
    "Output CGST": "9% central GST collected on sales",
    "Output SGST": "9% state GST collected on sales",
    "TDS Receivable": "TDS the customer deducts (used by the later journal)",
    "Sales Returns": "credit note for rusted shafts (used by the later journal)",
    "Purchases": "purchase cost (GST case)",
    "Surya Components Pvt Ltd": "supplier - invoice P-5001 present in GSTR-2B",
    "Ganga Castings": "supplier - invoice P-5002 present in GSTR-2B",
    "Zenith Logistics Ltd": "supplier - invoice P-5003 MISSING from GSTR-2B (ITC at risk)",
}


# ---------------------------------------------------------------------------
# the plan: ledgers + vouchers, built only from demo_scenario.py
# ---------------------------------------------------------------------------
def tag_of(vid: str) -> str:
    return f"[TRUEUP-SEED:{vid}]"


def build_vouchers() -> list[dict]:
    inv, wd = ds.INVOICE, ds.WATCH_DEBTOR
    D = lambda x: Decimal(str(x))

    def sale(vid, party, no, d, taxable, cgst, sgst, total, why):
        assert D(taxable) + D(cgst) + D(sgst) == D(total), f"{vid}: taxable+GST != total"
        return {"id": vid, "vtype": "Sales", "number": no, "date": d, "party": party,
                "narration": f"Sale of precision gear shafts, invoice {no} {tag_of(vid)}",
                "entries": [
                    {"ledger": party, "side": "Dr", "amount": D(total), "bill_ref": no, "bill_type": "New Ref"},
                    {"ledger": "Sales", "side": "Cr", "amount": D(taxable)},
                    {"ledger": "Output CGST", "side": "Cr", "amount": D(cgst)},
                    {"ledger": "Output SGST", "side": "Cr", "amount": D(sgst)}],
                "why": why}

    def receipt(vid, r, why):
        return {"id": vid, "vtype": "Receipt", "number": r["vch_no"], "date": r["date"], "party": "",
                "narration": f"{r['narration']} {tag_of(vid)}",
                "entries": [{"ledger": "HDFC Bank A/c", "side": "Dr", "amount": D(r["amount"])},
                            {"ledger": "Bank Suspense A/c", "side": "Cr", "amount": D(r["amount"])}],
                "why": why}

    def purchase(vid, p, why):
        return {"id": vid, "vtype": "Purchase", "number": p["vch_no"], "date": p["date"], "party": p["party"],
                "narration": f"Purchase invoice {p['vch_no']} from {p['party']} {tag_of(vid)}",
                "entries": [{"ledger": "Purchases", "side": "Dr", "amount": D(p["amount"])},
                            {"ledger": p["party"], "side": "Cr", "amount": D(p["amount"]),
                             "bill_ref": p["vch_no"], "bill_type": "New Ref"}],
                "why": why}

    p1, p2, p3 = ds.PURCHASES
    return [
        sale("V1", ds.CUSTOMER, inv["no"], inv["date"], inv["taxable"], inv["cgst"], inv["sgst"], inv["total"],
             "Kaveri's invoice: Rs 2,36,000, due 17-Nov -> 25 days overdue on 12-Dec"),
        sale("V2", wd["party"], wd["no"], wd["date"], wd["taxable"], wd["cgst"], wd["sgst"], wd["total"],
             "Malnad's invoice: Rs 1,41,600, due 16-Dec -> not yet due"),
        receipt("V3", ds.NEFT, "Rs 1,00,000 NEFT from Kaveri's SISTER FIRM, parked in suspense (name differs)"),
        receipt("V4", ds.IMPS, "Rs 25,000 IMPS nobody can identify -> orphan receipt"),
        purchase("V5", p1, "Surya invoice - present in GSTR-2B"),
        purchase("V6", p2, "Ganga invoice - present in GSTR-2B"),
        purchase("V7", p3, "Zenith invoice - MISSING from GSTR-2B (the GST gap)"),
    ]


def validate(vouchers: list[dict]) -> None:
    """Hard checks before anything can be sent: edu-date rule, Dr == Cr, 7 vouchers, 13 ledgers."""
    assert len(ds.LEDGERS) == 13, f"expected 13 ledgers, found {len(ds.LEDGERS)}"
    assert len(vouchers) == 7, f"expected 7 vouchers, found {len(vouchers)}"
    names = {n for n, _, _ in ds.LEDGERS}
    for v in vouchers:
        d = date.fromisoformat(v["date"])
        assert tally_dates.is_edu_allowed(d), (
            f"{v['id']} date {v['date']} is not the 1st or 2nd of a month - Educational Tally would reject it")
        dr = sum(e["amount"] for e in v["entries"] if e["side"] == "Dr")
        cr = sum(e["amount"] for e in v["entries"] if e["side"] == "Cr")
        assert dr == cr, f"{v['id']} does not balance: Dr {dr} vs Cr {cr}"
        assert v["narration"].endswith(tag_of(v["id"])), f"{v['id']} narration lacks its seed tag"
        for e in v["entries"]:
            assert e["ledger"] in names, f"{v['id']} uses unknown ledger {e['ledger']!r}"


# ---------------------------------------------------------------------------
# XML (ledgers are built locally: tally.ledger_xml cannot set bill-wise / GST fields)
# ---------------------------------------------------------------------------
def _q(s: str) -> str:
    return escape(s, {'"': "&quot;"})


def ledger_xml(company: str, name: str, parent: str, billwise: bool, variant: int = 0) -> str:
    """
    One ledger-create message. `variant` is a fallback ladder used by --post only if Tally rejects the first try:
      debtors/creditors: 0 = bill-wise Yes (+ state Karnataka for debtors), 1 = bill-wise Yes only
      Duties & Taxes   : 0 = plain ledger, 1 = + GST tax-type fields (TAXTYPE GST / GSTDUTYHEAD)
    """
    extra = ""
    if billwise:
        extra += "<ISBILLWISEON>Yes</ISBILLWISEON>"
        if parent == "Sundry Debtors" and variant == 0:
            extra += f"<COUNTRYNAME>India</COUNTRYNAME><LEDSTATENAME>{escape(ds.CUSTOMER_STATE)}</LEDSTATENAME>"
    if parent == GST_GROUP and variant == 1:
        head = "Central Tax" if "CGST" in name else "State Tax"
        extra += f"<TAXTYPE>GST</TAXTYPE><GSTDUTYHEAD>{head}</GSTDUTYHEAD>"
    return f"""<ENVELOPE>
 <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
 <BODY>
  <IMPORTDATA>
   <REQUESTDESC>
    <REPORTNAME>All Masters</REPORTNAME>
    <STATICVARIABLES><SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES>
   </REQUESTDESC>
   <REQUESTDATA>
    <TALLYMESSAGE xmlns:UDF="TallyUDF">
     <LEDGER NAME="{_q(name)}" ACTION="Create">
      <NAME.LIST><NAME>{escape(name)}</NAME></NAME.LIST>
      <PARENT>{escape(parent)}</PARENT>
      {extra}
     </LEDGER>
    </TALLYMESSAGE>
   </REQUESTDATA>
  </IMPORTDATA>
 </BODY>
</ENVELOPE>"""


def n_variants(parent: str, billwise: bool) -> int:
    return 2 if (parent == GST_GROUP or (billwise and parent == "Sundry Debtors")) else 1


def voucher_xml(t: TallyClient, v: dict) -> str:
    # New Ref bill allocations (bill_ref = invoice no) so the later journal can say "Agst Ref 1".
    return t.voucher_xml(v["vtype"], v["date"], v["number"], v["entries"], party=v["party"], narration=v["narration"])


# ---------------------------------------------------------------------------
# reading what is already in Tally
# ---------------------------------------------------------------------------
def _name(row: dict) -> str:
    return (row.get("NAME") or row.get("@NAME") or row.get("LANGUAGENAME") or "").strip()


def existing_state(t: TallyClient) -> tuple[set[str], dict[str, str], int]:
    """(lower-cased ledger names, {seed tag: voucher type+number}, total ledgers seen). Read-only."""
    rows = [r for r in t.list_ledgers() if _name(r)]
    led = {_name(r).lower() for r in rows}
    tags: dict[str, str] = {}
    for vch in t.list_vouchers(ds.FY_FROM, ds.FY_TO):
        m = TAG_RE.search(vch.get("NARRATION", "") or vch.get("@NARRATION", ""))
        if m:
            tags[m.group(1)] = f"{vch.get('VOUCHERTYPENAME', '?')} {vch.get('VOUCHERNUMBER', '?')}"
    return led, tags, len(rows)


# ---------------------------------------------------------------------------
# presentation
# ---------------------------------------------------------------------------
def inr(n) -> str:
    n = int(Decimal(str(n)))
    s = str(abs(n))
    if len(s) > 3:
        rest, last3 = s[:-3], s[-3:]
        parts = []
        while len(rest) > 2:
            parts.insert(0, rest[-2:]); rest = rest[:-2]
        if rest:
            parts.insert(0, rest)
        s = ",".join(parts) + "," + last3
    return ("-" if n < 0 else "") + s


def date_note(d: date) -> str:
    return "1st" if d.day == 1 else "2nd" if d.day == 2 else "NOT ALLOWED"


def print_plan(vouchers: list[dict], state=None) -> None:
    led_have, tags_have = (state[0], state[1]) if state else (None, None)
    print(f"\nCompany: {config.SELLER_COMPANY}   (FY from {ds.FY_FROM}, state {ds.CUSTOMER_STATE}, as-of {ds.AS_OF})")
    print("\nLEDGERS (13)")
    print(f"  {'#':<3}{'Ledger':<28}{'Group':<20}{'Bill-wise':<10}{'In Tally?':<10}Why")
    for i, (n, p, bw) in enumerate(ds.LEDGERS, 1):
        have = "" if led_have is None else ("exists" if n.lower() in led_have else "missing")
        print(f"  {i:<3}{n:<28}{p:<20}{'Yes' if bw else '-':<10}{have:<10}{LEDGER_WHY.get(n, '')}")
    print("\nVOUCHERS (7)")
    for v in vouchers:
        d = date.fromisoformat(v["date"])
        have = "" if tags_have is None else ("  [already in Tally]" if v["id"] in tags_have else "  [missing]")
        print(f"\n  {v['id']}  {v['vtype']} no. {v['number']}  {d.strftime('%d-%b-%Y')} ({date_note(d)} of month, allowed){have}")
        print(f"      why: {v['why']}")
        for e in v["entries"]:
            ref = f"   New Ref '{e['bill_ref']}'" if e.get("bill_ref") else ""
            print(f"      {e['side']}  {e['ledger']:<28}{inr(e['amount']):>10}{ref}")
        print(f"      narration: {v['narration']}")
    tot = sum(e["amount"] for v in vouchers for e in v["entries"] if e["side"] == "Dr")
    print(f"\n  All 7 vouchers balance (Dr = Cr); total debits Rs {inr(tot)}; every date allowed in Educational Tally.")
    print("  After seeding (before the dashboard Approve): Kaveri Dr 2,36,000 | Bank Suspense Cr 1,25,000 | "
          "Malnad Dr 1,41,600.")
    print("  The journal that settles Kaveri (TAU-1, 2-Dec-2026) is NOT seeded - the dashboard creates it on Approve.")


def make_client(args) -> TallyClient:
    host = args.host or config.TALLY_HOST
    port = args.port or config.TALLY_PORT
    return TallyClient(config.SELLER_COMPANY, host, port, timeout=30), host, port


# ---------------------------------------------------------------------------
# modes
# ---------------------------------------------------------------------------
def mode_dry(args, vouchers) -> int:
    t = TallyClient(config.SELLER_COMPANY, args.host or config.TALLY_HOST, args.port or config.TALLY_PORT)
    print("DRY RUN - nothing is sent to Tally.")
    print_plan(vouchers)
    n, p, bw = ds.LEDGERS[0]
    print("\n--- XML for the first ledger (%s) ---" % n)
    print(ledger_xml(config.SELLER_COMPANY, n, p, bw))
    gl = next(x for x in ds.LEDGERS if x[1] == GST_GROUP)
    print("\n--- XML for a Duties & Taxes ledger (%s): plain version tried first ---" % gl[0])
    print(ledger_xml(config.SELLER_COMPANY, gl[0], gl[1], gl[2], 0))
    print("    (if Tally rejects it, --post automatically retries with TAXTYPE=GST / GSTDUTYHEAD added)")
    print("\n--- XML for the first voucher (V1) ---")
    print(voucher_xml(t, vouchers[0]))
    print("\nNext: `seed_tally.py --check` (read-only) to see what is already in Tally, then `seed_tally.py --post`.")
    return 0


def mode_check(args, vouchers) -> int:
    t, host, port = make_client(args)
    print(f"READ-ONLY check of company '{config.SELLER_COMPANY}' at {host}:{port}")
    try:
        print("Tally says:", t.ping())
        state = existing_state(t)
    except (TallyError, Exception) as e:  # noqa: BLE001 - show any read problem plainly
        print(f"\nCould not read Tally: {e}")
        return 2
    led, tags, seen = state
    if seen == 0:
        print("\nTally returned NO ledgers for this company name. Is the company created and OPEN in TallyPrime, "
              f"spelled exactly '{config.SELLER_COMPANY}'?")
        return 2
    print_plan(vouchers, state)
    miss_l = [n for n, _, _ in ds.LEDGERS if n.lower() not in led]
    miss_v = [v["id"] for v in vouchers if v["id"] not in tags]
    print(f"\nSummary: ledgers {13 - len(miss_l)}/13 present, vouchers {7 - len(miss_v)}/7 present. "
          f"{'Nothing to seed.' if not (miss_l or miss_v) else 'Missing: ' + ', '.join(miss_l + miss_v)}")
    return 0


def _post(t: TallyClient, xml: str) -> dict:
    return t.post_import(xml, confirm=True)


def mode_post(args, vouchers) -> int:
    if config.SELLER_COMPANY != REQUIRED_COMPANY:
        print(f"REFUSING to write: company is '{config.SELLER_COMPANY}', but seeding is only allowed into the "
              f"throwaway company '{REQUIRED_COMPANY}'. Fix SELLER_COMPANY in .env.")
        return 3
    t, host, port = make_client(args)
    print(f"About to WRITE to TallyPrime:\n  company : {config.SELLER_COMPANY}\n  host    : {host}:{port}\n"
          f"  creates : up to 13 ledgers + 7 vouchers (anything already present is skipped)")
    try:
        print("Tally says:", t.ping())
        led, tags, seen = existing_state(t)
    except Exception as e:  # noqa: BLE001
        print(f"\nCannot read Tally first (needed to avoid duplicates): {e}\nNothing was sent.")
        return 2
    if seen == 0:
        print("\nTally returned no ledgers for this company - it is not created/open under that exact name. "
              "Nothing was sent.")
        return 2
    print(f"  currently: {seen} ledgers in the company, {len(tags)} seed vouchers already tagged")
    if input("\nType the word SEED to proceed (anything else cancels): ").strip() != "SEED":
        print("Cancelled. Nothing was sent.")
        return 1

    created_l = skipped_l = created_v = skipped_v = 0
    print("\n== Ledgers ==")
    for name, parent, bw in ds.LEDGERS:
        if name.lower() in led:
            print(f"  skip   {name}  (already exists)")
            skipped_l += 1
            continue
        res = None
        for variant in range(n_variants(parent, bw)):
            res = _post(t, ledger_xml(config.SELLER_COMPANY, name, parent, bw, variant))
            if res["ok"]:
                note = f" (fallback variant {variant})" if variant else ""
                print(f"  OK     {name}  [{parent}]  created={res['created']}{note}")
                break
            print(f"  retry  {name}: Tally said {res['line_errors'] or res['errors']}")
        if not res["ok"]:
            return stop("ledger", name, res, created_l, created_v)
        created_l += 1
        led.add(name.lower())

    print("\n== Vouchers ==")
    for v in vouchers:
        label = f"{v['id']} {v['vtype']} {v['number']} {v['date']}"
        if v["id"] in tags:
            print(f"  skip   {label}  (seed tag already in Tally)")
            skipped_v += 1
            continue
        res = _post(t, voucher_xml(t, v))
        if not res["ok"]:
            return stop("voucher", label, res, created_l, created_v)
        print(f"  OK     {label}  created={res['created']}")
        created_v += 1

    try:
        led2, tags2, _ = existing_state(t)
        missing = [v["id"] for v in vouchers if v["id"] not in tags2]
    except Exception as e:  # noqa: BLE001
        missing = [f"(read-back failed: {e})"]
    print(f"\nSUMMARY: ledgers created {created_l}, skipped {skipped_l}; vouchers created {created_v}, skipped {skipped_v}.")
    print("Read-back: all 7 seed vouchers found in Tally." if not missing else f"Read-back MISSING: {missing}")
    print("Next: `python verify_tally.py --expect pre` to confirm the balances.")
    return 0 if not missing else 4


def stop(kind: str, label: str, res: dict, nl: int, nv: int) -> int:
    print(f"\nSTOPPED at {kind} '{label}'. Tally rejected it:")
    for e in res["line_errors"] or [f"errors={res['errors']} created={res['created']} ignored={res['ignored']}"]:
        print(f"   LINEERROR: {e}")
    print(f"   (before stopping: {nl} ledgers and {nv} vouchers were created this run. Fix the cause, then re-run "
          f"--post: finished items are skipped.)")
    return 5


def main() -> int:
    ap = argparse.ArgumentParser(description="Seed the TrueUp AI demo books into a throwaway TallyPrime company.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="read-only: what already exists in Tally")
    g.add_argument("--post", action="store_true", help="WRITE the missing ledgers and vouchers (asks you to type SEED)")
    ap.add_argument("--host", help="override TALLY_HOST (e.g. localhost for a mock)")
    ap.add_argument("--port", type=int, help="override TALLY_PORT (e.g. 9100 for a mock)")
    args = ap.parse_args()
    vouchers = build_vouchers()
    try:
        validate(vouchers)
    except AssertionError as e:
        print("PLAN INVALID - nothing sent:", e)
        return 6
    if args.post:
        return mode_post(args, vouchers)
    if args.check:
        return mode_check(args, vouchers)
    return mode_dry(args, vouchers)


if __name__ == "__main__":
    sys.exit(main())
