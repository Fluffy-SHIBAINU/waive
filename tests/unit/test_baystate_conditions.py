"""Two conditions of Baystate's own program (BH Hospitals Financial Assistance Policy, page 9 and
pages 11 to 12): it is for residents of four counties, and the patient applies through the state
first, that application counting as the hospital's. Waive asks no county and no home state (a
case's state is the hospital's), so every reader says both beside the tier, as conditions, on
every answer that offers help; a sheet without them answers, reads and dumps as before. A quote
stored in several spans (" || ") reads with an ellipsis wherever a patient sees it, and a sheet
whose hospital takes the state's application calls what Waive makes a letter, never a form."""

import base64
from decimal import Decimal

import pytest

from waive.atlas import repo
from waive.atlas.corrections import corrections_file, load_corrections
from waive.atlas.publish import publish_sheet
from waive.atlas.samples import SAMPLE_SOURCE_ID, st_example_sheet
from waive.atlas.schema import (
    OTHER_COVERAGE_CONDITION,
    STATE_FIRST_CONDITION,
    Cited,
    residency_condition,
)
from waive.atlas.selfcheck import selfcheck
from waive.atlas.verify import (
    LIST_REASON,
    SPAN_SEPARATOR,
    STATE_FIRST_REASON,
    quote_found,
    shown_quote,
    verify_sheet,
)
from waive.cases.service import CaseContext, confirm_bill, set_household, start_case
from waive.cases.vault import FieldCipher, TokenSigner, new_key
from waive.db import CaseRow, init_db, make_engine, session_scope
from waive.learning.gaps import MISSING_FORM, gap_ask
from waive.learning.outcomes import Decision, DenialReason, OutcomeExtract
from waive.learning.triage import LIMITED_DENIED_HELP, Triage, appeal_draft, triage
from waive.rules.eligibility import Household, Tier, evaluate_eligibility
from waive.rules.explain import (
    FORM_CLOSING,
    STATE_FIRST_CLOSING,
    caregiver_summary,
    senior_message,
)
from waive.web.plain import field_label, plain_lines

from tests.unit.test_atlas_baystate_guard import EXHIBIT, POLICY_ID, sheet_for
from tests.unit.test_case_service import TODAY, FakeAI
from tests.unit.test_publish_public import skip_without
from tests.unit.test_tier_scope import AT_300, NAME, limited_sheet, seeded, words_per_sentence
from tests.unit.test_web_senior import HOSPITAL
from tests.unit.test_web_typed import pdf_text, start

skip_without(corrections_file("ma-baystate-tiers"))
COUNTIES = ["Franklin", "Hampden", "Hampshire", "Worcester"]
RESIDENCY = (
    "This hospital's own program is for residents of Franklin, Hampden, Hampshire or Worcester "
    "County."
)
FILE = [c for c in load_corrections(corrections_file("ma-baystate-tiers")) if not c.prepared]
[RES] = [c for c in FILE if (c.ccn, c.field) == ("220077", "eligibility.residency_counties")]
[FIRST] = [c for c in FILE if (c.ccn, c.field) == ("220077", "programs.state_first")]
[OTHER] = [c for c in FILE if (c.ccn, c.field) == ("220077", "eligibility.other_coverage_excluded")]
# The exclusion, said in the policy's own words.
EXCLUSION = OTHER_COVERAGE_CONDITION.format(quote=OTHER.quote)
# St. Example gives free care to 250%; at 1.5 times the 1-person guideline income is 150%.
AT_150 = Decimal("23940")


def conditioned(sheet=None, source_id=SAMPLE_SOURCE_ID):
    """The sheet (St. Example with its band on full charges only) with Baystate's three
    conditions, quoted as the corrections file quotes them."""
    sheet = sheet or limited_sheet()
    counties = Cited[list[str]](
        value=COUNTIES, quote=RES.quote, source_id=source_id, checked_on=TODAY
    )
    first = Cited[bool](value=True, quote=FIRST.quote, source_id=source_id, checked_on=TODAY)
    other = Cited[bool](value=True, quote=OTHER.quote, source_id=source_id, checked_on=TODAY)
    rules = {"residency_counties": counties, "other_coverage_excluded": other}
    return sheet.model_copy(
        update={
            "eligibility": sheet.eligibility.model_copy(update=rules),
            "programs": sheet.programs.model_copy(update={"state_first": first}),
        }
    )


def html(text: str) -> str:
    return text.replace("'", "&#39;").replace('"', "&#34;")


# The sentences


