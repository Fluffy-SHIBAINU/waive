"""The steps both links share: camera → read-back → two questions → result, and the hospital's
letter afterwards (spec §9, §10, §11).

Phase 9: every step has one handler, registered under both links. The limited link (/s/{token})
only adds photos and sees the result; the full link (/c/{token}) runs the same steps and, in
routes_caregiver, the check, approve and delete pages. `Flow` says which link a request came in
on, and a token is always checked against that link's scope, so a limited token is refused
everywhere under /c/."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from waive.ai.client import AIOutputError, ZDRRequired
from waive.atlas import repo
from waive.cases.extract import drop_ssn
from waive.cases.images import ImageError
from waive.cases.service import (
    CaseContext,
    CaseView,
    authorize,
    confirm_bill,
    limited_token,
    set_household,
    set_income,
    submit_bill,
    submit_income_letter,
    type_bill,
    view,
)
from waive.cases.submission import load_submission
from waive.cases.vault import Scope
from waive.db import session_scope
from waive.learning.gaps import answer_gap_ask, pending_gap_ask
from waive.learning.intake import ingest_paper
from waive.learning.outcomes import OutcomeExtract, load_outcome, outcome_text
from waive.learning.triage import TriageResult, triage_for
from waive.rules.coverage import cost_sharing_protected, medicaid_name
from waive.rules.eligibility import COUNTY_OTHER, COUNTY_UNSURE, EMPLOYER_NO, EMPLOYER_YES, UNSURE
from waive.web.deps import deps_of, render
from waive.web.signin import keep_offer

router = APIRouter()


def flow_links(token: str, *, full: bool) -> dict[str, str]:
    """Where each step lives for one link. Only the full link has the pages after the result."""
    base = f"/c/{token}" if full else f"/s/{token}"
    links = {
        # The photo step. The limited link's own address is its photo step (and its result page
        # once there is a result); the full link's own address is the check page.
        "start": f"{base}/bill" if full else base,
        "bill": f"{base}/bill",
        "confirm": f"{base}/confirm",
        "household": f"{base}/household",
        "income": f"{base}/income",
        "result": f"{base}/result",
        "paper": f"{base}/paper",
        "skip": f"{base}/paper/skip",
    }
    if full:
        links.update(
            review=base,
            # "Type it in instead": the bill typed, no photo (only the full link can type).
            type=f"{base}/type",
            correct=f"{base}/correct",
            approve=f"{base}/approve",
            form=f"{base}/form",
            delete=f"{base}/delete",
            packet=f"{base}/packet.pdf",
            reminders=f"{base}/reminders.ics",
            outcome=f"{base}/outcome",
            check_in=f"{base}/check-in",
            sent=f"{base}/sent",
            unsent=f"{base}/sent/remove",
            relink=f"{base}/relink",
            save=f"{base}/save",
        )
    return links


@dataclass(frozen=True)
class Flow:
    """The link a request came in on."""

    token: str
    full: bool

    @property
    def scope(self) -> Scope:
        return "caregiver" if self.full else "senior"

    @property
    def links(self) -> dict[str, str]:
        return flow_links(self.token, full=self.full)


def shown_links(request: Request, full_token: str, limited: str) -> dict[str, dict[str, str]]:
    """The two links as the case bar shows them: the path, and the whole address as text that
    can be selected and copied when the clipboard button cannot be used."""
    origin = str(request.base_url).rstrip("/")

    def shown(path: str) -> dict[str, str]:
        return {"path": path, "url": origin + path}

    return {
        "mine": shown(flow_links(full_token, full=True)["review"]),
        "share": shown(flow_links(limited, full=False)["start"]),
    }


def money(value: Decimal | None) -> str:
    return "" if value is None else f"${value:,.2f}"


def long_date(value) -> str:
    return "" if value is None else f"{value:%B} {value.day}, {value:%Y}"


# Digits with an optional decimal part. Decimal() alone also accepts "NaN", "Infinity" and
# exponents ("1e9999999"), none of which may reach the sealed case or the percent-of-poverty sums.
_PLAIN_NUMBER = re.compile(r"-?\d{1,12}(\.\d*)?")


def to_decimal(value: str) -> Decimal | None:
    """A typed dollar amount ("$1,900.50"), or None when it is empty or not a plain number."""
    text = value.replace("$", "").replace(",", "").strip()
    if not _PLAIN_NUMBER.fullmatch(text):
        return None
    return Decimal(text)


# Why a step stopped short: (what the limited link hears before "Your helper will take it from
# here", what the full link hears). Whoever holds the full link is the helper, so that page
# points at the check page, where every detail can be typed in.
WAIT: dict[str, tuple[str, str]] = {
    "off": ("reading is switched off right now", "Reading photos is switched off right now."),
    "setup": ("your helper needs to finish setting things up", "Reading photos is not set up yet."),
    "unread": ("your helper will read the bill", "We could not read that photo."),
    "fix": ("your helper will fix the details", "You can fix the details yourself."),
    "unfinished": ("your helper will finish the check", "We cannot finish the check yet."),
    "under_review": (
        "Waive does not have a checked policy for this hospital yet",
        "Waive does not have a checked policy for this hospital yet.",
    ),
}


@dataclass
class Step:
    """One request on one case: the link it came in on and the case that link opens."""

    request: Request
    flow: Flow
    ctx: CaseContext
    case_id: str

    def view(self) -> CaseView:
        return view(self.ctx, self.case_id)

    def page(self, name: str, shown: CaseView | None = None, **extra) -> HTMLResponse:
        if self.flow.full:
            # The case bar on every page the full link opens: the link to keep, a photo-only
            # link to send to someone else, delete. The limited link gets none of it.
            extra["bar"] = shown_links(
                self.request, self.flow.token, limited_token(self.ctx, self.case_id)
            )
        shown = shown or self.view()
        return render(
            self.request,
            name,
            links=self.flow.links,
            full=self.flow.full,
            case=shown,
            # The state's name for Medicaid on the card question and the result (9.12).
            card=medicaid_name(shown.state),
            money=money,
            long_date=long_date,
            **extra,
        )

    def keep(self, back: str) -> dict[str, str] | None:
        """What the result and check pages offer about keeping this case in the reader's
        account. Only the full link gets the offer: the photo-only link cannot put a case into
        anyone's account."""
        if not self.flow.full:
            return None
        return keep_offer(self.request, self.ctx.session, self.case_id, back)

    def wait(self, why: str, shown: CaseView | None = None) -> HTMLResponse:
        return self.page("senior_wait.html", shown, reason=WAIT[why][1 if self.flow.full else 0])

    def to(self, link: str, suffix: str = "") -> RedirectResponse:
        return RedirectResponse(self.flow.links[link] + suffix, status_code=303)


