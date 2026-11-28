"""Every published sheet scored at household sizes 1 to 8 (`waive atlas selfcheck`).

For each sheet and each household size, incomes just below, at and just above each of the
sheet's own thresholds (the free-care limit, each band's edges, the assistance ceiling when it is
the sheet's only rule) go through evaluate_eligibility. The answer must be the one the sheet's own
table gives at that income, as a percentage of the poverty guideline for that size. The
guidelines here are written out for 1 to 8 people, a code path apart from waive.rules.fpl, so a
household of 5 to 8 scored against the 4-person figure fails.

It checks each sheet against itself and the evaluator, not against the hospital's documents: a
wrong number read from a policy passes here, as long as the evaluator applies it as written.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from waive.atlas.schema import ProcedureSheet, SheetStatus
from waive.rules.eligibility import Household, Tier, evaluate_eligibility

SCOPE = (
    "This checks each sheet against itself and the evaluator, not against the hospital's documents."
)
SIZES = range(1, 9)
# The 2026 poverty guidelines for 1 to 8 people, written out from rules/data/fpl_2026.json (base
# plus the per-person step; HHS figures verified 2026-10-02 there). A test keeps them equal.
GUIDELINES_2026: dict[str, tuple[int, ...]] = {
    "contiguous": (15960, 21640, 27320, 33000, 38680, 44360, 50040, 55720),
    "AK": (19950, 27050, 34150, 41250, 48350, 55450, 62550, 69650),
    "HI": (18360, 24890, 31420, 37950, 44480, 51010, 57540, 64070),
}
# The evaluator's precision: fpl_percent rounds to hundredths of a percent.
STEP = Decimal("0.01")


@dataclass(frozen=True)
class Failure:
    ccn: str
    size: int
    percent: Decimal
    expected: str
    got: str


@dataclass
class Report:
    sheets: int = 0
    cases: int = 0
    failures: list[Failure] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Nothing checked is a failure too: an empty data directory must not pass a release."""
        return self.cases > 0 and not self.failures


def guideline(size: int, state: str) -> Decimal:
    return Decimal(GUIDELINES_2026.get(state.upper(), GUIDELINES_2026["contiguous"])[size - 1])


def _only_ceiling(sheet: ProcedureSheet) -> bool:
    rules = sheet.eligibility
    tiers = rules.discount_tiers.value if rules.discount_tiers else []
    return (
        rules.free_care_max_fpl is None and not tiers and rules.assistance_ceiling_fpl is not None
    )


def thresholds(sheet: ProcedureSheet) -> list[Decimal]:
    rules = sheet.eligibility
    found = []
    if rules.free_care_max_fpl is not None:
        found.append(rules.free_care_max_fpl.value)
    for tier in rules.discount_tiers.value if rules.discount_tiers else []:
        found += [tier.min_fpl_exclusive, tier.max_fpl_inclusive]
    if _only_ceiling(sheet):
        assert rules.assistance_ceiling_fpl is not None
        found.append(rules.assistance_ceiling_fpl.value)
    return sorted(set(found))


def expected(sheet: ProcedureSheet, percent: Decimal) -> tuple[Tier, Decimal | None]:
    """The sheet's own answer at `percent` of the poverty line: a band where one names it (bands
    first, as the policies' tables are the specific answer), then free care, then nothing known
    below the top of the table, and no help above it."""
    rules = sheet.eligibility
    if _only_ceiling(sheet):
        assert rules.assistance_ceiling_fpl is not None
        within = percent <= rules.assistance_ceiling_fpl.value
        return (Tier.ASSISTANCE if within else Tier.NOT_ELIGIBLE), None
    tiers = rules.discount_tiers.value if rules.discount_tiers else []
    for tier in tiers:
        low = tier.min_fpl_exclusive
        if (percent >= low if low == 0 else percent > low) and percent <= tier.max_fpl_inclusive:
            return Tier.DISCOUNT, tier.discount_percent
    free = rules.free_care_max_fpl
    if free is not None and percent <= free.value:
        return Tier.FREE, Decimal(100)
    top = max(tier.max_fpl_inclusive for tier in tiers) if tiers else free.value if free else None
    # Above the top of a table whose policy names other routes, the table has no row: no denial.
    routes = rules.above_table_routes is not None and rules.above_table_routes.value
    above = Tier.UNKNOWN if routes else Tier.NOT_ELIGIBLE
    return (Tier.UNKNOWN if top is not None and percent <= top else above), None


def _answer(tier: Tier, percent: Decimal | None) -> str:
    return tier.value if percent is None else f"{tier.value} {percent}%"


def selfcheck(sheets: Iterable[ProcedureSheet]) -> Report:
    report = Report()
    for sheet in sheets:
        if sheet.status is not SheetStatus.PUBLISHED:
            continue
        report.sheets += 1
        state = sheet.hospital.state
        residency = sheet.eligibility.residency
        if residency is not None and state.upper() not in {s.upper() for s in residency.value}:
            continue  # the sheet answers its own state's households with a residency denial
        points = sorted({t + step for t in thresholds(sheet) for step in (-STEP, 0, STEP)})
        for size in SIZES:
            for percent in (p for p in points if p >= 0):
                income = guideline(size, state) * percent / 100
                got = evaluate_eligibility(sheet, Household(size, income, state))
                want = expected(sheet, percent)
                report.cases += 1
                if (got.tier, got.discount_percent) != want or got.fpl_percent != percent:
                    report.failures.append(
                        Failure(
                            sheet.hospital.ccn,
                            size,
                            percent,
                            f"{_answer(*want)} at {percent}%",
                            f"{_answer(got.tier, got.discount_percent)} at {got.fpl_percent}%",
                        )
                    )
    return report
