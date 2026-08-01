"""
app.py — UNLOCK API.

Auth model for this build: a simple `X-User-Id` / `X-Org-Id` header pair
resolved against the memberships table (section 17/18/19 call for real
OAuth/SSO in production; that requires a real identity provider, which this
sandbox can't reach over the network — the RBAC + tenant isolation
enforcement underneath is real and is what's actually tested).
"""
import time
import os
from flask import Flask, request, jsonify, g, send_from_directory
from werkzeug.exceptions import HTTPException
from collections import defaultdict, deque

from db import init_db, get_conn, close_conn, TenantIsolationError
from security import (TenantAccessError, AuthorizationError, NotFoundError,
                      wrap_untrusted_content, audit, require_write)
from goal_service import create_goal, get_goal_workspace, tick_workflow, list_goals, stop_goal
from ai_gateway import classify_document, SchemaValidationError
from models import new_id, now
from db import execute, scoped_one
from relay import list_notifications, mark_notification_read, mark_all_read

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app = Flask(__name__, static_folder=STATIC_DIR)

# Schema creation has to happen at import time, not under `__main__`. A WSGI
# server (gunicorn, uwsgi) imports this module rather than executing it, so a
# `__main__`-only init leaves every worker talking to a database with no
# tables — the deploy looks healthy and every request fails. init_db is
# idempotent (CREATE TABLE IF NOT EXISTS), so running it per worker is safe.
init_db(fresh=False)

MAX_DOCUMENT_CHARS = 100_000


@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.post("/demo/bootstrap")
def demo_bootstrap():
    """
    DEMO-ONLY identity bootstrap. There is no real IdP wired into this
    sandbox build (section 17/103 — real auth needs a network-reachable
    OAuth provider). This endpoint exists purely so the frontend has a
    valid X-User-Id/X-Org-Id pair to call the real, fully-enforced
    tenant/RBAC layer with. It must NOT ship to production as-is.
    """
    if not DEMO_BOOTSTRAP_ENABLED:
        return jsonify({"error": "demo bootstrap is disabled"}), 404
    body = request.get_json(silent=True) or {}
    org_name = body.get("org_name", "Demo Organization")
    email = body.get("email", f"founder+{new_id('demo')}@example.com")
    role = body.get("role", "OWNER")
    if role not in ("OWNER", "ADMIN", "MEMBER", "VIEWER", "OPERATOR"):
        return jsonify({"error": "invalid role"}), 400
    org_id = new_id("org")
    user_id = new_id("usr")
    execute("INSERT INTO organizations (id, name, created_at) VALUES (?,?,?)", (org_id, org_name, now()))
    execute("INSERT INTO users (id, email, created_at) VALUES (?,?,?)", (user_id, email, now()))
    execute(
        "INSERT INTO memberships (id, user_id, organization_id, role, created_at) VALUES (?,?,?,?,?)",
        (new_id("mem"), user_id, org_id, role, now()),
    )
    return jsonify({"organization_id": org_id, "user_id": user_id, "role": role,
                    "organization_name": org_name, "email": email}), 201


@app.post("/demo/join")
def demo_join():
    """
    DEMO-ONLY: adds a second identity with a different role to an existing
    org, so the UI can demonstrate that VIEWER really is read-only against
    the same data rather than asserting it in a tooltip. Same caveat as
    /demo/bootstrap — this is not a production invitation flow.
    """
    if not DEMO_BOOTSTRAP_ENABLED:
        return jsonify({"error": "demo bootstrap is disabled"}), 404
    body = request.get_json(silent=True) or {}
    org_id = body.get("organization_id")
    role = body.get("role", "VIEWER")
    if role not in ("OWNER", "ADMIN", "MEMBER", "VIEWER", "OPERATOR"):
        return jsonify({"error": "invalid role"}), 400
    org = get_conn().execute("SELECT * FROM organizations WHERE id=?", (org_id,)).fetchone()
    if not org:
        return jsonify({"error": "organization not found"}), 404
    user_id = new_id("usr")
    email = body.get("email", f"{role.lower()}+{new_id('demo')}@example.com")
    execute("INSERT INTO users (id, email, created_at) VALUES (?,?,?)", (user_id, email, now()))
    execute(
        "INSERT INTO memberships (id, user_id, organization_id, role, created_at) VALUES (?,?,?,?,?)",
        (new_id("mem"), user_id, org_id, role, now()),
    )
    return jsonify({"organization_id": org_id, "user_id": user_id, "role": role,
                    "organization_name": org["name"], "email": email}), 201


# ---- naive per-user rate limiting (section 44) -----------------------
_rate_buckets = defaultdict(lambda: deque())
RATE_LIMIT_WINDOW_S = 60
RATE_LIMIT_MAX = 240
_MAX_TRACKED_BUCKETS = 10_000

