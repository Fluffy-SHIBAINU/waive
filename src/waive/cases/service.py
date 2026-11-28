"""Case lifecycle: start, read bill, confirm, household, evaluate, approve, delete (spec §9)."""

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from waive.ai.client import AIClient
from waive.atlas import repo
from waive.atlas.schema import DocType
from waive.cases.extract import BillExtract, drop_ssn, extract_bill, extract_income
from waive.cases.images import prepare_image
from waive.cases.match import MatchCandidate, fap_domain, is_confident, match_hospital
from waive.cases.vault import FieldCipher, Scope, TokenSigner
from waive.db import AccountCaseRow, CaseRow, ReviewItemRow
from waive.learning.hashing import case_hash
from waive.rules.coverage import (
    OUTSIDE_FAP,
    Route,
    cost_sharing_protected,
    cost_sharing_result,
    medicaid_name,
    payee_route,
)
from waive.rules.deadlines import Deadlines, deadlines_for
from waive.rules.eligibility import (
    EligibilityResult,
    Household,
    Tier,
    evaluate_eligibility,
    ruled_out,
)
from waive.rules.explain import caregiver_summary, senior_message

SENIOR_TTL = timedelta(days=90)
CAREGIVER_TTL = timedelta(days=365)
DEFAULT_DOCUMENTS = [DocType.PHOTO_ID, DocType.PROOF_OF_INCOME]
# Paid reads one case may ask for per UTC day, by photo kind. A real household never needs more,
# and one senior link must not be a free meter on the vision model (spec §11).
READ_LIMITS = {"bill": 5, "income": 5, "paper": 10}
# The answers a hospital's decision can confirm or contradict (spec §10): the case is evaluated
# and its prediction kept for the learning loop.
PREDICTED_TIERS = frozenset({Tier.FREE, Tier.DISCOUNT, Tier.ASSISTANCE, Tier.NOT_ELIGIBLE})


class TooManyReads(RuntimeError):
    """A case asked the paid reader more often today than READ_LIMITS allows."""


def count_read(sealed: dict[str, Any], kind: str, today: date) -> None:
    """Record one paid read of `kind` for today in the sealed blob, or refuse it. Callers do this
    before the model is asked and save the blob at once, so a failed read still counts."""
    reads = sealed.setdefault("reads", {})
    day = today.isoformat()
    today_reads = [stamp for stamp in reads.get(kind, []) if stamp == day]
    if len(today_reads) >= READ_LIMITS[kind]:
        raise TooManyReads(f"{READ_LIMITS[kind]} {kind} photos were already read today")
    reads[kind] = [*today_reads, day]


@dataclass
class CaseContext:
    session: Session
    ai: AIClient
    cipher: FieldCipher
    signer: TokenSigner
    today: date


@dataclass(frozen=True)
class CaseLinks:
    case_id: str
    senior_token: str
    caregiver_token: str


# What the result leads to (task 9.12): the hospital's FAP application, a cost-sharing complaint
# (QMB or Medicaid), a request to the payee's own assistance program, or a SHIP Medicare appeal.
NextStep = Literal["fap", "cost_sharing", "payee_request", "ship"]


@dataclass
class CaseView:
    case_id: str
    status: str
    state: str = "MA"
    hospital_name: str | None = None
    ccn: str | None = None
    candidates: list[MatchCandidate] = field(default_factory=list)
    bill: BillExtract | None = None
    household_size: int | None = None
    annual_income: Decimal | None = None
    tier: Tier | None = None
    senior_text: str = ""
    # The same answer for someone who holds the full link and works without a helper.
    own_text: str = ""
    caregiver_text: str = ""
    deadlines: Deadlines | None = None
    missing: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    needs_scouting: bool = False
    # The hospital has a sheet, but its newest version is held: still being checked, so there is
    # no answer from it (audit rules-correctness-9).
    under_review: bool = False
    result: EligibilityResult | None = None
    next_step: NextStep = "fap"
    # Who sent a bill the policy does not cover.
    payee_name: str | None = None
    # The bill was typed in, not photographed: the income step asks for no letter either.
    typed: bool = False
    # The hospital's own program takes the state's application, with no form of its own
    # (programs.state_first): what Waive makes for it is a letter.
    state_first: bool = False
    # The counties the hospital's own program is for (Eligibility.residency_counties): the
    # household step asks which one the patient lives in. `county` is the answer: a listed
    # county, "other" or "unsure"; None when it was not asked.
    counties: tuple[str, ...] = ()
    county: str | None = None
    # The job-coverage question (Eligibility.other_coverage_excluded): asked or not, and the
    # answer: "yes", "no" or "unsure"; None when it was not asked.
    asks_employer: bool = False
    employer: str | None = None

    @property
    def paper(self) -> str:
        """What the pages call what Waive makes: the hospital's form, or a letter (to another
        payee, a complaint, or to a hospital that takes the state's application)."""
        return "letter" if self.next_step != "fap" or self.state_first else "form"


