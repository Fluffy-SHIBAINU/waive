"""Deterministic eligibility check against a procedure sheet (spec section 9, step 6)."""

from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum
from typing import Any

from waive.atlas.schema import (
    ABOVE_TABLE_ROUTES,
    COST_SHARING_CONDITION,
    COUNSELING_CONDITION,
    POLICY_CONDITIONS,
    STATE_FIRST_CONDITION,
    Cited,
    ProcedureSheet,
    TierScope,
    residency_condition,
)
from waive.atlas.verify import shown_quote
from waive.rules.fpl import fpl_percent

ASSET_WARNING = "This hospital also looks at savings and other assets."
# The hospital's own program takes the state's application (schema.Programs.state_first).
STATE_FIRST_PATH = "programs.state_first"
# The counties the hospital's own program is for (schema.Eligibility.residency_counties).
RESIDENCY_PATH = "eligibility.residency_counties"
# Not for people eligible for employer or State Program coverage (Eligibility.other_coverage_excluded).
OTHER_COVERAGE_PATH = "eligibility.other_coverage_excluded"
# The answers to "Which county do you live in?" besides a listed county, and to "Can you get
# health insurance through a job, yours or a family member's?" (asked where the sheet has
# Eligibility.other_coverage_excluded). "I'm not sure" is UNSURE for both.
COUNTY_OTHER = "other"
UNSURE = COUNTY_UNSURE = "unsure"
EMPLOYER_YES = "yes"
EMPLOYER_NO = "no"
COUNTY_MISSING = "the county you live in"
EMPLOYER_MISSING = "whether you can get health insurance through a job"
# Final approval by the hospital (Eligibility.approval_required, Baystate page 10): an answer on
# such a sheet says what the table shows for people who qualify, never how likely help is.
APPROVAL_PATH = "eligibility.approval_required"
COST_SHARING_PATH = "eligibility.cost_sharing_scope"
ABOVE_TABLE_PATH = "eligibility.above_table_routes"
# Answered "Yes" to the job-coverage question: no positive answer from this program, and never a
# flat "not eligible" (the owner's wording of 2026-11-27, to confirm; keep it in this one place).
EMPLOYER_YES_TEXT = (
    'This program may not be available to you. The policy says: "{quote}" You can still apply '
    "and ask the hospital."
)
# shortcut: names Massachusetts' programs, the only state with a sheet that lists counties.
OTHER_ROUTES = (
    "Massachusetts residents can still apply to MassHealth or the Health Safety Net.",
    "You can also ask the hospital's billing office about a payment plan.",
)
# The bill shows an insurance payment and the band comes off full charges only (TierScope).
INSURED_WARNING = (
    "The bill shows a payment from insurance, so what is left is likely co-payments, "
    "deductibles or co-insurance, which this discount does not reduce."
)


class Tier(StrEnum):
    FREE = "free"
    DISCOUNT = "discount"
    # Help exists, under an assistance ceiling, and the hospital decides how much (7.9a-2).
    ASSISTANCE = "assistance"
    # A QMB or Medicaid card: federal law forbids billing the cost-sharing at all (9.12).
    NOT_OWED = "not_owed"
    # The bill comes from a payee outside the hospital's policy: physician group, ambulance.
    NOT_COVERED = "not_covered"
    NOT_ELIGIBLE = "not_eligible"
    NEEDS_INFO = "needs_info"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Household:
    size: int
    annual_income: Decimal | None
    state: str
    programs: tuple[str, ...] = ()
    # Waive asks no insurance question: True when the bill shows an insurance payment, False only
    # when known uninsured, None when it cannot tell.
    insured: bool | None = None
    # The answer to "Which county do you live in?", asked only when the sheet lists counties: a
    # listed county, COUNTY_OTHER or COUNTY_UNSURE; None when it was not asked.
    county: str | None = None
    # The answer to the job-coverage question, asked only when the sheet excludes people who can
    # get employer coverage: EMPLOYER_YES, EMPLOYER_NO or UNSURE; None when it was not asked.
    employer: str | None = None


@dataclass(frozen=True)
class Reason:
    text: str
    field_path: str
    quote: str | None
    source_id: str | None