DEMO_BOOTSTRAP_ENABLED = os.environ.get("UNLOCK_DEMO_BOOTSTRAP", "1") == "1"

PUBLIC_PREFIXES = ("/health", "/static")
PUBLIC_PATHS = ("/", "/demo/bootstrap", "/demo/join", "/favicon.ico")


def rate_limited(key: str) -> bool:
    now_t = time.time()
    bucket = _rate_buckets[key]
    while bucket and now_t - bucket[0] > RATE_LIMIT_WINDOW_S:
        bucket.popleft()
    if len(bucket) >= RATE_LIMIT_MAX:
        return True
    bucket.append(now_t)
    # Keep the bucket map from growing without bound in a long-lived process:
    # drop the entries that have fully aged out.
    if len(_rate_buckets) > _MAX_TRACKED_BUCKETS:
        for k in [k for k, b in _rate_buckets.items() if not b or now_t - b[-1] > RATE_LIMIT_WINDOW_S]:
            del _rate_buckets[k]
    return False


@app.before_request
def _auth_and_rate_limit():
    if request.path in PUBLIC_PATHS or request.path.startswith(PUBLIC_PREFIXES):
        return
    user_id = request.headers.get("X-User-Id")
    org_id = request.headers.get("X-Org-Id")
    if not user_id or not org_id:
        return jsonify({"error": "missing X-User-Id / X-Org-Id"}), 401
    if rate_limited(f"{org_id}:{user_id}"):
        return jsonify({"error": "rate limit exceeded"}), 429
    # Resolve the pair against memberships once, here, so no route can
    # accidentally run with an org id the caller isn't actually a member of.
    membership = scoped_one("memberships", org_id, "user_id = ?", (user_id,))
    if not membership:
        return jsonify({"error": "not a member of this organization"}), 403
    g.user_id = user_id
    g.org_id = org_id
    g.role = membership["role"]


@app.teardown_appcontext
def _release_conn(exc):
    # Each request runs on its own thread; release its SQLite handle rather
    # than leaving one cached per thread for the life of the process.
    close_conn(exc)


@app.after_request
def _no_store(resp):
    # API responses are per-tenant; never let a shared cache hold them.
    if request.path not in PUBLIC_PATHS:
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


@app.errorhandler(TenantAccessError)
def _tenant_error(e):
    return jsonify({"error": str(e)}), 403


@app.errorhandler(AuthorizationError)
def _authz_error(e):
    return jsonify({"error": str(e)}), 403


@app.errorhandler(TenantIsolationError)
def _tenant_isolation_error(e):
    # A query tried to run without an organization scope. That's a bug, not a
    # user error — refuse rather than serve cross-tenant data.
    return jsonify({"error": "request could not be scoped to an organization"}), 403


@app.errorhandler(SchemaValidationError)
def _schema_error(e):
    # The AI gateway returned something that didn't validate. It is never let
    # into workflow state; the request fails loudly instead.
    return jsonify({"error": f"model output failed schema validation: {e}"}), 502


@app.errorhandler(NotFoundError)
def _not_found_error(e):
    # Registered ahead of the ValueError handler it subclasses: another
    # tenant's ID and a nonexistent ID both land here, indistinguishably.
    return jsonify({"error": str(e)}), 404


@app.errorhandler(ValueError)
def _value_error(e):
    return jsonify({"error": str(e)}), 400


@app.errorhandler(HTTPException)
def _http_error(e):
    """Keep Flask's own aborts (404/405/413/…) as JSON with their real status,
    instead of letting the catch-all below flatten them into a 500."""
    return jsonify({"error": e.description}), e.code


@app.errorhandler(Exception)
def _unhandled(e):
    # Log the detail server-side; return a generic message so an internal
    # failure can't leak schema or path information to a caller.
    app.logger.exception("unhandled error on %s %s", request.method, request.path)
    return jsonify({"error": "internal server error"}), 500


@app.get("/health/liveness")
def liveness():
    return jsonify({"status": "ok"})


@app.get("/health/readiness")
def readiness():
    try:
        get_conn().execute("SELECT 1")
        db_ok = True
    except Exception:
        db_ok = False
    return jsonify({"status": "ok" if db_ok else "degraded", "db": db_ok}), (200 if db_ok else 503)


@app.get("/me")
def me():
    """Who the caller is and what they're allowed to do — the UI uses this to
    render a read-only workspace for VIEWERs instead of buttons that 403."""
    from models import Role, WRITE_ROLES
    org = get_conn().execute("SELECT * FROM organizations WHERE id=?", (g.org_id,)).fetchone()
    return jsonify({
        "user_id": g.user_id,
        "organization_id": g.org_id,
        "organization_name": org["name"] if org else None,
        "role": g.role,
        "can_write": Role(g.role) in WRITE_ROLES,
    })


