from datetime import UTC, date, datetime

import pytest

from waive.cases.service import approve, get_row, load_sealed, save_sealed, view
from waive.cases.submission import (
    Basis,
    SentDateError,
    Submission,
    load_submission,
    record_submission,
    remove_submission,
    submission_counts,
)
from waive.learning.outcomes import pending_check_in

from tests.unit.test_outcomes import ctx, evaluated_case  # noqa: F401  (the fixture)

TODAY = date(2026, 10, 2)


def prepared_case(ctx):  # noqa: F811
    """An approved case started and prepared on TODAY (created_at comes from the real clock)."""
    case_id = evaluated_case(ctx)
    get_row(ctx, case_id).created_at = datetime(2026, 10, 2, 9, tzinfo=UTC)
    approve(ctx, case_id)
    return case_id


def state(ctx, case_id):  # noqa: F811
    row = get_row(ctx, case_id)
    return load_sealed(ctx, row), row.status, row.prediction, row.outcome


def test_the_button_records_a_reported_date_inside_the_sealed_case(ctx):  # noqa: F811
    case_id = prepared_case(ctx)
    ctx.today = date(2026, 10, 9)
    assert load_submission(ctx, case_id) is None
    saved = record_submission(ctx, case_id, "2026-10-09")
    assert saved == Submission(date(2026, 10, 9), Basis.REPORTED, date(2026, 10, 9))
    row = get_row(ctx, case_id)
    assert load_sealed(ctx, row)["submission"] == {
        "on": "2026-10-09",
        "basis": "reported",
        "recorded_on": "2026-10-09",
    }
    assert "2026-10-09" not in (row.sealed or "") and "reported" not in (row.sealed or "")
    assert "submission" not in (row.prediction or {}) and row.outcome is None
    assert row.status == "approved"


def test_pressing_again_edits_the_date_and_remove_restores_the_case(ctx):  # noqa: F811
    case_id = prepared_case(ctx)
    ctx.today = date(2026, 10, 9)
    before = state(ctx, case_id)
    record_submission(ctx, case_id, "2026-10-05")
    record_submission(ctx, case_id, "2026-10-07")
    assert load_submission(ctx, case_id).on == date(2026, 10, 7)
    ctx.today = date(2026, 10, 12)
    remove_submission(ctx, case_id)
    assert state(ctx, case_id) == before
    remove_submission(ctx, case_id)  # nothing to remove: still the same
    assert state(ctx, case_id) == before


@pytest.mark.parametrize(
    ("typed", "words"),
    [
        ("2026-10-11", "has not come yet"),  # the server's UTC today plus two
        ("2026-10-01", "before this case was started on October 2, 2026"),
        ("", "Please pick the day"),
        ("next tuesday", "Please pick the day"),
    ],
)
def test_a_future_date_or_one_before_the_case_is_refused_and_nothing_saved(
    ctx,  # noqa: F811
    typed,
    words,
):
    case_id = prepared_case(ctx)
    ctx.today = date(2026, 10, 9)
    record_submission(ctx, case_id, "2026-10-05")
    before = state(ctx, case_id)
    with pytest.raises(SentDateError, match=words):
        record_submission(ctx, case_id, typed)
    assert state(ctx, case_id) == before
    # The bounds themselves are allowed: the day the case started, today, and tomorrow (UTC),
    # which is already today on a device east of UTC.
    assert record_submission(ctx, case_id, "2026-10-02").on == date(2026, 10, 2)
    assert record_submission(ctx, case_id, "2026-10-09").on == date(2026, 10, 9)
    assert record_submission(ctx, case_id, "2026-10-10").on == date(2026, 10, 10)


def test_check_ins_count_from_the_reported_date_and_return_without_it(ctx):  # noqa: F811
    case_id = prepared_case(ctx)  # prepared 2026-10-02
    ctx.today = date(2026, 10, 20)  # 18 days after preparing: the day-14 check-in, as today
    without = pending_check_in(ctx, case_id)
    assert without.day == 14 and "since we prepared the application" in without.text
    record_submission(ctx, case_id, "2026-10-10")  # 10 days ago: nothing due yet
    assert pending_check_in(ctx, case_id) is None
    ctx.today = date(2026, 10, 24)
    sent = pending_check_in(ctx, case_id)
    assert sent.day == 14 and "14 days since you sent the application" in sent.text
    ctx.today = date(2026, 11, 9)  # 30 days after sending, 38 after preparing
    assert pending_check_in(ctx, case_id).day == 30
    remove_submission(ctx, case_id)
    assert pending_check_in(ctx, case_id).day == 30  # 38 days after preparing
    ctx.today = date(2026, 10, 20)
    assert pending_check_in(ctx, case_id) == without


def test_hospital_deadlines_never_move_with_the_sent_date(ctx):  # noqa: F811
    case_id = prepared_case(ctx)
    ctx.today = date(2026, 10, 9)
    before = view(ctx, case_id).deadlines
    assert before is not None
    record_submission(ctx, case_id, "2026-10-03")
    assert view(ctx, case_id).deadlines == before
    record_submission(ctx, case_id, "2026-10-09")
    assert view(ctx, case_id).deadlines == before
    remove_submission(ctx, case_id)
    assert view(ctx, case_id).deadlines == before


def test_counts_keep_reported_and_confirmed_apart(ctx):  # noqa: F811
    cases = [prepared_case(ctx) for _ in range(4)]
    ctx.today = date(2026, 10, 9)
    assert submission_counts(ctx) == {Basis.REPORTED: 0, Basis.CONFIRMED: 0}
    for case_id in cases[:3]:
        record_submission(ctx, case_id, "2026-10-05")
    # A later evidence step (a redacted receipt) is what would set "confirmed"; the button never.
    row = get_row(ctx, cases[2])
    sealed = load_sealed(ctx, row)
    sealed["submission"]["basis"] = "confirmed"
    save_sealed(ctx, row, sealed)
    assert submission_counts(ctx) == {Basis.REPORTED: 2, Basis.CONFIRMED: 1}
    assert load_submission(ctx, cases[2]).basis is Basis.CONFIRMED
    # Pressing the button again on a confirmed date makes it the person's word again.
    record_submission(ctx, cases[2], "2026-10-06")
    assert submission_counts(ctx) == {Basis.REPORTED: 3, Basis.CONFIRMED: 0}
