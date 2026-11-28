"""Procedure sheet: one cited, versioned record per hospital (spec section 7)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Generic, Literal, TypeVar

from pydantic import (
    BaseModel,
    Field,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)

T = TypeVar("T")


class Layer(StrEnum):
    DOCUMENTED = "documented"
    REPORTED = "reported"


class SourceKind(StrEnum):
    HOSPITAL_WEB = "hospital_web"
    STATE_REPOSITORY = "state_repository"
    PATIENT_PHOTO = "patient_photo"
    IRS_990 = "irs_990"


class DocType(StrEnum):
    PHOTO_ID = "photo_id"
    PROOF_OF_INCOME = "proof_of_income"
    SOCIAL_SECURITY_LETTER = "social_security_letter"
    TAX_RETURN = "tax_return"
    PAY_STUBS = "pay_stubs"
    BANK_STATEMENTS = "bank_statements"
    PROOF_OF_RESIDENCY = "proof_of_residency"
    INSURANCE_CARD = "insurance_card"
    MEDICAID_DENIAL = "medicaid_denial"
    OTHER = "other"


class SheetStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    HELD = "held"


class SourceDoc(BaseModel):
    id: str
    kind: SourceKind
    url: str | None = None
    title: str = ""
    fetched_on: date
    sha256: str
    effective_date: date | None = None


class Cited(BaseModel, Generic[T]):
    """A fact plus where it came from. Documented facts quote their source exactly."""

    value: T
    layer: Layer = Layer.DOCUMENTED
    quote: str | None = None
    source_id: str | None = None
    checked_on: date
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    support_count: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check_layer(self) -> Cited[T]:
        if self.layer is Layer.DOCUMENTED and not (self.quote and self.source_id):
            raise ValueError("documented fields need a quote and a source_id")
        if self.layer is Layer.REPORTED and self.support_count < 1:
            raise ValueError("reported fields need support_count of at least 1")
        return self


class TierScope(StrEnum):
    # Baystate's Exhibit 1: the percentage comes off gross charges, and 0% off an insured
    # patient's co-payments, deductibles and co-insurance.
    GROSS_CHARGES = "gross_charges"


GROSS_CHARGES_LIMIT = (
    "This discount applies to the hospital's full charges. It does not reduce an insured "
    "patient's co-payments, deductibles or co-insurance."
)


# The conditions of a hospital's own program that Waive cannot check (Baystate's policy, pages 9 and
# 11-12), in plain sentences of 14 words or fewer that every reader shows beside the tier. Neutral
# voice: the packet letter is addressed to the hospital.
def residency_condition(counties: list[str]) -> str:
    """The residency sentence, e.g. for Baystate's four counties: "This hospital's own program
    is for residents of Franklin, Hampden, Hampshire or Worcester County."."""
    area = counties[0] if len(counties) == 1 else f"{', '.join(counties[:-1])} or {counties[-1]}"
    return f"This hospital's own program is for residents of {area} County."


# shortcut: names Massachusetts' programs, the only state with a sheet that sets state_first; give
# it the state's names when another state's sheet needs it.
STATE_FIRST_CONDITION = (
    "People first apply for MassHealth or another State Program, or the Health Safety Net. "
    "That application also counts as the application to the hospital's own program. No "
    "separate hospital application is needed."
)