def test_the_sentences_are_plain_and_short():
    assert residency_condition(COUNTIES) == RESIDENCY
    assert residency_condition(["Worcester"]).endswith("residents of Worcester County.")
    for sentence in (RESIDENCY, STATE_FIRST_CONDITION):
        assert all(count <= 14 for count in words_per_sentence(sentence)), sentence
        assert "you" not in sentence.lower().split()  # the packet letter is to the hospital


# The evaluator

HELP = [
    pytest.param(Household(1, AT_150, "MA"), Tier.FREE, id="free-care"),
    pytest.param(Household(1, AT_300, "MA"), Tier.DISCOUNT, id="full-charges-band"),
    pytest.param(Household(1, None, "MA", programs=("MassHealth",)), Tier.FREE, id="presumptive"),
]


@pytest.mark.parametrize(("household", "tier"), HELP)
def test_every_help_answer_says_both_conditions_and_keeps_its_numbers(household, tier):
    before = evaluate_eligibility(limited_sheet(), household)
    after = evaluate_eligibility(conditioned(), household)
    assert after.tier is before.tier is tier
    kept = ("discount_percent", "fpl_percent", "reasons", "limit", "warnings", "missing")
    assert all(getattr(after, name) == getattr(before, name) for name in kept)
    assert before.conditions == ()
    assert [(c.text, c.field_path, c.quote, c.source_id) for c in after.conditions] == [
        (RESIDENCY, "eligibility.residency_counties", RES.quote, SAMPLE_SOURCE_ID),
        (STATE_FIRST_CONDITION, "programs.state_first", FIRST.quote, SAMPLE_SOURCE_ID),
        (
            EXCLUSION,
            "eligibility.other_coverage_excluded",
            OTHER.quote,
            SAMPLE_SOURCE_ID,
        ),
    ]


@pytest.mark.parametrize(
    "household",
    [Household(1, AT_300 * 2, "MA"), Household(1, None, "MA")],
    ids=["above-the-table", "no-income-yet"],
)
def test_an_answer_that_offers_no_help_carries_no_condition(household):
    assert evaluate_eligibility(conditioned(), household).conditions == ()


def test_the_selfcheck_still_passes():
    assert selfcheck([conditioned()]).ok


# Messages (rules/explain.py)


@pytest.mark.parametrize(("household", "tier"), HELP)
def test_the_result_message_says_both_and_promises_nothing(household, tier):
    result = evaluate_eligibility(conditioned(), household)
    for alone in (False, True):
        message = senior_message(result, NAME, alone=alone)
        # The county was not asked: the residency is said; the closing says the state route.
        assert RESIDENCY in message and EXCLUSION in message
        assert message.endswith(STATE_FIRST_CLOSING) and STATE_FIRST_CONDITION not in message
        assert "likely" not in message.lower() and "off this bill" not in message
        assert "gives free care to people like you" not in message
        assert all(count <= 14 for count in words_per_sentence(message)), message
    opening = "Good news. You may not have to pay this bill." if tier is Tier.FREE else NAME
    assert senior_message(result, NAME).startswith(opening)


def test_the_check_summary_says_possible_and_quotes_both_conditions():
    result = evaluate_eligibility(conditioned(), Household(1, AT_150, "MA"))
    summary = caregiver_summary(result, NAME)
    assert summary.startswith(f"Possible free care at {NAME}.")
    for text, quote in ((RESIDENCY, RES.quote), (STATE_FIRST_CONDITION, FIRST.quote)):
        assert f'{text}\nPolicy says: "{shown_quote(quote)}"' in summary
    # The exclusion is said in the policy's own words: no second "Policy says" line.
    assert f"{EXCLUSION}\n" in summary and summary.count(OTHER.quote) == 1
    band = caregiver_summary(evaluate_eligibility(conditioned(), Household(1, AT_300, "MA")), NAME)
    assert band.startswith(f"Possible 60% discount at {NAME}.")


def test_a_sheet_without_the_conditions_reads_as_before():
    free = evaluate_eligibility(st_example_sheet(), Household(1, AT_150, "MA"))
    assert free.conditions == ()
    assert senior_message(free, "St. Example") == (
        "Good news. You may not have to pay this bill. St. Example gives free care to people "
        "like you. We can fill in the form for you."
    )
    assert caregiver_summary(free, "St. Example").startswith("Likely free care at St. Example.")


# The atlas sheet page and its JSON (web/plain.py, routes_atlas.py)


