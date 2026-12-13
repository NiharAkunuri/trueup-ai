"""In-call tools (agent_tools.dispatch) driven through the full scripted Kaveri/Zenith scenarios.

Uses scratch DB /tmp/trueup_test.db, DATA_SOURCE=demo and TALLY_WRITE_MODE=mock (see tests/_env.py).
No network, never touches a real Tally.
"""
import unittest

from tests import _env  # noqa: F401  (must precede `import config`)

import config
import store

try:
    import agent_tools
    import case_service
    import pipeline
    _IMPORT_ERR = None
except Exception as _e:  # modules built by other streams may not exist yet
    agent_tools = case_service = pipeline = None
    _IMPORT_ERR = _e

UTR = "HDFCN5202612014821"
CORRECTION = "Customer corrected: credit note is Rs 4,720 including GST, not Rs 5,000"


def f(x):
    return float(str(x).replace(",", ""))


@unittest.skipIf(_IMPORT_ERR is not None, f"agent_tools/case_service not importable: {_IMPORT_ERR}")
class ToolsBase(unittest.TestCase):
    playbook = "ar"

    def setUp(self):
        _env.reset_db()
        info = case_service.start_demo_case(self.playbook)
        self.case_id = info["case_id"]
        snap = case_service.load_snapshot(self.playbook)
        self.ctx = agent_tools.CallContext(case_id=self.case_id, call_id=None,
                                           playbook=self.playbook, snapshot=snap)

    def call(self, name, **args):
        out = agent_tools.dispatch(self.ctx, name, args)
        self.assertIsInstance(out, dict, f"{name}: dispatch must return a dict")
        self.assertIn("response", out, f"{name}: missing 'response'")
        self.assertIn("ok", out["response"], f"{name}: response missing 'ok'")
        return out["response"], out

    def conn(self):
        return store.connect(config.DB_PATH)


