"""models.py — domain enums and lightweight dataclasses (schema is the source of truth)."""
from dataclasses import dataclass, field
from enum import Enum
import uuid
import datetime


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def now() -> str:
    # Naive-UTC ISO string, kept naive so every timestamp in the DB sorts
    # lexicographically against every other one (utcnow() itself is
    # deprecated from 3.12 onward).
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()


class ActionState(str, Enum):
    DISCOVERED = "DISCOVERED"
    READY = "READY"
    WAITING = "WAITING"
    IN_PROGRESS = "IN_PROGRESS"
    NEEDS_APPROVAL = "NEEDS_APPROVAL"
    SUBMITTED = "SUBMITTED"
    ACCEPTED = "ACCEPTED"
    COMPLETED = "COMPLETED"
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"


class ActionType(str, Enum):
    READ = "READ"
    PREPARE = "PREPARE"
    REQUEST = "REQUEST"
    EXECUTE = "EXECUTE"
    VERIFY = "VERIFY"


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class Role(str, Enum):
    OWNER = "OWNER"
    ADMIN = "ADMIN"
    MEMBER = "MEMBER"
    VIEWER = "VIEWER"
    OPERATOR = "OPERATOR"


class FailureClass(str, Enum):
    RETRYABLE = "RETRYABLE"
    NON_RETRYABLE = "NON_RETRYABLE"
    USER_FIX_REQUIRED = "USER_FIX_REQUIRED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    EXTERNAL_OUTAGE = "EXTERNAL_OUTAGE"
    UNKNOWN = "UNKNOWN"


# Risk level -> which roles may authorize an action of that risk.
RISK_APPROVAL_ROLES = {
    RiskLevel.LOW: {Role.VIEWER, Role.MEMBER, Role.ADMIN, Role.OWNER, Role.OPERATOR},
    RiskLevel.MEDIUM: {Role.MEMBER, Role.ADMIN, Role.OWNER, Role.OPERATOR},
    RiskLevel.HIGH: {Role.ADMIN, Role.OWNER},
    RiskLevel.CRITICAL: {Role.OWNER},
}

# Roles allowed to mutate goal state at all. VIEWER is read-only everywhere:
# the risk table above governs *which* actions a writer may authorize, this
# set governs whether they may write in the first place.
WRITE_ROLES = {Role.OWNER, Role.ADMIN, Role.MEMBER, Role.OPERATOR}


class EvidenceKind(str, Enum):
    """
    Section 13's golden distinction, made explicit in the API payload so the
    UI can never accidentally render a user's claim the same way it renders
    an externally-confirmed fact.
    """
    EXTERNAL_VERIFIED = "EXTERNAL_VERIFIED"   # an external system confirmed it
    USER_ATTESTED = "USER_ATTESTED"           # a human said so; nobody checked


USER_ATTESTED_PREFIX = "user_attested:"
EXTERNAL_EVIDENCE_PREFIX = "external_reference="


def evidence_kind(verification_evidence: str):
    """Derives the evidence kind from stored evidence. Returns None if unverified."""
    if not verification_evidence:
        return None
    if verification_evidence.startswith(USER_ATTESTED_PREFIX):
        return EvidenceKind.USER_ATTESTED.value
    if verification_evidence.startswith(EXTERNAL_EVIDENCE_PREFIX):
        return EvidenceKind.EXTERNAL_VERIFIED.value
    return None
