"""
workflow.py — durable workflow engine.

PRODUCTION NOTE: the spec calls for Temporal (or an equivalent durable-
execution system) for retries/timers/signals/pause-resume. This sandbox has
no network egress and can't run a Temporal server, so this module
implements the same *guarantee* — durability across restarts — using an
event-sourced design entirely inside SQLite:

  - Every workflow_run's only source of truth is workflow_events + the
    entity tables (goals/requirements/actions). There is NO in-memory
    workflow state anywhere.
  - `advance()` can be called at any time, by any process, any number of
    times. It re-derives "what's next" purely from what's in the database.
  - This is what test_workflow_durability.py proves: we call advance(),
    throw away the Python process's entire in-memory state (simulating a
    crash/restart), reconnect, and call advance() again — the workflow
    picks up exactly where it left off because nothing lived in memory.

Migrating this to Temporal later means moving `advance()`'s step logic into
Temporal activities/workflow code — the domain logic doesn't change, only
who's responsible for durability.
"""
from models import new_id, now, ActionState, ActionType, RiskLevel
from db import execute, get_conn
from requirements_engine import discover_requirements, is_requirement_blocked
from integrations.mock_adapters import MockBRS, MockBank, MockCountyPermit, adapter_for_reference
from security import NotFoundError

_brs = MockBRS()
_bank = MockBank()
_permit = MockCountyPermit()

# A run in one of these statuses is finished. advance() must not resurrect it —
# an emergency stop that the next tick quietly undoes is not a stop.
TERMINAL_RUN_STATUSES = ("CANCELLED", "COMPLETED")