def test_the_plain_lines_say_the_sentences():
    assert plain_lines(COUNTIES, "eligibility.residency_counties") == [RESIDENCY]
    assert plain_lines(True, "programs.state_first") == [STATE_FIRST_CONDITION]
    assert field_label("eligibility.residency_counties") == (
        "Where you must live for the hospital's own program"
    )
    assert field_label("programs.state_first") == "Apply to the state first"


def test_the_atlas_page_and_json_say_both_and_store_no_sentence():
    client, engine = seeded(conditioned())
    page = client.get(f"/atlas/{HOSPITAL['ccn']}").text
    assert html(RESIDENCY) in page and html(STATE_FIRST_CONDITION) in page
    assert "Franklin, Hampden, Hampshire and Worcester counties." in page  # the quote
    data = client.get(f"/atlas/{HOSPITAL['ccn']}.json").json()
    assert data["eligibility"]["residency_counties"]["value"] == COUNTIES
    assert data["eligibility"]["residency_counties"]["condition"] == RESIDENCY
    assert data["programs"]["state_first"]["condition"] == STATE_FIRST_CONDITION
    with session_scope(engine) as session:
        _, row = repo.latest_sheet(session, HOSPITAL["ccn"])
        assert "condition" not in row.body["eligibility"]["residency_counties"]
        assert "condition" not in row.body["programs"]["state_first"]


def test_a_sheet_without_them_has_no_condition_in_its_json():
    client, _ = seeded(st_example_sheet())
    data = client.get(f"/atlas/{HOSPITAL['ccn']}.json").json()
    assert data["eligibility"]["residency_counties"] is None
    assert data["programs"]["state_first"] is None


# The result page, the check page and the packet letter, through the typed path


@pytest.mark.parametrize(
    ("monthly", "headline"),
    [("1,995", "Likely free care"), ("3,990", "Possible 60% discount")],
    ids=["free-care", "full-charges-band"],
)
def test_result_check_and_packet_say_both_conditions(monthly, headline):
    client, _ = seeded(conditioned())
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    client.post(
        f"{base}/household",
        data={"size": "1", "programs": "none", "county": "Hampden", "employer": "no"},
    )
    result = client.post(
        f"{base}/income", data={"amount": monthly, "period": "month"}, follow_redirects=True
    ).text
    check = client.get(base).text
    lives = f"Lives in Hampden County. {RESIDENCY}"
    assert html(EXCLUSION) in result and html(STATE_FIRST_CLOSING) in result
    for text in (lives, STATE_FIRST_CONDITION, EXCLUSION):
        assert html(text) in check
    assert headline in check
    client.post(f"{base}/approve")
    packet = pdf_text(client.get(f"{base}/packet.pdf").content)
    assert headline in packet
    for text in (lives, STATE_FIRST_CONDITION, EXCLUSION):
        assert text in packet
    assert "Franklin, Hampden, Hampshire and Worcester counties." in packet  # the quote


# The case service and triage: a denial for where the patient lives is no hospital slip


@pytest.fixture
def ctx():
    engine = make_engine("sqlite+pysqlite:///:memory:")
    init_db(engine)
    with session_scope(engine) as session:
        repo.upsert_hospital(session, {**HOSPITAL, "hospital_type": "Acute Care Hospitals"})
        publish_sheet(session, conditioned())
        yield CaseContext(
            session=session,
            ai=FakeAI(),
            cipher=FieldCipher(base64.b64decode(new_key())),
            signer=TokenSigner("x" * 40),
            today=TODAY,
        )


def test_free_care_on_a_condition_is_flagged_and_its_denial_is_no_slip(ctx):
    links = start_case(ctx, "MA")
    confirm_bill(ctx, links.case_id, {"amount_due": "300.00"}, ccn=HOSPITAL["ccn"])
    shown = set_household(ctx, links.case_id, 1, AT_150, ())
    assert shown.tier is Tier.FREE and RESIDENCY in shown.senior_text
    prediction = ctx.session.get(CaseRow, links.case_id).prediction
    assert prediction["tier"] == "free" and prediction["limited"] is True
    denied = OutcomeExtract(decision=Decision.DENIED, reasons=[DenialReason.OTHER])
    found = triage(prediction, denied, prediction["sheet_version"])
    assert found.kind is Triage.CASE_ISSUE and not found.rescout and found.appeal_text is None
    assert LIMITED_DENIED_HELP in (found.help_text or "")


# The recheck (verify.verify_sheet) that `correct` runs before and after


