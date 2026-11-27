"""The day the application was sent to the hospital: an optional step on the form and check
pages (approved 2026-11-27).

Only a date, kept inside the sealed case as `sealed["submission"]`: no channel, no free text, no
clear column. It times the check-ins and the 14/30/45-day calendar reminders and tells us how long
applying takes. It never moves a hospital deadline, which counts from the bill (rules.deadlines).

Two kinds are kept apart. "reported" is the person's own word: the button only ever writes it.
"confirmed" is backed by evidence such as a redacted receipt, and only confirmed ones may count
toward a pass line. Nothing writes "confirmed" yet."""

from datetime import date, timedelta
from enum import StrEnum
from typing import NamedTuple

from sqlalchemy import select

from waive.cases.service import CaseContext, get_row, load_sealed, save_sealed
from waive.db import CaseRow


class Basis(StrEnum):
    REPORTED = "reported"
    CONFIRMED = "confirmed"


class Submission(NamedTuple):
    on: date
    basis: Basis
    recorded_on: date


class SentDateError(ValueError):
    """A date the step refuses; the message is the plain sentence the page shows."""


def _long(day: date) -> str:
    return f"{day:%B} {day.day}, {day:%Y}"


def load_submission(ctx: CaseContext, case_id: str) -> Submission | None:
    raw = load_sealed(ctx, get_row(ctx, case_id)).get("submission")
    if not raw:
        return None
    return Submission(
        date.fromisoformat(raw["on"]), Basis(raw["basis"]), date.fromisoformat(raw["recorded_on"])
    )


def sent_date(ctx: CaseContext, case_id: str, typed: str) -> date:
    """The date from the form, or SentDateError: not a date, later than tomorrow, or before the
    case was started. The page fills the field with the patient's own local date, which can be a
    day ahead of the server's UTC date, so tomorrow (UTC) is still allowed."""
    try:
        on = date.fromisoformat(typed.strip())
    except ValueError:
        raise SentDateError("Please pick the day you sent it.") from None
    if on > ctx.today + timedelta(days=1):
        raise SentDateError("That day has not come yet. Please pick today or an earlier day.")
    started = get_row(ctx, case_id).created_at.date()
    if on < started:
        raise SentDateError(
            f"That day is before this case was started on {_long(started)}. "
            "Please pick the day you sent it."
        )
    return on


def record_submission(ctx: CaseContext, case_id: str, typed: str) -> Submission:
    """Save the day the person says they sent it (basis "reported"), replacing any earlier one.
    A refused date raises SentDateError and saves nothing."""
    on = sent_date(ctx, case_id, typed)
    row = get_row(ctx, case_id)
    sealed = load_sealed(ctx, row)
    sealed["submission"] = {
        "on": on.isoformat(),
        "basis": Basis.REPORTED.value,
        "recorded_on": ctx.today.isoformat(),
    }
    save_sealed(ctx, row, sealed)
    return Submission(on, Basis.REPORTED, ctx.today)


def remove_submission(ctx: CaseContext, case_id: str) -> None:
    """Take the date out again: the sealed case is as it was before it was saved."""
    row = get_row(ctx, case_id)
    sealed = load_sealed(ctx, row)
    if sealed.pop("submission", None) is not None:
        save_sealed(ctx, row, sealed)


def submission_counts(ctx: CaseContext) -> dict[Basis, int]:
    """How many cases carry a sent date, reported and confirmed apart. Opens every sealed case,
    so it is for an operator's count, never a page."""
    counts = dict.fromkeys(Basis, 0)
    for row in ctx.session.scalars(select(CaseRow).where(CaseRow.sealed.is_not(None))):
        raw = load_sealed(ctx, row).get("submission")
        if raw:
            counts[Basis(raw["basis"])] += 1
    return counts