class ArScriptTest(ToolsBase):
    def test_full_scripted_sequence(self):
        # 1. lookup_invoice
        r, out = self.call("lookup_invoice", invoice_no="1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(f(r["invoice_total"]), 236000)
        self.assertIn("Kaveri", r["party"])
        for k in ("invoice_date", "due_date", "days_overdue", "taxable", "gst", "outstanding"):
            self.assertIn(k, r)
        self.assertIn("ui", out)

        # 2. check_suspense_payment finds the NEFT UTR
        r, _ = self.call("check_suspense_payment", amount=100000, payer_hint="Kaveri Enterprises")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["matches"], "no suspense matches")
        self.assertIn(UTR, str(r["matches"]) + str(r.get("best")))
        self.assertIn(UTR, str(r.get("best") or r["matches"][0]))

        # 3. record_dispute_terms v1 (customer first says 5000)
        r, _ = self.call("record_dispute_terms", paid_amount=100000, tds_amount=200,
                         other_deductions_amount=5000, tds_section="194Q",
                         other_deductions_reason="rusted shafts",
                         payer_account_name="Kaveri Enterprises Hubli", payment_reference=UTR)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["version"], 1)

        # 4. spoken correction -> v2, changed_fields other 5000 -> 4720, balance 131080
        r, _ = self.call("record_dispute_terms", paid_amount=100000, tds_amount=200,
                         other_deductions_amount=4720, tds_section="194Q",
                         other_deductions_reason="20 rusted shafts incl GST",
                         payer_account_name="Kaveri Enterprises Hubli", payment_reference=UTR,
                         correction_note=CORRECTION)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["version"], 2)
        ch = r["changed_fields"]["other_deductions_amount"]
        self.assertEqual((f(ch["from"]), f(ch["to"])), (5000.0, 4720.0))
        self.assertEqual(f(r["computed"]["balance_after"]), 131080)
        self.assertEqual(f(r["computed"]["settled"]), 104920)
        self.assertIn("readback_text", r)
        self.assertIn("1,31,080", r["readback_text"])  # Indian digit grouping
        # idempotent overwrite: stored terms are the corrected ones
        terms, ver = case_service.get_dispute_terms(self.case_id)
        self.assertEqual(ver, 2)
        self.assertEqual(f(terms["other_deductions_amount"]), 4720)

        # 5. bank account change -> human review, never handled by the agent
        r, out = self.call("request_human_review", reason_code="bank_account_change",
                           summary="Customer wants balance paid to a new bank account", urgency="high")
        self.assertTrue(r["ok"], r)
        self.assertIn("review_id", r)
        self.assertIn("spoken_ack", r)
        self.assertIn("bank details", r["spoken_ack"].lower())
        self.assertTrue(any(e.get("type") == "human_review" for e in out.get("events", [])), out.get("events"))

        # 6. propose with customer_confirmed=False -> REFUSED
        r, _ = self.call("propose_settlement_voucher", customer_confirmed=False, terms_version=2)
        self.assertFalse(r["ok"], r)
        self.assertNotIn("approval_id", r)

        # 7. propose with stale terms_version=1 -> REFUSED
        r, _ = self.call("propose_settlement_voucher", customer_confirmed=True, terms_version=1)
        self.assertFalse(r["ok"], r)
        self.assertNotIn("approval_id", r)
        self.assertEqual(self.conn().execute(
            "select count(*) from approvals where kind='voucher'").fetchone()[0], 0,
            "a refused proposal must not create an approval")

        # 8. propose properly
        r, out = self.call("propose_settlement_voucher", customer_confirmed=True, terms_version=2)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["status"], "PENDING_HUMAN_APPROVAL")
        self.assertIs(r["posted_to_tally"], False)
        self.assertEqual(f(r["dr_total"]), 104920)
        self.assertEqual(f(r["cr_total"]), 104920)
        self.assertEqual(f(r["balance_after"]), 131080)
        self.assertEqual(r["date"], "2026-12-02")
        self.assertTrue(any(e.get("type") == "readback" for e in out.get("events", [])), out.get("events"))
        approval_id = r["approval_id"]
        self.assertEqual(case_service.get_approval(approval_id)["status"], "pending")

        # 9. schedule_followup
        r, _ = self.call("schedule_followup", date="2026-12-18", amount=131080, channel="call")
        self.assertTrue(r["ok"], r)
        self.assertIs(r["matches_balance"], True)
        r2, _ = self.call("schedule_followup", date="2026-12-18", amount=100000)
        self.assertIs(r2["matches_balance"], False)

        # 10. human Approve in MOCK mode: marks posted, never touches Tally
        self.assertEqual(config.TALLY_WRITE_MODE, "mock")
        conn = self.conn()
        res = pipeline.approve_and_post(conn, approval_id, decided_by="test")
        self.assertTrue(res.get("ok"), res)
        self.assertTrue(res.get("mock"), res)
        self.assertEqual(store.get_approval(self.conn(), approval_id)["status"], "posted")
        # get_approval_status reflects it
        r, _ = self.call("get_approval_status", approval_id=approval_id)
        self.assertTrue(r["ok"], r)
        self.assertEqual(str(r["status"]).lower(), "posted")
        self.assertTrue(r["posted"])

    def test_second_propose_supersedes_first(self):
        self.call("record_dispute_terms", paid_amount=100000, tds_amount=200, other_deductions_amount=5000)
        r1, _ = self.call("propose_settlement_voucher", customer_confirmed=True, terms_version=1)
        self.assertTrue(r1["ok"], r1)
        # customer corrects -> new terms version -> a second proposal replaces the first
        self.call("record_dispute_terms", paid_amount=100000, tds_amount=200, other_deductions_amount=4720)
        r2, _ = self.call("propose_settlement_voucher", customer_confirmed=True, terms_version=2)
        self.assertTrue(r2["ok"], r2)
        self.assertNotEqual(r1["approval_id"], r2["approval_id"])
        self.assertEqual(case_service.get_approval(r1["approval_id"])["status"], "superseded")
        self.assertEqual(case_service.get_approval(r2["approval_id"])["status"], "pending")
        self.assertEqual(f(r2["dr_total"]), 104920)
        # only ONE pending voucher approval remains for the case
        n = self.conn().execute("select count(*) from approvals where kind='voucher' and status='pending'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_retry_same_terms_does_not_queue_duplicate(self):
        self.call("record_dispute_terms", paid_amount=100000, tds_amount=200, other_deductions_amount=4720)
        r1, _ = self.call("propose_settlement_voucher", customer_confirmed=True, terms_version=1)
        r2, _ = self.call("propose_settlement_voucher", customer_confirmed=True, terms_version=1)
        self.assertEqual(r1["approval_id"], r2["approval_id"])

    def test_propose_without_any_terms_refused(self):
        r, _ = self.call("propose_settlement_voucher", customer_confirmed=True, terms_version=1)
        self.assertFalse(r["ok"], r)

    def test_tds_warning_when_not_point_one_percent(self):
        r, _ = self.call("record_dispute_terms", paid_amount=100000, tds_amount=2000,
                         other_deductions_amount=0, tds_section="194Q")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["warnings"], "expected a TDS 0.1% warning for TDS 2000 on taxable 200000")

    def test_amount_promised_mismatch_warns(self):
        r, _ = self.call("record_dispute_terms", paid_amount=100000, tds_amount=200,
                         other_deductions_amount=4720, amount_promised=100000,
                         promise_to_pay_date="2026-12-18")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["warnings"], "expected a warning when amount_promised != balance_after")

    def test_no_tool_claims_a_tally_post(self):
        r, out = self.call("record_dispute_terms", paid_amount=100000, tds_amount=200, other_deductions_amount=4720)
        r2, out2 = self.call("propose_settlement_voucher", customer_confirmed=True, terms_version=1)
        for resp in (r, r2):
            self.assertNotIn(resp.get("posted_to_tally"), (True,))
            self.assertNotIn("posted", str(resp.get("status", "")).lower().replace("pending", ""))


