"""The county question (prepared for the owner, not decided): where a hospital's sheet lists the
counties its own program is for (Baystate, policy page 9), the household step asks "Which county
do you live in?" in both the typed and the photo path. A listed county lets the income answer
stand as "Likely", with the other conditions beside it; "I'm not sure" gives no answer either way
("We can't tell yet"); another county or state gives no answer from this program and points to
the state route and a payment plan. A sheet without counties never asks."""

import re
from html import unescape

import pytest
from sqlalchemy import select

from waive.atlas import repo
from waive.atlas.corrections import corrections_file, load_corrections
from waive.atlas.publish import publish_sheet
from waive.atlas.samples import st_example_sheet
from waive.atlas.schema import STATE_FIRST_CONDITION, Cited
from waive.atlas.selfcheck import selfcheck
from waive.atlas.verify import OTHER_COVERAGE_REASON, quote_found, verify_sheet
from waive.cases.service import start_case
from waive.db import CaseRow, session_scope
from waive.rules.eligibility import (
    ASSET_WARNING,
    COUNTY_OTHER,
    COUNTY_UNSURE,
    HELP_TIERS,
    OTHER_ROUTES,
    Household,
    evaluate_eligibility,
)
from waive.rules.explain import STATE_FIRST_CLOSING, caregiver_summary, senior_message

from tests.unit.test_atlas_baystate_guard import EXHIBIT, POLICY_ID
from tests.unit.test_baystate_conditions import (
    AT_150,
    EXCLUSION,
    OTHER,
    RESIDENCY,
    conditioned,
    html,
    stored,
)
from tests.unit.test_publish_public import skip_without
from tests.unit.test_tier_scope import AT_300, NAME, limited_sheet, seeded, words_per_sentence
from tests.unit.test_web_app import make_client
from tests.unit.test_web_flow import sealed_of
from tests.unit.test_web_senior import HOSPITAL, FakeAI, photo
from tests.unit.test_web_typed import pdf_text, start

skip_without(corrections_file("ma-baystate-tiers"))
QUESTION = "Which county do you live in?"
LIVES = f"Lives in Hampden County. {RESIDENCY}"
# St. Example at 150% of the poverty line (free care) and 300% (its 60% band, full charges only).
MONTHLY = {"free": "1,995", "band": "3,990"}


def case_id(client) -> str:
    with session_scope(client.app.state.deps.engine) as session:
        return session.scalars(select(CaseRow.id)).one()


def typed(client, county: str | None, monthly: str = MONTHLY["free"], employer: str | None = "no"):
    """A typed case through the household step (with `county` when given) and the income step:
    the full link, and the result page."""
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    answers = {"size": "1", "programs": "none"} | ({"county": county} if county else {})
    answers |= {"employer": employer} if employer else {}
    client.post(f"{base}/household", data=answers)
    result = client.post(
        f"{base}/income", data={"amount": monthly, "period": "month"}, follow_redirects=True
    )
    return base, result.text


def card(page: str) -> str:
    """The result card's text, as it is read aloud."""
    found = re.search(r'id="result-text">(.*?)</div>', page, re.S)
    assert found, "no result card"
    return unescape(found.group(1))


# The question


def test_the_question_shows_only_where_the_sheet_lists_counties():
    client, _ = seeded(conditioned())
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    page = client.get(f"{base}/household").text
    assert QUESTION in page
    for choice in ("Franklin County", "Hampden County", "Hampshire County", "Worcester County"):
        assert choice in page
    assert "Another county or another state" in page and "I'm not sure" in page

    plain, _ = seeded(limited_sheet())
    base = start(plain)
    plain.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    assert QUESTION not in plain.get(f"{base}/household").text
    _, result = typed(plain, None)
    assert "We can&#39;t tell yet" not in result and QUESTION not in result


