"""goal_service.py — orchestrates goal creation end-to-end (section 80 scenario)."""
from models import new_id, now, evidence_kind
from db import execute, get_conn, scoped, scoped_one
from ai_gateway import interpret_goal
from requirements_engine import discover_requirements
from workflow import create_run, advance
from security import get_membership, assert_same_org, audit, require_write, NotFoundError

MAX_GOAL_TEXT = 2000


def create_goal(organization_id: str, user_id: str, raw_text: str) -> dict:
    get_membership(user_id, organization_id)  # raises TenantAccessError if not a member
    require_write(user_id, organization_id)   # VIEWER may read a workspace, never start one

    raw_text = (raw_text or "").strip()
    if not raw_text:
        raise ValueError("goal text is required")
    if len(raw_text) > MAX_GOAL_TEXT:
        raise ValueError(f"goal text is too long (max {MAX_GOAL_TEXT} characters)")

    interpretation = interpret_goal(organization_id, raw_text)

    goal_id = new_id("goal")
    execute(
        """INSERT INTO goals (id, organization_id, created_by, original_text, current_version, status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (goal_id, organization_id, user_id, raw_text, 1, "ACTIVE", now(), now()),
    )
    execute(
        """INSERT INTO goal_versions
           (id, goal_id, organization_id, version, goal_type, desired_outcome, business_type, country, city,
            constraints_json, ai_model, ai_model_version, ai_confidence, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (new_id("gv"), goal_id, organization_id, 1, interpretation["goal_type"], interpretation["desired_outcome"],
         interpretation["business_type"], interpretation["country"], interpretation["city"], "{}",
         "unlock-mock-model", "mock-1.0", interpretation["confidence"], now()),
    )

    conn = get_conn()
    discover_requirements(conn, organization_id, goal_id, 1, interpretation["country"], interpretation["city"],
                           interpretation["goal_type"], interpretation["business_type"])

    run_id = create_run(organization_id, goal_id)
    advance(organization_id, goal_id, run_id)

    audit(organization_id, user_id, "create_goal", goal_id, reason=raw_text[:200], result="ok")

    return get_goal_workspace(organization_id, goal_id)


def get_goal_workspace(organization_id: str, goal_id: str) -> dict:
    # scoped_one() below filters by organization_id in SQL, so a goal_id
    # belonging to a different org simply doesn't match -> "not found",
    # never leaked. app.py's before_request layer additionally requires a
    # resolvable X-User-Id/X-Org-Id pair before any route runs.
    goal_row = scoped_one("goals", organization_id, "id = ?", (goal_id,))
    if not goal_row:
        raise NotFoundError("goal not found")
    assert_same_org(goal_row["organization_id"], organization_id, "goal")

    reqs = scoped("requirements", organization_id, "goal_id = ?", (goal_id,))
    actions = scoped("actions", organization_id, "goal_id = ?", (goal_id,))
    deps = scoped("dependencies", organization_id, "requirement_id IN (SELECT id FROM requirements WHERE goal_id=?)", (goal_id,))
    docs = scoped("documents", organization_id, "goal_id = ?", (goal_id,))

    total = len(reqs)
    satisfied = sum(1 for r in reqs if r["status"] == "SATISFIED")
    progress = round((satisfied / total) * 100) if total else 0

    def bucket(a):
        if a["state"] == "VERIFIED":
            return "satisfied"
        if a["action_type"] == "PREPARE" and a["state"] in ("READY", "IN_PROGRESS", "DISCOVERED"):
            return "auto"
        if a["action_type"] == "REQUEST":
            return "input"
        if a["risk_level"] in ("HIGH", "CRITICAL"):
            return "external"
        return "auto"

    counts = {"satisfied": 0, "auto": 0, "input": 0, "external": 0}
    for a in actions:
        counts[bucket(a)] += 1

    req_by_id = {r["id"]: r for r in reqs}
    blocked_by = {}
    for d in deps:
        blocker = req_by_id.get(d["depends_on_requirement_id"])
        if blocker and blocker["status"] != "SATISFIED":
            blocked_by.setdefault(d["requirement_id"], []).append(blocker["label"])

    enriched_actions = []
    for a in actions:
        a = dict(a)
        # Section 13, surfaced in the payload rather than left for the UI to
        # guess: an externally-confirmed fact and a human's say-so are not
        # the same claim and must never render identically.
        a["evidence_kind"] = evidence_kind(a["verification_evidence"])
        a["blocked_by"] = blocked_by.get(a["requirement_id"], [])
        req = req_by_id.get(a["requirement_id"])
        a["requirement_key"] = req["key"] if req else None
        a["requirement_label"] = req["label"] if req else None
        a["source"] = req["source"] if req else None
        a["source_type"] = req["source_type"] if req else None
        a["confidence"] = req["confidence"] if req else None
        enriched_actions.append(a)

    run = get_conn().execute(
        "SELECT * FROM workflow_runs WHERE organization_id=? AND goal_id=? ORDER BY created_at DESC LIMIT 1",
        (organization_id, goal_id),
    ).fetchone()

    return {
        "goal": dict(goal_row),
        "progress_pct": progress,
        "requirements": [dict(r) for r in reqs],
        "dependencies": [dict(d) for d in deps],
        "actions": enriched_actions,
        "documents": [dict(d) for d in docs],
        "status_counts": counts,
        "workflow_run": dict(run) if run else None,
        "is_terminal": goal_row["status"] in ("COMPLETED", "CANCELLED"),
    }


def list_goals(organization_id: str) -> list:
    """Every goal this org has ever started, newest first, with progress."""
    rows = get_conn().execute(
        """SELECT g.*,
                  (SELECT COUNT(*) FROM requirements r
                    WHERE r.goal_id = g.id AND r.organization_id = g.organization_id) AS req_total,
                  (SELECT COUNT(*) FROM requirements r
                    WHERE r.goal_id = g.id AND r.organization_id = g.organization_id
                      AND r.status = 'SATISFIED') AS req_done
             FROM goals g
            WHERE g.organization_id = ?
            ORDER BY g.created_at DESC""",
        (organization_id,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["progress_pct"] = round((d["req_done"] / d["req_total"]) * 100) if d["req_total"] else 0
        out.append(d)
    return out


def stop_goal(organization_id: str, user_id: str, goal_id: str) -> dict:
    """
    Section 16 — emergency stop. Cancels every action still in flight, the
    workflow run, and the goal itself, so the next advance() tick has nothing
    to pick back up. A stop the engine can undo is not a stop.
    """
    require_write(user_id, organization_id)
    goal_row = scoped_one("goals", organization_id, "id = ?", (goal_id,))
    if not goal_row:
        raise NotFoundError("goal not found")

    conn = get_conn()
    # Everything still in play gets cancelled, including BLOCKED work — a
    # stopped goal has no pending steps, only a history. SUBMITTED is
    # deliberately excluded: it has already been filed with an external
    # system and cannot be unsent by us saying so.
    conn.execute(
        "UPDATE actions SET state='CANCELLED', updated_at=? WHERE organization_id=? AND goal_id=? AND state IN "
        "('DISCOVERED','READY','WAITING','IN_PROGRESS','NEEDS_APPROVAL','BLOCKED')",
        (now(), organization_id, goal_id),
    )
    conn.execute(
        "UPDATE workflow_runs SET status='CANCELLED', updated_at=? WHERE organization_id=? AND goal_id=?",
        (now(), organization_id, goal_id),
    )
    conn.execute(
        "UPDATE goals SET status='CANCELLED', updated_at=? WHERE organization_id=? AND id=? AND status='ACTIVE'",
        (now(), organization_id, goal_id),
    )
    conn.commit()
    audit(organization_id, user_id, "stop_all_actions", goal_id, result="cancelled")
    return get_goal_workspace(organization_id, goal_id)


def tick_workflow(organization_id: str, goal_id: str, force_timeout_on: str = None):
    conn = get_conn()
    run = conn.execute(
        "SELECT * FROM workflow_runs WHERE organization_id=? AND goal_id=? ORDER BY created_at DESC LIMIT 1",
        (organization_id, goal_id),
    ).fetchone()
    if not run:
        raise NotFoundError("no workflow run for this goal")
    advance(organization_id, goal_id, run["id"], force_timeout_on=force_timeout_on)
    return get_goal_workspace(organization_id, goal_id)