@dataclass(frozen=True)
class CaseSummary:
    """What an account's history shows for one case."""

    case_id: str
    started: date
    hospital_name: str | None
    status: str
    # The hospital's decision once its answer was read ("approved", "denied", ...), else None.
    decision: str | None


def _load(ctx: CaseContext, row: CaseRow) -> dict[str, Any]:
    return ctx.cipher.decrypt(row.sealed) if row.sealed else {}


def _save(ctx: CaseContext, row: CaseRow, sealed: dict[str, Any]) -> None:
    row.sealed = ctx.cipher.encrypt(sealed)
    ctx.session.flush()


def _row(ctx: CaseContext, case_id: str) -> CaseRow:
    row = ctx.session.get(CaseRow, case_id)
    if row is None:
        raise KeyError(case_id)
    return row


def _unlocked(row: CaseRow, allow_approved: bool) -> None:
    """An approved case is the caregiver's signed deliverable (spec §9 step 9). The senior link
    only adds photos and sees the result, so a change after approval needs the caregiver's own
    correction form (`allow_approved`); papers from the hospital are not affected."""
    if row.status == "approved" and not allow_approved:
        raise PermissionError("this case is approved; only the caregiver can change it")


def _mint_links(ctx: CaseContext, row: CaseRow) -> CaseLinks:
    return CaseLinks(
        row.id,
        ctx.signer.mint(row.id, "senior", row.token_generation, SENIOR_TTL),
        ctx.signer.mint(row.id, "caregiver", row.token_generation, CAREGIVER_TTL),
    )


def limited_token(ctx: CaseContext, case_id: str) -> str:
    """A photo-only link for the case, minted when it is wanted ("Send the photo step to someone
    else") instead of being shown at the start. Nothing is stored: like every link it expires on
    its own and stops working when `relink` moves the generation."""
    row = _row(ctx, case_id)
    return ctx.signer.mint(row.id, "senior", row.token_generation, SENIOR_TTL)


def full_token(ctx: CaseContext, case_id: str) -> str:
    """A full link for the case, minted when its account opens it from the history (Phase 9):
    an account keeps which cases are its own, never their links. Like every link it lives as
    long as any full link and stops working when `relink` moves the generation."""
    row = _row(ctx, case_id)
    return ctx.signer.mint(row.id, "caregiver", row.token_generation, CAREGIVER_TTL)


def start_case(
    ctx: CaseContext, state: str, *, ccn: str | None = None, source: str | None = None
) -> CaseLinks:
    """A new case in `state`. With `ccn` the hospital is chosen before any photo (the start from
    a hospital page, `/start?ccn=`): its policy shows from the first step, and a bill the registry
    cannot match keeps it (`submit_bill`). `source` says where the start came from (/stats)."""
    row = CaseRow(
        id=uuid.uuid4().hex,
        state=state.upper(),
        ccn=ccn,
        source=source,
        status="new",
        token_generation=1,
    )
    ctx.session.add(row)
    ctx.session.flush()
    return _mint_links(ctx, row)


def relink(ctx: CaseContext, case_id: str) -> CaseLinks:
    """Revoke both links and mint fresh ones (spec §11: capability links are revocable). The
    generation moves, so every token minted before stops working at `authorize`; the case and
    its sealed data are untouched."""
    row = _row(ctx, case_id)
    row.token_generation += 1
    ctx.session.flush()
    return _mint_links(ctx, row)