def test_the_photo_path_asks_it_too():
    client, engine = make_client(ai=FakeAI())
    with session_scope(engine) as session:
        repo.upsert_hospital(session, HOSPITAL)
        publish_sheet(session, conditioned())
        links = start_case(client.app.state.deps.context(session), "MA")
    base = f"/c/{links.caregiver_token}"
    client.post(f"{base}/bill", files=photo())
    household = client.post(f"{base}/confirm", data={"answer": "yes"}, follow_redirects=True)
    assert str(household.url).endswith(f"{base}/household") and QUESTION in household.text


def test_only_a_button_answers_it_and_the_answer_is_sealed_with_the_case():
    client, _ = seeded(conditioned())
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    for answer in ({}, {"county": "Suffolk"}, {"county": "Hampden County"}):
        page = client.post(f"{base}/household", data={"size": "1", "programs": "none"} | answer)
        assert page.status_code == 200 and "Please pick your county" in page.text
    assert "household" not in sealed_of(client, case_id(client))
    moved = client.post(
        f"{base}/household",
        data={"size": "1", "programs": "none", "county": "Hampden", "employer": "no"},
        follow_redirects=False,
    )
    assert moved.headers["location"] == f"{base}/income"
    assert sealed_of(client, case_id(client))["household"]["county"] == "Hampden"
    assert "county" not in CaseRow.__table__.columns  # the encrypted blob only


def test_the_check_page_shows_and_fixes_the_answer():
    client, _ = seeded(conditioned())
    base, _ = typed(client, "Hampden")
    check = client.get(base).text
    assert "County you live in" in check and "Hampden County</strong>" in check
    client.post(f"{base}/correct", data={"size": "1", "annual_income": "23940", "county": "other"})
    assert sealed_of(client, case_id(client))["household"]["county"] == COUNTY_OTHER
    client.post(f"{base}/correct", data={"size": "1", "annual_income": "23940", "county": ""})
    assert sealed_of(client, case_id(client))["household"]["county"] == COUNTY_OTHER  # kept


# Each answer on the result, the check page, the packet and the reminders


HELP_APPLYING = (
    "I am writing to ask a financial counselor to help me apply for MassHealth or the Health "
    "Safety Net"
)


def assert_review_only(packet: str, state_first: bool = True) -> None:
    """An answer that offers no help: the letter makes its request (on a state-first sheet, help
    applying to the state; otherwise a review) and argues nothing against the person, neither
    the county, the job coverage nor the hospital's own program."""
    if state_first:
        assert "To: Financial Counseling" in packet and HELP_APPLYING in packet
    else:
        assert "Please review my application under your published policy." in packet
    for said in ("I believe I qualify", "can't tell", "Outside the area", RESIDENCY, "Policy says"):
        assert said not in packet
    assert "Your policy states" not in packet and "job coverage" not in packet


def packet_and_reminders(client, base):
    client.post(f"{base}/approve")
    packet = pdf_text(client.get(f"{base}/packet.pdf").content)
    reminders = client.get(f"{base}/reminders.ics")
    assert reminders.status_code == 200 and "BEGIN:VCALENDAR" in reminders.text
    for promise in ("Likely", "Possible", "free care", "discount"):
        assert promise not in reminders.text  # the reminders say when to follow up, never what
    return packet


@pytest.mark.parametrize("tier", ["free", "band"])
def test_a_listed_county_lets_the_income_answer_stand_with_the_other_conditions(tier):
    client, _ = seeded(conditioned())
    base, result = typed(client, "Hampden", MONTHLY[tier])
    said = card(result)
    if tier == "free":
        assert said.startswith("Good news. You may not have to pay this bill.")
        assert f"{NAME} gives free care to people like you." in said
    else:
        assert said.startswith(f"{NAME} may give you a 60% discount.")  # the limit keeps "may"
    assert RESIDENCY not in said  # answered: the county is no longer a condition
    assert EXCLUSION in said and said.endswith(STATE_FIRST_CLOSING)
    check = client.get(base).text
    headline = "Likely free care" if tier == "free" else "Possible 60% discount"
    assert f"{headline} at {NAME}." in check
    for text in (LIVES, STATE_FIRST_CONDITION, EXCLUSION):
        assert html(text) in check
    packet = packet_and_reminders(client, base)
    # A state-first hospital decides after the state does: the letter claims nothing.
    assert f"{headline} at {NAME}." in packet and "I believe I qualify" not in packet
    for text in (LIVES, STATE_FIRST_CONDITION, EXCLUSION):
        assert text in packet