@dataclass(frozen=True)
class EligibilityResult:
    tier: Tier
    fpl_percent: Decimal | None = None
    discount_percent: Decimal | None = None
    reasons: tuple[Reason, ...] = ()
    missing: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    # The matched band's limits in plain words (DiscountTier.limit): the discount may not reduce
    # what this person owes, so no message may promise that it does.
    limit: str | None = None
    # Conditions of the hospital's own program Waive cannot check (where the patient lives, the
    # state application first), each with its quote: every reader says them beside the tier.
    conditions: tuple[Reason, ...] = ()

    @property
    def state_first(self) -> bool:
        """The hospital's own program takes the state's application, with no form of its own."""
        return any(reason.field_path == STATE_FIRST_PATH for reason in self.conditions)

    # The conditions Waive asks about that this case has not answered (a case from before the
    # questions): the answer reads "Possible" until they are.
    unanswered: tuple[str, ...] = ()

    @property
    def needs_approval(self) -> bool:
        """The hospital gives final approval (Baystate page 10): say what its table shows."""
        return any(reason.field_path == APPROVAL_PATH for reason in self.conditions)


def _reason(text: str, path: str, cited: Cited[Any]) -> Reason:
    return Reason(text=text, field_path=path, quote=cited.quote, source_id=cited.source_id)


CEILING_PATH = "eligibility.assistance_ceiling_fpl"


def _under_ceiling(
    ceiling: Cited[Decimal], percent: Decimal, warnings: tuple[str, ...]
) -> EligibilityResult:
    """The policy states only the income up to which any help is given (decision 7.9a-2): at or
    below it help exists and the hospital decides the amount; above it this policy gives none."""
    limit = ceiling.value
    if percent <= limit:
        text = (
            f"Income is {percent:.0f}% of the poverty line; assistance exists up to {limit:.0f}% "
            "of the poverty level, and the hospital decides the amount."
        )
        return EligibilityResult(
            Tier.ASSISTANCE,
            percent,
            None,
            (_reason(text, CEILING_PATH, ceiling),),
            warnings=warnings,
        )
    text = f"Income is {percent:.0f}% of the poverty line; this policy helps up to {limit:.0f}%."
    return EligibilityResult(
        Tier.NOT_ELIGIBLE, percent, None, (_reason(text, CEILING_PATH, ceiling),), warnings=warnings
    )


# The answers that say help is likely; a condition of the hospital's program goes beside each.
HELP_TIERS = (Tier.FREE, Tier.DISCOUNT, Tier.ASSISTANCE)


def program_conditions(sheet: ProcedureSheet) -> tuple[Reason, ...]:
    """The sheet's conditions of the hospital's own program, as plain sentences with quotes."""
    found = []
    counties = sheet.eligibility.residency_counties
    if counties is not None and counties.value:
        text = residency_condition(counties.value)
        found.append(_reason(text, RESIDENCY_PATH, counties))
    first = sheet.programs.state_first
    if first is not None and first.value:
        found.append(_reason(STATE_FIRST_CONDITION, STATE_FIRST_PATH, first))
    for path in POLICY_CONDITIONS:
        cited = getattr(sheet.eligibility, path.split(".")[1])
        if cited is not None and cited.value:
            found.append(_reason(condition_text(path, cited), path, cited))
    return tuple(found)


def condition_text(path: str, cited: Cited[Any]) -> str:
    """The condition's sentence; one said in the policy's own words takes the field's quote."""
    return POLICY_CONDITIONS[path].format(quote=shown_quote(cited.quote or ""))


INCOME_PATHS = ("eligibility.free_care_max_fpl", "eligibility.discount_tiers")


def _above_table(sheet: ProcedureSheet, result: EligibilityResult) -> EligibilityResult | None:
    """Above the top of a table whose policy names other routes (Baystate, page 10 (g) and page
    9): the table has no row there, which is not a "not eligible"."""
    routes = sheet.eligibility.above_table_routes
    if not (
        routes is not None
        and routes.value
        and result.tier is Tier.NOT_ELIGIBLE
        and result.reasons
        and result.reasons[0].field_path in INCOME_PATHS
    ):
        return None
    rules = sheet.eligibility
    tops = (
        [tier.max_fpl_inclusive for tier in rules.discount_tiers.value]
        if rules.discount_tiers
        else []
    )
    top = max([*tops, *([rules.free_care_max_fpl.value] if rules.free_care_max_fpl else [])])
    text = f"The hospital's table has no row above {top:.0f}%. {ABOVE_TABLE_ROUTES}"
    return EligibilityResult(
        Tier.UNKNOWN, result.fpl_percent, reasons=(_reason(text, ABOVE_TABLE_PATH, routes),)
    )


