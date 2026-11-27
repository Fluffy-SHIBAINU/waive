"""The typed path ("Type it in instead"): a case finished without any photo and without the
vision model, and no Social Security number kept on either path."""

import io
import json
from datetime import date

import pytest
from pypdf import PdfReader

from waive.atlas import repo
from waive.atlas.publish import publish_sheet
from waive.atlas.samples import st_example_sheet
from waive.cases.extract import BillExtract, drop_ssn
from waive.cases.packet import SSN_LINE
from waive.cases.service import view
from waive.db import CaseRow, session_scope
from waive.web.routes_senior import MAX_HOUSEHOLD

from tests.unit.test_atlas_hold import hold_now
from tests.unit.test_web_app import make_client
from tests.unit.test_web_senior import HOSPITAL, FakeAI, photo, seeded_client

COVER_SSN = "Cover any Social Security number before you take the photo."
# A registry hospital with no sheet yet: a typed case for it cannot be answered.
NO_SHEET = {**HOSPITAL, "ccn": "228888", "name": "NO SHEET GENERAL HOSPITAL"}


class RecordingAI:
    """Counts every call to the model; the typed path must make none."""

    def __init__(self):
        self.calls = []

    def complete_json(self, role, messages, schema, *, phi, purpose, max_tokens=2000):
        self.calls.append((purpose, phi))
        raise AssertionError(f"the typed path called the model ({purpose})")


def typed_client():
    ai = RecordingAI()
    client, engine = make_client(ai=ai)
    with session_scope(engine) as session:
        repo.upsert_hospital(session, HOSPITAL)
        repo.upsert_hospital(session, NO_SHEET)
        publish_sheet(session, st_example_sheet())
    return client, ai


def start(client) -> str:
    """A case started from the home page's form: its full link."""
    created = client.post("/cases", data={"state": "MA"}, follow_redirects=False)
    assert created.status_code == 303
    return created.headers["location"].removesuffix("/bill")


def sealed_of(client, case_id) -> dict:
    """The case's decrypted blob; empty while nothing was saved."""
    deps = client.app.state.deps
    with session_scope(deps.engine) as session:
        sealed = session.get(CaseRow, case_id).sealed
        return deps.cipher.decrypt(sealed) if sealed else {}


def only_case(client) -> str:
    with session_scope(client.app.state.deps.engine) as session:
        return session.query(CaseRow).one().id


def pdf_text(content: bytes) -> str:
    pages = PdfReader(io.BytesIO(content)).pages
    return " ".join(" ".join(page.extract_text() for page in pages).split())


def type_through(client, base, bill, size="1", income=None, more=""):
    """Typed bill, household, typed income: the result page."""
    typed = client.post(f"{base}/type", data=bill, follow_redirects=False)
    assert typed.headers["location"] == f"{base}/household"
    household = client.post(
        f"{base}/household",
        data={"size": size, "more": more, "programs": "none"},
        follow_redirects=False,
    )
    assert household.headers["location"] == f"{base}/income"
    return client.post(f"{base}/income", data=income or {"skip": "1"}, follow_redirects=True)