def test_not_sure_gives_no_answer_either_way():
    client, _ = seeded(conditioned())
    base, result = typed(client, COUNTY_UNSURE)
    said = card(result)
    assert said == f"We can't tell yet. {RESIDENCY}"
    for word in ("Likely", "Possible", "Good news", "qualify", "not eligible"):
        assert word not in said
    check = client.get(base).text
    assert f"We can&#39;t tell yet at {NAME}." in check
    assert "Still needed: the county you live in." in check
    assert f'href="{base}/household" class="btn primary">Answer the questions' in check
    assert_review_only(packet_and_reminders(client, base))


def test_another_county_points_to_the_state_route_and_never_says_help_is_refused():
    client, _ = seeded(conditioned())
    base, result = typed(client, COUNTY_OTHER)
    said = card(result)
    assert said == " ".join([RESIDENCY, *OTHER_ROUTES])
    for word in ("Likely", "Possible", "Good news", "not eligible", "denied", "does not qualify"):
        assert word not in said
    assert all(count <= 14 for count in words_per_sentence(said)), said
    check = client.get(base).text
    assert f"Outside the area of {NAME}&#39;s own program." in check
    assert html(OTHER_ROUTES[0]) in check and html(OTHER_ROUTES[1]) in check
    assert_review_only(packet_and_reminders(client, base))
    with session_scope(client.app.state.deps.engine) as session:
        # Decided by the county, not the sheet's income rules: nothing for triage to test.
        assert session.get(CaseRow, case_id(client)).prediction is None


def test_the_closing_sits_beside_the_policy_line_that_says_the_state_application_counts():
    client, _ = seeded(conditioned())
    _, result = typed(client, "Hampden")
    after = result[result.index('id="result-text"') :]
    after = after[after.index("</div>") + len("</div>") :]
    first = re.search(r"<p[^>]*>(.*?)</p>", after, re.S).group(1).replace("&#34;", '"')
    assert first.startswith('Policy says: "… seeking assistance')
    assert "will serve as the patient’s application" in first
    assert after.index("Policy says") < after.index("Read this to me")


# The product rule: no "Possible" or "Likely" without every condition the patient can check

ANSWERS = [None, "Hampden", COUNTY_OTHER, COUNTY_UNSURE]
INCOMES = [AT_150, AT_300, AT_300 * 2, None]


@pytest.mark.parametrize("county", ANSWERS)
@pytest.mark.parametrize("income", INCOMES)
@pytest.mark.parametrize("programs", [(), ("MassHealth",)])
def test_no_possible_or_likely_without_its_conditions(county, income, programs):
    household = Household(1, income, "MA", programs, county=county)
    result = evaluate_eligibility(conditioned(), household)
    summary = caregiver_summary(result, NAME)
    said = senior_message(result, NAME)
    headline = summary.split("\n")[0]
    if result.tier in HELP_TIERS:
        assert "Possible" in headline or "Likely" in headline
        for condition in result.conditions:
            assert condition.text in summary
            if condition.field_path != "programs.state_first":
                assert condition.text in said
        assert said.endswith(STATE_FIRST_CLOSING)
        assert EXCLUSION in said  # the one condition only the patient can check
        assert (RESIDENCY in said) is (county is None)  # unanswered, it stays a condition
    if county in (COUNTY_OTHER, COUNTY_UNSURE):
        assert result.tier not in HELP_TIERS
        for word in ("Possible", "Likely", "Good news"):
            assert word not in said
        assert "Possible" not in headline and "Likely free" not in headline


def test_a_sheet_without_counties_ignores_any_county_answer():
    for county in ANSWERS:
        for sheet in (st_example_sheet(), limited_sheet()):
            household = Household(1, AT_150, "MA", county=county)
            assert evaluate_eligibility(sheet, household) == evaluate_eligibility(
                sheet, Household(1, AT_150, "MA")
            )


