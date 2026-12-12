"""
LESSON 1 - Read from and write to Tally.

Run these in order (PowerShell, inside the project folder, venv active):

    python lesson1_tally.py                 # 1. ping + read ledgers and vouchers
    python lesson1_tally.py --raw           # 2. also print the RAW XML Tally sends back  <-- do this first on real Tally
    python lesson1_tally.py --web           # 2b. same data as a readable web page (tables + indented raw XML)
    python lesson1_tally.py --credit-note   # 3. build the credit note XML and print it (nothing is sent)
    python lesson1_tally.py --credit-note --post   # 4. actually write it into Tally (use a THROWAWAY company first)

Add  --port 9100  to practise against mock_tally.py started with `python mock_tally.py 9100`.
"""
import argparse
from datetime import date
from decimal import Decimal

import config
from tally import TallyClient, TallyError


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--company", default=config.SELLER_COMPANY)
    ap.add_argument("--host", default=config.TALLY_HOST)
    ap.add_argument("--port", type=int, default=config.TALLY_PORT)
    ap.add_argument("--raw", action="store_true", help="print raw XML replies")
    ap.add_argument("--web", action="store_true", help="show ledgers, vouchers and raw XML as a web page instead")
    ap.add_argument("--credit-note", action="store_true")
    ap.add_argument("--post", action="store_true", help="really send the voucher to Tally")
    a = ap.parse_args()

    if a.web:
        import view_tally
        view_tally.run(a.company, a.host, a.port)
        return

    t = TallyClient(a.company, a.host, a.port)

    print("== Step 1: is Tally reachable? ==")
    print(t.ping())

    print("\n== Step 2: read ledgers ==")
    xml = t._collection_request("AgentLedgers", "Ledger", "Name, Parent, OpeningBalance, ClosingBalance")
    if a.raw:
        print(t.post_xml(xml))
    for row in t.list_ledgers():
        print(row)

    print("\n== Step 3: read vouchers for October 2026 ==")
    for row in t.list_vouchers("2026-10-01", "2026-10-31"):
        print(row)

    if a.credit_note:
        print("\n== Step 4: build the credit note for the 20 rusted shafts ==")
        base, gst = Decimal("4000"), Decimal("720")
        entries = [
            # The customer's account goes DOWN by 4,720 (credit) and is tied to the invoice it adjusts
            {"ledger": "Kaveri Auto Distributors", "side": "Cr", "amount": base + gst, "bill_ref": "INV-1042"},
            # Our sales are reversed (debit) ... these ledger names must already exist in your Tally
            {"ledger": "Sales Returns", "side": "Dr", "amount": base},
            {"ledger": "Output GST", "side": "Dr", "amount": gst},
        ]
        vxml = t.voucher_xml(
            "Credit Note", date(2026, 10, 24), "CN-001", entries,
            party="Kaveri Auto Distributors",
            narration="20 rusted gear shafts rejected - INV-1042 (confirmed by phone)",
        )
        result = t.post_voucher(vxml, confirm=a.post)
        if result["sent"]:
            print("Tally replied:", {k: v for k, v in result.items() if k not in ("raw",)})
        else:
            print("DRY RUN - nothing sent. XML that would be posted:\n")
            print(result["xml"])
            print("\nAdd --post to really send it.")


if __name__ == "__main__":
    try:
        main()
    except TallyError as e:
        print("TALLY ERROR:", e)
