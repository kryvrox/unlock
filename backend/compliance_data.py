"""
compliance_data.py — the sourced compliance dataset.

THIS FILE IS THE PRODUCT. Everything else is plumbing around it.

Rules this file lives by, because a compliance tool that is confidently wrong
is worse than no tool at all:

  1. Every figure carries a `source` URL, a `legal_basis`, and the date it was
     last checked. Nothing is asserted from memory.
  2. Where sources disagree, the disagreement is recorded in `conflict` and
     confidence drops below VERIFY_BELOW — the UI shows it as
     NEEDS_VERIFICATION instead of picking a winner and looking certain.
  3. Rates change. `effective_from` / `effective_to` let a figure be dated, so
     a schedule generated for March uses March's numbers, not today's.
  4. `last_verified` ageing past STALE_AFTER_DAYS is surfaced to the user as
     stale. Silence is not the same as still-correct.

Checked against sources on 2026-08-01. See README "Keeping the data honest"
for the refresh process this file assumes.
"""
import datetime
from dataclasses import dataclass, field
from typing import Optional

DATA_VERIFIED_ON = "2026-08-01"

# Below this confidence a figure is shown as NEEDS_VERIFICATION, never as fact.
VERIFY_BELOW = 0.75
# Past this age we tell the user the figure may have moved, even if confident.
STALE_AFTER_DAYS = 120


# ---------------------------------------------------------------------------
# Frequencies and applicability
# ---------------------------------------------------------------------------

MONTHLY = "MONTHLY"
ANNUAL = "ANNUAL"


@dataclass(frozen=True)
class Citation:
    source: str            # human-readable publisher
    url: str
    legal_basis: str       # the actual instrument, where known
    last_verified: str = DATA_VERIFIED_ON
    confidence: float = 0.9
    conflict: Optional[str] = None   # set when sources disagree

    @property
    def needs_verification(self) -> bool:
        return self.confidence < VERIFY_BELOW or bool(self.conflict)

    def is_stale(self, today: datetime.date = None) -> bool:
        today = today or datetime.date.today()
        try:
            checked = datetime.date.fromisoformat(self.last_verified)
        except ValueError:
            return True
        return (today - checked).days > STALE_AFTER_DAYS

    def to_dict(self, today: datetime.date = None) -> dict:
        return {
            "source": self.source,
            "url": self.url,
            "legal_basis": self.legal_basis,
            "last_verified": self.last_verified,
            "confidence": self.confidence,
            "conflict": self.conflict,
            "needs_verification": self.needs_verification,
            "is_stale": self.is_stale(today),
        }


# ---------------------------------------------------------------------------
# Payroll statutory rates (used to estimate what each filing will cost)
# ---------------------------------------------------------------------------

# PAYE monthly bands. (upper_bound_of_band_or_None, rate)
PAYE_BANDS = [
    (24_000, 0.10),
    (32_333, 0.25),
    (500_000, 0.30),
    (800_000, 0.325),
    (None, 0.35),
]
PAYE_PERSONAL_RELIEF_MONTHLY = 2_400

PAYE_CITATION = Citation(
    source="Kenya Revenue Authority PAYE bands (2026)",
    url="https://www.payecalculator.co.ke/",
    legal_basis="Income Tax Act (Cap 470), as amended by the Finance Act",
    confidence=0.88,
)

# NSSF changed mid-year: the limits rose in February 2026. Both sets are kept
# so a schedule generated for January uses January's ceiling.
NSSF_REGIMES = [
    {
        "effective_from": "2024-02-01",
        "effective_to": "2026-01-31",
        "lower_earnings_limit": 8_000,
        "upper_earnings_limit": 72_000,
        "rate": 0.06,
    },
    {
        "effective_from": "2026-02-01",
        "effective_to": None,
        "lower_earnings_limit": 9_000,
        "upper_earnings_limit": 108_000,
        "rate": 0.06,
    },
]

