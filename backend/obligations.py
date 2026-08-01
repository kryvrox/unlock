"""
obligations.py — the recurring compliance engine.

The goal engine gets a business legal. This keeps it legal, which is the part
that never ends and the part that actually costs people money.

Design notes:

  - The schedule is *derived*, never authored. `generate_schedule()` is
    idempotent: run it every day, twice a day, from two processes — it only
    ever fills gaps, and it never disturbs a period the user has already
    filed. That means a change to the catalogue or the profile is picked up
    on the next run without a migration.
  - Status is computed from dates at read time rather than stored, so an
    obligation can't silently sit in the database claiming to be UPCOMING
    three weeks after it went overdue.
  - Every amount is an *estimate* and says so, with its basis attached. The
    penalty figure is the one that matters commercially, and it always
    carries the citation for the rule that produced it.
"""
import calendar
import datetime

from models import new_id, now
from db import execute, get_conn, scoped, scoped_one
from security import NotFoundError, require_write, audit
import compliance_data as cd

DEFAULT_HORIZON_DAYS = 180
DUE_SOON_DAYS = 7

DEFAULT_PROFILE = {
    "country": "Kenya",
    "county": "Nairobi",
    "entity_type": "sole_proprietor",
    "business_type": None,
    "has_employees": 0,
    "employee_count": 0,
    "gross_payroll_monthly": 0.0,
    "annual_turnover": 0.0,
    "vat_registered": 0,
    "registered_on": None,
}


# ---------------------------------------------------------------------------
# Business profile
# ---------------------------------------------------------------------------

def get_profile(organization_id: str):
    rows = scoped("business_profiles", organization_id)
    return dict(rows[0]) if rows else None


def profile_or_default(organization_id: str) -> dict:
    return get_profile(organization_id) or {**DEFAULT_PROFILE, "organization_id": organization_id}


def _coerce_profile(data: dict) -> dict:
    def num(key, default=0.0):
        try:
            return max(float(data.get(key, default) or 0), 0.0)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a number")

    entity_type = data.get("entity_type", "sole_proprietor")
    if entity_type not in ("sole_proprietor", "partnership", "limited_company"):
        raise ValueError("entity_type must be sole_proprietor, partnership or limited_company")

    employee_count = int(num("employee_count"))
    return {
        "country": (data.get("country") or "Kenya").strip(),
        "county": (data.get("county") or "Nairobi").strip(),
        "entity_type": entity_type,
        "business_type": (data.get("business_type") or None),
        "employee_count": employee_count,
        # "Do you have employees" is derived from the count rather than trusted
        # separately — the two can't disagree and produce a wrong schedule.
        "has_employees": 1 if employee_count > 0 else 0,
        "gross_payroll_monthly": num("gross_payroll_monthly"),
        "annual_turnover": num("annual_turnover"),
        "vat_registered": 1 if data.get("vat_registered") else 0,
        "registered_on": data.get("registered_on") or None,
    }


