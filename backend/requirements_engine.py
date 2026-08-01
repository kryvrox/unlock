"""
requirements_engine.py — discovers requirements + dependency edges for a
goal, driven by (jurisdiction, goal_type, business_type) data rather than
hardcoded per-goal branching in the UI. Adding a new city/industry means
adding rows to JURISDICTION_REQUIREMENTS, not writing new screens
(section 4, 67).

Every requirement carries provenance (section 22, 37): source, source_type,
jurisdiction, confidence, last_verified. Conflicting/uncertain sources are
marked NEEDS_VERIFICATION rather than silently asserted as fact.
"""
from models import new_id, now

# Keyed by (country, city, goal_type, business_type_or_None)
# Each requirement: key, label, source, source_type, confidence, depends_on (keys)
JURISDICTION_REQUIREMENTS = {
    ("Kenya", "Nairobi", "business_launch", "coffee_shop"): [
        dict(key="business_structure", label="Business structure", source="Business Registration Service",
             source_type="official", confidence=0.97, depends_on=[]),
        dict(key="premises", label="Premises", source="User-provided", source_type="user_fact",
             confidence=1.0, depends_on=[]),
        dict(key="registration", label="Registration (BRS)", source="Business Registration Service",
             source_type="official_api", confidence=0.95, depends_on=["business_structure"]),
        dict(key="county_food", label="County & food-service requirements", source="Nairobi City County",
             source_type="official", confidence=0.81, depends_on=["premises"]),
        dict(key="tax", label="Tax setup (KRA)", source="Kenya Revenue Authority / GavaConnect",
             source_type="official_api", confidence=0.9, depends_on=["registration", "county_food"]),
        dict(key="licensing", label="Unified Business Permit", source="Nairobi City County",
             source_type="official", confidence=0.88, depends_on=["tax"]),
        dict(key="banking", label="Banking", source="Partner bank API", source_type="partner",
             confidence=0.85, depends_on=["tax"]),
        dict(key="inspection", label="Health & safety inspection", source="Nairobi City County Public Health",
             source_type="official", confidence=0.83, depends_on=["licensing"]),
    ],
    ("Kenya", "Nairobi", "employment", None): [
        dict(key="nssf", label="NSSF registration", source="NSSF", source_type="official",
             confidence=0.96, depends_on=[]),
        dict(key="shif", label="SHIF / NHIF setup", source="SHA", source_type="official",
             confidence=0.94, depends_on=[]),
        dict(key="contract", label="Employment contract", source="Employment Act 2007", source_type="official",
             confidence=0.9, depends_on=["nssf"]),
        dict(key="paye", label="PAYE registration (KRA)", source="Kenya Revenue Authority",
             source_type="official_api", confidence=0.92, depends_on=["shif"]),
        dict(key="payroll", label="Payroll setup", source="Internal", source_type="derived",
             confidence=0.9, depends_on=["contract", "paye"]),
    ],
    ("Tanzania", "Dar es Salaam", "expansion", None): [
        dict(key="entity", label="Foreign entity structure", source="Tanzania Investment Centre",
             source_type="official", confidence=0.62, depends_on=[]),
        dict(key="eac_rules", label="EAC cross-border rules", source="East African Community Secretariat",
             source_type="official", confidence=0.58, depends_on=[]),
        dict(key="brela", label="BRELA registration (TZ)", source="BRELA", source_type="official",
             confidence=0.7, depends_on=["entity"]),
        dict(key="tra", label="TRA tax registration", source="Tanzania Revenue Authority",
             source_type="official", confidence=0.7, depends_on=["eac_rules"]),
        dict(key="crossborder_bank", label="Cross-border banking", source="Partner bank API",
             source_type="partner", confidence=0.75, depends_on=["brela", "tra"]),
    ],
}

CONFIDENCE_NEEDS_VERIFICATION = 0.75  # below this -> NEEDS_VERIFICATION, never asserted as fact


def discover_requirements(conn, organization_id: str, goal_id: str, goal_version: int,
                           country: str, city: str, goal_type: str, business_type):
    from db import execute
    lookup_key = (country, city, goal_type, business_type)
    if lookup_key not in JURISDICTION_REQUIREMENTS:
        lookup_key = (country, city, goal_type, None)
    defs = JURISDICTION_REQUIREMENTS.get(lookup_key, [])

    key_to_id = {}
    created = []
    for d in defs:
        rid = new_id("req")
        key_to_id[d["key"]] = rid
        status = "NEEDS_VERIFICATION" if d["confidence"] < CONFIDENCE_NEEDS_VERIFICATION else "PENDING"
        execute(
            """INSERT INTO requirements
               (id, goal_id, organization_id, goal_version, key, label, source, source_type,
                jurisdiction, last_verified, confidence, status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (rid, goal_id, organization_id, goal_version, d["key"], d["label"], d["source"],
             d["source_type"], f"{country}/{city}", None, d["confidence"], status, now()),
        )
        created.append({"id": rid, **d, "status": status})

    for d in defs:
        for dep_key in d["depends_on"]:
            if dep_key not in key_to_id:
                continue
            execute(
                "INSERT INTO dependencies (id, organization_id, requirement_id, depends_on_requirement_id) VALUES (?,?,?,?)",
                (new_id("dep"), organization_id, key_to_id[d["key"]], key_to_id[dep_key]),
            )
    return created


def is_requirement_blocked(conn, organization_id: str, requirement_id: str) -> bool:
    """A requirement is blocked if any dependency is not yet SATISFIED."""
    deps = conn.execute(
        "SELECT depends_on_requirement_id FROM dependencies WHERE organization_id=? AND requirement_id=?",
        (organization_id, requirement_id),
    ).fetchall()
    for dep in deps:
        row = conn.execute(
            "SELECT status FROM requirements WHERE organization_id=? AND id=?",
            (organization_id, dep["depends_on_requirement_id"]),
        ).fetchone()
        if not row or row["status"] != "SATISFIED":
            return True
    return False