# Baystate's page 9, said as the policy says it. Whether being found eligible for a State Program
# or the Health Safety Net ends this help is not settled by the text (page 9 and pages 11 to 12
# against page 7 and page 10 (a) to (d)): STATE_QUALIFIED_CONDITION is said beside it, and the
# hospital decides. "State Program" is the policy's defined term (pages 7 to 8), which does not
# include the Health Safety Net.
# A template: the sentence is the policy's own words, filled from the field's quote.
OTHER_COVERAGE_CONDITION = 'The policy says: "{quote}"'
STATE_QUALIFIED_CONDITION = (
    "The policy also lists cases where it may still help. These include people who qualify for "
    "a State Program or the Health Safety Net. The hospital decides."
)
# Page 10: "must be approved by the BH Senior Vice President of Finance or his or her designee".
APPROVAL_CONDITION = "Final approval is made by the hospital."
# Page 9, clause (2): said when the bill shows an insurance payment and the table gives 100%.
COST_SHARING_CONDITION = (
    "The bill shows an insurance payment. The policy links co-payment help to State Programs "
    "and the Health Safety Net. For private or job insurance, the hospital decides."
)
# Page 10 (g) and page 9: said above the top of the table, never "not eligible".
ABOVE_TABLE_ROUTES = (
    "The policy names hardship help and a prompt-payment discount you can ask about."
)
# Page 4: who answers questions about the policy, said to someone not sure of their county.
COUNSELING_CONDITION = (
    "The hospital's counseling office can tell you if you live in its service area."
)
# The conditions of a hospital's own program, by sheet field (each a Cited[bool]): the plain
# sentence every reader shows beside the answer, with the field's quote. FOLDED ones are on the
# atlas page, the check page and the packet in full, and folded away under the result card.
POLICY_CONDITIONS: dict[str, str] = {
    "eligibility.approval_required": APPROVAL_CONDITION,
    "eligibility.other_coverage_excluded": OTHER_COVERAGE_CONDITION,
    "eligibility.state_qualified_cases": STATE_QUALIFIED_CONDITION,
    "eligibility.prompt_pay_not_combined": (
        "This help cannot be combined with the hospital's prompt-payment discount."
    ),
    "eligibility.one_year_all_balances": (
        "An approval lasts one year unless a change in income or insurance ends it. It applies "
        "to all balances for covered care, including accounts at collection agencies."
    ),
    "eligibility.physician_bills": (
        "Doctors' bills are generally not part of this program. Ask the doctor's billing office."
    ),
    "eligibility.covered_services_only": (
        "Only medically necessary care from providers on the hospital's covered list is included."
    ),
    "eligibility.patient_duties": (
        "Patients must help the hospital check their finances and give documents on time. They "
        "must report the state's decisions and any change in their finances."
    ),
}
FOLDED_CONDITIONS = frozenset(
    {
        "eligibility.prompt_pay_not_combined",
        "eligibility.one_year_all_balances",
        "eligibility.physician_bills",
        "eligibility.covered_services_only",
        "eligibility.patient_duties",
    }
)


class DiscountTier(BaseModel):
    min_fpl_exclusive: Decimal = Field(ge=0)
    max_fpl_inclusive: Decimal = Field(gt=0)
    # A decimal, as policies write it: an integer truncated Lowell General's 63.28% and Berkshire's
    # 46.07% (220063, 220046), and the verifier then found neither number in its quote (7.15b).
    discount_percent: Decimal = Field(ge=1, le=99, max_digits=5, decimal_places=2)
    # What the percentage comes off; None, as on every sheet before this field: the whole bill.
    applies_to: TierScope | None = None
    # A test the band adds, in plain words ("medical expenses exceed 30% of income", MGB).
    condition: str | None = Field(default=None, min_length=3, max_length=200)

    @property
    def limit(self) -> str | None:
        """The band's limits as plain sentences, None for a band on the whole bill."""
        parts = []
        if self.applies_to is TierScope.GROSS_CHARGES:
            parts.append(GROSS_CHARGES_LIMIT)
        if self.condition:
            parts.append(f"The policy gives this discount only if {self.condition}.")
        return " ".join(parts) or None

    @model_serializer(mode="wrap")
    def _old_shape_when_unlimited(self, handler: Any) -> Any:
        """A band without the new fields dumps as it did before them, so stored sheets, exports
        and diffs of every older sheet stay byte for byte the same."""
        data = handler(self)
        for name in ("applies_to", "condition"):
            if data.get(name) is None:
                data.pop(name, None)
        return data

    @field_validator("discount_percent", mode="before")
    @classmethod
    def _whole_percent_as_written(cls, value: Any) -> Any:
        """75, never 75.00 or 7.5E+1 (Decimal.normalize writes 90 as 9E+1): a whole percentage
        is kept without decimals, so the sheet and the answers print it as the policy does."""
        if isinstance(value, bool) or not isinstance(value, int | float | str | Decimal):
            return value
        try:
            number = Decimal(str(value).strip().rstrip("%"))
        except InvalidOperation:
            return value
        if number.is_finite() and number == number.to_integral_value():
            return number.quantize(Decimal(1))
        return number

    @field_serializer("discount_percent", when_used="json")
    def _percent_as_a_number(self, value: Decimal) -> int | float:
        """Stored sheets and the public exports keep a number (75, 63.28), never a string."""
        return int(value) if value == value.to_integral_value() else float(value)