def evaluate_eligibility(sheet: ProcedureSheet, household: Household) -> EligibilityResult:
    result = _evaluate(sheet, household)
    if (above := _above_table(sheet, result)) is not None:
        return above
    # Every path, the presumptive one included; the tier and the numbers stay as they are.
    if result.tier not in HELP_TIERS or not (conditions := program_conditions(sheet)):
        return result
    # The patient's answers to the conditions Waive asks about (county, job coverage): each
    # meets its condition, rules this program out, or leaves it open. Unasked, it stays a
    # condition. The state-program half of page 9's exclusion is never asked: it stays one.
    met: list[Reason] = []
    failed: list[Reason] = []
    unsure: list[Reason] = []
    missing: list[str] = []
    rules = sheet.eligibility
    counties = rules.residency_counties
    if counties is not None and counties.value and household.county is not None:
        area = residency_condition(counties.value)
        if household.county in counties.value:
            met.append(
                _reason(f"Lives in {household.county} County. {area}", RESIDENCY_PATH, counties)
            )
        elif household.county == UNSURE:
            unsure.append(_reason(area, RESIDENCY_PATH, counties))
            missing.append(COUNTY_MISSING)
            office = sheet.apply.counseling_office
            if office is not None and office.value:
                unsure.append(_reason(COUNSELING_CONDITION, "apply.counseling_office", office))
        else:
            failed.append(_reason(area, RESIDENCY_PATH, counties))
    other = rules.other_coverage_excluded
    if other is not None and other.value and household.employer in (EMPLOYER_YES, UNSURE):
        if household.employer == UNSURE:
            text = condition_text(OTHER_COVERAGE_PATH, other)
            unsure.append(_reason(text, OTHER_COVERAGE_PATH, other))
            missing.append(EMPLOYER_MISSING)
        else:
            text = EMPLOYER_YES_TEXT.format(quote=shown_quote(other.quote or ""))
            failed.append(_reason(text, OTHER_COVERAGE_PATH, other))
    if failed:
        # Any "no" on a condition wins: no help from this program, and never a word on help
        # elsewhere being refused.
        return EligibilityResult(
            Tier.NOT_ELIGIBLE, result.fpl_percent, reasons=tuple(failed), warnings=OTHER_ROUTES
        )
    if unsure:
        # Then any "not sure": no answer either way from the hospital's own program.
        return EligibilityResult(
            Tier.NEEDS_INFO, result.fpl_percent, reasons=tuple(unsure), missing=tuple(missing)
        )
    rest = tuple(c for c in conditions if not (met and c.field_path == RESIDENCY_PATH))
    scope = rules.cost_sharing_scope
    if result.tier is Tier.FREE and household.insured and scope is not None and scope.value:
        # Page 9, clause (2) ties help with co-payments to State Programs and the Health Safety
        # Net; for other insurance the policy does not say, so the hospital decides.
        rest = (*rest, _reason(COST_SHARING_CONDITION, COST_SHARING_PATH, scope))
    unanswered = tuple(
        path
        for path, cited, answer in (
            (RESIDENCY_PATH, counties, household.county),
            (OTHER_COVERAGE_PATH, other, household.employer),
        )
        if cited is not None and cited.value and answer is None
    )
    return replace(result, reasons=(*result.reasons, *met), conditions=rest, unanswered=unanswered)


# The conditions whose answers the household step asks for.
ANSWERED_PATHS = (RESIDENCY_PATH, OTHER_COVERAGE_PATH)


def ruled_out(result: EligibilityResult) -> bool:
    """An answer (another county, job coverage) rules out the hospital's own program."""
    return result.tier is Tier.NOT_ELIGIBLE and _on_answer(result)


def undecided(result: EligibilityResult) -> bool:
    """An answer of "I'm not sure" leaves the hospital's own program open."""
    return result.tier is Tier.NEEDS_INFO and _on_answer(result)


def above_table(result: EligibilityResult) -> bool:
    """An income above the top of a table whose policy names other routes: no row, no denial."""
    return (
        result.tier is Tier.UNKNOWN
        and bool(result.reasons)
        and result.reasons[0].field_path == ABOVE_TABLE_PATH
    )


def _on_answer(result: EligibilityResult) -> bool:
    return bool(result.reasons) and result.reasons[0].field_path in ANSWERED_PATHS