def test_a_case_is_finished_by_typing_only_with_no_photo_and_no_model_call():
    client, ai = typed_client()
    base = start(client)

    photo_step = client.get(f"{base}/bill").text
    assert COVER_SSN in photo_step
    assert f'<a href="{base}/type" class="btn">Type it in instead</a>' in photo_step

    form = client.get(f"{base}/type")
    assert form.status_code == 200 and "<h1>Type in your bill</h1>" in form.text
    assert 'type="file"' not in form.text
    assert ">ST. EXAMPLE MEDICAL CENTER, BOSTON</option>" in form.text
    for field in ("hospital_ccn", "statement_date", "account_reference", "amount_due"):
        # Every input has its own label.
        assert f'<label for="{field}">' in form.text and f'id="{field}"' in form.text, field
    assert 'name="ssn"' not in form.text.lower()

    typed = client.post(
        f"{base}/type",
        data={
            "hospital_ccn": "229999",
            "statement_date": "2026-09-03",
            "account_reference": "A-1001",
            "amount_due": "$1,850.00",
        },
        follow_redirects=False,
    )
    assert typed.status_code == 303 and typed.headers["location"] == f"{base}/household"
    client.post(f"{base}/household", data={"size": "1", "programs": "none"})
    income = client.get(f"{base}/income").text
    # No letter photo on the typed path: the income is typed, per month or per year.
    assert 'type="file"' not in income and "Social Security letter" not in income
    assert 'name="amount"' in income and 'value="month" checked' in income
    assert 'value="year"' in income
    assert "<legend>Is that each month or each year?</legend>" in income

    result = client.post(
        f"{base}/income", data={"amount": "1,900", "period": "month"}, follow_redirects=True
    )
    assert str(result.url).endswith(f"{base}/result")
    assert "may not have to pay this bill" in result.text

    check = client.get(base).text
    for shown in ("ST. EXAMPLE MEDICAL CENTER", "$1,850.00", "September 3, 2026", "$22,800.00"):
        assert shown in check, shown
    form_page = client.post(f"{base}/approve", follow_redirects=True)
    assert "<h1>Your form and reminders</h1>" in form_page.text
    packet = client.get(f"{base}/packet.pdf")
    assert packet.status_code == 200 and packet.content[:5] == b"%PDF-"
    text = pdf_text(packet.content)
    for printed in (
        "ST. EXAMPLE MEDICAL CENTER",
        "statement dated September 03, 2026 (account A-1001), amount due $1,850.00",
        "Yearly household income: $22,800",
        SSN_LINE,
    ):
        assert printed in text, printed

    # Stored like a bill read from a photo: inside the sealed blob, nothing in a clear column.
    sealed = sealed_of(client, only_case(client))
    assert sealed["typed"] is True and sealed["bill"]["account_reference"] == "A-1001"
    assert sealed["household"] == {"size": 1, "annual_income": "22800", "programs": []}
    assert ai.calls == []


def test_a_typed_bill_needs_only_the_hospital_and_the_packet_leaves_the_rest_blank():
    client, ai = typed_client()
    base = start(client)
    missing = client.post(f"{base}/type", data={"amount_due": "900"})
    assert missing.status_code == 200 and "Please choose the hospital" in missing.text
    # What was typed is kept for the second try.
    assert 'value="900"' in missing.text
    bad = client.post(f"{base}/type", data={"hospital_ccn": "229999", "amount_due": "lots"})
    assert bad.status_code == 200 and "as a number" in bad.text
    assert "bill" not in sealed_of(client, only_case(client))

    result = type_through(
        client,
        base,
        {"hospital_ccn": "229999", "statement_date": "2026-09-03"},
        income={"amount": "22800", "period": "year"},
    )
    assert "may not have to pay this bill" in result.text
    client.post(f"{base}/approve")
    text = pdf_text(client.get(f"{base}/packet.pdf").content)
    # No amount was typed: the letter says nothing about one, never "$0.00".
    assert "(account see enclosed statement)." in text
    assert "$0.00" not in text
    assert ai.calls == []


def test_a_bill_typed_with_only_the_hospital_reaches_the_form_packet_and_reminders():
    client, ai = typed_client()
    base = start(client)
    type_through(client, base, {"hospital_ccn": "229999"}, income={"amount": "1900"})
    form = client.post(f"{base}/approve", follow_redirects=True)
    assert form.status_code == 200 and "<h1>Your form and reminders</h1>" in form.text
    packet = client.get(f"{base}/packet.pdf")
    assert packet.status_code == 200
    text = pdf_text(packet.content)
    # No date, no amount: the letter points at the enclosed statement and prints no "$0.00".
    assert "for the enclosed statement." in text and "$0.00" not in text
    assert "Account number: Statement date: Amount due: People in household: 1" in text
    reminders = client.get(f"{base}/reminders.ics")
    assert reminders.status_code == 200 and "BEGIN:VCALENDAR" in reminders.text
    assert ai.calls == []


def test_a_case_started_from_a_hospital_page_opens_the_typed_form_with_its_hospital():
    client, ai = typed_client()
    started = client.post("/start", data={"ccn": "229999"}, follow_redirects=False)
    base = started.headers["location"].removesuffix("/bill")
    assert '<option value="229999" selected>' in client.get(f"{base}/type").text
    # Back on the form after typing: what was typed is shown again.
    type_through(client, base, {"hospital_ccn": "229999", "amount_due": "1850"})
    assert (
        'id="amount_due" name="amount_due" inputmode="decimal" autocomplete="off" value="1850"'
        in (client.get(f"{base}/type").text)
    )
    assert ai.calls == []


def test_a_typed_hospital_without_a_checked_policy_waits_without_an_error():
    client, ai = typed_client()
    base = start(client)
    result = type_through(client, base, {"hospital_ccn": "228888"})
    assert result.status_code == 200 and "We need your help with this" in result.text
    assert ai.calls == []