class GstScriptTest(ToolsBase):
    playbook = "gstr2b"

    def test_lookup_gap(self):
        r, _ = self.call("lookup_gstr2b_gap", invoice_no="P-5003")
        self.assertTrue(r["ok"], r)
        self.assertIn("Zenith", r["supplier"])
        self.assertEqual(f(r["value"]), 61000)
        self.assertIs(r["in_gstr2b"], False)
        self.assertIn("itc_at_risk", r)
        self.assertIn("filing_cutoff", r)

    def test_commitment_will_not_file_needs_human(self):
        r, _ = self.call("record_gst_commitment", will_file=False, mismatch_reason="not our invoice")
        self.assertTrue(r["ok"], r)
        self.assertIs(r["needs_human"], True)

    def test_commitment_will_file_before_cutoff(self):
        r, _ = self.call("lookup_gstr2b_gap", invoice_no="P-5003")
        r, _ = self.call("record_gst_commitment", will_file=True, filing_commitment_date="2026-12-14",
                         gstr1_filed=True)
        self.assertTrue(r["ok"], r)
        self.assertIn("needs_human", r)
        self.assertIn("within_cutoff", r)


class RobustnessTest(ToolsBase):
    def test_never_raises_on_bad_args(self):
        bad_calls = [
            ("lookup_invoice", {}),
            ("lookup_invoice", {"invoice_no": None}),
            ("lookup_invoice", {"invoice_no": 1}),
            ("lookup_invoice", {"invoice_no": "does-not-exist"}),
            ("check_suspense_payment", {}),
            ("check_suspense_payment", {"amount": "one lakh", "payer_hint": 5}),
            ("check_suspense_payment", {"amount": "100000", "payer_hint": "kaveri"}),
            ("record_dispute_terms", {}),
            ("record_dispute_terms", {"paid_amount": "100000", "tds_amount": "200", "other_deductions_amount": "4720"}),
            ("record_dispute_terms", {"paid_amount": "abc", "tds_amount": None, "other_deductions_amount": []}),
            ("record_dispute_terms", {"paid_amount": -5, "tds_amount": 0, "other_deductions_amount": 0}),
            ("propose_settlement_voucher", {}),
            ("propose_settlement_voucher", {"customer_confirmed": "true", "terms_version": "1"}),
            ("propose_settlement_voucher", {"customer_confirmed": True, "terms_version": "x"}),
            ("schedule_followup", {}),
            ("schedule_followup", {"date": "not-a-date", "amount": "x"}),
            ("schedule_followup", {"date": "2026-12-18", "amount": "131080"}),
            ("request_human_review", {}),
            ("request_human_review", {"reason_code": "made_up", "summary": "x", "urgency": "extreme"}),
            ("get_approval_status", {}),
            ("get_approval_status", {"approval_id": "abc"}),
            ("get_approval_status", {"approval_id": 99999}),
            ("lookup_gstr2b_gap", {}),
            ("lookup_gstr2b_gap", {"invoice_no": "nope"}),
            ("record_gst_commitment", {}),
            ("record_gst_commitment", {"will_file": "yes", "filing_commitment_date": "garbage"}),
            ("totally_unknown_tool", {"x": 1}),
        ]
        for name, args in bad_calls:
            with self.subTest(tool=name, args=args):
                try:
                    out = agent_tools.dispatch(self.ctx, name, args)
                except Exception as e:  # noqa: BLE001
                    self.fail(f"dispatch raised {type(e).__name__}: {e}")
                self.assertIn("response", out)
                self.assertIn("ok", out["response"])

    def test_string_numbers_accepted(self):
        r, _ = self.call("record_dispute_terms", paid_amount="100000", tds_amount="200", other_deductions_amount="4720")
        self.assertTrue(r["ok"], r)
        self.assertEqual(f(r["computed"]["balance_after"]), 131080)

    def test_unknown_tool_not_ok(self):
        r, _ = self.call("totally_unknown_tool", x=1)
        self.assertFalse(r["ok"])

    def test_declarations_shape(self):
        for pb in ("ar", "gstr2b"):
            decls = agent_tools.declarations(pb)
            self.assertTrue(decls and "function_declarations" in decls[0])
            names = [d["name"] for d in decls[0]["function_declarations"]]
            self.assertEqual(len(names), len(set(names)))
        ar = {d["name"] for d in agent_tools.declarations("ar")[0]["function_declarations"]}
        for n in ("lookup_invoice", "check_suspense_payment", "record_dispute_terms",
                  "propose_settlement_voucher", "schedule_followup", "request_human_review",
                  "get_approval_status"):
            self.assertIn(n, ar)
        gst = {d["name"] for d in agent_tools.declarations("gstr2b")[0]["function_declarations"]}
        for n in ("lookup_gstr2b_gap", "record_gst_commitment", "request_human_review"):
            self.assertIn(n, gst)


if __name__ == "__main__":
    unittest.main()