def authorize(ctx: CaseContext, token: str, required: Scope) -> CaseRow:
    claims = ctx.signer.verify(token)
    if claims is None:
        raise PermissionError("link is invalid or expired")
    row = ctx.session.get(CaseRow, claims.case_id)
    if row is None or row.token_generation != claims.generation:
        raise PermissionError("link was revoked")
    if required == "caregiver" and claims.scope != "caregiver":
        raise PermissionError("this link cannot approve or delete")
    return row


# Open scout requests the queue holds at most; past it bills still get "needs scouting" and the
# caregiver's manual pick, but an anonymous loop cannot flood the admin queue (spec §11).
MAX_OPEN_SCOUT_REQUESTS = 200
# A case created but never photographed is purged after this long (anonymous POST /cases mints them).
ABANDONED_AFTER = timedelta(days=1)


def _request_key(name: str | None, domain: str | None, state: str | None) -> tuple[str, str]:
    return (" ".join((name or domain or "").lower().split()), (state or "").upper())


def request_scouting(session: Session, row: CaseRow, extract: BillExtract) -> ReviewItemRow | None:
    """Ask the scouts for a hospital the registry did not match. The request keeps only what the
    scheduler's matcher reads (the name as printed, the FAP site's bare domain, the state) plus the
    case's one-way hash, so it is deleted with the case (spec §11) and never holds an account URL.
    Bills naming the same hospital in the same state share one request that counts distinct
    cases. Nothing is filed when the bill named no hospital and no web address."""
    if not extract.hospital_name and not extract.fap_url:
        return None
    digest = case_hash(row.id)
    domain = fap_domain(extract.fap_url) or None
    key = _request_key(extract.hospital_name, domain, row.state)
    open_requests = [i for i in repo.open_review_items(session) if i.kind == "scout_request"]
    for item in open_requests:
        detail = item.detail or {}
        if (
            _request_key(detail.get("hospital_name"), detail.get("fap_url"), detail.get("state"))
            == key
        ):
            cases = list(detail.get("cases", []))
            if digest not in cases:
                cases.append(digest)
                item.detail = {**detail, "cases": cases, "count": len(cases)}
                session.flush()
            return item
    if len(open_requests) >= MAX_OPEN_SCOUT_REQUESTS:
        return None
    detail = {
        "hospital_name": extract.hospital_name,
        "fap_url": domain,
        "state": row.state,
        "cases": [digest],
        "count": 1,
    }
    return repo.add_review_item(session, None, "scout_request", detail)


def withdraw_scouting(session: Session, case_id: str) -> int:
    """Take the case out of every scout request it raised, whatever the item's status, and drop
    requests left with no case. Returns the number of requests touched."""
    digest = case_hash(case_id)
    touched = 0
    for item in session.scalars(select(ReviewItemRow).where(ReviewItemRow.kind == "scout_request")):
        cases = list((item.detail or {}).get("cases", []))
        if digest not in cases:
            continue
        cases.remove(digest)
        touched += 1
        if cases:
            item.detail = {**item.detail, "cases": cases, "count": len(cases)}
        else:
            session.delete(item)
    session.flush()
    return touched


def _fpl_band(percent: Decimal | None) -> str | None:
    if percent is None:
        return None
    for limit, label in ((100, "<=100"), (200, "101-200"), (300, "201-300"), (400, "301-400")):
        if percent <= limit:
            return label
    return ">400"


def deadline_anchor(bill: BillExtract) -> tuple[date, bool]:
    """(the date the 501(r) clocks start from, whether it is known to be the first bill's).
    A first-bill date entered by the caregiver wins; otherwise the photographed statement's date,
    confirmed only when the reader marked it as the first statement and it carries no collection
    language (a final notice is almost never the first bill)."""
    if bill.first_statement_date:
        return bill.first_statement_date, True
    assert bill.statement_date is not None
    return bill.statement_date, bill.is_first_statement is True and not bill.collection_notice


