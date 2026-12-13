"""Educational TallyPrime date rule: only the 1st or 2nd of a month are used."""
import unittest
from datetime import date

from tests import _env  # noqa: F401  (must precede `import config`)

import tally_dates


class TallyDatesTest(unittest.TestCase):
    def test_voucher_date_for_demo_today(self):
        self.assertEqual(tally_dates.voucher_date(date(2026, 12, 12)), date(2026, 12, 2))

    def test_voucher_date_defaults_to_demo_today(self):
        self.assertEqual(tally_dates.voucher_date().isoformat(), "2026-12-02")

    def test_allowed_dates(self):
        for d in ("2026-12-01", "2026-12-02", "2027-01-01", "2027-02-02"):
            with self.subTest(d=d):
                self.assertTrue(tally_dates.is_edu_allowed(date.fromisoformat(d)), d)

    def test_not_allowed_dates(self):
        for d in ("2026-11-15", "2026-12-12", "2026-11-30", "2026-12-31", "2027-02-28"):
            with self.subTest(d=d):
                self.assertFalse(tally_dates.is_edu_allowed(date.fromisoformat(d)), d)

    def test_latest_allowed_on_or_before(self):
        self.assertEqual(tally_dates.latest_allowed_on_or_before(date(2026, 12, 12)), date(2026, 12, 2))
        self.assertEqual(tally_dates.latest_allowed_on_or_before(date(2026, 12, 1)), date(2026, 12, 1))
        self.assertEqual(tally_dates.latest_allowed_on_or_before(date(2026, 12, 1)), date(2026, 12, 1))
        # 2027-02-27 is not allowed -> falls back to 2027-02-02
        self.assertEqual(tally_dates.latest_allowed_on_or_before(date(2027, 2, 27)), date(2027, 2, 2))


if __name__ == "__main__":
    unittest.main()
