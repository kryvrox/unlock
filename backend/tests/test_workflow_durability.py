import unittest
import importlib
import sys

from tests.fixtures import fresh_db, make_org, make_user, make_membership


class TestWorkflowDurability(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org = make_org()
        self.user = make_user("owner@acme.coffee")
        make_membership(self.user, self.org, "OWNER")

    def _reload_all_modules(self):
        """
        Simulates a process restart: every UNLOCK module is evicted from
        sys.modules and re-imported fresh. Any state that lived only in
        Python memory (module-level dicts, closures, etc.) would be wiped
        here. The one deliberate exception is integrations.mock_adapters'
        `_shadow_store`, which explicitly stands in for "the external
        world's own database" and is NOT part of UNLOCK's durability
        contract — everything UNLOCK itself owns must survive this.
        """
        for name in list(sys.modules):
            if name.split(".")[0] in (
                "db", "models", "security", "ai_gateway", "requirements_engine",
                "workflow", "goal_service",
            ):
                del sys.modules[name]

    def test_workflow_resumes_after_simulated_restart(self):
        import goal_service
        ws = goal_service.create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        goal_id = ws["goal"]["id"]
        struct_req = next(r for r in ws["requirements"] if r["key"] == "business_structure")
        struct_action = next(a for a in ws["actions"] if a["requirement_id"] == struct_req["id"])

        import workflow
        workflow.complete_manual_action(self.org, struct_action["id"], self.user, "structure_confirmed")
        ws = goal_service.tick_workflow(self.org, goal_id)

        registration_req = next(r for r in ws["requirements"] if r["key"] == "registration")
        registration_action = next(a for a in ws["actions"] if a["requirement_id"] == registration_req["id"])
        workflow.approve_action(self.org, registration_action["id"], self.user)

        # --- simulate crash / restart --------------------------------
        self._reload_all_modules()
        import db as db2
        db2.get_conn()  # reconnects to the SAME sqlite file — this is the durability boundary
        import goal_service as goal_service2

        # A brand-new process, with zero shared in-memory state, calling
        # advance() must still find the approved action and carry it to
        # VERIFIED purely from what's on disk.
        ws_after = goal_service2.tick_workflow(self.org, goal_id)
        reg_after = next(a for a in ws_after["actions"] if a["id"] == registration_action["id"])
        self.assertEqual(reg_after["state"], "VERIFIED")

    def test_repeated_advance_calls_are_safe_and_convergent(self):
        import goal_service
        ws = goal_service.create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        goal_id = ws["goal"]["id"]
        struct_req = next(r for r in ws["requirements"] if r["key"] == "business_structure")
        struct_action = next(a for a in ws["actions"] if a["requirement_id"] == struct_req["id"])

        import workflow
        workflow.complete_manual_action(self.org, struct_action["id"], self.user, "structure_confirmed")
        ws = goal_service.tick_workflow(self.org, goal_id)

        reg_req = next(r for r in ws["requirements"] if r["key"] == "registration")
        reg_action = next(a for a in ws["actions"] if a["requirement_id"] == reg_req["id"])
        workflow.approve_action(self.org, reg_action["id"], self.user)

        ws1 = goal_service.tick_workflow(self.org, goal_id)
        ws2 = goal_service.tick_workflow(self.org, goal_id)  # calling advance() again must be a no-op, not a re-submit
        ws3 = goal_service.tick_workflow(self.org, goal_id)

        n_actions_1 = len(ws1["actions"])
        n_actions_3 = len(ws3["actions"])
        self.assertEqual(n_actions_1, n_actions_3, "advance() must not create duplicate actions on repeated calls")


if __name__ == "__main__":
    unittest.main()