@contextmanager
def opened(request: Request, token: str) -> Iterator[Step]:
    """Check the token against the scope of the link it was used on and open the case's
    session; a token that is invalid, revoked or too weak for this link raises PermissionError
    (the 403 page) before any handler code runs."""
    deps = deps_of(request)
    flow = Flow(token, full=request.url.path.startswith("/c/"))
    with session_scope(deps.engine) as session:
        ctx = deps.context(session)
        row = authorize(ctx, token, flow.scope)
        yield Step(request, flow, ctx, row.id)


def both(method: str, path: str, **options):
    """Register one handler under both links: /s/{token}{path} and /c/{token}{path}."""

    def register(handler):
        for prefix in ("/s", "/c"):
            router.add_api_route(f"{prefix}/{{token}}{path}", handler, methods=[method], **options)
        return handler

    return register


# Once the case is approved, the steps only show the result (and still take papers from the
# hospital): a forwarded link or a cached, auto-submitting form must not rewrite the packet. The
# full link changes an approved case through the correction form on its check page.
LOCKED_STATUSES = frozenset({"approved"})


def _locked(shown: CaseView) -> bool:
    return shown.status in LOCKED_STATUSES


@router.get("/s/{token}", response_class=HTMLResponse)
def senior_start(request: Request, token: str) -> HTMLResponse:
    """The limited link's own address: the photo step, or the result once there is one."""
    with opened(request, token) as case:
        shown = case.view()
        if shown.tier is not None and shown.status in {"evaluated", "approved"}:
            return case.page(
                "senior_result.html", shown, ask=pending_gap_ask(case.ctx, case.case_id)
            )
        if shown.under_review:
            return case.wait("under_review", shown)
        return case.page("senior_start.html", shown)