def _evaluate(ctx: CaseContext, row: CaseRow, sealed: dict[str, Any]) -> CaseView:
    bill = BillExtract.model_validate(sealed["bill"]) if "bill" in sealed else None
    household = sealed.get("household") or {}
    shown = CaseView(
        case_id=row.id,
        status=row.status,
        state=row.state,
        ccn=row.ccn,
        bill=bill,
        candidates=[MatchCandidate(**c) for c in sealed.get("candidates", [])],
        household_size=household.get("size"),
        annual_income=Decimal(household["annual_income"])
        if household.get("annual_income")
        else None,
        warnings=tuple(sealed.get("image_warnings", [])),
        needs_scouting=bool(sealed.get("needs_scouting")),
        typed=bool(sealed.get("typed")),
    )
    if row.ccn:
        hospital = repo.get_hospital(ctx.session, row.ccn)
        shown.hospital_name = hospital.name if hospital else None
    if row.status in {"new", "bill_read"}:
        return shown
    programs = tuple(household.get("programs", []))
    if cost_sharing_protected(programs):
        # Federal law, not the hospital's policy, decides: no sheet needed, no FAP deadline, and
        # no sheet prediction to learn from (task 9.12). The ban binds whoever sent the bill, so
        # an outside payee is named and the letter goes to it.
        name = shown.hospital_name or (bill.hospital_name if bill else None) or "the hospital"
        if bill and bill.payee_kind in OUTSIDE_FAP:
            shown.payee_name = bill.payee_name
        return _answered(ctx, row, shown, cost_sharing_result(), name, "cost_sharing")
    if row.ccn is None:
        return shown
    found = repo.published_sheet(ctx.session, row.ccn)
    if found is None:
        # A held sheet never answers, nor does the published version its hold withdrew.
        if repo.latest_sheet(ctx.session, row.ccn) is None:
            shown.needs_scouting = True
        else:
            shown.under_review = True
        return shown
    sheet, _ = found
    shown.state_first = bool(sheet.programs.state_first and sheet.programs.state_first.value)
    listed = sheet.eligibility.residency_counties
    shown.counties = tuple(listed.value) if listed else ()
    shown.county = household.get("county")
    excluded = sheet.eligibility.other_coverage_excluded
    shown.asks_employer = bool(excluded and excluded.value)
    shown.employer = household.get("employer")
    name = shown.hospital_name or sheet.hospital.name
    route = payee_route(sheet, bill) if bill else None
    if route is not None and route.result is not None:
        shown.payee_name = bill.payee_name if bill else None
        step: NextStep = "ship" if route.kind is Route.SHIP else "payee_request"
        return _answered(ctx, row, shown, route.result, name, step)
    result = evaluate_eligibility(
        sheet,
        Household(
            size=int(household.get("size") or 1),
            annual_income=shown.annual_income,
            state=row.state,
            programs=programs,
            county=household.get("county"),
            employer=household.get("employer"),
            # An insurance payment on the bill means insured; no payment proves nothing.
            insured=True if bill and bill.insurance_paid and bill.insurance_paid > 0 else None,
        ),
    )
    if route is not None and route.reason is not None:
        # A payee the policy names as covered: say so first, then the income answer.
        result = replace(result, reasons=(route.reason, *result.reasons))
    shown.result, shown.tier, shown.missing = result, result.tier, result.missing
    shown.senior_text = senior_message(result, name)
    shown.own_text = senior_message(result, name, alone=True)
    shown.caregiver_text = caregiver_summary(result, name)
    if bill and (bill.first_statement_date or bill.statement_date):
        anchor, confirmed = deadline_anchor(bill)
        shown.deadlines = deadlines_for(
            sheet, anchor, ctx.today, bill.collection_notice_date, anchor_confirmed=confirmed
        )
    # An answer decided by the patient's county says nothing about the sheet's income rules: no
    # prediction, so a hospital's later help never sends the sheet back to be scouted (triage).
    if result.tier in PREDICTED_TIERS and row.prediction is None and not ruled_out(result):
        documents = (
            sheet.apply.documents_required.value
            if sheet.apply.documents_required
            else DEFAULT_DOCUMENTS
        )
        row.prediction = {
            "sheet_version": sheet.version,
            "tier": result.tier.value,
            "fpl_band": _fpl_band(result.fpl_percent),
            "predicted_documents": [doc.value for doc in documents],
            "created_on": ctx.today.isoformat(),
        }
        if result.limit or result.conditions:
            # Full charges only, or a condition Waive cannot check (a band's, or the hospital's
            # program's: where the patient lives): a denial is no slip (triage).
            row.prediction["limited"] = True
        # An approved case that only now gets an income answer stays approved (review of 9.12).
        if row.status != "approved":
            row.status = "evaluated"
        shown.status = row.status
        ctx.session.flush()
    return shown


