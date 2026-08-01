"""
The outbox relay. The outbox pattern is only half a design until something
drains it, so these cover the half that was missing: that events reach a
consumer, exactly once, scoped to one tenant.
"""
import unittest

from tests.fixtures import fresh_db, make_org, make_user, make_membership
from goal_service import create_goal, tick_workflow
from workflow import complete_manual_action
from relay import drain_outbox, list_notifications, mark_notification_read, mark_all_read
from security import NotFoundError
from db import get_conn


def seed_activity(org, user):
    """
    Creates a goal and clears its first dependency. Goal creation alone emits
    nothing a human needs to see — every high-risk step starts BLOCKED — so
    the interesting events (unblocked, approval required) only appear once
    something actually moves.
    """
    ws = create_goal(org, user, "I want to open a small coffee shop in Nairobi.")
    struct = next(a for a in ws["actions"] if a["requirement_key"] == "business_structure")
    complete_manual_action(org, struct["id"], user, "structure_confirmed")
    return tick_workflow(org, ws["goal"]["id"])


class TestOutboxRelay(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org = make_org()
        self.user = make_user("owner@acme.coffee")
        make_membership(self.user, self.org, "OWNER")

    def _unpublished(self, org=None):
        return get_conn().execute(
            "SELECT COUNT(*) c FROM outbox WHERE organization_id=? AND published=0", (org or self.org,)
        ).fetchone()["c"]

    def test_advance_leaves_the_outbox_fully_drained(self):
        create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        self.assertEqual(self._unpublished(), 0)

    def test_goal_creation_alone_is_not_notification_worthy(self):
        """Nothing has moved yet — the relay must not manufacture noise."""
        create_goal(self.org, self.user, "I want to open a small coffee shop in Nairobi.")
        self.assertEqual(list_notifications(self.org, self.user), [])
        self.assertEqual(self._unpublished(), 0, "…but the rows are still drained")

    def test_events_become_notifications_for_org_members(self):
        seed_activity(self.org, self.user)
        notes = list_notifications(self.org, self.user, limit=500)
        self.assertTrue(notes)
        self.assertTrue(any(n["type"] == "APPROVAL_REQUIRED" for n in notes),
                        f"expected an approval notification, got {[n['type'] for n in notes]}")

    def test_draining_twice_does_not_duplicate_notifications(self):
        seed_activity(self.org, self.user)
        before = len(list_notifications(self.org, self.user, limit=500))
        self.assertEqual(drain_outbox(self.org), 0, "a second drain has nothing left to claim")
        drain_outbox(self.org)
        self.assertEqual(len(list_notifications(self.org, self.user, limit=500)), before)

    def test_relay_never_crosses_a_tenant_boundary(self):
        other_org = make_org("Other Org")
        other_user = make_user("other@other.com")
        make_membership(other_user, other_org, "OWNER")

        seed_activity(self.org, self.user)
        self.assertEqual(list_notifications(other_org, other_user), [])
        self.assertTrue(list_notifications(self.org, self.user, limit=500))

    def test_undrained_rows_survive_until_they_are_delivered(self):
        """At-least-once: a row stays claimable until its side effect is written."""
        seed_activity(self.org, self.user)
        get_conn().execute("UPDATE outbox SET published=0 WHERE organization_id=?", (self.org,))
        get_conn().commit()
        pending = self._unpublished()
        self.assertGreater(pending, 0)
        self.assertEqual(drain_outbox(self.org), pending)
        self.assertEqual(self._unpublished(), 0)

    def test_verification_and_completion_reach_the_user(self):
        seed_activity(self.org, self.user)
        types = {n["type"] for n in list_notifications(self.org, self.user, limit=500)}
        self.assertIn("UNBLOCKED", types)
        self.assertIn("APPROVAL_REQUIRED", types)


class TestNotificationReads(unittest.TestCase):
    def setUp(self):
        fresh_db()
        self.org = make_org()
        self.user = make_user("owner@acme.coffee")
        make_membership(self.user, self.org, "OWNER")
        seed_activity(self.org, self.user)

    def test_mark_one_read(self):
        note = list_notifications(self.org, self.user)[0]
        self.assertEqual(note["read"], 0)
        mark_notification_read(self.org, self.user, note["id"])
        updated = next(n for n in list_notifications(self.org, self.user, limit=500) if n["id"] == note["id"])
        self.assertEqual(updated["read"], 1)

    def test_cannot_mark_another_tenants_notification_read(self):
        other_org = make_org("Other Org")
        other_user = make_user("other@other.com")
        make_membership(other_user, other_org, "OWNER")
        note = list_notifications(self.org, self.user)[0]
        # Same notification id, different tenant — must not resolve.
        with self.assertRaises(NotFoundError):
            mark_notification_read(other_org, other_user, note["id"])

    def test_mark_all_read_then_none_unread(self):
        self.assertTrue(list_notifications(self.org, self.user, unread_only=True))
        mark_all_read(self.org, self.user)
        self.assertEqual(list_notifications(self.org, self.user, unread_only=True), [])


if __name__ == "__main__":
    unittest.main()