@both("GET", "/bill", response_class=HTMLResponse)
def senior_bill_form(request: Request, token: str):
    """The photo step by its own address (where a new case starts under the full link)."""
    with opened(request, token) as case:
        shown = case.view()
        if _locked(shown):
            return case.to("result")
        return case.page("senior_start.html", shown)


@both("POST", "/bill", response_class=HTMLResponse)
async def senior_bill(
    request: Request,
    token: str,
    photo: UploadFile = File(...),  # noqa: B008
):
    data = await photo.read()
    with opened(request, token) as case:
        if _locked(case.view()):
            return case.to("result")
        if case.ctx.ai is None:
            return case.wait("off")
        try:
            shown = submit_bill(case.ctx, case.case_id, data)
        except ImageError:
            return case.page(
                "senior_start.html",
                problem="We could not read that photo. Please try again in good light.",
            )
        except ZDRRequired:
            return case.wait("setup")
        except AIOutputError:
            # A traceback here would reach uvicorn's log with the model's answer in it.
            return case.wait("unread")
        return case.page("senior_readback.html", shown)


@both("POST", "/confirm")
def senior_confirm(request: Request, token: str, answer: str = Form(...)):
    with opened(request, token) as case:
        if _locked(case.view()):
            return case.to("result")
        if answer == "yes":
            confirm_bill(case.ctx, case.case_id, {})
            return case.to("household")
        if case.flow.full:
            # Whoever holds the full link fixes it on the check page, with the form open.
            return case.to("review", "?fix=1#fix")
        return case.wait("fix")


def _typed(text: str) -> str:
    """A typed value with anything shaped like a Social Security number dropped (blank)."""
    return drop_ssn(text.strip()) or ""


def typed_amount(text: str) -> str:
    """A typed dollar amount as `to_decimal` reads it, without "$" and ",", and blank when that
    is shaped like a Social Security number ("123,456,789" would otherwise be kept as one)."""
    return _typed(text.replace("$", "").replace(",", ""))


def _type_page(case: Step, problem: str = "", values: dict[str, str] | None = None) -> HTMLResponse:
    """The typed bill's form: the registry's hospitals in the case's state, filled with what was
    just sent (after a problem) or with the bill typed before (on a second visit)."""
    shown = case.view()
    if values is None:
        bill = shown.bill if shown.typed else None
        values = {"hospital_ccn": shown.ccn or ""}
        if bill is not None:
            values.update(
                statement_date=str(bill.statement_date or ""),
                account_reference=bill.account_reference or "",
                amount_due="" if bill.amount_due is None else str(bill.amount_due),
            )
    hospitals = repo.list_hospitals(case.ctx.session, state=shown.state)
    return case.page("senior_type.html", shown, hospitals=hospitals, values=values, problem=problem)


@router.get("/c/{token}/type", response_class=HTMLResponse)
def typed_bill_form(request: Request, token: str):
    """The "Type it in instead" step: the bill's details typed, for whoever would rather not
    send a photo. Only the full link has it; the photo-only link stays photo-only."""
    with opened(request, token) as case:
        if _locked(case.view()):
            return case.to("result")
        return _type_page(case)