def _answered(
    ctx: CaseContext,
    row: CaseRow,
    shown: CaseView,
    result: EligibilityResult,
    hospital_name: str,
    step: NextStep,
) -> CaseView:
    """An answer that does not come from the sheet's income rules (NOT_OWED, NOT_COVERED): the
    case is evaluated, with no sheet prediction and no FAP deadlines."""
    shown.result, shown.tier, shown.next_step = result, result.tier, step
    words = {
        "card": medicaid_name(row.state),
        "payee": shown.payee_name,
        "route": step,
    }
    shown.senior_text = senior_message(result, hospital_name, **words)
    shown.own_text = senior_message(result, hospital_name, alone=True, **words)
    shown.caregiver_text = caregiver_summary(result, hospital_name)
    if row.status != "approved":
        row.status = "evaluated"
        shown.status = row.status
    # A sheet prediction made before the answer moved off the sheet no longer describes what
    # is shown; triage must not test the hospital's decision against it.
    row.prediction = None
    ctx.session.flush()
    return shown


def view(ctx: CaseContext, case_id: str) -> CaseView:
    row = _row(ctx, case_id)
    return _evaluate(ctx, row, _load(ctx, row))


def summarize(ctx: CaseContext, row: CaseRow) -> CaseSummary:
    """One line of an account's history: the day the case started, the hospital once a bill was
    read, how far it got. Nothing is evaluated, and the sealed data is opened for one thing
    only: the hospital's name as the bill printed it, when the registry did not match it."""
    name = None
    if row.ccn:
        hospital = repo.get_hospital(ctx.session, row.ccn)
        name = hospital.name if hospital else None
    if name is None and row.sealed:
        name = (_load(ctx, row).get("bill") or {}).get("hospital_name")
    return CaseSummary(
        case_id=row.id,
        started=row.created_at.date(),
        hospital_name=name,
        status=row.status,
        decision=(row.outcome or {}).get("decision"),
    )


def submit_bill(
    ctx: CaseContext,
    case_id: str,
    image_bytes: bytes,
    *,
    synthetic: bool = False,
    allow_approved: bool = False,
) -> CaseView:
    row = _row(ctx, case_id)
    _unlocked(row, allow_approved)
    prepared = prepare_image(image_bytes)
    sealed = _load(ctx, row)
    count_read(sealed, "bill", ctx.today)
    _save(ctx, row, sealed)
    # A hospital chosen at the start (`start_case(ccn=...)`) stands until a bill is read: the
    # registry's confident match replaces it, an unsure one keeps it instead of asking the scouts.
    chosen = row.ccn if row.status == "new" else None
    extract = extract_bill(ctx.ai, prepared.jpeg, synthetic=synthetic)
    hospitals = [repo.hospital_ref(h) for h in repo.list_hospitals(ctx.session)]
    candidates = match_hospital(extract, hospitals)
    sealed["bill"] = extract.model_dump(mode="json")
    sealed["candidates"] = [c.__dict__ for c in candidates]
    sealed["image_warnings"] = list(prepared.warnings)
    sealed.pop("typed", None)  # a photo after typing puts the case back on the photo path
    if candidates and is_confident(candidates):
        row.ccn = candidates[0].ccn
        sealed["needs_scouting"] = False
    elif chosen is not None:
        row.ccn = chosen
        sealed["needs_scouting"] = False
    else:
        row.ccn = None
        sealed["needs_scouting"] = True
        request_scouting(ctx.session, row, extract)
    row.status = "bill_read"
    _save(ctx, row, sealed)
    return _evaluate(ctx, row, sealed)


