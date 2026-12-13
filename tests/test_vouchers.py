"""Deterministic voucher arithmetic and the Dr == Cr safety assertion (no network, no Tally)."""
import unittest
from decimal import Decimal

from tests import _env  # noqa: F401  (must precede `import config`)

import config
import pipeline
from tally import TallyClient, TallyError

KAVERI_TERMS = {
    "paid_amount": 100000, "tds_amount": 200, "tds_section": "194Q",
    "other_deductions_amount": 4720, "other_deductions_reason": "20 rusted shafts",
}


def _sum(entries, side):
    return sum(Decimal(str(e["amount"])) for e in entries if e["side"] == side)


class BuildArVoucherTest(unittest.TestCase):
    def setUp(self):
        self.payload = pipeline.build_ar_voucher("Kaveri Auto Distributors", "1", dict(KAVERI_TERMS))

    def test_four_legs(self):
        self.assertEqual(len(self.payload["entries"]), 4)
        self.assertEqual([e["side"] for e in self.payload["entries"]], ["Dr", "Dr", "Dr", "Cr"])

    def test_balanced_104920(self):
        e = self.payload["entries"]
        self.assertEqual(_sum(e, "Dr"), Decimal("104920"))
        self.assertEqual(_sum(e, "Cr"), Decimal("104920"))

    def test_bill_ref_agst_ref_on_credit_leg(self):
        cr = [e for e in self.payload["entries"] if e["side"] == "Cr"][0]
        self.assertEqual(cr["ledger"], "Kaveri Auto Distributors")
        self.assertEqual(cr["bill_ref"], "1")
        self.assertEqual(cr["bill_type"], "Agst Ref")

    def test_default_date_is_edu_voucher_date(self):
        self.assertEqual(self.payload["date"], "2026-12-02")

    def test_explicit_when_wins(self):
        p = pipeline.build_ar_voucher("Kaveri Auto Distributors", "1", dict(KAVERI_TERMS), when="2026-12-31")
        self.assertEqual(p["date"], "2026-12-31")

    def test_zero_legs_dropped(self):
        p = pipeline.build_ar_voucher("X", "9", {"paid_amount": 500, "tds_amount": 0, "other_deductions_amount": None})
        self.assertEqual(len(p["entries"]), 2)

    def test_nothing_to_settle_raises(self):
        with self.assertRaises(TallyError):
            pipeline.build_ar_voucher("X", "9", {"paid_amount": 0})

    def test_payload_renders_valid_xml(self):
        client = TallyClient(config.SELLER_COMPANY)
        xml = client.voucher_xml(**self.payload)
        self.assertIn("<DATE>20261202</DATE>", xml)
        self.assertIn("<BILLTYPE>Agst Ref</BILLTYPE>", xml)


class UnbalancedVoucherTest(unittest.TestCase):
    def test_unbalanced_raises_tally_error(self):
        client = TallyClient(config.SELLER_COMPANY)
        entries = [
            {"ledger": "Bank Suspense A/c", "side": "Dr", "amount": Decimal("100000")},
            {"ledger": "Kaveri Auto Distributors", "side": "Cr", "amount": Decimal("99999"), "bill_ref": "1"},
        ]
        with self.assertRaises(TallyError):
            client.voucher_xml(vtype="Journal", date="2026-12-02", number="TAU-X", entries=entries)

    def test_never_posts_without_confirm(self):
        """post_import defaults to confirm=False: it must not hit the network (dry run)."""
        client = TallyClient(config.SELLER_COMPANY)
        xml = client.voucher_xml(**pipeline.build_ar_voucher("Kaveri Auto Distributors", "1", dict(KAVERI_TERMS)))
        res = client.post_import(xml, confirm=False)
        self.assertFalse(res.get("sent", True))


if __name__ == "__main__":
    unittest.main()
