"""
LESSON 1b - Your first SAFE write into Tally.

It creates two harmless test ledgers under "Suspense A/c" and a Rs 1 journal between them,
then READS TALLY BACK to prove the write really landed. Nothing else in your books is touched.

    python lesson1b_write.py          # DRY RUN: shows exactly what would be sent. Nothing changes.
    python lesson1b_write.py --post   # really writes into the company in your .env

Options:  --company "Name"   --date 2026-10-24   --port 9100 (to practise on mock_tally.py)

Undo in Tally afterwards: delete the journal first (Day Book > select > Alt+D),
then the two ledgers (Chart of Accounts > Ledgers > select > Alt+D).
"""
import argparse
from datetime import date

import config
from tally import TallyClient, TallyError

GROUP = "Suspense A/c"          # a group Tally creates in every company
LEDGER_A = "Agent Test Ledger A"
LEDGER_B = "Agent Test Ledger B"


def show(label, result):
    if not result["sent"]:
        print(f"  [dry run] {label}: would send {len(result['xml'])} characters of XML")
        return True
    status = "OK" if result["ok"] else "FAILED"
    print(f"  {label}: {status} (created={result['created']}, errors={result['errors']}, ignored={result['ignored']})")
    for err in result["line_errors"]:
        print(f"    Tally says: {err}")
    return result["ok"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--company", default=config.SELLER_COMPANY)
    ap.add_argument("--host", default=config.TALLY_HOST)
    ap.add_argument("--port", type=int, default=config.TALLY_PORT)
    ap.add_argument("--date", default=date.today().isoformat(), help="journal date, YYYY-MM-DD")
    ap.add_argument("--post", action="store_true", help="really write into Tally")
    ap.add_argument("--show-xml", action="store_true", help="print the XML being sent")
    a = ap.parse_args()

    t = TallyClient(a.company, a.host, a.port)
    print(f"Company: {a.company}   Tally: {t.url}   Mode: {'WRITE' if a.post else 'DRY RUN'}")
    print("Tally:", t.ping())

    # ---- Step 1: create the two ledgers (skip any that already exist, so you can re-run safely)
    print("\nStep 1 - create test ledgers")
    existing = {row.get("NAME") or row.get("@NAME") for row in t.list_ledgers()}
    for name in (LEDGER_A, LEDGER_B):
        if name in existing:
            print(f"  {name}: already exists, skipping")
            continue
        xml = t.ledger_xml(name, GROUP)
        if a.show_xml:
            print(xml)
        if not show(name, t.post_import(xml, confirm=a.post)):
            print("\nStopped: fix the ledger error above first.")
            return

    # ---- Step 2: a Rs 1 journal, Dr A / Cr B
    print("\nStep 2 - post a Rs 1 journal")
    entries = [
        {"ledger": LEDGER_A, "side": "Dr", "amount": 1},
        {"ledger": LEDGER_B, "side": "Cr", "amount": 1},
    ]
    vno = f"AGENT-TEST-{a.date.replace('-', '')}"
    xml = t.voucher_xml("Journal", a.date, vno, entries, narration="Agent write test - safe to delete")
    if a.show_xml:
        print(xml)
    if not show(f"Journal {vno} on {a.date}", t.post_import(xml, confirm=a.post)):
        print("\nStopped. Common causes: the date is outside the company's financial year or books-beginning date,")
        print("or (after the trial ends) educational mode, which only accepts the 1st, 2nd and last day of a month.")
        return

    if not a.post:
        print("\nDry run finished. Nothing was written. Run again with --post to write for real.")
        return

    # ---- Step 3: read Tally back - the only real proof a write worked
    print("\nStep 3 - read back from Tally")
    names = {row.get("NAME") or row.get("@NAME") for row in t.list_ledgers()}
    for name in (LEDGER_A, LEDGER_B):
        print(f"  {name}: {'FOUND' if name in names else 'NOT FOUND'}")
    found = [v for v in t.list_vouchers(a.date, a.date) if v.get("VOUCHERNUMBER") == vno]
    print(f"  Journal {vno}: {'FOUND' if found else 'NOT FOUND'}")
    if found:
        print("\nWrite test passed. Check it in Tally too: Gateway > Day Book.")
    else:
        print("\nTally said OK but the journal wasn't read back. Open Day Book for that date in Tally and tell me what you see.")


if __name__ == "__main__":
    try:
        main()
    except TallyError as e:
        print("TALLY ERROR:", e)
