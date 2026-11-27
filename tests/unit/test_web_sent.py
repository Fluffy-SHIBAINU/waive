"""The optional "I sent my application to the hospital on [date]" step under the full link."""

import re
from datetime import UTC, date, datetime, timedelta

from waive.db import CaseRow, session_scope

from tests.unit.test_web_outcomes import client_at
from tests.unit.test_web_paper import to_result

TODAY = date(2026, 10, 2)
NOTE = (
    "We use this date only to time your reminders and to learn how long applying takes. "
    "It doesn't tell the hospital anything."
)


def prepared(today=TODAY):
    """An approved FAP case started and prepared on TODAY, and the clock the test moves."""
    client, clock, links = client_at(today)
    with session_scope(client.app.state.deps.engine) as session:
        session.get(CaseRow, links.case_id).created_at = datetime(2026, 10, 2, 9, tzinfo=UTC)
    to_result(client, links)
    base = f"/c/{links.caregiver_token}"
    client.post(f"{base}/approve")
    return client, clock, links, base


def sealed_of(client, case_id):
    deps = client.app.state.deps
    with session_scope(deps.engine) as session:
        row = session.get(CaseRow, case_id)
        return deps.cipher.decrypt(row.sealed), row.status, row.prediction, row.outcome


def step_of(page):
    """The step's own block, so word checks never reach the rest of the page."""
    found = re.search(r'<section id="sent".*?</section>', page.text, re.S)
    return found.group(0) if found else None


def events(ics):
    """(day, summary, description) for each event, without the random UID."""
    return re.findall(r"DTSTART;VALUE=DATE:(\d+)\r\nSUMMARY:(.*?)\r\nDESCRIPTION:(.*?)\r\n", ics)


def test_nothing_appears_before_the_application_is_prepared():
    client, _, links = client_at(TODAY)
    to_result(client, links)
    base = f"/c/{links.caregiver_token}"
    assert step_of(client.get(base)) is None
    assert client.get(f"{base}/form").url.path == base  # no form page yet
    # The server refuses too, whatever a stale form posts.
    saved = client.post(f"{base}/sent", data={"on": "2026-10-02"}, follow_redirects=False)
    assert saved.status_code == 303 and saved.headers["location"] == base
    assert "submission" not in sealed_of(client, links.case_id)[0]


def test_both_pages_offer_the_step_with_its_note_and_a_labelled_date_from_the_device():
    client, clock, _, base = prepared()
    clock["today"] = date(2026, 10, 9)
    for page in (client.get(f"{base}/form"), client.get(base)):
        step = step_of(page)
        assert step is not None
        assert NOTE in step
        assert '<label for="sent-on">I sent my application to the hospital on</label>' in step
        # Never the server's date: the field is blank in the HTML and the page's script fills
        # it from the device's own local date (not toISOString(), which is UTC).
        assert re.search(r'<input id="sent-on" name="on" type="date" value=""', step)
        assert "2026-10-09" not in step and "2026-10-10" not in step
        assert "new Date()" in step and "getDate()" in step and "toISOString" not in step
        assert 'aria-describedby="sent-note"' in step
        assert "Save this date" in step and "Remove this date" not in step
        assert "Submitted" not in step and "Done" not in step
        assert f'action="{base}/sent"' in step


def test_recording_editing_and_removing_the_date():
    client, clock, links, base = prepared()
    clock["today"] = date(2026, 10, 9)
    form = client.get(f"{base}/form")
    assert "Send it by" in form.text and "Print it, sign it, and send it" in form.text
    before = sealed_of(client, links.case_id)

    saved = client.post(
        f"{base}/sent", data={"on": "2026-10-09", "basis": "confirmed"}, follow_redirects=False
    )
    assert saved.status_code == 303 and saved.headers["location"] == f"{base}/form#sent"
    assert sealed_of(client, links.case_id)[0]["submission"] == {
        "on": "2026-10-09",
        "basis": "reported",  # the form never chooses the basis
        "recorded_on": "2026-10-09",
    }
    after = client.get(f"{base}/form")
    step = step_of(after)
    assert "You told us you sent your application to the hospital on October 9, 2026." in step
    assert NOTE in step and "Change the date" in step and "Remove this date" in step
    assert 'value="2026-10-09"' in step
    assert "Submitted" not in step and "Done" not in step
    # The "send it" prompts stop; the hospital's dates stay on the check page.
    assert "Send it by" not in after.text and "Print it, sign it" not in after.text
    review = client.get(base)
    assert "have it signed, and send it" not in review.text and "Apply by" in review.text
    assert "Print it, sign it" not in client.get(f"{base}/result").text

    edited = client.post(
        f"{base}/sent", data={"on": "2026-10-06", "back": "review"}, follow_redirects=False
    )
    assert edited.headers["location"] == f"{base}#sent"
    assert "on October 6, 2026." in step_of(client.get(base))

    removed = client.post(f"{base}/sent/remove", data={"back": "form"}, follow_redirects=False)
    assert removed.headers["location"] == f"{base}/form#sent"
    assert sealed_of(client, links.case_id) == before
    again = client.get(f"{base}/form")
    assert "Send it by" in again.text and "Print it, sign it, and send it" in again.text
    assert "You told us" not in step_of(again)
    assert "have it signed, and send it" in client.get(base).text