def _evaluate(sheet: ProcedureSheet, household: Household) -> EligibilityResult:
    eligibility = sheet.eligibility
    warnings: tuple[str, ...] = ()
    if eligibility.asset_test is not None and eligibility.asset_test.value:
        warnings = (ASSET_WARNING,)

    residency = eligibility.residency
    if residency is not None:
        allowed = {state.upper() for state in residency.value}
        if household.state.upper() not in allowed:
            text = f"The policy covers residents of {', '.join(residency.value)}."
            return EligibilityResult(
                Tier.NOT_ELIGIBLE,
                reasons=(_reason(text, "eligibility.residency", residency),),
                warnings=warnings,
            )

    free_limit = eligibility.free_care_max_fpl
    tiers = eligibility.discount_tiers
    has_tiers = tiers is not None and bool(tiers.value)
    # With a free-care band or a table those decide, as they always have; the ceiling is the
    # answer only when it is the one income rule the documents give (decision 7.9a-2).
    ceiling = None if free_limit is not None or has_tiers else eligibility.assistance_ceiling_fpl

    presumptive = sheet.programs.presumptive
    if presumptive is not None:
        listed = {program.lower(): program for program in presumptive.value}
        matches = [listed[p.lower()] for p in household.programs if p.lower() in listed]
        if matches and ceiling is not None:
            # The documents state no amount for anyone, so enrollment cannot promise free care.
            text = (
                f"People enrolled in {matches[0]} qualify for assistance without an income check; "
                "the hospital decides the amount."
            )
            return EligibilityResult(
                Tier.ASSISTANCE,
                reasons=(_reason(text, "programs.presumptive", presumptive),),
                warnings=warnings,
            )
        if matches:
            text = f"People enrolled in {matches[0]} qualify for free care without an income check."
            return EligibilityResult(
                Tier.FREE,
                discount_percent=Decimal(100),
                reasons=(_reason(text, "programs.presumptive", presumptive),),
                warnings=warnings,
            )

    if free_limit is None and not has_tiers and ceiling is None:
        return EligibilityResult(
            Tier.UNKNOWN, missing=("hospital income limits",), warnings=warnings
        )
    if household.annual_income is None:
        return EligibilityResult(Tier.NEEDS_INFO, missing=("household income",), warnings=warnings)

    percent = fpl_percent(household.annual_income, household.size, household.state)
    if ceiling is not None:
        return _under_ceiling(ceiling, percent, warnings)
    # Paid bands first: a documented band is the specific answer for the incomes it names, so a
    # free-care limit misread from an eligibility ceiling can never turn "85% off" into "free".
    if tiers is not None and has_tiers:
        for tier in tiers.value:
            lower = tier.min_fpl_exclusive
            # A band written "0 – 400%" starts at no income at all; "0" is inclusive there.
            above_lower = percent >= lower if lower == 0 else percent > lower
            if above_lower and percent <= tier.max_fpl_inclusive:
                text = (
                    f"Income is {percent:.0f}% of the poverty line; the policy gives a "
                    f"{tier.discount_percent}% discount between {tier.min_fpl_exclusive:.0f}% "
                    f"and {tier.max_fpl_inclusive:.0f}%."
                )
                if tier.limit:
                    text = f"{text} {tier.limit}"
                # Never a denial on a photo-read payment: the policy still discounts any part
                # of the bill at full charges, so the answer stays a discount with the limit said.
                if tier.applies_to is TierScope.GROSS_CHARGES and household.insured:
                    warnings = (*warnings, INSURED_WARNING)
                return EligibilityResult(
                    Tier.DISCOUNT,
                    percent,
                    tier.discount_percent,
                    (_reason(text, "eligibility.discount_tiers", tiers),),
                    warnings=warnings,
                    limit=tier.limit,
                )

    if free_limit is not None and percent <= free_limit.value:
        text = (
            f"Income is {percent:.0f}% of the poverty line; "
            f"free care covers up to {free_limit.value:.0f}%."
        )
        return EligibilityResult(
            Tier.FREE,
            percent,
            Decimal(100),
            (_reason(text, "eligibility.free_care_max_fpl", free_limit),),
            warnings=warnings,
        )

    if tiers is not None and has_tiers:
        top = max(tier.max_fpl_inclusive for tier in tiers.value)
        cited: Cited[Any] = tiers
        path = "eligibility.discount_tiers"
    else:
        assert free_limit is not None
        top = free_limit.value
        cited = free_limit
        path = "eligibility.free_care_max_fpl"
    if percent <= top:
        # Below the lowest documented band, or in a gap between bands: the sheet is silent here
        # (often an extraction that kept only the paid bands), so the answer is "not yet known",
        # never a confident denial for the poorest households.
        text = (
            f"Income is {percent:.0f}% of the poverty line; the policy text we have does not "
            f"say what happens at {percent:.0f}%."
        )
        return EligibilityResult(
            Tier.UNKNOWN,
            percent,
            None,
            (_reason(text, path, cited),),
            missing=(f"hospital rules for incomes around {percent:.0f}% of the poverty line",),
            warnings=warnings,
        )
    text = f"Income is {percent:.0f}% of the poverty line; this policy helps up to {top:.0f}%."
    return EligibilityResult(
        Tier.NOT_ELIGIBLE, percent, None, (_reason(text, path, cited),), warnings=warnings
    )