class Eligibility(BaseModel):
    free_care_max_fpl: Cited[Decimal] | None = None
    discount_tiers: Cited[list[DiscountTier]] | None = None
    # The highest income (% FPL) at which the documents offer any help, when they state no
    # free-care band and no table (decision 7.9a-2, task 7.14): "up to 300% of the Federal
    # Poverty Guidelines may qualify for financial assistance". The hospital decides the amount.
    assistance_ceiling_fpl: Cited[Decimal] | None = None
    asset_test: Cited[bool] | None = None
    residency: Cited[list[str]] | None = None
    # The counties, in the hospital's own state, whose residents its own program covers (Baystate,
    # page 9: "Franklin, Hampden, Hampshire and Worcester counties"). Waive asks no county and no
    # home state (a case's state is the hospital's), so readers say it as a condition, and the
    # evaluator never denies on it.
    residency_counties: Cited[list[str]] | None = None
    # True: people eligible for health coverage through an employer (their own or a family
    # member's) or a state program are not eligible for the hospital's own program (Baystate,
    # page 9). Waive asks no such question, so readers say it as a condition.
    other_coverage_excluded: Cited[bool] | None = None
    # More of the hospital's own program, each True with its quote (POLICY_CONDITIONS gives the
    # sentence): final approval by the hospital (Baystate page 10); the policy's cases where
    # people who qualify for a State Program or the Health Safety Net may still be helped
    # (pages 7 and 10); not combined with a prompt-payment discount (page 9); one year, all
    # balances (page 15); doctors' bills (page 4); covered providers (page 7); the patient's
    # duties (pages 11, 13, 14, 15).
    approval_required: Cited[bool] | None = None
    state_qualified_cases: Cited[bool] | None = None
    prompt_pay_not_combined: Cited[bool] | None = None
    one_year_all_balances: Cited[bool] | None = None
    physician_bills: Cited[bool] | None = None
    covered_services_only: Cited[bool] | None = None
    patient_duties: Cited[bool] | None = None
    # Said only in some answers: help with co-payments is tied to State Programs and the Health
    # Safety Net (page 9, clause (2)), for a bill showing an insurance payment; and the routes
    # the policy names above the top of its table (page 10 (g), page 9).
    cost_sharing_scope: Cited[bool] | None = None
    above_table_routes: Cited[bool] | None = None
    insured_patients_covered: Cited[bool] | None = None
    min_balance: Cited[Decimal] | None = None
    services_excluded: Cited[list[str]] | None = None

    @model_validator(mode="after")
    def _check_tiers(self) -> Eligibility:
        if self.discount_tiers is None:
            return self
        tiers = self.discount_tiers.value
        for tier in tiers:
            if tier.max_fpl_inclusive <= tier.min_fpl_exclusive:
                raise ValueError("each discount tier needs max above min")
        for lower, upper in zip(tiers, tiers[1:], strict=False):
            if upper.min_fpl_exclusive < lower.max_fpl_inclusive:
                raise ValueError("discount tiers must be ascending and must not overlap")
        return self