def test_the_selfcheck_still_passes_with_all_three_conditions():
    assert selfcheck([conditioned()]).ok


# The page 9 exclusion: cited, checked by the recheck, and in the corrections file


def test_the_recheck_accepts_the_exclusion_and_rejects_it_on_another_quote():
    assert (
        "eligibility.other_coverage_excluded"
        in verify_sheet(stored(), {POLICY_ID: EXHIBIT}).accepted
    )
    sheet = stored()
    rules = sheet.eligibility
    other = rules.other_coverage_excluded.model_copy(update={"quote": OTHER.quote[:60]})
    wrong = sheet.model_copy(
        update={"eligibility": rules.model_copy(update={"other_coverage_excluded": other})}
    )
    rejected = dict(verify_sheet(wrong, {POLICY_ID: EXHIBIT}).rejected)
    assert rejected["eligibility.other_coverage_excluded"] == OTHER_COVERAGE_REASON


def test_the_file_gives_each_hospital_the_exclusion_in_the_policys_words():
    entries = load_corrections(corrections_file("ma-baystate-tiers"))
    exclusion = [
        c for c in entries if c.field == "eligibility.other_coverage_excluded" and not c.prepared
    ]
    assert [c.ccn for c in exclusion] == ["220077", "220016", "220065", "220030"]
    assert {(c.value, c.was, c.quote) for c in exclusion} == {(True, None, OTHER.quote)}
    assert OTHER.quote == (
        "Patients eligible for health coverage through their (or a family member’s) employer "
        "or State Programs will not be eligible for the Hospital Supplemental Financial "
        "Assistance Program."
    )
    assert quote_found(OTHER.quote, EXHIBIT)


# The rest of what the branch reaches


def test_an_unlimited_band_reads_likely_once_the_county_is_answered():
    sheet = conditioned(st_example_sheet())  # its 250-400% band is on the whole bill
    result = evaluate_eligibility(
        sheet, Household(1, AT_300, "MA", county="Hampden", employer="no")
    )
    said = senior_message(result, NAME)
    assert said.startswith("Good news. You likely get 60% off this bill.")
    assert EXCLUSION in said and said.endswith(STATE_FIRST_CLOSING)
    assert caregiver_summary(result, NAME).startswith(f"Likely 60% discount at {NAME}.")
    unanswered = evaluate_eligibility(sheet, Household(1, AT_300, "MA"))
    assert senior_message(unanswered, NAME).startswith(f"{NAME} may give you a 60% discount.")


def test_the_exclusion_shows_on_the_atlas_page_and_in_its_json():
    client, _ = seeded(conditioned())
    page = client.get(f"/atlas/{HOSPITAL['ccn']}").text
    assert "People eligible for job or State Program coverage" in page
    assert "The policy&#39;s own words, quoted below." in page and html(OTHER.quote) in page
    data = client.get(f"/atlas/{HOSPITAL['ccn']}.json").json()
    excluded = data["eligibility"]["other_coverage_excluded"]
    assert (excluded["value"], excluded["condition"]) == (True, EXCLUSION)
    assert excluded["quote"] == OTHER.quote


@pytest.mark.parametrize("sheet", [st_example_sheet(), conditioned()], ids=["plain", "baystate"])
def test_an_asset_test_is_said_on_the_card_beside_every_answer_that_offers_help(sheet):
    assets = Cited[bool](
        value=True,
        quote="Assets are considered.",
        source_id=sheet.sources[0].id,
        checked_on=sheet.eligibility.free_care_max_fpl.checked_on,
    )
    sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"asset_test": assets})}
    )
    for income in (AT_150, AT_300):
        result = evaluate_eligibility(sheet, Household(1, income, "MA", county="Hampden"))
        assert result.tier in HELP_TIERS and ASSET_WARNING in senior_message(result, NAME)


def test_a_packet_for_an_income_above_the_table_asks_for_review_only():
    client, _ = seeded(limited_sheet())
    base, _ = typed(client, None, "9,000")
    assert_review_only(packet_and_reminders(client, base), state_first=False)
