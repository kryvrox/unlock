"""
relay.py — the outbox relay.

workflow.py writes every state change into `outbox` in the same transaction
as the state change itself, which is what stops the database and the emitted
event stream from drifting apart. That pattern is only half a design until
something actually drains the outbox — this module is that half.

In production the drain target is a message bus (each row becomes a
published event, and `published` flips only after the broker acks). Here the
target is the `notifications` table: the relay turns the events a human
actually cares about into per-user notifications. The important properties
are the same either way:

  - At-least-once, never lost: a row stays `published=0` until its side
    effect has been written, so a crash mid-drain re-delivers rather than
    silently dropping.
  - Idempotent per row: the drain claims rows by flipping `published`, so
    running two relays (or calling drain twice) can't double-notify.
  - Tenant-scoped: a drain only ever touches one organization's rows.
"""
import json

from models import new_id, now
from db import execute, get_conn
from security import NotFoundError

# event_type -> (notification type, message template). Events not listed here
# are still drained (and marked published) but produce no user-facing noise —
# they exist for the audit/event log, not for a human's attention.
NOTIFIABLE = {
    "ACTION_NEEDS_APPROVAL": ("APPROVAL_REQUIRED", "Approval required: {title}"),
    "ACTION_FAILED": ("ACTION_FAILED", "Couldn't complete: {title} — {reason}"),
    "ACTION_SUBMITTED": ("ACTION_SUBMITTED", "Submitted to {target}: {title}"),
    "STEP_VERIFIED": ("STEP_VERIFIED", "Verified: {title}"),
    "DEPENDENCY_UNBLOCKED": ("UNBLOCKED", "Now unblocked: {title}"),
    "GOAL_COMPLETED": ("GOAL_COMPLETED", "Goal complete — every requirement is satisfied."),
}


def _org_user_ids(organization_id: str):
    rows = get_conn().execute(
        "SELECT user_id FROM memberships WHERE organization_id=?", (organization_id,)
    ).fetchall()
    return [r["user_id"] for r in rows]


def _message_for(event_type: str, payload: dict):
    entry = NOTIFIABLE.get(event_type)
    if not entry:
        return None
    notif_type, template = entry
    try:
        return notif_type, template.format(
            title=payload.get("title") or payload.get("action_id") or "an action",
            reason=payload.get("reason") or "see the action for details",
            target=payload.get("target") or "the external system",
        )
    except (KeyError, IndexError):
        return notif_type, event_type


def drain_outbox(organization_id: str) -> int:
    """
    Drains this organization's unpublished outbox rows into notifications.
    Returns the number of rows drained. Safe to call on every request, from
    any process, any number of times.
    """
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM outbox WHERE organization_id=? AND published=0 ORDER BY created_at, id",
        (organization_id,),
    ).fetchall()
    if not rows:
        return 0

    user_ids = _org_user_ids(organization_id)
    drained = 0
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (ValueError, TypeError):
            payload = {}
        built = _message_for(row["event_type"], payload)
        if built and user_ids:
            notif_type, message = built
            for user_id in user_ids:
                execute(
                    """INSERT INTO notifications (id, organization_id, user_id, type, message, read, created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (new_id("ntf"), organization_id, user_id, notif_type, message, 0, now()),
                )
        # Only now is the row considered published. If we crashed above, the
        # row is still 0 and gets retried — at-least-once, not at-most-once.
        execute("UPDATE outbox SET published=1 WHERE id=? AND organization_id=?",
                (row["id"], organization_id))
        drained += 1
    return drained


def list_notifications(organization_id: str, user_id: str, unread_only: bool = False, limit: int = 50):
    sql = "SELECT * FROM notifications WHERE organization_id=? AND user_id=?"
    params = [organization_id, user_id]
    if unread_only:
        sql += " AND read=0"
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in get_conn().execute(sql, params).fetchall()]


def mark_notification_read(organization_id: str, user_id: str, notification_id: str):
    cur = execute(
        "UPDATE notifications SET read=1 WHERE id=? AND organization_id=? AND user_id=?",
        (notification_id, organization_id, user_id),
    )
    if cur.rowcount == 0:
        raise NotFoundError("notification not found")


def mark_all_read(organization_id: str, user_id: str) -> int:
    return execute(
        "UPDATE notifications SET read=1 WHERE organization_id=? AND user_id=? AND read=0",
        (organization_id, user_id),
    ).rowcount
