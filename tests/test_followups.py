"""Follow-ups: a supplier's GSTR-1 filing promise (and a customer's payment promise) become a visible
follow-up with a dashboard alert level, can be re-checked against GSTR-2B, closed, or escalated.

Scratch DB, demo data, mock Tally (see tests/_env.py). No network.
"""
import unittest
from datetime import date

from tests import _env  # noqa: F401  (must precede `import config`)

import agent_tools
import case_service as cs


def _gst_ctx():
    _env.reset_db()
    r = cs.start_demo_case("gstr2b")
    call = cs.start_call(r["case_id"], "gstr2b", "test")
    return agent_tools.CallContext(case_id=r["case_id"], call_id=call, playbook="gstr2b",
                                   snapshot=r.get("snapshot") or r)


class FollowupTests(unittest.TestCase):
    def test_commitment_creates_followup_and_event(self):
        ctx = _gst_ctx()
        out = agent_tools.dispatch(ctx, "record_gst_commitment",
                                   {"will_file": True, "filing_commitment_date": "2026-12-13"})
        ev = [e for e in out["events"] if e["type"] == "followup"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["kind"], "gst_filing")
        self.assertEqual(ev[0]["due_date"], "2026-12-13")
        self.assertIn("P-5003", ev[0]["title"])
        rows = cs.list_followups("open")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["level"], "soon")          # demo today is 12 Dec -> due tomorrow

    def test_levels(self):
        ctx = _gst_ctx()
        agent_tools.dispatch(ctx, "record_gst_commitment", {"will_file": True, "filing_commitment_date": "2026-12-13"})
        lv = lambda d: cs.list_followups("open", today=d)[0]["level"]   # noqa: E731
        self.assertEqual(lv(date(2026, 12, 13)), "due_today")
        self.assertEqual(lv(date(2026, 12, 14)), "overdue")
        self.assertEqual(lv(date(2026, 12, 1)), "scheduled")

    def test_correction_reschedules_in_place(self):
        ctx = _gst_ctx()
        agent_tools.dispatch(ctx, "record_gst_commitment", {"will_file": True, "filing_commitment_date": "2026-12-15"})
        out = agent_tools.dispatch(ctx, "record_gst_commitment", {"will_file": True, "filing_commitment_date": "2026-12-13"})
        self.assertEqual(out["events"][0]["action"], "updated")
        rows = cs.list_followups("open")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["due_date"], "2026-12-13")

    def test_no_date_or_refusal_makes_no_followup(self):
        ctx = _gst_ctx()
        out = agent_tools.dispatch(ctx, "record_gst_commitment", {"will_file": False})
        self.assertEqual([e for e in out["events"] if e["type"] == "followup"], [])
        self.assertEqual(cs.list_followups(), [])

    def test_recheck_still_missing_then_done(self):
        ctx = _gst_ctx()
        agent_tools.dispatch(ctx, "record_gst_commitment", {"will_file": True, "filing_commitment_date": "2026-12-13"})
        fid = cs.list_followups("open")[0]["id"]
        res = cs.recheck_followup(fid)
        self.assertTrue(res["checked"] and not res["filed"])
        self.assertEqual(len(cs.list_followups("open")), 1)
        cs.complete_followup(fid, "human", "ok")
        self.assertEqual(cs.list_followups("open"), [])

    def test_escalate_raises_high_urgency_review(self):
        ctx = _gst_ctx()
        agent_tools.dispatch(ctx, "record_gst_commitment", {"will_file": True, "filing_commitment_date": "2026-12-13"})
        fid = cs.list_followups("open")[0]["id"]
        rid = cs.escalate_followup(fid)
        self.assertTrue(rid)
        self.assertEqual(cs.list_followups()[0]["status"], "escalated")

    def test_ar_followup_is_payment_kind(self):
        _env.reset_db()
        r = cs.start_demo_case("ar")
        call = cs.start_call(r["case_id"], "ar", "test")
        ctx = agent_tools.CallContext(case_id=r["case_id"], call_id=call, playbook="ar", snapshot=r.get("snapshot") or r)
        out = agent_tools.dispatch(ctx, "schedule_followup", {"date": "2026-12-18", "amount": 236000, "channel": "call"})
        ev = [e for e in out["events"] if e["type"] == "followup"]
        self.assertEqual(ev[0]["kind"], "payment")
        self.assertIn("promised to pay", ev[0]["title"])


if __name__ == "__main__":
    unittest.main()