NSSF_CITATION = Citation(
    source="NSSF contribution rates (2026)",
    url="https://www.payecalculator.co.ke/blog/the-complete-guide-to-nssf-contributions-in-kenya-for-2026",
    legal_basis="National Social Security Fund Act, 2013 (Third Schedule)",
    confidence=0.85,
)

SHIF_RATE = 0.0275
SHIF_MINIMUM_MONTHLY = 300
SHIF_CITATION = Citation(
    source="Social Health Insurance Fund contribution rate",
    url="https://www.payecalculator.co.ke/tax-calendar",
    legal_basis="Social Health Insurance Act, 2023",
    confidence=0.85,
)

HOUSING_LEVY_RATE = 0.015   # each side: employee 1.5%, employer 1.5%
HOUSING_LEVY_CITATION = Citation(
    source="Affordable Housing Levy",
    url="https://afrotools.com/blog/complete-guide-kenya-income-tax-2026/",
    legal_basis="Affordable Housing Act, 2024",
    confidence=0.85,
)

VAT_STANDARD_RATE = 0.16
VAT_REGISTRATION_THRESHOLD = 5_000_000     # annual turnover, KES
VAT_CITATION = Citation(
    source="KRA VAT registration threshold and standard rate",
    url="https://biasharaguide.co.ke/articles/vat-registration-kenya/",
    legal_basis="Value Added Tax Act, 2013",
    confidence=0.88,
)

# Turnover tax: sources disagree on the current rate (3% vs 1.5%). We record
# the disagreement rather than guessing — this is exactly the case where a
# confident wrong answer would cost the user money.
TURNOVER_TAX_RATE = 0.03
TURNOVER_TAX_MIN_TURNOVER = 1_000_000
TURNOVER_TAX_MAX_TURNOVER = 25_000_000
TURNOVER_TAX_CITATION = Citation(
    source="KRA Turnover Tax",
    url="https://www.kra.go.ke/news-center/blog/1546-understanding-turnover-tax",
    legal_basis="Income Tax Act (Cap 470) s.12C, as amended by the Finance Act, 2023",
    confidence=0.55,
    conflict=("Sources disagree on the current rate: several report 3% while others "
              "report 1.5%. Confirm the rate with KRA before filing — we show 3% as "
              "the higher-exposure figure so an estimate here is not an under-estimate."),
)


# ---------------------------------------------------------------------------
# Payroll maths
# ---------------------------------------------------------------------------

def nssf_regime_for(period_end: datetime.date) -> dict:
    """The NSSF limits in force for a given period."""
    chosen = NSSF_REGIMES[0]
    for regime in NSSF_REGIMES:
        start = datetime.date.fromisoformat(regime["effective_from"])
        end = datetime.date.fromisoformat(regime["effective_to"]) if regime["effective_to"] else None
        if period_end >= start and (end is None or period_end <= end):
            chosen = regime
    return chosen


def nssf_employee_contribution(gross_monthly: float, period_end: datetime.date) -> float:
    """
    Tier I covers pay up to the lower limit; Tier II covers pay between the
    lower and upper limits. Nothing is charged above the upper limit.
    """
    regime = nssf_regime_for(period_end)
    lel, uel, rate = regime["lower_earnings_limit"], regime["upper_earnings_limit"], regime["rate"]
    pensionable = min(max(gross_monthly, 0.0), uel)
    tier1 = min(pensionable, lel) * rate
    tier2 = max(pensionable - lel, 0.0) * rate
    return round(tier1 + tier2, 2)


def shif_contribution(gross_monthly: float) -> float:
    return round(max(gross_monthly * SHIF_RATE, SHIF_MINIMUM_MONTHLY), 2)


def housing_levy(gross_monthly: float) -> float:
    return round(max(gross_monthly, 0.0) * HOUSING_LEVY_RATE, 2)


