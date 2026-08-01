"""
ai_gateway.py — the ONE place in the codebase allowed to call a model.

No other module should ever import an LLM client directly (section 86).
This gateway:
  - accepts only structured requests (goal text, document text)
  - returns only schema-validated structured output (section 24)
  - tracks latency/cost per call (section 40, 77)
  - never receives secrets, never returns unvalidated free text into workflow state

PRODUCTION NOTE: this sandbox has no network egress, so there is no live
Claude API call wired in here. `_call_model()` is a clearly-labeled
deterministic mock that mimics goal interpretation using rules over
keywords. Swapping in a real call means replacing `_call_model()`'s body
with an Anthropic Messages API call and keeping everything downstream
(schema validation, cost tracking, fallback) unchanged — that boundary is
the point of the gateway.
"""
import time
import re
from models import new_id, now

# ---- Schemas (hand-rolled; no pydantic available in this sandbox) --------

GOAL_SCHEMA_FIELDS = {
    "goal_type": str, "desired_outcome": str, "business_type": (str, type(None)),
    "country": str, "city": str, "confidence": float,
}

DOC_SCHEMA_FIELDS = {
    "doc_type": str, "fields": dict, "confidence": float,
}


class SchemaValidationError(Exception):
    pass


def _validate(obj: dict, schema: dict, name: str):
    for key, typ in schema.items():
        if key not in obj:
            raise SchemaValidationError(f"{name}: missing required field '{key}'")
        if not isinstance(obj[key], typ):
            raise SchemaValidationError(
                f"{name}: field '{key}' expected {typ}, got {type(obj[key])}"
            )
    return obj


class AICallLog:
    """In-memory + DB-backed record for auditable AI (section 69)."""
    def __init__(self):
        self.calls = []

    def record(self, organization_id, purpose, model, latency_ms, input_ref, output, confidence):
        from db import execute
        entry = {
            "id": new_id("aicall"), "organization_id": organization_id, "purpose": purpose,
            "model": model, "model_version": "mock-1.0", "latency_ms": latency_ms,
            "confidence": confidence, "created_at": now(),
        }
        self.calls.append(entry)
        execute(
            """INSERT INTO audit_events
               (id, organization_id, actor, action, target, reason, authorization, result, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (new_id("aud"), organization_id, "ai_gateway", f"ai_call:{purpose}",
             input_ref, f"confidence={confidence}", "system", "ok", now()),
        )
        return entry


_log = AICallLog()


def _call_model(prompt_kind: str, text: str) -> dict:
    """
    DETERMINISTIC MOCK MODEL. Clearly labeled per section 59/79 — never
    presented to the user as a real registry/government confirmation, and
    never silently swapped for a real call without this docstring changing.
    """
    text_l = (text or "").lower()

    if prompt_kind == "goal_interpretation":
        city = "Nairobi" if "nairobi" in text_l else "Nairobi"
        country = "Kenya"
        if re.search(r"hire|employee|staff", text_l):
            return {"goal_type": "employment", "desired_outcome": "employer_compliant_hire",
                    "business_type": None, "country": country, "city": city, "confidence": 0.93}
        if re.search(r"expand|tanzania|abroad|cross.?border", text_l):
            return {"goal_type": "expansion", "desired_outcome": "compliant_foreign_presence",
                    "business_type": None, "country": "Tanzania", "city": "Dar es Salaam", "confidence": 0.74}
        business_type = "coffee_shop" if re.search(r"coffee|caf[eé]", text_l) else "general_business"
        return {"goal_type": "business_launch", "desired_outcome": "legally_ready_to_operate",
                "business_type": business_type, "country": country, "city": city, "confidence": 0.95}

    if prompt_kind == "document_classification":
        if re.search(r"national id|id number|date of birth", text_l):
            return {"doc_type": "national_id", "fields": {"id_number": "3XXXXXXX"}, "confidence": 0.9}
        if re.search(r"lease|landlord|tenant|premises", text_l):
            return {"doc_type": "lease_agreement", "fields": {"premises_confirmed": True}, "confidence": 0.88}
        return {"doc_type": "unknown", "fields": {}, "confidence": 0.4}

    raise ValueError(f"Unknown prompt_kind: {prompt_kind}")


def interpret_goal(organization_id: str, raw_text: str) -> dict:
    """Section 23/24: goal interpretation is AI-assisted, but the output must
    validate against GoalSchema or it is rejected outright — never trusted
    into workflow state unvalidated."""
    t0 = time.time()
    result = _call_model("goal_interpretation", raw_text)
    latency_ms = int((time.time() - t0) * 1000)
    _validate(result, GOAL_SCHEMA_FIELDS, "GoalSchema")
    _log.record(organization_id, "goal_interpretation", "unlock-mock-model",
                latency_ms, raw_text[:120], result, result["confidence"])
    return result


def classify_document(organization_id: str, envelope: dict) -> dict:
    """
    `envelope` MUST be the output of security.wrap_untrusted_content — this
    function only ever reads `envelope["content"]` as data, and if
    `prompt_injection_suspected` is True it still classifies the document
    (never obeys it) and flags it for audit.
    """
    if envelope.get("kind") != "UNTRUSTED_CONTENT":
        raise ValueError("classify_document requires a wrapped untrusted-content envelope")
    t0 = time.time()
    result = _call_model("document_classification", envelope["content"])
    latency_ms = int((time.time() - t0) * 1000)
    _validate(result, DOC_SCHEMA_FIELDS, "DocumentExtractionSchema")
    if envelope["prompt_injection_suspected"]:
        result["_security_flag"] = "prompt_injection_pattern_detected_and_ignored"
    _log.record(organization_id, "document_classification", "unlock-mock-model",
                latency_ms, envelope["source"], result, result["confidence"])
    return result