def _emit(organization_id: str, workflow_run_id: str, event_type: str, payload: dict):
    conn = get_conn()
    seq_row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM workflow_events WHERE workflow_run_id=?",
        (workflow_run_id,),
    ).fetchone()
    seq = seq_row["n"]
    import json
    execute(
        """INSERT INTO workflow_events (id, workflow_run_id, organization_id, seq, event_type, payload_json, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (new_id("evt"), workflow_run_id, organization_id, seq, event_type, json.dumps(payload), now()),
    )
    # Outbox: guarantees DB state and emitted events never drift (section 30)
    execute(
        "INSERT INTO outbox (id, organization_id, event_type, payload_json, published, created_at) VALUES (?,?,?,?,?,?)",
        (new_id("obx"), organization_id, event_type, json.dumps(payload), 0, now()),
    )


def create_run(organization_id: str, goal_id: str) -> str:
    run_id = new_id("wf")
    execute(
        "INSERT INTO workflow_runs (id, goal_id, organization_id, status, cursor, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (run_id, goal_id, organization_id, "RUNNING", 0, now(), now()),
    )
    _emit(organization_id, run_id, "GOAL_CREATED", {"goal_id": goal_id})
    return run_id


# ---- action-type -> risk level (deterministic policy, not model output) ----
ACTION_RISK = {
    "registration": ("EXECUTE", RiskLevel.HIGH),
    "tax": ("EXECUTE", RiskLevel.HIGH),
    "banking": ("EXECUTE", RiskLevel.CRITICAL),
    "licensing": ("EXECUTE", RiskLevel.HIGH),
    "inspection": ("REQUEST", RiskLevel.LOW),
    "county_food": ("PREPARE", RiskLevel.MEDIUM),
    "premises": ("REQUEST", RiskLevel.LOW),
    "business_structure": ("PREPARE", RiskLevel.MEDIUM),
    "nssf": ("EXECUTE", RiskLevel.MEDIUM),
    "shif": ("EXECUTE", RiskLevel.MEDIUM),
    "contract": ("PREPARE", RiskLevel.MEDIUM),
    "paye": ("EXECUTE", RiskLevel.HIGH),
    "payroll": ("PREPARE", RiskLevel.MEDIUM),
    "entity": ("REQUEST", RiskLevel.HIGH),
    "eac_rules": ("PREPARE", RiskLevel.LOW),
    "brela": ("EXECUTE", RiskLevel.HIGH),
    "tra": ("EXECUTE", RiskLevel.HIGH),
    "crossborder_bank": ("EXECUTE", RiskLevel.CRITICAL),
}


def plan_actions(organization_id: str, goal_id: str, workflow_run_id: str):
    """
    Creates one Action per requirement that doesn't already have one, sets
    state to BLOCKED or READY based on the dependency graph (never a flat
    checklist — section 9), and emits ACTION_READY / DEPENDENCY events.
    """
    conn = get_conn()
    reqs = conn.execute(
        "SELECT * FROM requirements WHERE organization_id=? AND goal_id=?",
        (organization_id, goal_id),
    ).fetchall()
    created_or_updated = []
    for req in reqs:
        existing = conn.execute(
            "SELECT * FROM actions WHERE organization_id=? AND requirement_id=?",
            (organization_id, req["id"]),
        ).fetchone()
        blocked = is_requirement_blocked(conn, organization_id, req["id"])
        action_type, risk = ACTION_RISK.get(req["key"], ("PREPARE", RiskLevel.MEDIUM))
        needs_verification = req["status"] == "NEEDS_VERIFICATION"

        if existing:
            new_state = existing["state"]
            if not blocked and existing["state"] == "BLOCKED":
                # Respect the approval gate on unblock — never let a
                # dependency clearing skip a HIGH/CRITICAL action straight
                # to READY (that would bypass required human authorization).
                new_state = "NEEDS_APPROVAL" if existing["requires_approval"] else "READY"
                _emit(organization_id, workflow_run_id, "DEPENDENCY_UNBLOCKED",
                      {"action_id": existing["id"], "title": existing["title"]})
                if new_state == "NEEDS_APPROVAL":
                    _emit(organization_id, workflow_run_id, "ACTION_NEEDS_APPROVAL",
                          {"action_id": existing["id"], "title": existing["title"]})
            elif blocked and existing["state"] in ("DISCOVERED", "READY", "NEEDS_APPROVAL"):
                new_state = "BLOCKED"
            if new_state != existing["state"]:
                execute("UPDATE actions SET state=?, updated_at=? WHERE id=?", (new_state, now(), existing["id"]))
            created_or_updated.append(existing["id"])
            continue

        state = "BLOCKED" if blocked else ("NEEDS_APPROVAL" if risk in (RiskLevel.HIGH, RiskLevel.CRITICAL) else "READY")
        requires_approval = 1 if risk in (RiskLevel.HIGH, RiskLevel.CRITICAL) else 0
        action_id = new_id("act")
        title = f"{action_type.title()}: {req['label']}"
        desc = (f"Confidence {req['confidence']:.0%} from {req['source']}."
                + (" Needs verification before UNLOCK proceeds." if needs_verification else ""))
        execute(
            """INSERT INTO actions
               (id, goal_id, organization_id, requirement_id, action_type, risk_level, title, description,
                state, requires_approval, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (action_id, goal_id, organization_id, req["id"], action_type, risk.value, title, desc,
             state, requires_approval, now(), now()),
        )
        event = {"READY": "ACTION_READY", "NEEDS_APPROVAL": "ACTION_NEEDS_APPROVAL"}.get(state, "ACTION_DISCOVERED")
        _emit(organization_id, workflow_run_id, event,
              {"action_id": action_id, "requirement_key": req["key"], "title": title})
        created_or_updated.append(action_id)
    return created_or_updated


def approve_action(organization_id: str, action_id: str, approved_by: str):
    from security import require_can_approve, assert_same_org
    conn = get_conn()
    action = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
    if not action:
        raise NotFoundError("action not found")
    assert_same_org(action["organization_id"], organization_id, "action")
    if not action["requires_approval"]:
        raise ValueError("this action does not require approval")
    if action["state"] != "NEEDS_APPROVAL":
        raise ValueError(f"action is not awaiting approval (state={action['state']})")
    require_can_approve(approved_by, organization_id, action["risk_level"])
    execute(
        "UPDATE actions SET state='READY', approved_by=?, approved_at=?, updated_at=? WHERE id=?",
        (approved_by, now(), now(), action_id),
    )
    from security import audit
    audit(organization_id, approved_by, "approve_action", action_id,
          reason="high-risk action approval", authorization="role_check_passed", result="approved")


def execute_action(organization_id: str, action_id: str, force_timeout: bool = False,
                   workflow_run_id: str = None):
    """
    Runs the appropriate mock adapter behind an idempotency key. Never marks
    VERIFIED here — only SUBMITTED/ACCEPTED/FAILED. Verification is a
    separate, later step (section 12/13 golden rule).
    """
    conn = get_conn()
    action = conn.execute("SELECT a.*, r.key as req_key FROM actions a JOIN requirements r ON a.requirement_id=r.id WHERE a.id=?", (action_id,)).fetchone()
    if not action:
        raise NotFoundError("action not found")
    if action["state"] not in ("READY",):
        raise ValueError(f"action {action_id} not READY (state={action['state']})")

    idem_key = action["idempotency_key"] or new_id("idem")
    execute("UPDATE actions SET idempotency_key=?, state='IN_PROGRESS', updated_at=? WHERE id=?",
            (idem_key, now(), action_id))

    req_key = action["req_key"]
    try:
        if req_key == "registration":
            outcome = _brs.submit_registration(organization_id, idem_key, "coffee_shop_co", force_timeout=force_timeout)
        elif req_key == "banking":
            outcome = _bank.open_account(organization_id, idem_key, "applicant", tax_ref="KRA-VERIFIED-1")
        elif req_key == "licensing":
            outcome = _permit.submit_permit(organization_id, idem_key, tax_ref="KRA-VERIFIED-1")
        else:
            outcome = _brs.submit_registration(organization_id, idem_key, req_key)
    except TimeoutError:
        # Network timeout: DO NOT assume failure or success. Reconcile.
        recon = _brs.reconcile(organization_id, idem_key)
        if recon.status == "ACCEPTED":
            execute("UPDATE actions SET state='SUBMITTED', external_reference=?, updated_at=? WHERE id=?",
                    (recon.external_reference, now(), action_id))
            _record_attempt(organization_id, action_id, "RECONCILED", "timeout, then reconciled as already accepted")
            _emit_if(organization_id, workflow_run_id, "ACTION_SUBMITTED",
                     {"action_id": action_id, "title": action["title"], "target": req_key,
                      "external_reference": recon.external_reference, "reconciled": True})
            return {"state": "SUBMITTED", "external_reference": recon.external_reference, "reconciled": True}
        else:
            execute("UPDATE actions SET state='READY', updated_at=? WHERE id=?", (now(), action_id))
            _record_attempt(organization_id, action_id, "RETRYABLE_FAILURE", "timeout, reconciliation found no record — safe to retry")
            return {"state": "READY", "retry": True}

    if outcome.status == "REJECTED":
        execute("UPDATE actions SET state='FAILED', updated_at=? WHERE id=?", (now(), action_id))
        _record_attempt(organization_id, action_id, "NON_RETRYABLE_FAILURE", outcome.reason)
        _emit_if(organization_id, workflow_run_id, "ACTION_FAILED",
                 {"action_id": action_id, "title": action["title"], "reason": outcome.reason})
        return {"state": "FAILED", "reason": outcome.reason}

    execute("UPDATE actions SET state='SUBMITTED', external_reference=?, updated_at=? WHERE id=?",
            (outcome.external_reference, now(), action_id))
    _record_attempt(organization_id, action_id, "SUCCESS", f"submitted, ref={outcome.external_reference}")
    _emit_if(organization_id, workflow_run_id, "ACTION_SUBMITTED",
             {"action_id": action_id, "title": action["title"], "target": req_key,
              "external_reference": outcome.external_reference})
    return {"state": "SUBMITTED", "external_reference": outcome.external_reference}


def retry_action(organization_id: str, action_id: str, actor: str):
    """
    Puts a FAILED action back in the queue. The original idempotency key is
    deliberately preserved: if the first attempt did land on the external
    side after all, the ledger short-circuits the retry to the existing
    reference instead of filing a second registration.
    """
    from security import assert_same_org, require_write, audit
    require_write(actor, organization_id)
    conn = get_conn()
    action = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
    if not action:
        raise NotFoundError("action not found")
    assert_same_org(action["organization_id"], organization_id, "action")
    if action["state"] != "FAILED":
        raise ValueError(f"only FAILED actions can be retried (state={action['state']})")
    if action["requires_approval"] and not action["approved_by"]:
        raise ValueError("action must be approved before it can be retried")

    execute("UPDATE actions SET state='READY', updated_at=? WHERE id=?", (now(), action_id))
    _record_attempt(organization_id, action_id, "RETRY_REQUESTED", f"retry requested by {actor}")
    audit(organization_id, actor, "retry_action", action_id,
          reason="user-requested retry after failure", result="requeued")
    return {"state": "READY"}


def _emit_if(organization_id, workflow_run_id, event_type, payload):
    """Emit only when we're running inside a workflow run (direct unit-level
    calls to execute_action don't have one)."""
    if workflow_run_id:
        _emit(organization_id, workflow_run_id, event_type, payload)


def _record_attempt(organization_id, action_id, outcome, detail):
    conn = get_conn()
    n = conn.execute("SELECT COUNT(*) c FROM action_attempts WHERE action_id=?", (action_id,)).fetchone()["c"] + 1
    execute(
        "INSERT INTO action_attempts (id, action_id, organization_id, attempt_number, outcome, detail, created_at) VALUES (?,?,?,?,?,?,?)",
        (new_id("att"), action_id, organization_id, n, outcome, detail, now()),
    )


def verify_action(organization_id: str, action_id: str, workflow_run_id: str = None):
    """
    Separate VERIFY step — only this function is allowed to move an action
    to VERIFIED, and only after checking an external signal. This is the
    golden trust rule enforced in code, not merely in prompt language.
    """
    conn = get_conn()
    action = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
    if not action or action["state"] != "SUBMITTED":
        raise ValueError("action must be SUBMITTED before it can be verified")

    # Ask the system that actually issued the reference, not whichever
    # adapter happens to be first in the file.
    adapter = adapter_for_reference(action["external_reference"]) or _brs
    outcome = adapter.check_status(action["external_reference"])
    if outcome.status != "VERIFIED":
        # Still pending on their side. Stay SUBMITTED and poll again on the
        # next tick — an unanswered request is not a completed one.
        return {"state": action["state"], "verified": False, "pending_reason": outcome.reason}

    execute(
        "UPDATE actions SET state='VERIFIED', verification_evidence=?, verification_timestamp=?, updated_at=? WHERE id=?",
        (f"external_reference={action['external_reference']}", now(), now(), action_id),
    )
    execute("UPDATE requirements SET status='SATISFIED' WHERE id=?", (action["requirement_id"],))
    if workflow_run_id:
        _emit(organization_id, workflow_run_id, "STEP_VERIFIED",
              {"action_id": action_id, "title": action["title"]})
    return {"state": "VERIFIED", "verified": True}


def complete_manual_action(organization_id: str, action_id: str, actor: str, evidence: str):
    """
    PREPARE/REQUEST actions have no external API to poll — completion means
    the user did the thing (uploaded the document, confirmed the address,
    attended the inspection) and is asserting it here. This still moves the
    action to VERIFIED, but the evidence is an explicit user attestation
    rather than an external API response — the UI must always label this
    distinction (section 13: USER FACT vs VERIFIED shown differently, never
    conflated as equal).
    """
    conn = get_conn()
    action = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
    if not action:
        raise NotFoundError("action not found")
    from security import assert_same_org, audit, require_write
    assert_same_org(action["organization_id"], organization_id, "action")
    require_write(actor, organization_id)
    if action["action_type"] not in ("PREPARE", "REQUEST"):
        raise ValueError("complete_manual_action is only for PREPARE/REQUEST actions")
    if action["state"] not in ("READY", "IN_PROGRESS"):
        raise ValueError(f"action must be READY to complete (state={action['state']})")

    execute(
        "UPDATE actions SET state='VERIFIED', verification_evidence=?, verification_timestamp=?, updated_at=? WHERE id=?",
        (f"user_attested:{evidence}", now(), now(), action_id),
    )
    execute("UPDATE requirements SET status='SATISFIED' WHERE id=?", (action["requirement_id"],))
    audit(organization_id, actor, "complete_manual_action", action_id, reason=evidence, result="verified_by_user_attestation")


def _maybe_complete_goal(organization_id: str, goal_id: str, workflow_run_id: str) -> bool:
    """
    A goal is complete when it has requirements and every one of them is
    SATISFIED. Nothing else closes a goal — in particular the model never
    does, and neither does "the user clicked through all the steps".
    Idempotent: the transition only fires on the way out of ACTIVE.
    """
    conn = get_conn()
    counts = conn.execute(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN status='SATISFIED' THEN 1 ELSE 0 END) AS done "
        "FROM requirements WHERE organization_id=? AND goal_id=?",
        (organization_id, goal_id),
    ).fetchone()
    total, done = counts["total"], (counts["done"] or 0)
    if not total or done < total:
        return False

    goal = conn.execute(
        "SELECT status FROM goals WHERE organization_id=? AND id=?", (organization_id, goal_id)
    ).fetchone()
    if not goal or goal["status"] != "ACTIVE":
        return False

    execute("UPDATE goals SET status='COMPLETED', updated_at=? WHERE id=? AND organization_id=?",
            (now(), goal_id, organization_id))
    execute("UPDATE workflow_runs SET status='COMPLETED', updated_at=? WHERE id=? AND organization_id=?",
            (now(), workflow_run_id, organization_id))
    _emit(organization_id, workflow_run_id, "GOAL_COMPLETED",
          {"goal_id": goal_id, "requirements_satisfied": total})
    return True


