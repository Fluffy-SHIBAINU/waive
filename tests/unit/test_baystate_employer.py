"""The job-coverage question (owner's decision, 2026-11-27): where a hospital's sheet excludes
people who can get employer coverage (Baystate, policy page 9), the household step asks "Can you
get health insurance through a job, yours or a family member's?" next to the county question.
Yes rules this program out; I'm not sure is "We can't tell yet"; No lets the income answer stand.
A "no" on any condition wins over "not sure", and "not sure" over a positive answer. The
state-program half of the exclusion is never asked: it stays a condition in the policy's words."""

import itertools
import re

import pytest

from waive.atlas.corrections import corrections_file
from waive.db import CaseRow, session_scope
from waive.rules.eligibility import (
    COUNTY_MISSING,
    EMPLOYER_MISSING,
    EMPLOYER_YES_TEXT,
    HELP_TIERS,
    OTHER_ROUTES,
    Household,
    Tier,
    evaluate_eligibility,
    ruled_out,
    undecided,
)
from waive.rules.explain import STATE_FIRST_CLOSING, caregiver_summary, senior_message

from tests.unit.test_baystate_conditions import (
    AT_150,
    EXCLUSION,
    OTHER,
    RESIDENCY,
    conditioned,
    html,
)
from tests.unit.test_baystate_county import (
    assert_review_only,
    card,
    case_id,
    packet_and_reminders,
    typed,
)
from tests.unit.test_publish_public import skip_without
from tests.unit.test_tier_scope import NAME, limited_sheet, seeded, words_per_sentence
from tests.unit.test_web_flow import sealed_of
from tests.unit.test_web_senior import HOSPITAL
from tests.unit.test_web_typed import start

skip_without(corrections_file("ma-baystate-tiers"))
QUESTION = "Can you get health insurance through a job, yours or a family member&#39;s?"
SHOWN_EXCLUSION = f'Policy says: "{OTHER.quote}"'


def without_exclusion():
    sheet = conditioned()
    rules = sheet.eligibility.model_copy(update={"other_coverage_excluded": None})
    return sheet.model_copy(update={"eligibility": rules})


# The question


def test_the_question_shows_only_where_the_sheet_excludes_job_coverage():
    for sheet, asked in (
        (conditioned(), True),
        (without_exclusion(), False),
        (limited_sheet(), False),
    ):
        client, _ = seeded(sheet)
        base = start(client)
        client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
        page = client.get(f"{base}/household").text
        assert (QUESTION.replace("&#39;", "'") in page) is asked
    county_only, _ = seeded(without_exclusion())
    _, result = typed(county_only, "Hampden", employer=None)
    assert "Likely free care" not in result  # the result page; its headline is on the check page
    assert card(result).startswith("Good news.")  # no question needed to answer it


def test_only_a_button_answers_it_and_the_answer_is_sealed_with_the_case():
    client, _ = seeded(conditioned())
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    county = {"size": "1", "programs": "none", "county": "Hampden"}
    for answer in ({}, {"employer": "maybe"}, {"employer": "Yes"}):
        page = client.post(f"{base}/household", data=county | answer)
        assert "Please say whether you can get health insurance through a job" in page.text
    assert "household" not in sealed_of(client, case_id(client))
    client.post(f"{base}/household", data=county | {"employer": "unsure"})
    assert sealed_of(client, case_id(client))["household"]["employer"] == "unsure"
    assert "employer" not in CaseRow.__table__.columns  # the encrypted blob only


def test_the_check_page_shows_and_fixes_the_answer():
    client, _ = seeded(conditioned())
    base, _ = typed(client, "Hampden", employer="unsure")
    check = client.get(base).text
    assert "Health insurance through a job" in check and "Not sure</strong>" in check
    assert f'href="{base}/household" class="btn primary">Answer the questions' in check
    client.post(f"{base}/correct", data={"size": "1", "annual_income": "23940", "employer": "no"})
    assert sealed_of(client, case_id(client))["household"]["employer"] == "no"
    client.post(f"{base}/correct", data={"size": "1", "annual_income": "23940", "employer": ""})
    assert sealed_of(client, case_id(client))["household"]["employer"] == "no"  # kept


# Every combination of the two answers


COUNTIES = ["Hampden", "other", "unsure", None]
EMPLOYERS = ["no", "yes", "unsure", None]


