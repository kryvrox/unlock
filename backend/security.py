"""
security.py — deterministic, code-enforced security boundaries.

Per the build spec: authorization, tenant isolation, and prompt-injection
defense must live in application code, never in the model. Nothing in this
file calls an LLM, and nothing here can be overridden by model output.
"""
import re
from models import Role, RiskLevel, RISK_APPROVAL_ROLES, WRITE_ROLES
from db import scoped_one


class AuthorizationError(Exception):
    pass


class TenantAccessError(Exception):
    pass


class NotFoundError(ValueError):
    """
    Deliberately a ValueError: another tenant asking for a resource by ID
    gets the identical "not found" that a genuinely missing ID gets, so the
    response can't be used to probe whether an ID exists in someone else's
    organization.
    """


def get_membership(user_id: str, organization_id: str):
    row = scoped_one("memberships", organization_id, "user_id = ?", (user_id,))
    if not row:
        raise TenantAccessError(
            f"User {user_id} is not a member of organization {organization_id}"
        )
    return row


def require_role(user_id: str, organization_id: str, allowed_roles: set):
    membership = get_membership(user_id, organization_id)
    role = Role(membership["role"])
    if role not in allowed_roles:
        raise AuthorizationError(
            f"Role {role} is not permitted to perform this action "
            f"(requires one of {sorted(r.value for r in allowed_roles)})"
        )
    return role


def require_can_approve(user_id: str, organization_id: str, risk_level: RiskLevel):
    """Section 25/26: high/critical actions require additional authorization."""
    allowed = RISK_APPROVAL_ROLES[RiskLevel(risk_level)]
    return require_role(user_id, organization_id, allowed)


def require_write(user_id: str, organization_id: str):
    """
    Gate for anything that mutates goal state (create a goal, attest an
    action complete, upload a document, stop the workflow, retry a failure).
    VIEWER can read the whole workspace and change none of it.
    """
    return require_role(user_id, organization_id, WRITE_ROLES)


def assert_same_org(resource_org_id: str, requested_org_id: str, resource_label: str = "resource"):
    """
    IDOR / tenant-isolation guard. Call this any time an object is loaded by
    ID before returning it — never trust that "the ID was scoped when we
    fetched it" without also checking the org on the object itself.
    """
    if resource_org_id != requested_org_id:
        raise TenantAccessError(
            f"{resource_label} belongs to a different organization — access denied"
        )


# ---------------------------------------------------------------------------
# Untrusted external content handling (prompt-injection defense)
# ---------------------------------------------------------------------------

INJECTION_PATTERNS = [
    r"ignore (all|any)?\s*(previous|prior)?\s*instructions",
    r"disregard (all|any)?\s*(previous|prior)?\s*instructions",
    r"you are now",
    r"system prompt",
    r"new instructions?:",
    r"act as (an? )?admin",
    r"grant\b.{0,25}\b(access|permission|approval|admin)",
    r"send (this|the|all|my)?\s*data to",
    r"reveal (your|the) (system|secret|api key|credentials)",
]
_INJECTION_RE = re.compile("|".join(INJECTION_PATTERNS), re.IGNORECASE)


def wrap_untrusted_content(source_label: str, text: str) -> dict:
    """
    Anything from a PDF, email, website, or user-uploaded document passes
    through here before it reaches the AI gateway. It is returned as an
    inert DATA envelope — never as something that can be concatenated into
    an instruction channel. The AI gateway is only ever allowed to *read*
    the `content` field, never `execute` it as a directive.
    """
    suspicious = bool(_INJECTION_RE.search(text or ""))
    return {
        "kind": "UNTRUSTED_CONTENT",
        "source": source_label,
        "content": text,
        "prompt_injection_suspected": suspicious,
        # Authority NEVER comes from this envelope. Tool permissions and
        # goal state are only ever mutated by application code reacting to
        "authoritative": False,
    }


def audit(organization_id: str, actor: str, action: str, target: str = None,
          reason: str = None, authorization: str = None, result: str = None):
    from db import execute
    from models import new_id, now
    execute(
        """INSERT INTO audit_events
           (id, organization_id, actor, action, target, reason, authorization, result, created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (new_id("aud"), organization_id, actor, action, target, reason, authorization, result, now()),
    )