def save_profile(organization_id: str, user_id: str, data: dict) -> dict:
    require_write(user_id, organization_id)
    fields = _coerce_profile(data)

    coverage = cd.coverage_for(fields["country"], fields["county"])
    if not coverage["supported"]:
        # Refuse rather than generate a schedule from Kenyan rules for a
        # country we hold no data for. Being unhelpful beats being wrong.
        raise ValueError(coverage["message"])

    existing = get_profile(organization_id)
    if existing:
        execute(
            """UPDATE business_profiles SET country=?, county=?, entity_type=?, business_type=?,
                   has_employees=?, employee_count=?, gross_payroll_monthly=?, annual_turnover=?,
                   vat_registered=?, registered_on=?, updated_at=?
                 WHERE organization_id=?""",
            (fields["country"], fields["county"], fields["entity_type"], fields["business_type"],
             fields["has_employees"], fields["employee_count"], fields["gross_payroll_monthly"],
             fields["annual_turnover"], fields["vat_registered"], fields["registered_on"],
             now(), organization_id),
        )
    else:
        execute(
            """INSERT INTO business_profiles
               (id, organization_id, country, county, entity_type, business_type, has_employees,
                employee_count, gross_payroll_monthly, annual_turnover, vat_registered,
                registered_on, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (new_id("bp"), organization_id, fields["country"], fields["county"], fields["entity_type"],
             fields["business_type"], fields["has_employees"], fields["employee_count"],
             fields["gross_payroll_monthly"], fields["annual_turnover"], fields["vat_registered"],
             fields["registered_on"], now(), now()),
        )

    audit(organization_id, user_id, "save_business_profile", organization_id,
          reason=f"{fields['entity_type']} · {fields['employee_count']} employees", result="saved")
    generate_schedule(organization_id)
    return get_profile(organization_id)


# ---------------------------------------------------------------------------
# Date maths
# ---------------------------------------------------------------------------

def _clamp_day(year: int, month: int, day: int) -> datetime.date:
    """A due day of 31 in a 30-day month means the last day of that month."""
    last = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, min(day, last))


def _add_months(d: datetime.date, months: int) -> datetime.date:
    total = d.month - 1 + months
    return _clamp_day(d.year + total // 12, total % 12 + 1, d.day)


def monthly_periods(start: datetime.date, end: datetime.date):
    """Yields (period_label, period_start, period_end) for each month touched."""
    cursor = datetime.date(start.year, start.month, 1)
    while cursor <= end:
        last = calendar.monthrange(cursor.year, cursor.month)[1]
        yield (f"{cursor.year:04d}-{cursor.month:02d}",
               cursor,
               datetime.date(cursor.year, cursor.month, last))
        cursor = _add_months(datetime.date(cursor.year, cursor.month, 1), 1)


def monthly_due_date(period_end: datetime.date, due_day: int) -> datetime.date:
    """Monthly filings are due in the month *after* the period they cover."""
    following = _add_months(datetime.date(period_end.year, period_end.month, 1), 1)
    return _clamp_day(following.year, following.month, due_day)


def annual_due_date(year: int, due_month: int, due_day: int) -> datetime.date:
    return _clamp_day(year, due_month, due_day)


# ---------------------------------------------------------------------------
# Estimating what each filing will cost
# ---------------------------------------------------------------------------

def estimate_amount(obligation_key: str, profile: dict, period_end: datetime.date):
    """
    Returns (amount, basis). Amount is None when we genuinely can't estimate —
    which we say, rather than printing a confident zero.
    """
    employees = int(profile.get("employee_count") or 0)
    payroll = float(profile.get("gross_payroll_monthly") or 0)
    turnover = float(profile.get("annual_turnover") or 0)
    monthly_sales = turnover / 12 if turnover else 0.0
    average_gross = (payroll / employees) if employees else 0.0

    if obligation_key == "paye":
        if not employees or not payroll:
            return None, "Add your payroll to estimate PAYE."
        per_head = cd.paye_for_employee(average_gross, period_end)
        return round(per_head * employees, 2), (
            f"{employees} employee(s) at an average gross of KES {average_gross:,.0f}. "
            f"Estimated on the average rather than each individual salary, so the real "
            f"figure will differ if pay varies a lot across the team.")

    if obligation_key == "shif":
        if not employees or not payroll:
            return None, "Add your payroll to estimate SHIF."
        return round(cd.shif_contribution(average_gross) * employees, 2), (
            f"2.75% of gross per employee (minimum KES {cd.SHIF_MINIMUM_MONTHLY}), "
            f"{employees} employee(s).")

    if obligation_key == "nssf":
        if not employees or not payroll:
            return None, "Add your payroll to estimate NSSF."
        per_side = cd.nssf_employee_contribution(average_gross, period_end)
        regime = cd.nssf_regime_for(period_end)
        return round(per_side * 2 * employees, 2), (
            f"Employee plus matching employer share, {employees} employee(s). "
            f"Upper earnings limit KES {regime['upper_earnings_limit']:,} for this period.")

    if obligation_key == "housing_levy":
        if not payroll:
            return None, "Add your payroll to estimate the housing levy."
        return round(payroll * cd.HOUSING_LEVY_RATE * 2, 2), (
            "1.5% employee share plus 1.5% employer share of gross payroll.")

    if obligation_key == "vat":
        if not monthly_sales:
            return None, "Add your annual turnover to estimate VAT."
        return round(monthly_sales * cd.VAT_STANDARD_RATE, 2), (
            "16% of estimated monthly sales (turnover ÷ 12). Output VAT only — your "
            "actual liability is reduced by input VAT you can claim, so treat this "
            "as a ceiling, not a bill.")

    if obligation_key == "turnover_tax":
        if not monthly_sales:
            return None, "Add your annual turnover to estimate turnover tax."
        return round(monthly_sales * cd.TURNOVER_TAX_RATE, 2), (
            f"{cd.TURNOVER_TAX_RATE:.1%} of estimated monthly gross sales. Note the "
            f"rate is disputed across sources — see the citation.")

    if obligation_key == "county_permit":
        est = cd.permit_fee_estimate(employees)
        return float(est["total"]), (
            f"{est['band']} band: permit KES {est['permit_fee']:,} plus KES "
            f"{est['application_fee']} application fee. Fees vary by activity as well "
            f"as headcount — confirm on the county portal.")

    return None, "No published fee we could source for this filing."


# ---------------------------------------------------------------------------
# Schedule generation
# ---------------------------------------------------------------------------

def applicable_obligations(profile: dict):
    return [o for o in cd.OBLIGATIONS if o.applies_to(profile)]


def schedule_start_for(profile: dict, today: datetime.date, backfill_days: int) -> datetime.date:
    """
    Where this business's calendar legitimately begins.

    We deliberately do NOT invent history. A business that signed up today gets
    a forward-looking calendar, not a wall of red for periods we have no idea
    whether they filed. History only appears once the user tells us when the
    business was registered — and even then it's capped, because a five-year
    backfill of 'probably already filed' is noise, not insight.
    """
    earliest = today - datetime.timedelta(days=backfill_days)
    candidates = [earliest]

    registered_on = profile.get("registered_on")
    if registered_on:
        try:
            candidates.append(datetime.date.fromisoformat(str(registered_on)[:10]))
        except ValueError:
            pass
    else:
        # No registration date given: start from when we first knew about them.
        created_at = profile.get("created_at")
        if created_at:
            try:
                candidates.append(datetime.date.fromisoformat(str(created_at)[:10]))
            except ValueError:
                pass
        else:
            candidates.append(today)

    return max(candidates)


def generate_schedule(organization_id: str, horizon_days: int = DEFAULT_HORIZON_DAYS,
                      today: datetime.date = None, backfill_days: int = 90) -> int:
    """
    Fills in every obligation instance the business owes between the start of
    its calendar and `horizon_days` ahead. Idempotent — existing rows are left
    exactly as they are, so a filed period is never reopened.

    Returns the number of new instances created.
    """
    today = today or datetime.date.today()
    profile = profile_or_default(organization_id)
    obligations = applicable_obligations(profile)
    if not obligations:
        return 0

    window_start = schedule_start_for(profile, today, backfill_days)
    window_end = today + datetime.timedelta(days=horizon_days)

    conn = get_conn()
    existing = {
        (r["obligation_key"], r["period_label"])
        for r in conn.execute(
            "SELECT obligation_key, period_label FROM obligation_instances WHERE organization_id=?",
            (organization_id,),
        ).fetchall()
    }

    created = 0
    for ob in obligations:
        if ob.frequency == cd.MONTHLY:
            # Periods whose *due date* lands inside the window.
            for label, p_start, p_end in monthly_periods(
                    window_start - datetime.timedelta(days=62), window_end):
                due = monthly_due_date(p_end, ob.due_day)
                if not (window_start <= due <= window_end):
                    continue
                if (ob.key, label) in existing:
                    continue
                created += _insert_instance(organization_id, ob, label, p_start, p_end, due, profile)
        else:
            for year in range(window_start.year, window_end.year + 1):
                due = annual_due_date(year, ob.due_month, ob.due_day)
                if not (window_start <= due <= window_end):
                    continue
                label = str(year)
                if (ob.key, label) in existing:
                    continue
                p_start = datetime.date(year, 1, 1)
                p_end = datetime.date(year, 12, 31)
                created += _insert_instance(organization_id, ob, label, p_start, p_end, due, profile)

    return created


def _insert_instance(organization_id, ob, label, p_start, p_end, due, profile) -> int:
    amount, basis = estimate_amount(ob.key, profile, p_end)
    try:
        execute(
            """INSERT INTO obligation_instances
               (id, organization_id, obligation_key, period_label, period_start, period_end,
                due_date, estimated_amount, estimate_basis, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (new_id("obl"), organization_id, ob.key, label, p_start.isoformat(), p_end.isoformat(),
             due.isoformat(), amount, basis, "OPEN", now(), now()),
        )
        return 1
    except Exception:
        # UNIQUE violation: another process generated the same period first.
        # That's the idempotency guarantee doing its job, not an error.
        return 0


# ---------------------------------------------------------------------------
# Reading the calendar
# ---------------------------------------------------------------------------

def _derive_status(row, today: datetime.date) -> str:
    if row["status"] in ("FILED", "WAIVED"):
        return row["status"]
    due = datetime.date.fromisoformat(row["due_date"])
    if due < today:
        return "OVERDUE"
    if (due - today).days <= DUE_SOON_DAYS:
        return "DUE_SOON"
    return "UPCOMING"


def _months_late(row, today: datetime.date) -> int:
    due = datetime.date.fromisoformat(row["due_date"])
    if due >= today:
        return 0
    return max(1, ((today - due).days // 30) + 1)


def list_obligations(organization_id: str, today: datetime.date = None,
                     horizon_days: int = DEFAULT_HORIZON_DAYS, include_filed: bool = True) -> list:
    today = today or datetime.date.today()
    horizon = today + datetime.timedelta(days=horizon_days)
    rows = get_conn().execute(
        """SELECT * FROM obligation_instances
            WHERE organization_id=? AND due_date <= ?
            ORDER BY due_date ASC, obligation_key ASC""",
        (organization_id, horizon.isoformat()),
    ).fetchall()

    out = []
    for row in rows:
        ob = cd.OBLIGATIONS_BY_KEY.get(row["obligation_key"])
        if not ob:
            continue
        status = _derive_status(row, today)
        if not include_filed and status in ("FILED", "WAIVED"):
            continue
        due = datetime.date.fromisoformat(row["due_date"])
        late = _months_late(row, today)
        penalty = cd.penalty_for(ob.key, row["estimated_amount"] or 0.0, late or 1)

        item = dict(row)
        item.update({
            "name": ob.name,
            "authority": ob.authority,
            "frequency": ob.frequency,
            "description": ob.description,
            "filing_channel": ob.filing_channel,
            "applies_when": ob.applies_when,
            "nil_return_required": ob.nil_return_required,
            "citation": ob.citation.to_dict(today) if ob.citation else None,
            "derived_status": status,
            "days_until_due": (due - today).days,
            "months_late": late,
            # The commercial heart of the product: what missing this costs.
            "penalty_if_missed": penalty["amount"],
            "penalty_basis": penalty["describe"],
            "penalty_citation": penalty["citation"],
            "amount_is_estimate": True,
        })
        out.append(item)
    return out


def exposure_summary(organization_id: str, today: datetime.date = None, within_days: int = 30) -> dict:
    """
    Headline numbers: what is already overdue, and what is at risk in the next
    `within_days`. This is the sentence the product exists to be able to say.
    """
    today = today or datetime.date.today()
    items = list_obligations(organization_id, today=today, include_filed=False)
    cutoff = within_days

    overdue = [i for i in items if i["derived_status"] == "OVERDUE"]
    upcoming = [i for i in items if i["derived_status"] in ("DUE_SOON", "UPCOMING")
                and i["days_until_due"] <= cutoff]

    def total(rows, field):
        return round(sum(r[field] or 0 for r in rows), 2)

    stale = [i for i in items if i["citation"] and i["citation"]["is_stale"]]
    unverified = [i for i in items if i["citation"] and i["citation"]["needs_verification"]]

    return {
        "as_of": today.isoformat(),
        "window_days": within_days,
        "overdue_count": len(overdue),
        "overdue_penalty_exposure": total(overdue, "penalty_if_missed"),
        "upcoming_count": len(upcoming),
        "upcoming_amount_due": total(upcoming, "estimated_amount"),
        "upcoming_penalty_at_risk": total(upcoming, "penalty_if_missed"),
        "next_due": upcoming[0] if upcoming else None,
        "needs_verification_count": len(unverified),
        "stale_data_count": len(stale),
    }


def mark_filed(organization_id: str, user_id: str, instance_id: str,
               evidence: str = None, external_reference: str = None) -> dict:
    """
    Records that a filing was made. This is a USER ATTESTATION — we have no
    integration with iTax, so we are recording a claim, not confirming one.
    The evidence string keeps that distinction visible, exactly as the goal
    engine does for manual actions.
    """
    require_write(user_id, organization_id)
    row = scoped_one("obligation_instances", organization_id, "id = ?", (instance_id,))
    if not row:
        raise NotFoundError("obligation not found")
    if row["status"] == "FILED":
        raise ValueError("this period is already marked filed")

    execute(
        """UPDATE obligation_instances
              SET status='FILED', filed_at=?, filed_by=?, filing_evidence=?, external_reference=?, updated_at=?
            WHERE id=? AND organization_id=?""",
        (now(), user_id, f"user_attested:{evidence or 'filed'}", external_reference, now(),
         instance_id, organization_id),
    )
    audit(organization_id, user_id, "mark_obligation_filed", instance_id,
          reason=f"{row['obligation_key']} {row['period_label']}",
          result="filed_by_user_attestation")
    return dict(scoped_one("obligation_instances", organization_id, "id = ?", (instance_id,)))


def reopen(organization_id: str, user_id: str, instance_id: str) -> dict:
    """Undo a mis-clicked filing. Audited, because a compliance record that can
    be quietly edited is not a record."""
    require_write(user_id, organization_id)
    row = scoped_one("obligation_instances", organization_id, "id = ?", (instance_id,))
    if not row:
        raise NotFoundError("obligation not found")
    execute(
        """UPDATE obligation_instances
              SET status='OPEN', filed_at=NULL, filed_by=NULL, filing_evidence=NULL,
                  external_reference=NULL, updated_at=?
            WHERE id=? AND organization_id=?""",
        (now(), instance_id, organization_id),
    )
    audit(organization_id, user_id, "reopen_obligation", instance_id,
          reason=f"{row['obligation_key']} {row['period_label']}", result="reopened")
    return dict(scoped_one("obligation_instances", organization_id, "id = ?", (instance_id,)))


def coverage_report(organization_id: str) -> dict:
    """What we cover for this business, and what we deliberately don't."""
    profile = profile_or_default(organization_id)
    applicable = applicable_obligations(profile)
    excluded = [
        {"key": o.key, "name": o.name, "applies_when": o.applies_when}
        for o in cd.OBLIGATIONS if o not in applicable
    ]
    return {
        "profile": profile,
        "coverage": cd.coverage_for(profile.get("country"), profile.get("county")),
        "applicable": [
            {"key": o.key, "name": o.name, "authority": o.authority, "frequency": o.frequency,
             "applies_when": o.applies_when,
             "citation": o.citation.to_dict() if o.citation else None}
            for o in applicable
        ],
        "not_applicable": excluded,
        "active_waivers": [
            {**{k: v for k, v in w.items() if k != "citation"},
             "citation": w["citation"].to_dict()}
            for w in cd.ACTIVE_WAIVERS
            if not profile.get("county") or w["county"] == profile.get("county")
        ],
        "data_verified_on": cd.DATA_VERIFIED_ON,
    }
