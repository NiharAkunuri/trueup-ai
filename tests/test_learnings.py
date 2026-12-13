"""Learnings: a customer's payer alias tags bank receipts later; a supplier's GSTR-1 filing frequency
(monthly 11th / quarterly 13th) is asked once, remembered, and drives the cutoff.

Scratch DB, demo data, mock Tally (see tests/_env.py). No network.
"""
import unittest

from tests import _env  # noqa: F401  (must precede `import config`)

import agent_tools
import case_service as cs
import store
import sweep_report as sw


def _ctx(playbook):
    _env.reset_db()
    r = cs.start_demo_case(playbook)
    call = cs.start_call(r["case_id"], playbook, "test")
    return agent_tools.CallContext(case_id=r["case_id"], call_id=call, playbook=playbook,
                                   snapshot=r.get("snapshot") or r)


KAV = "Kaveri Auto Distributors"


class AliasLearningTests(unittest.TestCase):
    def test_alias_hit_uses_the_distinctive_word(self):
        self.assertTrue(sw.alias_hit(KAV, "Kaveri Hubli", "UPI-HUBLI TRADERS-REF 4421"))
        self.assertFalse(sw.alias_hit(KAV, "Kaveri Hubli", "NEFT SURYA COMPONENTS"))

    def test_learning_tags_a_receipt_that_name_matching_misses(self):
        ctx = _ctx("ar")
        before = cs.test_narration("UPI-HUBLI TRADERS-REF 4421", 50000)
        self.assertFalse(before["tagged"])                      # nothing learned yet
        lr = cs.learn(KAV, "payer_alias", "Kaveri Hubli", ctx.case_id, ctx.call_id)
        self.assertEqual(lr["action"], "created")
        after = cs.test_narration("UPI-HUBLI TRADERS-REF 4421", 50000)
        self.assertTrue(after["tagged"])
        self.assertIn("LEARNED", after["with_learnings"]["why"])
        self.assertEqual(after["learning_id"], lr["id"])

    def test_same_alias_is_not_duplicated_and_can_be_switched_off(self):
        ctx = _ctx("ar")
        a = cs.learn(KAV, "payer_alias", "Kaveri Hubli", ctx.case_id)
        b = cs.learn(KAV, "payer_alias", "kaveri hubli", ctx.case_id)
        self.assertEqual(b["action"], "unchanged")
        self.assertEqual(len(cs.list_learnings()), 1)
        cs.set_learning_active(a["id"], False)
        self.assertFalse(cs.test_narration("UPI-HUBLI TRADERS-REF 4421", 50000)["tagged"])

    def test_application_is_counted_once_per_receipt(self):
        ctx = _ctx("ar")
        lr = cs.learn(KAV, "payer_alias", "Kaveri Hubli", ctx.case_id)
        susp = [{"utr": "U1", "amount": 50000.0, "narration": "UPI-HUBLI TRADERS", "_learning_id": lr["id"], "_party": KAV}]
        cs.note_alias_applications(susp)
        cs.note_alias_applications(susp)
        self.assertEqual(cs.list_learnings()[0]["times_applied"], 1)

    def test_old_memory_row_is_backfilled(self):
        _env.reset_db()
        with store.connect() as conn:
            store.upsert_memory(conn, KAV, "pays_via", "Kaveri Hubli", None)
        self.assertEqual(cs.backfill_learnings(), 1)
        self.assertEqual(cs.list_learnings()[0]["kind"], "payer_alias")


class FilingFrequencyTests(unittest.TestCase):
    def test_unknown_frequency_is_asked_then_remembered_quarterly(self):
        ctx = _ctx("gstr2b")
        out = agent_tools.dispatch(ctx, "lookup_gstr2b_gap", {})
        self.assertEqual(out["response"]["filing_frequency"], "unknown")
        self.assertTrue(out["response"]["ask_filing_frequency"])
        out = agent_tools.dispatch(ctx, "record_gst_commitment",
                                   {"will_file": True, "filing_commitment_date": "2026-12-13", "filing_frequency": "quarterly"})
        self.assertTrue(out["response"]["within_cutoff"])
        self.assertEqual(out["response"]["filing_cutoff"], "2026-12-13")
        self.assertIn("learning", [e["type"] for e in out["events"]])
        self.assertEqual(cs.gst_frequency("Zenith Logistics Ltd"), "quarterly")
        # next call: remembered, not asked again
        out2 = agent_tools.dispatch(ctx, "lookup_gstr2b_gap", {})
        self.assertEqual(out2["response"]["filing_frequency"], "quarterly")
        self.assertNotIn("ask_filing_frequency", out2["response"])

    def test_monthly_filer_cutoff_is_the_11th_so_13_dec_needs_a_human(self):
        ctx = _ctx("gstr2b")
        out = agent_tools.dispatch(ctx, "record_gst_commitment",
                                   {"will_file": True, "filing_commitment_date": "2026-12-13", "filing_frequency": "monthly"})
        self.assertEqual(out["response"]["filing_cutoff"], "2026-12-11")
        self.assertFalse(out["response"]["within_cutoff"])
        self.assertTrue(out["response"]["needs_human"])

    def test_commitment_without_frequency_asks_for_it(self):
        ctx = _ctx("gstr2b")
        out = agent_tools.dispatch(ctx, "record_gst_commitment", {"will_file": True, "filing_commitment_date": "2026-12-13"})
        self.assertIn("monthly or quarterly", out["response"]["recommended_next"])
        self.assertFalse(out["response"]["needs_human"])

    def test_learning_listed_with_effect_text(self):
        ctx = _ctx("gstr2b")
        agent_tools.dispatch(ctx, "record_gst_commitment",
                             {"will_file": True, "filing_commitment_date": "2026-12-13", "filing_frequency": "quarterly"})
        row = cs.list_learnings()[0]
        self.assertEqual((row["counterparty"], row["value"]), ("Zenith Logistics Ltd", "quarterly"))
        self.assertIn("13th", row["effect"])


if __name__ == "__main__":
    unittest.main()
