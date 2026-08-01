import unittest
from tests.fixtures import fresh_db, make_org, make_user, make_membership
from goal_service import create_goal, tick_workflow
from workflow import approve_action, execute_action


class TestFailureRecoveryAndIdempotency(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org = make_org()
        self.user = make_user("owner@acme.coffee")
        make_membership(self.user, self.org, "OWNER")
        self.ws = create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        self.goal_id = self.ws["goal"]["id"]

        from workflow import complete_manual_action
        struct_req = next(r for r in self.ws["requirements"] if r["key"] == "business_structure")
        struct_action = next(a for a in self.ws["actions"] if a["requirement_id"] == struct_req["id"])
        complete_manual_action(self.org, struct_action["id"], self.user, "structure_confirmed")
        self.ws = tick_workflow(self.org, self.goal_id)

        reg_req = next(r for r in self.ws["requirements"] if r["key"] == "registration")
        self.registration_action = next(a for a in self.ws["actions"] if a["requirement_id"] == reg_req["id"])
        approve_action(self.org, self.registration_action["id"], self.user)

    def test_network_timeout_reconciles_instead_of_blind_retry(self):
        """Section 81: request times out on our side, but the external system
        actually accepted it. UNLOCK must reconcile, not double-submit."""
        result = execute_action(self.org, self.registration_action["id"], force_timeout=True)
        # Because the mock's shadow store shows it went through, we should
        # land on SUBMITTED with a reconciled reference, not silently retry
        # and create a duplicate registration.
        self.assertEqual(result["state"], "SUBMITTED")
        self.assertTrue(result.get("reconciled"))
        self.assertIn("BRS-", result["external_reference"])

    def test_retry_after_timeout_does_not_create_duplicate_external_reference(self):
        r1 = execute_action(self.org, self.registration_action["id"], force_timeout=True)
        ref1 = r1["external_reference"]

        # Simulate a second worker retrying the exact same action/idempotency key
        from db import get_conn
        conn = get_conn()
        conn.execute("UPDATE actions SET state='READY' WHERE id=?", (self.registration_action["id"],))
        conn.commit()

        r2 = execute_action(self.org, self.registration_action["id"])
        self.assertEqual(r2["external_reference"], ref1, "retry must resolve to the SAME external reference")

    def test_bank_rejection_has_fixable_reason_and_other_branches_continue(self):
        """Section 82: external provider rejects with a reason; other
        independent branches of the graph keep moving."""
        ws = tick_workflow(self.org, self.goal_id)
        reg_action = next(a for a in ws["actions"] if a["id"] == self.registration_action["id"])
        self.assertEqual(reg_action["state"], "VERIFIED")

        # banking requires a verified tax ref; our mock bank rejects without one
        from integrations.mock_adapters import MockBank
        bank = MockBank()
        outcome = bank.open_account(self.org, "idem-test-1", "applicant", tax_ref=None)
        self.assertEqual(outcome.status, "REJECTED")
        self.assertIn("KRA PIN", outcome.reason)

        # meanwhile, the independent 'premises' branch (a REQUEST action) is
        # still actionable and was never blocked by the bank rejection
        premises_req = next(r for r in ws["requirements"] if r["key"] == "premises")
        premises_action = next(a for a in ws["actions"] if a["requirement_id"] == premises_req["id"])
        self.assertNotEqual(premises_action["state"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
