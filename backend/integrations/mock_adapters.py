"""
integrations/mock_adapters.py

Realistic mock adapters implementing the IntegrationAdapter shape from the
spec. Each demonstrates the failure modes real government/bank APIs
actually have: timeouts where the external side effect *did* happen,
outright rejections with a fixable reason, and idempotent retries.

Every adapter call is idempotency-key protected via the idempotency_ledger
table — see `execute_idempotent()`. This is what prevents duplicate
registrations/payments on retry (section 26, test in test_failure_modes.py).
"""
from models import new_id, now
from db import execute, get_conn


class ExternalOutcome:
    def __init__(self, status, external_reference=None, reason=None, retryable=False):
        self.status = status  # SUBMITTED | ACCEPTED | REJECTED | TIMEOUT | VERIFIED
        self.external_reference = external_reference
        self.reason = reason
        self.retryable = retryable


def execute_idempotent(organization_id: str, idempotency_key: str, side_effect_fn):
    """
    Guarantees a given idempotency_key only ever produces one real external
    side effect. If the key is already CONFIRMED, we return the existing
    external_reference instead of calling the adapter again — this is how
    UNLOCK avoids duplicate registrations/payments on retry.
    """
    conn = get_conn()
    existing = conn.execute(
        "SELECT * FROM idempotency_ledger WHERE idempotency_key=? AND organization_id=?",
        (idempotency_key, organization_id),
    ).fetchone()
    if existing and existing["status"] == "CONFIRMED":
        return ExternalOutcome("ACCEPTED", external_reference=existing["external_reference"])

    if not existing:
        execute(
            "INSERT INTO idempotency_ledger (idempotency_key, organization_id, external_reference, status, created_at) VALUES (?,?,?,?,?)",
            (idempotency_key, organization_id, None, "PENDING", now()),
        )

    outcome = side_effect_fn()

    if outcome.status in ("ACCEPTED", "SUBMITTED"):
        execute(
            "UPDATE idempotency_ledger SET external_reference=?, status=? WHERE idempotency_key=? AND organization_id=?",
            (outcome.external_reference, "CONFIRMED" if outcome.status == "ACCEPTED" else "PENDING",
             idempotency_key, organization_id),
        )
    return outcome


class MockBRS:
    """Business Registration Service — simulates submit -> wait -> verify."""
    name = "MockBRS"

    def submit_registration(self, organization_id, idempotency_key, business_name, force_timeout=False):
        def _do():
            if force_timeout:
                # The registration MAY have gone through on BRS's side even
                # though we never got the response — this is the exact
                # scenario in section 81 / test_failure_modes.
                ref = f"BRS-{idempotency_key[-8:]}"
                _shadow_store[idempotency_key] = ref
                raise TimeoutError("network timeout waiting for BRS response")
            ref = f"BRS-{idempotency_key[-8:]}"
            return ExternalOutcome("SUBMITTED", external_reference=ref)
        return execute_idempotent(organization_id, idempotency_key, _do)

    def reconcile(self, organization_id, idempotency_key):
        """Called after a timeout: 'did the registration already exist?'"""
        ref = _shadow_store.get(idempotency_key)
        if ref:
            execute(
                "UPDATE idempotency_ledger SET external_reference=?, status=? WHERE idempotency_key=? AND organization_id=?",
                (ref, "CONFIRMED", idempotency_key, organization_id),
            )
            return ExternalOutcome("ACCEPTED", external_reference=ref)
        return ExternalOutcome("REJECTED", reason="No matching registration found on reconciliation")

    def check_status(self, external_reference):
        return ExternalOutcome("VERIFIED", external_reference=external_reference)


class MockBank:
    """Simulates a rejection with a fixable, user-visible reason (section 82)."""
    name = "MockBank"

    def open_account(self, organization_id, idempotency_key, applicant_name, tax_ref=None):
        def _do():
            if not tax_ref:
                return ExternalOutcome("REJECTED", reason="Missing verified KRA PIN", retryable=False)
            return ExternalOutcome("ACCEPTED", external_reference=f"BANK-{idempotency_key[-8:]}")
        return execute_idempotent(organization_id, idempotency_key, _do)

    def check_status(self, external_reference):
        return ExternalOutcome("VERIFIED", external_reference=external_reference)


class MockCountyPermit:
    name = "MockCountyPermit"

    def submit_permit(self, organization_id, idempotency_key, tax_ref=None):
        def _do():
            if not tax_ref:
                return ExternalOutcome("REJECTED", reason="Tax registration not yet verified", retryable=False)
            return ExternalOutcome("SUBMITTED", external_reference=f"PERMIT-{idempotency_key[-8:]}")
        return execute_idempotent(organization_id, idempotency_key, _do)

    def check_status(self, external_reference):
        """
        A county permit is not granted the instant you submit it. The first
        poll comes back still-pending on purpose: UNLOCK must keep the action
        SUBMITTED and poll again rather than declaring victory, which is the
        same golden rule as everywhere else (never VERIFIED without an
        external confirmation actually in hand).
        """
        seen = _poll_counts.get(external_reference, 0) + 1
        _poll_counts[external_reference] = seen
        if seen < 2:
            return ExternalOutcome("SUBMITTED", external_reference=external_reference,
                                   reason="County has received the application; decision pending")
        return ExternalOutcome("VERIFIED", external_reference=external_reference)


# Dispatches a reference back to the adapter that issued it, so verification
# polls the system that actually holds the record instead of assuming BRS.
_ADAPTERS_BY_PREFIX = {}


def adapter_for_reference(external_reference: str):
    if not external_reference:
        return None
    for prefix, adapter in _ADAPTERS_BY_PREFIX.items():
        if external_reference.startswith(prefix):
            return adapter
    return None


def _register_default_adapters():
    _ADAPTERS_BY_PREFIX.update({
        "BRS-": MockBRS(),
        "BANK-": MockBank(),
        "PERMIT-": MockCountyPermit(),
    })


# In-memory "what actually happened on the external side" — stands in for
# the real world's own database, used only to demonstrate reconciliation.
# Deliberately NOT durable: it models the *other* party's storage, not ours.
_shadow_store = {}
_poll_counts = {}

_register_default_adapters()