def paye_for_employee(gross_monthly: float, period_end: datetime.date) -> float:
    """
    PAYE on one employee's gross. NSSF, SHIF and the housing levy come off
    before the bands are applied; personal relief comes off the computed tax.
    """
    gross = max(gross_monthly, 0.0)
    deductions = (nssf_employee_contribution(gross, period_end)
                  + shif_contribution(gross)
                  + housing_levy(gross))
    taxable = max(gross - deductions, 0.0)

    tax = 0.0
    previous_ceiling = 0.0
    for ceiling, rate in PAYE_BANDS:
        if ceiling is None:
            tax += max(taxable - previous_ceiling, 0.0) * rate
            break
        band = max(min(taxable, ceiling) - previous_ceiling, 0.0)
        tax += band * rate
        previous_ceiling = ceiling
        if taxable <= ceiling:
            break

    return round(max(tax - PAYE_PERSONAL_RELIEF_MONTHLY, 0.0), 2)


# ---------------------------------------------------------------------------
# Penalty formulas — the number that makes this worth paying for
# ---------------------------------------------------------------------------

def _greater_of(percentage_of, amount, floor):
    return round(max(amount * percentage_of, floor), 2)


PENALTY_RULES = {
    "paye": {
        "describe": "25% of the tax due or KES 10,000 — whichever is higher, plus 5% "
                    "late-payment penalty and 1% interest per month.",
        "compute": lambda amount, months_late: round(
            max(amount * 0.25, 10_000) + amount * 0.05 + amount * 0.01 * max(months_late, 1), 2),
        "citation": Citation(
            source="KRA penalties for late filing and payment",
            url="https://muteamuthuriadvocates.com/blog/kra-tax-penalties-kenya",
            legal_basis="Tax Procedures Act, 2015 s.83, s.84",
            confidence=0.85,
        ),
    },
    "vat": {
        "describe": "KES 10,000 or 5% of the VAT due — whichever is higher, plus 1% "
                    "interest per month.",
        "compute": lambda amount, months_late: round(
            max(amount * 0.05, 10_000) + amount * 0.01 * max(months_late, 1), 2),
        "citation": Citation(
            source="KRA VAT penalties",
            url="https://afrotools.com/blog/kenya-vat-guide-2026/",
            legal_basis="Tax Procedures Act, 2015 s.83",
            confidence=0.85,
        ),
    },
    "shif": {
        "describe": "2% of the unpaid contribution per month.",
        "compute": lambda amount, months_late: round(amount * 0.02 * max(months_late, 1), 2),
        "citation": Citation(
            source="SHIF late payment penalty",
            url="https://www.payecalculator.co.ke/tax-calendar",
            legal_basis="Social Health Insurance Act, 2023",
            confidence=0.8,
        ),
    },
    "turnover_tax": {
        "describe": "Late-filing penalty under the Tax Procedures Act, plus 1% "
                    "interest per month on the unpaid tax.",
        "compute": lambda amount, months_late: round(
            max(amount * 0.05, 10_000) + amount * 0.01 * max(months_late, 1), 2),
        "citation": Citation(
            source="Tax Procedures Act general late-filing penalty",
            url="https://muteamuthuriadvocates.com/blog/kra-tax-penalties-kenya",
            legal_basis="Tax Procedures Act, 2015 s.83",
            confidence=0.6,
            conflict="The specific penalty applied to turnover-tax returns was not "
                     "confirmed against a primary KRA source. Treat this figure as "
                     "indicative until verified.",
        ),
    },
    "nssf": {
        "describe": "Penalty interest on the unpaid contribution under the NSSF Act.",
        # 5% per month is the widely-cited figure but we could not confirm it
        # against the Act itself, so this stays flagged rather than asserted.
        "compute": lambda amount, months_late: round(amount * 0.05 * max(months_late, 1), 2),
        "citation": Citation(
            source="NSSF late contribution penalty",
            url="https://www.transfer.co.ke/blog/the-complete-guide-to-nssf-contributions-in-kenya",
            legal_basis="National Social Security Fund Act, 2013",
            confidence=0.55,
            conflict="The exact penalty rate was not confirmed against the Act. "
                     "Shown as an indicative 5% per month.",
        ),
    },
    "county_permit": {
        "describe": "County penalties for operating on an expired permit, set by "
                    "county finance act and varying by county.",
        "compute": lambda amount, months_late: round(amount * 0.5, 2),
        "citation": Citation(
            source="Nairobi City County permit renewal",
            url="https://biasharaguide.co.ke/articles/single-business-permit/",
            legal_basis="Nairobi City County Finance Act",
            confidence=0.5,
            conflict="Penalty amounts vary by county and by year's finance act and "
                     "were not confirmed for 2026. Indicative only.",
        ),
    },
}