@pytest.mark.parametrize(
    ("size", "more", "income", "percent", "band"),
    [
        # 2026 guideline for 5 people is $38,680 (for 4 it is $33,000: 212%, band 201-300).
        ("5", "", {"amount": "70000", "period": "year"}, "180.97", "101-200"),
        # 8 people: $55,720 (for 4: 291%, band 201-300).
        ("8", "", {"amount": "8000", "period": "month"}, "172.29", "101-200"),
        # More than 8, typed: 10 people, $67,080.
        ("more", "10", {"amount": "8000", "period": "month"}, "143.11", "101-200"),
    ],
)
def test_households_of_5_to_8_and_more_use_their_own_poverty_level(
    size, more, income, percent, band
):
    client, ai = typed_client()
    base = start(client)
    result = type_through(client, base, {"hospital_ccn": "229999"}, size, income, more)
    assert "may not have to pay this bill" in result.text
    case_id = only_case(client)
    deps = client.app.state.deps
    with session_scope(deps.engine) as session:
        shown = view(deps.context(session), case_id)
        assert shown.household_size == int(more or size)
        assert str(shown.result.fpl_percent) == percent
        assert session.get(CaseRow, case_id).prediction["fpl_band"] == band
    assert ai.calls == []


def test_the_household_buttons_go_from_1_to_8_and_more_than_8_asks_for_the_number():
    client, links = seeded_client()
    base = f"/c/{links.caregiver_token}"
    page = client.get(f"{base}/household").text
    for n in range(1, 9):
        assert f'name="size" value="{n}"' in page, n
    assert "or more" not in page and 'value="more"> More than 8</label>' in page
    assert '<label for="more">' in page and f'max="{MAX_HOUSEHOLD}"' in page
    # The check page's fix form takes the same largest household.
    check = client.get(base).text
    assert f'id="size" name="size" type="number" min="1" max="{MAX_HOUSEHOLD}"' in check
    for more in ("", "7", str(MAX_HOUSEHOLD + 1), "ten"):
        asked = client.post(f"{base}/household", data={"size": "more", "more": more})
        assert asked.status_code == 200 and "please type how many" in asked.text, more
    assert "household" not in sealed_of(client, links.case_id)
    # The photo path gets the same fix: 6 people are 6, not "4 or more".
    client.post(f"{base}/household", data={"size": "6", "programs": "none"})
    assert sealed_of(client, links.case_id)["household"]["size"] == 6


def test_a_social_security_number_typed_into_a_free_text_field_is_dropped_not_saved():
    client, ai = typed_client()
    base = start(client)
    for ssn in ("123-45-6789", "123 45 6789", "123456789"):
        typed = client.post(
            f"{base}/type",
            data={"hospital_ccn": "229999", "account_reference": ssn, "amount_due": "1850"},
            follow_redirects=False,
        )
        # Dropped, and the rest of the bill carries on.
        assert typed.status_code == 303, ssn
        bill = sealed_of(client, only_case(client))["bill"]
        assert bill["account_reference"] is None and bill["amount_due"] == "1850", ssn
    # An amount of nine digits is an SSN shape too, written with commas or not: dropped, and the
    # bill carries on without it.
    typed = client.post(
        f"{base}/type",
        data={"hospital_ccn": "229999", "amount_due": "$123,456,789"},
        follow_redirects=False,
    )
    assert typed.status_code == 303
    assert sealed_of(client, only_case(client))["bill"]["amount_due"] is None
    client.post(f"{base}/household", data={"size": "1", "programs": "none"})
    skipped = client.post(
        f"{base}/income",
        data={"amount": "123,456,789", "period": "year"},
        follow_redirects=False,
    )
    assert skipped.headers["location"] == f"{base}/result"
    assert sealed_of(client, only_case(client))["household"]["annual_income"] is None
    # The check page's fix form: amounts and a program typed as an SSN are dropped, SNAP is kept.
    client.post(
        f"{base}/correct",
        data={
            "size": "1",
            "amount_due": "123,456,789",
            "annual_income": "123-45-6789",
            "programs": "123-45-6789, SNAP",
        },
    )
    sealed = sealed_of(client, only_case(client))
    stored = json.dumps(sealed)
    for digits in ("6789", "123456789"):
        assert digits not in stored, digits
    assert sealed["household"]["programs"] == ["SNAP"]
    assert ai.calls == []