@app.get("/goals")
def get_goals():
    return jsonify(list_goals(g.org_id))


@app.post("/goals")
def post_goal():
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"error": "text is required"}), 400
    result = create_goal(g.org_id, g.user_id, text)
    return jsonify(result), 201


@app.get("/goals/<goal_id>")
def get_goal(goal_id):
    return jsonify(get_goal_workspace(g.org_id, goal_id))


@app.post("/goals/<goal_id>/advance")
def advance_goal(goal_id):
    body = request.get_json(silent=True) or {}
    require_write(g.user_id, g.org_id)
    result = tick_workflow(g.org_id, goal_id, force_timeout_on=body.get("force_timeout_on"))
    return jsonify(result)


def _signal(goal_id):
    """
    An approval / attestation / retry is a *signal* into a running workflow,
    so the run reacts to it immediately rather than waiting for someone to
    press a button again. tick_workflow() is the same re-entrant advance()
    used everywhere else, and it no-ops on a stopped or completed run.
    """
    return jsonify(tick_workflow(g.org_id, goal_id))


@app.post("/goals/<goal_id>/actions/<action_id>/approve")
def approve(goal_id, action_id):
    from workflow import approve_action
    approve_action(g.org_id, action_id, g.user_id)
    return _signal(goal_id)


@app.post("/goals/<goal_id>/actions/<action_id>/complete")
def complete_manual(goal_id, action_id):
    """User attestation for PREPARE/REQUEST actions (no external API to poll)."""
    from workflow import complete_manual_action
    body = request.get_json(silent=True) or {}
    evidence = (body.get("evidence") or "user_confirmed").strip()[:500]
    complete_manual_action(g.org_id, action_id, g.user_id, evidence)
    return _signal(goal_id)


@app.post("/goals/<goal_id>/actions/<action_id>/retry")
def retry(goal_id, action_id):
    """Requeue a FAILED action. The original idempotency key is preserved, so
    a retry can never file a second registration."""
    from workflow import retry_action
    retry_action(g.org_id, action_id, g.user_id)
    return _signal(goal_id)


@app.post("/goals/<goal_id>/documents")
def upload_document(goal_id):
    """
    Section 27/83: the uploaded text is treated as UNTRUSTED CONTENT the
    whole way through. It can influence document classification fields; it
    can never redefine the goal, escalate permissions, or trigger a tool.
    """
    require_write(g.user_id, g.org_id)
    body = request.get_json(silent=True) or {}
    filename = (body.get("filename") or "upload.txt").strip()[:255]
    raw_text = body.get("text") or ""
    if not isinstance(raw_text, str):
        return jsonify({"error": "text must be a string"}), 400
    if len(raw_text) > MAX_DOCUMENT_CHARS:
        return jsonify({"error": f"document too large (max {MAX_DOCUMENT_CHARS} characters)"}), 413

    # Never attach a document to a goal the caller's org doesn't own. The FK
    # alone won't catch this: another tenant's goal_id is a perfectly valid
    # foreign key.
    goal_row = scoped_one("goals", g.org_id, "id = ?", (goal_id,))
    if not goal_row:
        raise NotFoundError("goal not found")

    doc_id = new_id("doc")
    execute(
        "INSERT INTO documents (id, goal_id, organization_id, filename, status, created_at) VALUES (?,?,?,?,?,?)",
        (doc_id, goal_id, g.org_id, filename, "UPLOADED", now()),
    )

    envelope = wrap_untrusted_content(source_label=f"upload:{filename}", text=raw_text)
    classification = classify_document(g.org_id, envelope)

    status = "FLAGGED_UNSAFE" if envelope["prompt_injection_suspected"] else "CLASSIFIED"
    execute("UPDATE documents SET status=?, doc_type=? WHERE id=?", (status, classification["doc_type"], doc_id))
    execute(
        "INSERT INTO document_extractions (id, document_id, organization_id, fields_json, confirmed_by_user, created_at) VALUES (?,?,?,?,?,?)",
        (new_id("ext"), doc_id, g.org_id, str(classification["fields"]), 0, now()),
    )

    audit(g.org_id, g.user_id, "upload_document", doc_id,
          reason="prompt_injection_suspected" if envelope["prompt_injection_suspected"] else None,
          result=status)

    return jsonify({
        "document_id": doc_id,
        "doc_type": classification["doc_type"],
        "fields": classification["fields"],
        "confidence": classification["confidence"],
        "prompt_injection_suspected": envelope["prompt_injection_suspected"],
        "status": status,
    }), 201