def _sync_cursor(organization_id: str, workflow_run_id: str):
    """
    Parks the run's cursor on the last event it has been advanced through, so
    "how far did this run get" is answerable from the run row alone rather
    than by replaying the whole event log.
    """
    conn = get_conn()
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS n FROM workflow_events WHERE workflow_run_id=?",
        (workflow_run_id,),
    ).fetchone()["n"]
    execute("UPDATE workflow_runs SET cursor=?, updated_at=? WHERE id=? AND organization_id=?",
            (seq, now(), workflow_run_id, organization_id))


def advance(organization_id: str, goal_id: str, workflow_run_id: str, force_timeout_on: str = None):
    """
    The single re-entrant "tick" of the workflow. Safe to call repeatedly,
    from a fresh process, after any crash — everything it needs is in the DB.
    """
    conn = get_conn()
    run = conn.execute(
        "SELECT * FROM workflow_runs WHERE id=? AND organization_id=?",
        (workflow_run_id, organization_id),
    ).fetchone()
    if run and run["status"] in TERMINAL_RUN_STATUSES:
        # Stopped or finished. Draining the outbox is still safe and still
        # required (events emitted before the stop must reach their consumer),
        # but no new work is planned or executed.
        _drain(organization_id)
        return []

    plan_actions(organization_id, goal_id, workflow_run_id)
    ready = conn.execute(
        "SELECT a.*, r.key as req_key FROM actions a JOIN requirements r ON a.requirement_id = r.id "
        "WHERE a.organization_id=? AND a.goal_id=? AND a.state='READY' AND a.action_type='EXECUTE'",
        (organization_id, goal_id),
    ).fetchall()
    results = []
    for a in ready:
        force_timeout = (force_timeout_on == a["req_key"])
        results.append((a["id"], execute_action(organization_id, a["id"], force_timeout=force_timeout,
                                                workflow_run_id=workflow_run_id)))

    submitted = conn.execute(
        "SELECT id FROM actions WHERE organization_id=? AND goal_id=? AND state='SUBMITTED'",
        (organization_id, goal_id),
    ).fetchall()
    for a in submitted:
        verify_action(organization_id, a["id"], workflow_run_id)

    # Re-run planning once more so newly-satisfied requirements unblock dependents
    plan_actions(organization_id, goal_id, workflow_run_id)
    _maybe_complete_goal(organization_id, goal_id, workflow_run_id)
    _sync_cursor(organization_id, workflow_run_id)
    _drain(organization_id)
    return results


def _drain(organization_id: str):
    """Hand the outbox to the relay. Imported lazily so workflow.py stays
    importable in isolation (the durability test reloads these modules)."""
    from relay import drain_outbox
    drain_outbox(organization_id)