class SSNModel(FakeAI):
    """The model reads a bill with a Social Security number on it, answering through the same
    validation the real client uses."""

    def complete_json(self, role, messages, schema, *, phi, purpose, max_tokens=2000):
        if schema is BillExtract:
            answer = {
                "hospital_name": "St. Example Medical Center",
                "statement_date": "2026-09-03",
                "amount_due": 1850.0,
                "account_reference": "123 45 6789",
                "patient_name": "Pat Example 123-45-6789",
                "confidence": 0.9,
            }
            return schema.model_validate_json(json.dumps(answer))
        return super().complete_json(role, messages, schema, phi=phi, purpose=purpose)


def test_a_social_security_number_returned_by_the_model_is_dropped_before_it_is_saved():
    client, links = seeded_client(ai=SSNModel())
    base = f"/c/{links.caregiver_token}"
    readback = client.post(f"{base}/bill", files=photo())
    assert readback.status_code == 200 and "$1,850.00" in readback.text
    sealed = sealed_of(client, links.case_id)
    assert sealed["bill"]["account_reference"] is None
    assert sealed["bill"]["patient_name"] is None
    assert sealed["bill"]["hospital_name"] == "St. Example Medical Center"
    stored = json.dumps(sealed)
    assert "6789" not in stored and "123 45" not in stored


def test_the_photo_only_link_has_no_typed_path_and_keeps_its_photo_steps():
    client, links = seeded_client()
    limited = f"/s/{links.senior_token}"
    page = client.get(limited).text
    assert COVER_SSN in page and "Type it in instead" not in page and "/type" not in page
    assert client.get(f"{limited}/type").status_code == 404
    assert client.post(f"{limited}/type", data={"hospital_ccn": "229999"}).status_code == 404
    # A case typed under the full link: the photo-only link's income step still asks for the
    # letter photo and leaves the typing to the helper.
    full = f"/c/{links.caregiver_token}"
    client.post(f"{full}/type", data={"hospital_ccn": "229999"})
    income = client.get(f"{limited}/income").text
    assert 'type="file"' in income and COVER_SSN in income and 'name="amount"' not in income


def test_a_photo_after_typing_puts_the_case_back_on_the_photo_path():
    client, links = seeded_client()
    base = f"/c/{links.caregiver_token}"
    client.post(f"{base}/type", data={"hospital_ccn": "229999", "account_reference": "A-1"})
    assert sealed_of(client, links.case_id)["typed"] is True
    client.post(f"{base}/bill", files=photo())
    sealed = sealed_of(client, links.case_id)
    assert "typed" not in sealed and sealed["bill"]["account_reference"] is None
    income = client.get(f"{base}/income").text
    assert 'type="file"' in income and 'name="monthly"' in income


def test_an_approved_typed_case_is_not_rewritten_by_the_typed_form():
    client, ai = typed_client()
    base = start(client)
    type_through(client, base, {"hospital_ccn": "229999"}, income={"amount": "1900"})
    client.post(f"{base}/approve")
    for answer in (
        client.get(f"{base}/type", follow_redirects=False),
        client.post(f"{base}/type", data={}, follow_redirects=False),
    ):
        assert answer.headers["location"] == f"{base}/result"


def test_social_security_number_shapes():
    for ssn in ("123-45-6789", "123 45 6789", "123456789", "Acct 123-45-6789", "A123456789"):
        assert drop_ssn(ssn) is None, ssn
    for kept in (
        "617-555-0100",  # a phone number
        "6175550100",  # ten digits
        "02118-1234",  # a ZIP+4
        "123-45 6789",  # two different separators
        "12345678",  # eight digits
        "A-1001",
        "2026-09-03",
        "",
        None,
    ):
        assert drop_ssn(kept) == kept, kept
    assert BillExtract(account_reference="123-45-6789").account_reference is None
    assert BillExtract(statement_date=date(2026, 9, 3)).statement_date == date(2026, 9, 3)


# Words that say a photo was taken or read: none may reach a typed case.
PHOTO_WORDS = ("what we read", "in the photo", "in your photo", "photographed", "new photo")