@app.post("/goals/<goal_id>/stop")
def stop_all(goal_id):
    """Section 16 — emergency stop. Propagates to the workflow, not just the UI."""
    return jsonify(stop_goal(g.org_id, g.user_id, goal_id))


@app.get("/notifications")
def get_notifications():
    unread_only = request.args.get("unread") == "1"
    return jsonify(list_notifications(g.org_id, g.user_id, unread_only=unread_only))


@app.post("/notifications/<notification_id>/read")
def read_notification(notification_id):
    mark_notification_read(g.org_id, g.user_id, notification_id)
    return jsonify({"ok": True})


@app.post("/notifications/read-all")
def read_all_notifications():
    return jsonify({"marked": mark_all_read(g.org_id, g.user_id)})


# ---- Compliance calendar --------------------------------------------------
# The goal engine gets a business legal; these routes keep it legal.

@app.get("/profile")
def get_business_profile():
    from obligations import profile_or_default
    return jsonify(profile_or_default(g.org_id))


@app.post("/profile")
def post_business_profile():
    from obligations import save_profile
    body = request.get_json(silent=True) or {}
    return jsonify(save_profile(g.org_id, g.user_id, body))


@app.get("/obligations")
def get_obligations():
    from obligations import list_obligations, generate_schedule
    generate_schedule(g.org_id)          # cheap, idempotent, keeps the horizon full
    try:
        horizon = min(max(int(request.args.get("horizon_days", 180)), 1), 730)
    except ValueError:
        raise ValueError("horizon_days must be a number")
    include_filed = request.args.get("include_filed", "1") == "1"
    return jsonify(list_obligations(g.org_id, horizon_days=horizon, include_filed=include_filed))


@app.get("/obligations/summary")
def get_obligations_summary():
    from obligations import exposure_summary, generate_schedule
    generate_schedule(g.org_id)
    try:
        within = min(max(int(request.args.get("within_days", 30)), 1), 365)
    except ValueError:
        raise ValueError("within_days must be a number")
    return jsonify(exposure_summary(g.org_id, within_days=within))


@app.post("/obligations/<instance_id>/file")
def file_obligation(instance_id):
    """Records a filing as a user attestation — we have no iTax integration,
    so this is a claim we are storing, not a confirmation we obtained."""
    from obligations import mark_filed
    body = request.get_json(silent=True) or {}
    return jsonify(mark_filed(g.org_id, g.user_id, instance_id,
                              evidence=(body.get("evidence") or "filed").strip()[:500],
                              external_reference=(body.get("external_reference") or None)))


@app.post("/obligations/<instance_id>/reopen")
def reopen_obligation(instance_id):
    from obligations import reopen
    return jsonify(reopen(g.org_id, g.user_id, instance_id))


@app.get("/coverage")
def get_coverage():
    """What we cover for this business and what we deliberately don't —
    surfaced in the product rather than buried in a footer."""
    from obligations import coverage_report
    return jsonify(coverage_report(g.org_id))


@app.get("/audit")
def get_audit():
    from security import require_role
    from models import Role
    require_role(g.user_id, g.org_id, {Role.OWNER, Role.ADMIN, Role.OPERATOR})
    rows = get_conn().execute(
        "SELECT * FROM audit_events WHERE organization_id=? ORDER BY created_at DESC, id DESC LIMIT 200", (g.org_id,)
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/goals/<goal_id>/events")
def get_workflow_events(goal_id):
    """The durable event log for this goal's run — the thing that makes the
    workflow replayable. Handy for demos, and the honest answer to 'how do
    you know it resumed rather than restarted?'"""
    goal_row = scoped_one("goals", g.org_id, "id = ?", (goal_id,))
    if not goal_row:
        raise NotFoundError("goal not found")
    rows = get_conn().execute(
        """SELECT e.* FROM workflow_events e
             JOIN workflow_runs w ON e.workflow_run_id = w.id
            WHERE e.organization_id=? AND w.goal_id=?
            ORDER BY e.seq ASC""",
        (g.org_id, goal_id),
    ).fetchall()
    return jsonify([dict(r) for r in rows])


if __name__ == "__main__":
    # init_db already ran at import time above.
    # Support both UNLOCK_* and standard PORT/HOST variables for production deployment
    host = os.environ.get("UNLOCK_HOST", os.environ.get("HOST", "127.0.0.1"))
    port_str = os.environ.get("UNLOCK_PORT", os.environ.get("PORT", "8000"))
    port = int(port_str)
    print(f"UNLOCK API on http://{host}:{port}  (db: {os.environ.get('UNLOCK_DB_PATH', 'backend/unlock.db')})")
    app.run(host=host, port=port, debug=False)
