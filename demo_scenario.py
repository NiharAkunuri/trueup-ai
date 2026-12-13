"""
demo_scenario.py - single source of truth for the demo numbers and dates (today = 12 Dec 2026).
Every voucher date is the 1st or 2nd of a month (Educational TallyPrime rule; the 'last day' of a month was REJECTED by the real Tally, so we only use 1st/2nd).
"""
SELLER = "Peenya Precision Parts Pvt Ltd"
AS_OF = "2026-12-12"
CREDIT_DAYS = 15
FY_FROM = "2026-04-01"
FY_TO = "2026-12-31"

CUSTOMER = "Kaveri Auto Distributors"
CUSTOMER_STATE = "Karnataka"

# Sales invoice no. 1 to Kaveri: 2,00,000 + 18% GST (9% CGST + 9% SGST) = 2,36,000; due 17-Nov => 25 days overdue on 12-Dec.
INVOICE = {"no": "1", "date": "2026-11-02", "taxable": 200000, "cgst": 18000, "sgst": 18000, "total": 236000, "due": "2026-11-17"}

# A second customer that is not yet due (due 16-Dec) -> the agent should only WATCH, not chase.
WATCH_DEBTOR = {"party": "Malnad Agro Spares", "no": "2", "date": "2026-12-01", "taxable": 120000,
                "cgst": 10800, "sgst": 10800, "total": 141600}

# 1,00,000 received by NEFT from a SISTER FIRM, parked in Bank Suspense because the payer name differs.
NEFT = {"vch_no": "1", "date": "2026-12-01", "amount": 100000, "utr": "HDFCN5202612014821",
        "narration": "NEFT-KAVERI Enterprises-HUBLI; UTR/Ref - HDFCN5202612014821"}
# 25,000 nobody can identify -> orphan, a human must trace it.
IMPS = {"vch_no": "2", "date": "2026-12-01", "amount": 25000, "narration": "IMPS UNKNOWN REF - 517790948102"}

# What the customer says on the call; the journal the app proposes (approved by a human, dated by tally_dates.voucher_date()).
SETTLEMENT = {"paid": 100000, "tds": 200, "tds_section": "194Q", "credit_note": 4720,
              "credit_reason": "20 rusted shafts (Rs 4,000 + 18% GST)", "settled": 104920,
              "balance": 131080, "promise_date": "2026-12-18"}
# 236000 - 100000 - 200 - 4720 = 131080 ; journal: Dr Bank Suspense 100000 + Dr TDS Receivable 200 + Dr Sales Returns 4720 = Cr Kaveri 104920

# (name, parent group, bill-wise on?)
LEDGERS = [
    ("Kaveri Auto Distributors", "Sundry Debtors", True),
    ("Malnad Agro Spares", "Sundry Debtors", True),
    ("HDFC Bank A/c", "Bank Accounts", False),
    ("Bank Suspense A/c", "Suspense A/c", False),
    ("Sales", "Sales Accounts", False),
    ("Output CGST", "Duties & Taxes", False),
    ("Output SGST", "Duties & Taxes", False),
    ("TDS Receivable", "Current Assets", False),
    ("Sales Returns", "Sales Accounts", False),
    ("Purchases", "Purchase Accounts", False),
    ("Surya Components Pvt Ltd", "Sundry Creditors", True),
    ("Ganga Castings", "Sundry Creditors", True),
    ("Zenith Logistics Ltd", "Sundry Creditors", True),
]

# Purchases for the GST (GSTR-2B) case. P-5003 is MISSING from the supplier's GSTR-2B (see data/gstr2b_demo.json).
PURCHASES = [
    {"vch_no": "P-5001", "date": "2026-11-01", "party": "Surya Components Pvt Ltd", "amount": 118000},
    {"vch_no": "P-5002", "date": "2026-11-02", "party": "Ganga Castings", "amount": 96000},
    {"vch_no": "P-5003", "date": "2026-11-02", "party": "Zenith Logistics Ltd", "amount": 61000},
]