class StateProgram(BaseModel):
    name: str
    how_to_apply: str


class Programs(BaseModel):
    presumptive: Cited[list[str]] | None = None
    state_programs: Cited[list[StateProgram]] | None = None
    # True: the hospital's own program helps only people the state programs do not cover, the
    # patient applies to those first, and that application is also the application to the
    # hospital's program (Baystate, pages 11-12). Kept apart from state_programs, which the state
    # overlay rewrites (overlays.run_overlay).
    state_first: Cited[bool] | None = None


class SubmitMethod(BaseModel):
    kind: Literal["mail", "fax", "email", "portal", "in_person", "phone"]
    detail: str


class Apply(BaseModel):
    # The policy names the office that answers questions about it (Baystate, page 4).
    counseling_office: Cited[bool] | None = None
    form_url: Cited[str] | None = None
    form_version: Cited[str] | None = None
    documents_required: Cited[list[DocType]] | None = None
    # Documents hospitals asked patients for that the policy text does not list (layer reported).
    documents_reported: Cited[list[DocType]] | None = None
    submit_methods: Cited[list[SubmitMethod]] | None = None
    window_days_from_first_bill: Cited[int] | None = None
    decision_days: Cited[int] | None = None
    decision_days_reported: Cited[int] | None = None


class Collections(BaseModel):
    eca_wait_days: Cited[int] | None = None
    collection_agencies: Cited[list[str]] | None = None


class Contacts(BaseModel):
    phone: Cited[str] | None = None
    hours: Cited[str] | None = None
    languages: Cited[list[str]] | None = None


class Coverage(BaseModel):
    facilities: Cited[list[str]] | None = None
    provider_list_url: Cited[str] | None = None
    # The 501(r)(4) list of providers whose care the FAP covers (physician groups, anesthesia,
    # radiology). A bill from a payee named here is inside the policy; other non-hospital
    # payees are not (task 9.12).
    covered_providers: Cited[list[str]] | None = None


class HospitalRef(BaseModel):
    ccn: str
    name: str
    city: str
    state: str = Field(min_length=2, max_length=2)
    zip: str
    phone: str | None = None
    ownership: str
    website_domain: str | None = None
    system: str | None = None


SECTIONS = ("eligibility", "programs", "apply", "collections", "contacts", "coverage")
CORE_FIELDS = (
    "eligibility.free_care_max_fpl",
    "eligibility.discount_tiers",
    "apply.form_url",
    "apply.documents_required",
    "apply.submit_methods",
    "contacts.phone",
)


class ProcedureSheet(BaseModel):
    hospital: HospitalRef
    version: int = Field(ge=1)
    status: SheetStatus = SheetStatus.DRAFT
    eligibility: Eligibility = Field(default_factory=Eligibility)
    programs: Programs = Field(default_factory=Programs)
    apply: Apply = Field(default_factory=Apply)
    collections: Collections = Field(default_factory=Collections)
    contacts: Contacts = Field(default_factory=Contacts)
    coverage: Coverage = Field(default_factory=Coverage)
    sources: list[SourceDoc] = Field(default_factory=list)
    accuracy: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_sources(self) -> ProcedureSheet:
        known = {source.id for source in self.sources}
        for path, cited in self.field_paths():
            if cited.source_id is not None and cited.source_id not in known:
                raise ValueError(f"{path} cites unknown source {cited.source_id}")
        return self

    def field_paths(self) -> list[tuple[str, Cited[Any]]]:
        found: list[tuple[str, Cited[Any]]] = []
        for section_name in SECTIONS:
            section = getattr(self, section_name)
            for field_name in type(section).model_fields:
                value = getattr(section, field_name)
                if isinstance(value, Cited):
                    found.append((f"{section_name}.{field_name}", value))
        return found

    def completeness(self) -> float:
        present = {path for path, _ in self.field_paths()}
        return sum(1 for path in CORE_FIELDS if path in present) / len(CORE_FIELDS)