# Obligations we know carry a penalty but whose exact formula we could not
# source. Saying so is the point — a blank cell reads as "no penalty", which
# would be a dangerous thing for this product to imply.
PENALTY_NOT_SOURCED = {
    "housing_levy": "The Affordable Housing Act provides for a penalty on late "
                    "remittance, but we could not confirm the rate against a primary "
                    "source. Assume late payment is costly and confirm with KRA.",
    "annual_returns": "The Companies Act provides for penalties on late annual "
                      "returns, including strike-off in prolonged cases. We could not "
                      "source a current figure.",
}


def penalty_for(obligation_key: str, amount: float, months_late: int = 1) -> dict:
    """What missing this filing would cost, and where that number comes from."""
    rule = PENALTY_RULES.get(obligation_key)
    if not rule:
        return {
            "amount": None,
            "describe": PENALTY_NOT_SOURCED.get(
                obligation_key,
                "We could not source a penalty figure for this filing. That does not "
                "mean there isn't one."),
            "citation": None,
            "unsourced": True,
        }
    return {
        "amount": rule["compute"](max(amount or 0.0, 0.0), months_late),
        "describe": rule["describe"],
        "citation": rule["citation"].to_dict(),
        "unsourced": False,
    }


# ---------------------------------------------------------------------------
# Obligation catalogue
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ObligationDef:
    key: str
    name: str
    authority: str
    frequency: str
    due_day: int                     # day of the month the filing is due
    due_month: Optional[int] = None  # for ANNUAL obligations
    description: str = ""
    citation: Citation = None
    filing_channel: str = ""
    applies_when: str = ""           # human-readable, mirrors applies() below
    nil_return_required: bool = False

    def applies_to(self, profile: dict) -> bool:
        return APPLICABILITY[self.key](profile)


# Each predicate takes a business profile dict and answers "does this business
# actually owe this?" — the difference between a useful product and a generic
# checklist someone printed off a blog.
APPLICABILITY = {
    "paye": lambda p: bool(p.get("has_employees")),
    "nssf": lambda p: bool(p.get("has_employees")),
    "shif": lambda p: bool(p.get("has_employees")),
    "housing_levy": lambda p: bool(p.get("has_employees")),
    "vat": lambda p: bool(p.get("vat_registered"))
                     or (p.get("annual_turnover") or 0) >= VAT_REGISTRATION_THRESHOLD,
    "turnover_tax": lambda p: (not p.get("vat_registered"))
                              and TURNOVER_TAX_MIN_TURNOVER <= (p.get("annual_turnover") or 0) < TURNOVER_TAX_MAX_TURNOVER,
    "county_permit": lambda p: True,
    "annual_returns": lambda p: p.get("entity_type") == "limited_company",
    "instalment_tax": lambda p: p.get("entity_type") == "limited_company"
                                and (p.get("annual_turnover") or 0) >= VAT_REGISTRATION_THRESHOLD,
}