@router.post("/c/{token}/type", response_class=HTMLResponse)
def typed_bill(
    request: Request,
    token: str,
    hospital_ccn: str = Form(""),
    statement_date: str = Form(""),
    account_reference: str = Form(""),
    amount_due: str = Form(""),
):
    """No photo and no model call: what was typed goes into the sealed case as the bill, and
    the household question comes next. Only the hospital is needed; a line left blank stays
    blank and the packet says "see enclosed statement" for it."""
    with opened(request, token) as case:
        if _locked(case.view()):
            return case.to("result")
        sent = {
            "hospital_ccn": hospital_ccn.strip(),
            "statement_date": statement_date.strip(),
            "account_reference": _typed(account_reference),
            "amount_due": typed_amount(amount_due),
        }
        if not sent["hospital_ccn"]:
            return _type_page(case, "Please choose the hospital from the list.", sent)
        typed: dict[str, str] = {}
        if when := sent["statement_date"]:
            try:
                typed["statement_date"] = date.fromisoformat(when).isoformat()
            except ValueError:
                problem = "Please pick the statement date again, or leave it blank."
                return _type_page(case, problem, sent)
        if amount := sent["amount_due"]:
            value = to_decimal(amount)
            if value is None or value < 0:
                problem = "Please type the amount due as a number, like 1850."
                return _type_page(case, problem, sent)
            typed["amount_due"] = str(value)
        if account := sent["account_reference"][:40]:
            typed["account_reference"] = account
        type_bill(case.ctx, case.case_id, sent["hospital_ccn"], typed)
        # An account number shaped like an SSN was dropped: the next page says so.
        dropped = account_reference.strip() and not account
        return case.to("household", "?dropped=account" if dropped else "")


def _programs(answer: str, card: str) -> tuple[str, ...]:
    """The household form's program answer: only the values its buttons offer reach the sealed
    case (review of 9.12); anything else, including "none", is no program."""
    offered = {name.lower(): name for name in (card, "QMB", "SNAP")}
    return tuple(
        offered[part.strip().lower()]
        for part in answer[:200].split(",")
        if part.strip().lower() in offered
    )


@both("GET", "/household", response_class=HTMLResponse)
def senior_household_form(request: Request, token: str, dropped: str = ""):
    with opened(request, token) as case:
        shown = case.view()
        if _locked(shown):
            return case.to("result")
        return case.page("senior_household.html", shown, dropped_account=dropped == "account")


def county_answer(answer: str, counties: tuple[str, ...]) -> str | None:
    """The county question's answer: only what its buttons offer reaches the sealed case."""
    return answer if answer in (*counties, COUNTY_OTHER, COUNTY_UNSURE) and counties else None


def employer_answer(answer: str, asked: bool) -> str | None:
    """The job-coverage question's answer: only what its buttons offer reaches the sealed case."""
    return answer if asked and answer in (EMPLOYER_YES, EMPLOYER_NO, UNSURE) else None


# The most people the household questions take, here and on the check page's fix form.
MAX_HOUSEHOLD = 20


def household_size(size: str, more: str) -> int | None:
    """The household form's answer: one of the buttons 1 to 8, or the number typed for "More
    than 8" (a number in that box wins whichever button is picked). None when it is neither."""
    if more.strip():
        text, low = more.strip(), 9
    else:
        text, low = size.strip(), 1
    if not re.fullmatch(r"[0-9]{1,3}", text):
        return None
    number = int(text)
    return number if low <= number <= MAX_HOUSEHOLD else None


@both("POST", "/household")
def senior_household(
    request: Request,
    token: str,
    size: str = Form("1"),
    more: str = Form(""),
    programs: str = Form("none"),
    county: str = Form(""),
    employer: str = Form(""),
):
    with opened(request, token) as case:
        shown = case.view()
        if _locked(shown):
            return case.to("result")
        people = household_size(size, more)
        if people is None:
            return case.page(
                "senior_household.html",
                shown,
                problem=f"For more than 8 people, please type how many, from 9 to {MAX_HOUSEHOLD}.",
            )
        answer = county_answer(county, shown.counties)
        if shown.counties and answer is None:
            return case.page(
                "senior_household.html", shown, problem="Please pick your county, or I'm not sure."
            )
        job = employer_answer(employer, shown.asks_employer)
        if shown.asks_employer and job is None:
            return case.page(
                "senior_household.html",
                shown,
                problem="Please say whether you can get health insurance through a job, or I'm not sure.",
            )
        chosen = _programs(programs, medicaid_name(shown.state))
        set_household(
            case.ctx, case.case_id, people, shown.annual_income, chosen, county=answer, employer=job
        )
        if cost_sharing_protected(chosen):
            # A QMB or Medicaid card answers the case by itself: no income is needed (9.12).
            return case.to("result")
        return case.to("income")