def stored(counties=None, first=None):
    """220077 as PR #18 left it, with the two conditions as the file quotes them (`counties` and
    `first` change them), against the stand-in policy text the guard tests store."""
    sheet = conditioned(sheet_for("220077", "BAYSTATE MEDICAL CENTER"), POLICY_ID)
    rules, programs = sheet.eligibility, sheet.programs
    return sheet.model_copy(
        update={
            "eligibility": rules.model_copy(
                update={
                    "residency_counties": rules.residency_counties.model_copy(update=counties or {})
                }
            ),
            "programs": programs.model_copy(
                update={"state_first": programs.state_first.model_copy(update=first or {})}
            ),
        }
    )


def rejected(sheet):
    return dict(verify_sheet(sheet, {POLICY_ID: EXHIBIT}).rejected)


def test_the_recheck_accepts_both_as_the_file_quotes_them():
    report = verify_sheet(stored(), {POLICY_ID: EXHIBIT})
    assert {"eligibility.residency_counties", "programs.state_first"} <= set(report.accepted)


def test_the_recheck_rejects_a_county_the_quote_does_not_name():
    more = stored(counties={"value": [*COUNTIES, "Berkshire"]})
    assert rejected(more)["eligibility.residency_counties"] == LIST_REASON
    nameless = stored(counties={"quote": FIRST.quote})
    assert rejected(nameless)["eligibility.residency_counties"] == "quote names no county"


def test_the_recheck_rejects_state_first_on_a_quote_that_does_not_say_it():
    assert rejected(stored(first={"quote": RES.quote}))["programs.state_first"] == (
        STATE_FIRST_REASON
    )


# The corrections file


def test_the_file_gives_each_hospital_both_conditions_in_the_same_words():
    for field, value, quote in (
        ("eligibility.residency_counties", COUNTIES, RES.quote),
        ("programs.state_first", True, FIRST.quote),
    ):
        entries = [c for c in FILE if c.field == field]
        assert [c.ccn for c in entries] == ["220077", "220016", "220065", "220030"]
        assert all((c.was, c.value, c.quote) == (None, value, quote) for c in entries)
        assert {c.source.key for c in entries} == {"baystate-policy"}


def test_the_state_first_sentence_is_quoted_in_two_spans_around_the_page_number():
    # Page 11's sentence runs onto page 12, and the stored text has "-12-" inside it: the whole
    # sentence as one span is not in the text, its two halves are, word for word.
    first, second = FIRST.quote.split(" || ")
    assert first.endswith("patients must first apply under those programs before")
    assert second.startswith("seeking assistance under the Hospital Supplemental")
    assert not quote_found(f"{first} {second}", EXHIBIT)
    assert quote_found(first, EXHIBIT) and quote_found(second, EXHIBIT)
    assert quote_found(RES.quote, EXHIBIT)
    assert "patient’s application" in second  # the apostrophe as the policy prints it


# A quote in several spans reads with an ellipsis; the stored quote and the JSON keep " || "

SHOWN_FIRST = "patients must first apply under those programs before \u2026 seeking assistance"


def test_a_multi_span_quote_is_shown_with_an_ellipsis():
    assert shown_quote("a quote of one span") == "a quote of one span"
    assert shown_quote(
        "151%-300% Baystate Medical Center 59%** || Baystate Wing Hospital 60%**"
    ) == ("151%-300% Baystate Medical Center 59%** \u2026 Baystate Wing Hospital 60%**")
    shown = shown_quote(FIRST.quote)
    assert SHOWN_FIRST in shown and "||" not in shown
    assert shown.replace(" \u2026 ", SPAN_SEPARATOR) == FIRST.quote  # nothing else changes


def test_no_page_a_patient_sees_shows_the_span_marker():
    sheet = conditioned()
    tiers = sheet.eligibility.discount_tiers
    banded = tiers.model_copy(update={"quote": f"{tiers.quote} || 250% to 400%"})
    rules = sheet.eligibility.model_copy(update={"discount_tiers": banded})
    client, engine = seeded(sheet.model_copy(update={"eligibility": rules}))
    atlas = client.get(f"/atlas/{HOSPITAL['ccn']}").text
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    client.post(
        f"{base}/household",
        data={"size": "1", "programs": "none", "county": "Hampden", "employer": "no"},
    )
    result = client.post(
        f"{base}/income", data={"amount": "3,990", "period": "month"}, follow_redirects=True
    ).text
    check = client.get(base).text
    client.post(f"{base}/approve")
    packet = pdf_text(client.get(f"{base}/packet.pdf").content)
    for page in (atlas, result, check, packet):
        assert "||" not in page
        assert SHOWN_FIRST in page
    shown_band = f"{tiers.quote} \u2026 250% to 400%"
    assert shown_band in atlas.replace("&#39;", "'") and shown_band in packet
    data = client.get(f"/atlas/{HOSPITAL['ccn']}.json").json()
    assert data["programs"]["state_first"]["quote"] == FIRST.quote  # raw, for verification
    assert SPAN_SEPARATOR in data["eligibility"]["discount_tiers"]["quote"]
    with session_scope(engine) as session:
        sheet, _ = repo.latest_sheet(session, HOSPITAL["ccn"])
        assert sheet.programs.state_first.quote == FIRST.quote