OBLIGATIONS = [
    ObligationDef(
        key="paye",
        name="PAYE return and payment",
        authority="Kenya Revenue Authority",
        frequency=MONTHLY,
        due_day=9,
        description="Deduct PAYE from every employee's pay, file the P10 return on iTax "
                    "and remit by the 9th of the following month.",
        filing_channel="KRA iTax",
        applies_when="You have at least one employee on payroll.",
        nil_return_required=True,
        citation=Citation(
            source="KRA tax calendar",
            url="https://www.payecalculator.co.ke/tax-calendar",
            legal_basis="Income Tax Act (Cap 470); Tax Procedures Act, 2015",
            confidence=0.9,
        ),
    ),
    ObligationDef(
        key="shif",
        name="SHIF contributions",
        authority="Social Health Authority",
        frequency=MONTHLY,
        due_day=9,
        description="Deduct 2.75% of gross pay (minimum KES 300) per employee and remit "
                    "by the 9th of the following month.",
        filing_channel="SHA portal",
        applies_when="You have at least one employee on payroll.",
        citation=SHIF_CITATION,
    ),
    ObligationDef(
        key="nssf",
        name="NSSF contributions",
        authority="National Social Security Fund",
        frequency=MONTHLY,
        due_day=9,
        description="Remit employee and employer contributions (6% each of pensionable "
                    "pay, tiered) by the 9th of the following month.",
        filing_channel="NSSF portal or M-Pesa",
        applies_when="You have at least one employee on payroll.",
        citation=NSSF_CITATION,
    ),
    ObligationDef(
        key="housing_levy",
        name="Affordable Housing Levy",
        authority="Kenya Revenue Authority",
        frequency=MONTHLY,
        due_day=9,
        description="Deduct 1.5% of gross pay and add a matching 1.5% employer share, "
                    "remitted with PAYE.",
        filing_channel="KRA iTax",
        applies_when="You have at least one employee on payroll.",
        citation=HOUSING_LEVY_CITATION,
    ),
    ObligationDef(
        key="vat",
        name="VAT return and payment",
        authority="Kenya Revenue Authority",
        frequency=MONTHLY,
        due_day=20,
        description="File the VAT3 return on iTax and pay by the 20th. A nil return is "
                    "still required in a month with no sales.",
        filing_channel="KRA iTax (eTIMS invoices)",
        applies_when="You are VAT-registered, or your annual turnover reached KES 5 million.",
        nil_return_required=True,
        citation=VAT_CITATION,
    ),
    ObligationDef(
        key="turnover_tax",
        name="Turnover Tax return",
        authority="Kenya Revenue Authority",
        frequency=MONTHLY,
        due_day=20,
        description="File and pay turnover tax on gross sales by the 20th. A nil return "
                    "is required in a month with no sales.",
        filing_channel="KRA iTax",
        applies_when="Annual turnover between KES 1 million and KES 25 million and you are "
                     "not VAT-registered.",
        nil_return_required=True,
        citation=TURNOVER_TAX_CITATION,
    ),
    ObligationDef(
        key="county_permit",
        name="Single Business Permit renewal",
        authority="County Government",
        frequency=ANNUAL,
        due_day=31,
        due_month=3,
        description="Renew the unified/single business permit for the year. Nairobi County "
                    "sets a renewal deadline of 31 March; operating on an expired permit "
                    "is an offence.",
        filing_channel="County portal (Nairobi: NairobiPay / *647#)",
        applies_when="Every business premises, in every county.",
        citation=Citation(
            source="Nairobi City County business permit guidance",
            url="https://biasharaguide.co.ke/articles/single-business-permit/",
            legal_basis="County Governments Act, 2012; county finance acts",
            confidence=0.78,
        ),
    ),
    ObligationDef(
        key="annual_returns",
        name="Annual returns to the Registrar",
        authority="Business Registration Service",
        frequency=ANNUAL,
        due_day=30,
        due_month=6,
        description="File the company's annual return with the Registrar of Companies.",
        filing_channel="eCitizen / BRS",
        applies_when="You are a limited company.",
        citation=Citation(
            source="Business Registration Service annual returns",
            url="https://www.kenyalaw.co.ke/business-permits-licenses-kenya",
            legal_basis="Companies Act, 2015",
            confidence=0.7,
        ),
    ),
]