def type_bill(ctx: CaseContext, case_id: str, ccn: str, typed: dict[str, Any]) -> CaseView:
    """The bill typed in instead of photographed ("Type it in instead"): no photo and no model
    call. The hospital comes from the registry; `typed` holds what else the person filled in
    (statement date, account number, amount due), stored in the sealed blob like a bill read
    from a photo. It replaces any bill read before and needs no read-back: the person typed it."""
    row = _row(ctx, case_id)
    _unlocked(row, allow_approved=False)
    hospital = repo.get_hospital(ctx.session, ccn)
    if hospital is None:
        raise KeyError(ccn)  # only registry hospitals, as in confirm_bill
    sealed = _load(ctx, row)
    bill = BillExtract.model_validate({**typed, "hospital_name": hospital.name})
    sealed.update(
        bill=bill.model_dump(mode="json"),
        candidates=[],
        image_warnings=[],
        needs_scouting=False,
        typed=True,
    )
    row.ccn = hospital.ccn
    withdraw_scouting(ctx.session, row.id)  # a photo read earlier may have asked the scouts
    row.status = "confirmed"
    _save(ctx, row, sealed)
    return _evaluate(ctx, row, sealed)


def confirm_bill(
    ctx: CaseContext,
    case_id: str,
    corrections: dict[str, Any],
    ccn: str | None = None,
    *,
    allow_approved: bool = False,
) -> CaseView:
    row = _row(ctx, case_id)
    _unlocked(row, allow_approved)
    sealed = _load(ctx, row)
    bill = BillExtract.model_validate({**sealed.get("bill", {}), **corrections})
    if corrections.get("is_first_statement"):
        # The caregiver says the photographed statement is the first bill: pin the clocks to it.
        bill = bill.model_copy(update={"first_statement_date": bill.statement_date})
    sealed["bill"] = bill.model_dump(mode="json")
    if ccn:
        if repo.get_hospital(ctx.session, ccn) is None:
            raise KeyError(ccn)  # only registry hospitals: a case never points at a made-up CCN
        row.ccn = ccn
        sealed["needs_scouting"] = False
        withdraw_scouting(ctx.session, row.id)  # the caregiver supplied the hospital
    row.status = "confirmed"
    _save(ctx, row, sealed)
    return _evaluate(ctx, row, sealed)


def set_household(
    ctx: CaseContext,
    case_id: str,
    size: int,
    annual_income: Decimal | None,
    programs: tuple[str, ...],
    *,
    county: str | None = None,
    employer: str | None = None,
    allow_approved: bool = False,
) -> CaseView:
    """`county` answers "Which county do you live in?" and `employer` the job-coverage
    question; None keeps the answer already given."""
    row = _row(ctx, case_id)
    _unlocked(row, allow_approved)
    sealed = _load(ctx, row)
    before = sealed.get("household") or {}
    sealed["household"] = {
        "size": size,
        "annual_income": None if annual_income is None else str(annual_income),
        "programs": list(programs),
    }
    for key, answer in (("county", county), ("employer", employer)):
        kept = answer if answer is not None else before.get(key)
        if kept is not None:  # only where the question was asked
            sealed["household"][key] = kept
    if row.status in {"new", "bill_read"}:
        row.status = "confirmed"
    _save(ctx, row, sealed)
    return _evaluate(ctx, row, sealed)


def submit_income_letter(
    ctx: CaseContext,
    case_id: str,
    image_bytes: bytes,
    *,
    synthetic: bool = False,
    allow_approved: bool = False,
) -> CaseView:
    row = _row(ctx, case_id)
    _unlocked(row, allow_approved)
    prepared = prepare_image(image_bytes)
    sealed = _load(ctx, row)
    count_read(sealed, "income", ctx.today)
    _save(ctx, row, sealed)
    income = extract_income(ctx.ai, prepared.jpeg, synthetic=synthetic)
    _store_income(sealed, income.annual())
    _save(ctx, row, sealed)
    return _evaluate(ctx, row, sealed)


def _store_income(sealed: dict[str, Any], annual: Decimal | None) -> None:
    """Replace the yearly income only; the household size and programs already answered stay."""
    household = sealed.get("household") or {"size": 1, "programs": []}
    household["annual_income"] = None if annual is None else str(annual)
    sealed["household"] = household