@both("GET", "/income", response_class=HTMLResponse)
def senior_income_form(request: Request, token: str):
    with opened(request, token) as case:
        shown = case.view()
        if _locked(shown):
            return case.to("result")
        return case.page("senior_income.html", shown)


@both("POST", "/income")
async def senior_income(
    request: Request,
    token: str,
    photo: UploadFile | None = File(None),  # noqa: B008
    skip: str | None = Form(None),
    monthly: str = Form(""),
    amount: str = Form(""),
    period: str = Form("month"),
):
    data = await photo.read() if photo is not None and photo.filename else b""
    # The photo path's box is per month; the typed path's (`amount`) says month or year.
    typed = typed_amount(monthly or amount)
    with opened(request, token) as case:
        if _locked(case.view()):
            return case.to("result")
        if case.flow.full and typed:
            # One link, no helper to fill the income in later: the amount can be typed here.
            value = to_decimal(typed)
            if value is None or value < 0:
                return case.page(
                    "senior_income.html",
                    problem="Please type the amount as a number, like 1900.",
                )
            yearly = amount and not monthly and period == "year"
            set_income(case.ctx, case.case_id, value if yearly else value * 12)
        elif data and case.ctx.ai is not None:
            try:
                submit_income_letter(case.ctx, case.case_id, data)
            except (ImageError, ZDRRequired, AIOutputError):
                problem = "We could not read that letter. You can skip this step."
                if case.flow.full:
                    problem = (
                        "We could not read that letter. You can type the amount below, "
                        "or skip this step."
                    )
                return case.page("senior_income.html", problem=problem)
        return case.to("result")


@both("GET", "/result", response_class=HTMLResponse)
def senior_result(request: Request, token: str) -> HTMLResponse:
    with opened(request, token) as case:
        shown = case.view()
        if shown.tier is None:
            return case.wait("under_review" if shown.under_review else "unfinished", shown)
        return case.page(
            "senior_result.html",
            shown,
            ask=pending_gap_ask(case.ctx, case.case_id),
            keep=case.keep("result"),
            # A reported sent date ends the "send it" line; only the full link's branch has it.
            sent=load_submission(case.ctx, case.case_id) if case.flow.full else None,
        )


def _letter(
    case: Step,
    message: str = "",
    outcome: OutcomeExtract | None = None,
    triage: TriageResult | None = None,
) -> HTMLResponse:
    """The letter step, "Did the hospital answer?": the photo button and, on the same page, what
    the hospital's answer says once one was read."""
    return case.page(
        "senior_paper.html",
        message=message,
        answer=outcome_text(outcome) if outcome else None,
        triage_note=triage,
    )


@both("GET", "/paper", response_class=HTMLResponse)
def senior_paper_form(request: Request, token: str) -> HTMLResponse:
    with opened(request, token) as case:
        return _letter(
            case,
            outcome=load_outcome(case.ctx, case.case_id),
            triage=triage_for(case.ctx, case.case_id),
        )


@both("POST", "/paper", response_class=HTMLResponse)
async def senior_paper(
    request: Request,
    token: str,
    photo: UploadFile = File(...),  # noqa: B008
) -> HTMLResponse:
    data = await photo.read()
    with opened(request, token) as case:
        if case.ctx.ai is None:
            return case.wait("off")
        try:
            result = ingest_paper(case.ctx, case.case_id, data)
        except ImageError:
            return _letter(case, "We could not read that photo. Please try again in good light.")
        except ZDRRequired:
            return case.wait("setup")
        # What was just read is shown at once; a paper on another route only has its message.
        return _letter(case, result.message, result.outcome, result.triage)


@both("POST", "/paper/skip")
def senior_paper_skip(request: Request, token: str):
    with opened(request, token) as case:
        answer_gap_ask(case.ctx, case.case_id, "skipped")
        return case.to("result")