def test_a_typed_case_never_says_a_photo_was_read():
    client, ai = typed_client()
    base = start(client)
    # A typed date that is not marked as the first bill: the provisional-date notes show.
    type_through(
        client,
        base,
        {"hospital_ccn": "229999", "statement_date": "2026-09-03"},
        income={"amount": "1900"},
    )
    pages = {"result": client.get(f"{base}/result").text, "check": client.get(base).text}
    assert (
        "<h1>Check your details</h1>" in pages["check"] and "<h2>Your bill</h2>" in pages["check"]
    )
    assert "Counted from the statement date (September 3, 2026)." in pages["check"]
    client.post(f"{base}/approve")
    pages["form"] = client.get(f"{base}/form").text
    assert "Counted from this bill's date." in pages["form"]
    pages["reminders"] = client.get(f"{base}/reminders.ics").text
    pages["packet"] = pdf_text(client.get(f"{base}/packet.pdf").content)
    assert "Counted from the date of the statement you gave Waive" in pages["packet"]
    # A typed hospital with no checked policy: the wait page.
    other = start(client)
    pages["wait"] = type_through(client, other, {"hospital_ccn": "228888"}).text
    assert f'<a href="{other}/bill" class="btn quiet">Start again</a>' in pages["wait"]
    # An income above every limit: the answer points at the check page in the same words.
    third = start(client)
    pages["not eligible"] = type_through(
        client, third, {"hospital_ccn": "229999"}, income={"amount": "900000", "period": "year"}
    ).text
    assert "The next page shows the details we used." in pages["not eligible"]
    for name, text in pages.items():
        folded = " ".join(text.split()).lower()
        for words in PHOTO_WORDS:
            assert words not in folded, (name, words)
    assert ai.calls == []


def test_the_typed_and_photo_steps_say_what_happens_to_what_is_sent():
    client, ai = typed_client()
    base = start(client)
    photo_step = client.get(f"{base}/bill").text
    assert COVER_SSN in photo_step
    assert (
        "Your photo is sent to an AI reading service so the bill can be read. Waive does not "
        "keep the photo. It keeps what was read, encrypted, with your case. You can delete your "
        "case at any time."
    ) in photo_step
    assert "stays private" not in photo_step
    typed = client.get(f"{base}/type").text
    assert (
        "No photo is needed. What you type is not sent to an AI reading service. Waive keeps it "
        "encrypted with your case, and you can delete your case at any time."
    ) in typed
    assert "private" not in typed.lower()


def test_the_next_page_says_when_a_typed_account_number_was_dropped():
    client, ai = typed_client()
    base = start(client)
    note = "We did not keep the account number you typed because it has nine digits"
    dropped = client.post(
        f"{base}/type",
        data={"hospital_ccn": "229999", "account_reference": "123 45 6789"},
        follow_redirects=False,
    )
    assert dropped.headers["location"] == f"{base}/household?dropped=account"
    page = client.get(dropped.headers["location"]).text
    assert note in page and "You can write it on the form yourself." in page
    kept = client.post(
        f"{base}/type",
        data={"hospital_ccn": "229999", "account_reference": "A-1001"},
        follow_redirects=False,
    )
    assert kept.headers["location"] == f"{base}/household"
    assert note not in client.get(kept.headers["location"]).text
    assert ai.calls == []


def test_see_enclosed_statement_only_where_the_packet_asks_for_the_statement():
    client, ai = typed_client()
    base = start(client)
    type_through(client, base, {"hospital_ccn": "229999"}, income={"amount": "1900"})
    client.post(f"{base}/approve")
    text = pdf_text(client.get(f"{base}/packet.pdf").content)
    assert "enclosed statement" in text
    assert "[ ] A copy of the hospital statement" in text


def test_a_typed_case_for_a_hospital_on_hold_takes_the_under_review_path():
    # PR #17's owner hold and the typed path together: no answer, no packet, no model call.
    client, ai = typed_client()
    engine = client.app.state.deps.engine
    hold_now(engine, "229999")
    base = start(client)
    # The registry still lists the hospital, so it can be typed; the case just gets no answer.
    assert '<option value="229999">' in client.get(f"{base}/type").text
    result = type_through(
        client,
        base,
        {"hospital_ccn": "229999", "statement_date": "2026-09-03", "amount_due": "1850"},
        income={"amount": "1900"},
    )
    assert "Waive does not have a checked policy for this hospital yet." in result.text
    assert "250%" not in result.text and "free care" not in result.text.lower()
    review = client.get(base).text
    assert "still being checked" in review and "Likely free care" not in review
    assert "250%" not in review
    # Nothing to approve, no form page, no packet.
    approve = client.post(f"{base}/approve", follow_redirects=False)
    assert approve.headers["location"] == base
    assert client.get(f"{base}/form", follow_redirects=False).status_code == 303
    assert client.get(f"{base}/packet.pdf").status_code == 404
    with session_scope(engine) as session:
        row = session.get(CaseRow, only_case(client))
        assert row.status == "confirmed" and row.prediction is None
    assert ai.calls == []
