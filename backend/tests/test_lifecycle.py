"""
Goal + workflow-run lifecycle: the transitions that close a goal out, the
emergency stop that has to survive the next tick, and the retry path for a
failed action.
"""
import unittest

from tests.fixtures import fresh_db, make_org, make_user, make_membership
from goal_service import create_goal, get_goal_workspace, tick_workflow, list_goals, stop_goal
from workflow import approve_action, complete_manual_action, retry_action
from db import get_conn


def drive_to_completion(org, user, goal_id, max_ticks=25):
    """Approves / attests everything until the goal stops being ACTIVE."""
    ws = get_goal_workspace(org, goal_id)
    for _ in range(max_ticks):
        if ws["goal"]["status"] != "ACTIVE":
            return ws
        acted = False
        for a in ws["actions"]:
            if a["state"] == "NEEDS_APPROVAL":
                approve_action(org, a["id"], user)
                acted = True
                break
            if a["state"] == "READY" and a["action_type"] in ("PREPARE", "REQUEST"):
                complete_manual_action(org, a["id"], user, "attested")
                acted = True
                break
        ws = tick_workflow(org, goal_id)
        if not acted and ws["progress_pct"] == 100:
            break
    return ws


class TestGoalCompletion(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org = make_org()
        self.user = make_user("owner@acme.coffee")
        make_membership(self.user, self.org, "OWNER")

    def test_goal_and_run_close_only_when_every_requirement_is_satisfied(self):
        ws = create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        goal_id = ws["goal"]["id"]

        # Nothing is done yet, so nothing may be closed yet.
        self.assertEqual(ws["goal"]["status"], "ACTIVE")
        self.assertEqual(ws["workflow_run"]["status"], "RUNNING")
        self.assertFalse(ws["is_terminal"])

        ws = drive_to_completion(self.org, self.user, goal_id)

        self.assertEqual(ws["progress_pct"], 100)
        self.assertEqual(ws["goal"]["status"], "COMPLETED")
        self.assertEqual(ws["workflow_run"]["status"], "COMPLETED")
        self.assertTrue(ws["is_terminal"])
        self.assertTrue(all(r["status"] == "SATISFIED" for r in ws["requirements"]))

    def test_completion_is_idempotent_and_emits_once(self):
        ws = create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        goal_id = ws["goal"]["id"]
        drive_to_completion(self.org, self.user, goal_id)

        for _ in range(3):
            tick_workflow(self.org, goal_id)

        n = get_conn().execute(
            "SELECT COUNT(*) c FROM workflow_events WHERE organization_id=? AND event_type='GOAL_COMPLETED'",
            (self.org,),
        ).fetchone()["c"]
        self.assertEqual(n, 1, "GOAL_COMPLETED must be emitted exactly once")

    def test_partially_done_goal_does_not_complete(self):
        ws = create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        goal_id = ws["goal"]["id"]
        struct = next(a for a in ws["actions"] if a["requirement_key"] == "business_structure")
        complete_manual_action(self.org, struct["id"], self.user, "structure_confirmed")
        ws = tick_workflow(self.org, goal_id)

        self.assertLess(ws["progress_pct"], 100)
        self.assertEqual(ws["goal"]["status"], "ACTIVE")


class TestEmergencyStop(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org = make_org()
        self.user = make_user("owner@acme.coffee")
        make_membership(self.user, self.org, "OWNER")
        self.ws = create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        self.goal_id = self.ws["goal"]["id"]

    def test_stop_cancels_goal_run_and_every_pending_action(self):
        ws = stop_goal(self.org, self.user, self.goal_id)
        self.assertEqual(ws["goal"]["status"], "CANCELLED")
        self.assertEqual(ws["workflow_run"]["status"], "CANCELLED")
        self.assertTrue(ws["is_terminal"])
        live = [a for a in ws["actions"]
                if a["state"] in ("DISCOVERED", "READY", "WAITING", "IN_PROGRESS", "NEEDS_APPROVAL", "BLOCKED")]
        self.assertFalse(live, f"stop left actions in play: {[a['state'] for a in live]}")

    def test_advancing_a_stopped_run_does_not_resurrect_it(self):
        """A stop the next tick quietly undoes is not a stop (section 16)."""
        stop_goal(self.org, self.user, self.goal_id)
        before = [(a["id"], a["state"]) for a in get_goal_workspace(self.org, self.goal_id)["actions"]]

        for _ in range(3):
            tick_workflow(self.org, self.goal_id)

        after_ws = get_goal_workspace(self.org, self.goal_id)
        self.assertEqual(before, [(a["id"], a["state"]) for a in after_ws["actions"]])
        self.assertEqual(after_ws["goal"]["status"], "CANCELLED")
        self.assertEqual(after_ws["workflow_run"]["status"], "CANCELLED")

    def test_stop_does_not_cancel_already_submitted_work(self):
        """Something already filed with an external system can't be unsent."""
        struct = next(a for a in self.ws["actions"] if a["requirement_key"] == "business_structure")
        complete_manual_action(self.org, struct["id"], self.user, "ok")
        ws = tick_workflow(self.org, self.goal_id)
        reg = next(a for a in ws["actions"] if a["requirement_key"] == "registration")
        approve_action(self.org, reg["id"], self.user)

        # Park the registration in SUBMITTED without verifying it.
        get_conn().execute("UPDATE actions SET state='SUBMITTED', external_reference='BRS-parked' WHERE id=?",
                           (reg["id"],))
        get_conn().commit()

        ws = stop_goal(self.org, self.user, self.goal_id)
        parked = next(a for a in ws["actions"] if a["id"] == reg["id"])
        self.assertEqual(parked["state"], "SUBMITTED")


class TestRetryAfterFailure(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org = make_org()
        self.user = make_user("owner@acme.coffee")
        make_membership(self.user, self.org, "OWNER")
        self.ws = create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        self.goal_id = self.ws["goal"]["id"]
        struct = next(a for a in self.ws["actions"] if a["requirement_key"] == "business_structure")
        complete_manual_action(self.org, struct["id"], self.user, "ok")
        ws = tick_workflow(self.org, self.goal_id)
        self.reg = next(a for a in ws["actions"] if a["requirement_key"] == "registration")
        approve_action(self.org, self.reg["id"], self.user)

    def _fail_it(self):
        get_conn().execute("UPDATE actions SET state='FAILED' WHERE id=?", (self.reg["id"],))
        get_conn().commit()

    def test_failed_action_can_be_requeued(self):
        self._fail_it()
        retry_action(self.org, self.reg["id"], self.user)
        row = get_conn().execute("SELECT state FROM actions WHERE id=?", (self.reg["id"],)).fetchone()
        self.assertEqual(row["state"], "READY")

    def test_retry_preserves_the_idempotency_key(self):
        """The whole point: a retry must not be able to file a second registration."""
        tick_workflow(self.org, self.goal_id)   # submits + verifies, assigning an idempotency key
        key_before = get_conn().execute(
            "SELECT idempotency_key FROM actions WHERE id=?", (self.reg["id"],)).fetchone()["idempotency_key"]
        self.assertIsNotNone(key_before)

        self._fail_it()
        retry_action(self.org, self.reg["id"], self.user)
        key_after = get_conn().execute(
            "SELECT idempotency_key FROM actions WHERE id=?", (self.reg["id"],)).fetchone()["idempotency_key"]
        self.assertEqual(key_before, key_after)

    def test_only_failed_actions_can_be_retried(self):
        with self.assertRaises(ValueError):
            retry_action(self.org, self.reg["id"], self.user)   # currently READY, not FAILED


class TestGoalListing(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org_a = make_org("Org A")
        self.org_b = make_org("Org B")
        self.user_a = make_user("a@a.com")
        self.user_b = make_user("b@b.com")
        make_membership(self.user_a, self.org_a, "OWNER")
        make_membership(self.user_b, self.org_b, "OWNER")

    def test_listing_is_scoped_to_the_callers_organization(self):
        create_goal(self.org_a, self.user_a, "I want to open a small coffee shop in Nairobi.")
        create_goal(self.org_a, self.user_a, "I want to hire my first employee.")
        create_goal(self.org_b, self.user_b, "I want to expand my business into Tanzania.")

        a_goals = list_goals(self.org_a)
        b_goals = list_goals(self.org_b)
        self.assertEqual(len(a_goals), 2)
        self.assertEqual(len(b_goals), 1)
        self.assertTrue(all(g["organization_id"] == self.org_a for g in a_goals))
        self.assertNotIn("Tanzania", " ".join(g["original_text"] for g in a_goals))

    def test_listing_reports_progress(self):
        ws = create_goal(self.org_a, self.user_a, "I want to open a small coffee shop in Nairobi.")
        self.assertEqual(list_goals(self.org_a)[0]["progress_pct"], 0)
        drive_to_completion(self.org_a, self.user_a, ws["goal"]["id"])
        self.assertEqual(list_goals(self.org_a)[0]["progress_pct"], 100)


if __name__ == "__main__":
    unittest.main()