def test_the_appeal_draft_shows_no_span_marker():
    sheet = conditioned()
    tiers = sheet.eligibility.discount_tiers
    banded = tiers.model_copy(update={"quote": "60% || 250% to 400%"})
    sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"discount_tiers": banded})}
    )
    denied = OutcomeExtract(decision=Decision.DENIED, reasons=[DenialReason.OTHER])
    draft = appeal_draft(sheet, {"tier": "discount", "fpl_band": "201-300"}, denied)
    assert 'states: "60% \u2026 250% to 400%"' in draft and "||" not in draft


# Where the hospital takes the state's application: Waive makes a letter, never "the form"


def residency_only():
    sheet = conditioned()
    return sheet.model_copy(
        update={"programs": sheet.programs.model_copy(update={"state_first": None})}
    )


@pytest.mark.parametrize(("household", "tier"), HELP)
def test_the_card_closes_with_the_letter_where_the_state_takes_the_application(household, tier):
    result = evaluate_eligibility(conditioned(), household)
    assert result.state_first
    for alone in (False, True):
        message = senior_message(result, NAME, alone=alone)
        assert message.endswith(STATE_FIRST_CLOSING) and FORM_CLOSING not in message
        assert all(count <= 14 for count in words_per_sentence(message)), message
    other = evaluate_eligibility(residency_only(), household)
    assert not other.state_first
    assert senior_message(other, NAME).endswith(FORM_CLOSING)


def test_every_other_sheet_keeps_the_form_closing():
    for sheet in (st_example_sheet(), limited_sheet()):
        for monthly in (AT_150, AT_300):
            message = senior_message(evaluate_eligibility(sheet, Household(1, monthly, "MA")), NAME)
            assert message.endswith(FORM_CLOSING) and STATE_FIRST_CLOSING not in message


def walk(sheet):
    """A typed case at 200% of the poverty line: its result page, check page and, once approved,
    the result, check and form pages again."""
    client, _ = seeded(sheet)
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    client.post(
        f"{base}/household",
        data={"size": "1", "programs": "none", "county": "Hampden", "employer": "no"},
    )
    before = [
        client.post(
            f"{base}/income", data={"amount": "3,990", "period": "month"}, follow_redirects=True
        ).text,
        client.get(base).text,
    ]
    client.post(f"{base}/approve")
    after = [
        client.get(f"{base}/result").text,
        client.get(base).text,
        client.get(f"{base}/form").text,
    ]
    return before, after


def test_the_pages_call_it_a_letter_where_the_state_takes_the_application():
    (result, check), (result_after, check_after, form) = walk(conditioned())
    closing = STATE_FIRST_CLOSING.replace("'", "&#39;")
    assert closing in result and "We can fill in the form for you." not in result
    ask = "letter asking the hospital to help you apply"
    assert f"Check your details. Then we make the {ask}, for you to sign and send." in result
    assert "Take a photo of the blank form" not in result  # no hospital form to ask for
    assert f"When it looks right, we make your {ask}." in check and "make my letter" in check
    assert "Your letter is ready." in result_after and "Your letter and reminders" in result_after
    assert "Your letter and reminders" in check_after
    assert "<h1>Your letter and reminders</h1>" in form and "Your letter is ready." in form
    for page in (result, check, result_after, check_after, form):
        assert "make the form" not in page and "Your form" not in page


def test_every_other_sheet_still_calls_it_a_form():
    (result, check), (result_after, _, form) = walk(limited_sheet())
    assert "We can fill in the form for you." in result
    assert "Check your details. Then we make the form for you to sign and send." in result
    assert "When it looks right, we make your form." in check and "make my form" in check
    assert "Your form is ready." in result_after and "<h1>Your form and reminders</h1>" in form


def test_no_blank_form_is_asked_for_where_the_state_takes_the_application():
    without = conditioned().model_copy(
        update={"apply": conditioned().apply.model_copy(update={"submit_methods": None})}
    )
    assert gap_ask(without) is None
    plain = without.model_copy(
        update={"programs": without.programs.model_copy(update={"state_first": None})}
    )
    assert gap_ask(plain) is MISSING_FORM