@pytest.mark.parametrize(("county", "employer"), list(itertools.product(COUNTIES, EMPLOYERS)))
def test_every_combination_of_the_two_answers(county, employer):
    household = Household(1, AT_150, "MA", county=county, employer=employer)
    result = evaluate_eligibility(conditioned(), household)
    said = senior_message(result, NAME)
    headline = caregiver_summary(result, NAME).split("\n")[0]
    paths = [reason.field_path for reason in result.reasons]
    if county == "other" or employer == "yes":
        # Any "no" on a condition wins over "not sure" and over the income answer.
        assert result.tier is Tier.NOT_ELIGIBLE and ruled_out(result)
        assert ("eligibility.residency_counties" in paths) is (county == "other")
        assert ("eligibility.other_coverage_excluded" in paths) is (employer == "yes")
        assert said.endswith(" ".join(OTHER_ROUTES))
        for word in ("Good news", "Possible", "Likely", "denied", "no help"):
            assert word not in said and word not in headline
    elif "unsure" in (county, employer):
        # Then any "not sure": no answer either way from this program.
        assert result.tier is Tier.NEEDS_INFO and undecided(result)
        assert said.startswith("We can't tell yet.") and headline.startswith("We can't tell yet")
        assert (RESIDENCY in said) is (county == "unsure")
        assert (EXCLUSION in said) is (employer == "unsure")
        assert (COUNTY_MISSING in result.missing) is (county == "unsure")
        assert (EMPLOYER_MISSING in result.missing) is (employer == "unsure")
    else:
        # The income answer stands; "Likely" only once both questions are answered.
        assert result.tier is Tier.FREE and result.tier in HELP_TIERS
        likely = county == "Hampden" and employer == "no"
        assert headline.startswith("Likely free care" if likely else "Possible free care")
        # The state-program half of the exclusion is never asked: it stays beside the answer.
        assert EXCLUSION in said and said.endswith(STATE_FIRST_CLOSING)
        assert (RESIDENCY in said) is (county is None)
    # Waive's own sentences stay short; the policy's words quoted inside one are as written.
    own = re.sub(r'The policy says: "[^"]*"', "", said)
    assert all(count <= 14 for count in words_per_sentence(own)), said


# Yes and not sure, on the result, the check page, the packet and the reminders


def under_card(page: str) -> str:
    after = page[page.index('id="result-text"') :]
    after = after[after.index("</div>") + len("</div>") :]
    return re.search(r"<p[^>]*>(.*?)</p>", after, re.S).group(1).replace("&#34;", '"')


def test_yes_rules_out_this_program_in_the_policys_words_and_points_to_the_other_routes():
    client, _ = seeded(conditioned())
    base, result = typed(client, "Hampden", employer="yes")
    said = card(result).replace("&#34;", '"')
    yes = EMPLOYER_YES_TEXT.format(quote=OTHER.quote)
    assert said == " ".join([yes, *OTHER_ROUTES])  # the policy's words in the card itself
    assert "not eligible" not in said.replace(OTHER.quote, "")  # only inside the quote
    check = client.get(base).text
    assert (
        f"{html(NAME)}&#39;s own program may not be available to people who can get job coverage."
        in check
    )
    assert html(OTHER_ROUTES[0]) in check
    assert_review_only(packet_and_reminders(client, base))
    with session_scope(client.app.state.deps.engine) as session:
        assert session.get(CaseRow, case_id(client)).prediction is None


def test_not_sure_is_we_cant_tell_yet_with_the_exclusion_beside_it():
    client, _ = seeded(conditioned())
    base, result = typed(client, "Hampden", employer="unsure")
    said = card(result)
    assert said == f"We can't tell yet. {EXCLUSION}"  # the policy's words in the card itself
    check = client.get(base).text
    assert f"We can&#39;t tell yet at {NAME}." in check
    assert "Still needed: whether you can get health insurance through a job." in check
    assert_review_only(packet_and_reminders(client, base))


def test_no_lets_the_income_answer_stand_and_keeps_the_state_half_as_a_condition():
    client, _ = seeded(conditioned())
    base, result = typed(client, "Hampden", employer="no")
    said = card(result)
    assert f"{NAME} gives free care to people like you." in said
    assert EXCLUSION in said and said.endswith(STATE_FIRST_CLOSING)
    assert f"Likely free care at {NAME}." in client.get(base).text
    packet = packet_and_reminders(client, base)
    assert "Likely free care" in packet and "I believe I qualify" not in packet
    assert OTHER.quote.replace("’", "'") in packet.replace("’", "'")


# The letter: it asks the hospital to help the patient apply, as the card promises


def test_the_letter_asks_the_hospitals_financial_counselors_to_help_the_patient_apply():
    client, _ = seeded(conditioned())
    base, result = typed(client, "Hampden", employer="no")
    assert card(result).endswith("Waive can write a letter asking the hospital to help you apply.")
    assert "Then we make the letter asking the hospital to help you apply" in result
    client.post(f"{base}/approve")
    form = client.get(f"{base}/form").text
    assert "a letter asking the hospital's financial counselors to help you apply" in form
    packet = packet_and_reminders(client, base)
    assert "To: Financial Counseling, " in packet
    assert (
        "I am writing to ask a financial counselor to help me apply for MassHealth or the Health "
        "Safety Net, about the enclosed statement. Your policy says that this application also "
        "counts as my application for your own financial assistance program."
    ) in packet
    plain, _ = seeded(limited_sheet())
    base, _ = typed(plain, None)
    plain.post(f"{base}/approve")
    other = packet_and_reminders(plain, base)
    assert "To: Patient Financial Services" in other and "financial counselor" not in other