def set_income(
    ctx: CaseContext, case_id: str, annual_income: Decimal, *, allow_approved: bool = False
) -> CaseView:
    """A yearly income the person typed at the income step instead of photographing a letter."""
    row = _row(ctx, case_id)
    _unlocked(row, allow_approved)
    sealed = _load(ctx, row)
    _store_income(sealed, annual_income)
    _save(ctx, row, sealed)
    return _evaluate(ctx, row, sealed)


def approve(ctx: CaseContext, case_id: str) -> CaseView:
    row = _row(ctx, case_id)
    row.status = "approved"
    ctx.session.flush()
    return view(ctx, case_id)


def unlink_accounts(session: Session, case_id: str) -> int:
    """Take the case out of every account's history (Phase 9: deleting a case unlinks it).
    Returns the number of accounts that kept it."""
    gone = session.execute(delete(AccountCaseRow).where(AccountCaseRow.case_id == case_id))
    return gone.rowcount


def delete_case(ctx: CaseContext, case_id: str) -> None:
    """One-tap delete: the case and every personal field derived from it, the scout request its
    bill raised and its place in an account's history included (README privacy notes)."""
    row = _row(ctx, case_id)
    withdraw_scouting(ctx.session, row.id)
    unlink_accounts(ctx.session, row.id)
    ctx.session.delete(row)
    ctx.session.flush()


def purge_cases(session: Session, today: date) -> dict[str, int]:
    """Delete cases nobody can reach any more: created but never photographed for over a day
    ("abandoned") or older than the caregiver link's life ("expired"). Their scout requests and
    their places in account histories go with them, as on one-tap delete. Returns the counts by
    kind."""
    abandoned_before = datetime.combine(today - ABANDONED_AFTER, time.min, tzinfo=UTC)
    expired_before = datetime.combine(today - CAREGIVER_TTL, time.min, tzinfo=UTC)
    counts = {"abandoned": 0, "expired": 0}
    for row in list(session.scalars(select(CaseRow))):
        created = row.created_at
        if created.tzinfo is None:  # SQLite hands back naive timestamps; they were written in UTC
            created = created.replace(tzinfo=UTC)
        if created < expired_before:
            kind = "expired"
        elif row.status == "new" and row.sealed is None and created < abandoned_before:
            kind = "abandoned"
        else:
            continue
        withdraw_scouting(session, row.id)
        unlink_accounts(session, row.id)
        session.delete(row)
        counts[kind] += 1
    session.flush()
    return counts


def _without_ssn(value: Any) -> tuple[Any, int]:
    """`value` with every string shaped like a Social Security number dropped (None in a dict,
    left out of a list), at any depth, and how many were dropped."""
    if isinstance(value, str):
        return (None, 1) if drop_ssn(value) is None else (value, 0)
    if isinstance(value, dict):
        pairs = {key: _without_ssn(item) for key, item in value.items()}
        return {key: kept for key, (kept, _) in pairs.items()}, sum(n for _, n in pairs.values())
    if isinstance(value, list):
        kept = [item for item in value if not (isinstance(item, str) and drop_ssn(item) is None)]
        inner = [_without_ssn(item) for item in kept]
        return [item for item, _ in inner], len(value) - len(kept) + sum(n for _, n in inner)
    return value, 0


def scrub_ssn(session: Session, cipher: FieldCipher, *, write: bool = True) -> dict[str, int]:
    """One pass over every saved case: drop each value shaped like a Social Security number from
    the sealed blob, by the rule new values are saved under (`drop_ssn`), and re-seal only the
    cases that changed. `write=False` only counts (a dry run, or the check that none is left).
    Returns counts, never values. A blob that cannot be opened raises before anything is
    written, and the caller's transaction rolls back."""
    counts = {"read": 0, "changed": 0, "dropped": 0}
    for row in session.scalars(select(CaseRow).order_by(CaseRow.id)):
        counts["read"] += 1
        if not row.sealed:
            continue
        cleaned, dropped = _without_ssn(cipher.decrypt(row.sealed))
        if dropped:
            counts["changed"] += 1
            counts["dropped"] += dropped
            if write:
                row.sealed = cipher.encrypt(cleaned)
    session.flush()
    return counts


# Public access to the sealed blob for the learning loop (spec §10). The blob stays encrypted at
# rest; callers must keep personal values out of clear columns and logs.
get_row = _row
load_sealed = _load
save_sealed = _save