OBLIGATIONS_BY_KEY = {o.key: o for o in OBLIGATIONS}


# ---------------------------------------------------------------------------
# One-off cost of getting legal (used by the launch flow)
# ---------------------------------------------------------------------------

NAIROBI_PERMIT_FEE_BANDS = [
    {"label": "Small informal trader", "max_employees": 0, "fee": 3_500},
    {"label": "Small trader / shop (up to 4 employees)", "max_employees": 4, "fee": 4_000},
    {"label": "Medium business (5–10 employees)", "max_employees": 10, "fee": 15_200},
    {"label": "Large business (11–49 employees)", "max_employees": 49, "fee": 30_000},
    {"label": "Large business (50+ employees)", "max_employees": None, "fee": 100_000},
]
PERMIT_APPLICATION_FEE = 200

PERMIT_FEE_CITATION = Citation(
    source="Nairobi County permit fee bands (2026)",
    url="https://lawzana.com/articles/kenya/nairobi-county-business-permit-ubp-costs-steps-2026-waiver-159",
    legal_basis="Nairobi City County Finance Act",
    confidence=0.7,
    conflict="Fee bands vary by business activity as well as headcount and are "
             "reported inconsistently across sources. Treat as an estimate and "
             "confirm on the county portal.",
)

# Worth surfacing loudly — a founder would never know to ask.
ACTIVE_WAIVERS = [
    {
        "key": "nairobi_startup_permit_waiver_2026",
        "county": "Nairobi",
        "headline": "Nairobi waived business-permit fees for new startups in 2026",
        "detail": "The county announced a waiver of permit fees for newly launching "
                  "businesses. Confirm your eligibility on the county portal before "
                  "paying anything — this could take your permit cost to zero.",
        "citation": Citation(
            source="Nairobi County permit fee waiver announcement (January 2026)",
            url="https://lawzana.com/articles/kenya/nairobi-county-business-permit-ubp-costs-steps-2026-waiver-159",
            legal_basis="County executive announcement",
            confidence=0.6,
            conflict="Announced publicly; eligibility rules and end date were not "
                     "confirmed against a county gazette notice.",
        ),
    },
]


def permit_fee_estimate(employee_count: int) -> dict:
    band = NAIROBI_PERMIT_FEE_BANDS[-1]
    for candidate in NAIROBI_PERMIT_FEE_BANDS:
        if candidate["max_employees"] is None or employee_count <= candidate["max_employees"]:
            band = candidate
            break
    return {
        "band": band["label"],
        "permit_fee": band["fee"],
        "application_fee": PERMIT_APPLICATION_FEE,
        "total": band["fee"] + PERMIT_APPLICATION_FEE,
        "citation": PERMIT_FEE_CITATION.to_dict(),
    }


# ---------------------------------------------------------------------------
# Coverage — what we can honestly answer for
# ---------------------------------------------------------------------------

SUPPORTED_COUNTRIES = {"Kenya"}
# Obligations are national; only the county permit is local, and we hold real
# fee data for Nairobi alone. Everything else in Kenya still gets correct
# national obligations, with the permit flagged as county-specific.
COUNTIES_WITH_FEE_DATA = {"Nairobi"}


def coverage_for(country: str, county: str = None) -> dict:
    supported = country in SUPPORTED_COUNTRIES
    return {
        "country": country,
        "county": county,
        "supported": supported,
        "has_local_fee_data": county in COUNTIES_WITH_FEE_DATA if county else False,
        "message": (
            None if supported else
            f"UNLOCK does not yet cover {country}. We only publish obligations we can "
            f"source and keep current, and right now that is Kenya. We would rather tell "
            f"you that than guess."
        ),
    }
