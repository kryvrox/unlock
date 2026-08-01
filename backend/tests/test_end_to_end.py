import unittest
from tests.fixtures import fresh_db, make_org, make_user, make_membership
from goal_service import create_goal, get_goal_workspace, tick_workflow


class TestEndToEndScenario(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org = make_org()
        self.user = make_user("owner@acme.coffee")
        make_membership(self.user, self.org, "OWNER")

    def test_full_business_launch_flow(self):
        # 1-6: goal created, normalized, requirements discovered, sources
        # associated, dependency graph created
        ws = create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        self.assertEqual(ws["goal"]["status"], "ACTIVE")
        self.assertGreater(len(ws["requirements"]), 5)
        self.assertGreater(len(ws["dependencies"]), 3)
        for r in ws["requirements"]:
            self.assertTrue(r["source"])
            self.assertTrue(r["source_type"])

        # every requirement has a provenance-carrying jurisdiction tag
        self.assertTrue(all(r["jurisdiction"] == "Kenya/Nairobi" for r in ws["requirements"]))

        # 7: missing information identified — some actions are REQUEST type
        request_actions = [a for a in ws["actions"] if a["action_type"] == "REQUEST"]
        self.assertTrue(request_actions)

        # tax/licensing/banking must start BLOCKED — they depend on registration
        by_key = {a["requirement_id"]: a for a in ws["actions"]}
        tax_req = next(r for r in ws["requirements"] if r["key"] == "tax")
        tax_action = by_key[tax_req["id"]]
        self.assertIn(tax_action["state"], ("BLOCKED",))

        # 13-14: approve + execute the high-risk registration action
        struct_req = next(r for r in ws["requirements"] if r["key"] == "business_structure")
        prep_action = by_key[struct_req["id"]]
        self.assertEqual(prep_action["action_type"], "PREPARE")
        self.assertEqual(prep_action["state"], "READY")

        # 8-12: UNLOCK prepares what it can; user attests business structure
        # is done (a PREPARE action — there's no external API to poll here).
        from workflow import complete_manual_action
        complete_manual_action(self.org, prep_action["id"], self.user, "structure_confirmed_sole_proprietor")

        ws = tick_workflow(self.org, ws["goal"]["id"])
        by_key = {a["requirement_id"]: a for a in ws["actions"]}

        # find registration action (EXECUTE, HIGH risk, needs approval) —
        # now unblocked since business_structure is SATISFIED
        registration_req = next(r for r in ws["requirements"] if r["key"] == "registration")
        registration_action = by_key[registration_req["id"]]
        self.assertEqual(registration_action["risk_level"], "HIGH")
        self.assertEqual(registration_action["requires_approval"], 1)
        self.assertEqual(registration_action["state"], "NEEDS_APPROVAL")

        from workflow import approve_action, complete_manual_action
        approve_action(self.org, registration_action["id"], self.user)

        # 15-19: execute -> submitted -> wait -> verify
        ws = tick_workflow(self.org, ws["goal"]["id"])
        reg_after = next(a for a in ws["actions"] if a["id"] == registration_action["id"])
        self.assertEqual(reg_after["state"], "VERIFIED")
        self.assertIsNotNone(reg_after["verification_evidence"])

        # tax also depends on county_food -> premises; satisfy that branch too
        by_key2 = {a["requirement_id"]: a for a in ws["actions"]}
        premises_req = next(r for r in ws["requirements"] if r["key"] == "premises")
        complete_manual_action(self.org, by_key2[premises_req["id"]]["id"], self.user, "premises_address_confirmed")
        ws = tick_workflow(self.org, ws["goal"]["id"])
        by_key2 = {a["requirement_id"]: a for a in ws["actions"]}
        county_req = next(r for r in ws["requirements"] if r["key"] == "county_food")
        complete_manual_action(self.org, by_key2[county_req["id"]]["id"], self.user, "county_checklist_reviewed")
        ws = tick_workflow(self.org, ws["goal"]["id"])

        # 20: dependent step unblocked — tax should no longer be BLOCKED now
        # that both of its dependencies (registration, county_food) are satisfied.
        tax_after = next(a for a in ws["actions"] if a["requirement_id"] == tax_req["id"])
        self.assertNotEqual(tax_after["state"], "BLOCKED")

        # golden rule: nothing is VERIFIED without verification_evidence
        for a in ws["actions"]:
            if a["state"] == "VERIFIED":
                self.assertIsNotNone(a["verification_evidence"])
                self.assertIsNotNone(a["verification_timestamp"])

    def test_second_goal_produces_different_graph_same_engine(self):
        """Section 58 — no hardcoded per-goal UI; new goal types use the same code path."""
        ws1 = create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        ws2 = create_goal(self.org, self.user, "I want to hire my first employee.")
        ws3 = create_goal(self.org, self.user, "I want to expand my company into Tanzania.")

        keys1 = {r["key"] for r in ws1["requirements"]}
        keys2 = {r["key"] for r in ws2["requirements"]}
        keys3 = {r["key"] for r in ws3["requirements"]}

        self.assertTrue(keys1 - keys2)
        self.assertTrue(keys2 - keys1)
        self.assertTrue(keys3 - keys1 - keys2)
        self.assertIn("registration", keys1)
        self.assertIn("nssf", keys2)
        self.assertIn("brela", keys3)


if __name__ == "__main__":
    unittest.main()