def test_tomorrow_in_utc_is_accepted_because_a_device_east_of_utc_is_already_there():
    client, clock, links, base = prepared()
    clock["today"] = date(2026, 10, 9)
    saved = client.post(f"{base}/sent", data={"on": "2026-10-10"}, follow_redirects=False)
    assert saved.status_code == 303
    assert sealed_of(client, links.case_id)[0]["submission"]["on"] == "2026-10-10"


def test_a_future_date_or_one_before_the_case_shows_a_plain_error_and_saves_nothing():
    client, clock, links, base = prepared()
    clock["today"] = date(2026, 10, 9)
    before = sealed_of(client, links.case_id)
    cases = [
        ("form", "2026-10-11", "That day has not come yet. Please pick today or an earlier day."),
        ("review", "2026-12-25", "That day has not come yet."),
        ("form", "2026-10-01", "That day is before this case was started on October 2, 2026."),
        ("review", "", "Please pick the day you sent it."),
    ]
    for back, typed, words in cases:
        page = client.post(f"{base}/sent", data={"on": typed, "back": back})
        assert page.status_code == 200, typed
        step = step_of(page)
        assert words in step and 'role="alert"' in step, typed
        assert 'aria-describedby="sent-note sent-problem"' in step and "autofocus" in step
        assert f'value="{typed}"' in step
        assert "<script>" not in step  # a refused field is shown as sent, never refilled
        title = "Your form and reminders" if back == "form" else "Check your details"
        assert f"<h1>{title}</h1>" in page.text, typed
        assert sealed_of(client, links.case_id) == before, typed
    assert "Send it by" in client.get(f"{base}/form").text
    # What was typed comes back in the field escaped, never as markup.
    page = client.post(f"{base}/sent", data={"on": '"><i>x', "back": "form"})
    assert '"><i>x' not in page.text and 'value="&#34;&gt;&lt;i&gt;x"' in page.text
    assert sealed_of(client, links.case_id) == before


def test_the_limited_link_cannot_record_or_remove_the_date():
    client, clock, links, base = prepared()
    clock["today"] = date(2026, 10, 9)
    limited = f"/s/{links.senior_token}"
    assert client.post(f"{limited}/sent", data={"on": "2026-10-09"}).status_code == 404
    client.post(f"{base}/sent", data={"on": "2026-10-05"})
    assert client.post(f"{limited}/sent/remove").status_code == 404
    assert sealed_of(client, links.case_id)[0]["submission"]["on"] == "2026-10-05"
    # Its own pages never show the step.
    assert step_of(client.get(limited)) is None and step_of(client.get(f"{limited}/paper")) is None


def test_check_ins_on_the_check_page_count_from_the_reported_date():
    client, clock, _, base = prepared()
    clock["today"] = TODAY + timedelta(days=20)
    assert "20 days since we prepared the application" in client.get(base).text
    client.post(f"{base}/sent", data={"on": "2026-10-12", "back": "review"})  # 10 days ago
    assert "Has the hospital answered" not in client.get(base).text
    clock["today"] = date(2026, 10, 26)
    assert "14 days since you sent the application" in client.get(base).text
    client.post(f"{base}/sent/remove", data={"back": "review"})
    assert "24 days since we prepared the application" in client.get(base).text


def test_calendar_reminders_count_from_the_reported_date_and_deadlines_never_move():
    client, clock, _, base = prepared()
    clock["today"] = date(2026, 10, 9)
    plain = events(client.get(f"{base}/reminders.ics").text)
    assert len(plain) == 5
    # No report: the three check-ins count from the download day, as before.
    assert [day for day, _, _ in plain[:3]] == ["20261023", "20261108", "20261123"]
    client.post(f"{base}/sent", data={"on": "2026-10-05"})
    sent = events(client.get(f"{base}/reminders.ics").text)
    assert [day for day, _, _ in sent[:3]] == ["20261019", "20261104", "20261119"]
    assert [text for _, *text in sent[:3]] == [text for _, *text in plain[:3]]
    # Collections and last-chance events: same presence, dates and words with or without it.
    assert sent[3:] == plain[3:] and len(sent[3:]) == 2
    assert "Last chance to apply" in sent[4][1]
    client.post(f"{base}/sent/remove")
    assert events(client.get(f"{base}/reminders.ics").text) == plain


def test_hospital_deadlines_on_the_pages_are_the_same_with_and_without_a_report():
    client, clock, _, base = prepared()
    clock["today"] = date(2026, 10, 9)

    def dates(page):
        return re.findall(
            r"<span>(Apply by|No collections before)</span><strong>(.*?)</strong>", page
        )

    without = dates(client.get(base).text)
    assert len(without) == 2
    client.post(f"{base}/sent", data={"on": "2026-10-03"})
    assert dates(client.get(base).text) == without
    assert re.search(r"<span>Send it by</span>", client.get(f"{base}/form").text) is None
