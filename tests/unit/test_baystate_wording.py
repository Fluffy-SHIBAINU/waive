"""Baystate's wording in line with the policy text (owner's decision of 2026-11-27, after two
independent AI second reads): on a sheet whose hospital gives final approval, no answer promises
help or says how likely it is; it says what the hospital's table shows for people who qualify,
that the hospital decides, and shows the policy's line. Where the two reads disagree (a person
who qualifies for a State Program or the Health Safety Net), both sides are shown in the
policy's words and the hospital decides. Above the table, the table has no row; nothing on a
Baystate answer reads "not eligible" outside the policy's own words."""

import json
import re
from decimal import Decimal

import pytest

from waive.atlas import repo
from waive.atlas.corrections import corrections_file, load_corrections
from waive.atlas.holds import approve_sheet, check_problem, evidence_problem
from waive.atlas.pipeline import build_hospital
from waive.atlas.publish import publish_sheet
from waive.atlas.schema import (
    APPROVAL_CONDITION,
    COST_SHARING_CONDITION,
    COUNSELING_CONDITION,
    FOLDED_CONDITIONS,
    OTHER_COVERAGE_CONDITION,
    POLICY_CONDITIONS,
    STATE_QUALIFIED_CONDITION,
    ProcedureSheet,
)
from waive.atlas.scout import source_id_for
from waive.atlas.selfcheck import selfcheck
from waive.cases.packet import SSN_LINE
from waive.db import session_scope
from waive.rules.eligibility import Household, Tier, evaluate_eligibility
from waive.rules.explain import card_quotes, caregiver_summary, senior_message

from tests.unit.test_atlas_guard import CHECKER, NOW, gated  # noqa: F401
from tests.unit.test_baystate_county import card, packet_and_reminders, typed
from tests.unit.test_pipeline import REAL_HOSPITAL, TODAY, FakeAI, FakeGateway
from tests.unit.test_publish_public import skip_without
from tests.unit.test_tier_scope import NAME, seeded, words_per_sentence
from tests.unit.test_web_app import make_client
from tests.unit.test_web_senior import HOSPITAL

skip_without(corrections_file("ma-baystate-tiers"), corrections_file("ma-2026-11-27"))
TIERS = load_corrections(corrections_file("ma-baystate-tiers"))
FREE = next(
    c
    for c in load_corrections(corrections_file("ma-2026-11-27"))
    if (c.ccn, c.field) == ("220077", "eligibility.free_care_max_fpl")
)
QUOTE = {c.field: c.quote for c in TIERS if c.ccn == "220077"}
EXCLUSION = OTHER_COVERAGE_CONDITION.format(quote=QUOTE["eligibility.other_coverage_excluded"])
# The 2026 guideline for one person; St. Example's registry entry stands in for the hospital.
G1 = Decimal(15960)
TABLE_FREE = "At your income, the hospital's table shows 100% help with charges."
QUALIFY = "That is for people who qualify for its own program."


def baystate(hospital=HOSPITAL) -> ProcedureSheet:
    """Baystate Medical Center's corrected sheet, as the two corrections files write it."""
    [spec] = {c.source for c in TIERS}
    source = {
        "id": source_id_for("fap", spec.sha256),
        "kind": "hospital_web",
        "url": spec.url,
        "title": spec.title,
        "fetched_on": "2026-11-27",
        "sha256": spec.sha256,
        "effective_date": "2026-01-01",
    }
    ref = {k: hospital[k] for k in ("ccn", "name", "city", "state", "zip", "ownership")}
    body = {"hospital": ref, "version": 1, "status": "published", "sources": [source]}
    body |= {"eligibility": {}, "programs": {}, "apply": {}}
    for c in (FREE, *(c for c in TIERS if c.ccn == "220077")):
        section, field = c.field.split(".")
        body[section][field] = {
            "value": c.value,
            "quote": c.quote,
            "source_id": source["id"],
            "checked_on": "2026-11-27",
        }
    return ProcedureSheet.model_validate(body)


def answer(percent, county="Hampden", employer="no", insured=None, size=1):
    income = G1 * Decimal(percent) / 100
    household = Household(size, income, "MA", county=county, employer=employer, insured=insured)
    return evaluate_eligibility(baystate(), household)


def outside_quotes(text: str) -> str:
    """Waive's own words: the policy's quoted words taken out."""
    return re.sub(r'"[^"]*"', "", text)


def pages_of(field: str) -> str:
    entries = json.loads(corrections_file("ma-baystate-tiers").read_text())["corrections"]
    return next(e["pages"] for e in entries if (e["ccn"], e["field"]) == ("220077", field))


# No promise: what the table shows, for people who qualify, and that the hospital decides


@pytest.mark.parametrize("percent", [50, 120, 150])
def test_the_free_band_says_what_the_table_shows_never_a_promise(percent):
    result = answer(percent)
    said = senior_message(result, NAME)
    headline = caregiver_summary(result, NAME).split("\n")[0]
    assert result.tier is Tier.FREE and result.needs_approval
    assert said.startswith(f"{TABLE_FREE} {QUALIFY} {APPROVAL_CONDITION}")
    assert headline == (
        f"{NAME}'s table shows 100% help with charges at this income, for people who qualify."
    )
    promises = ("Good news", "gives free care", "Likely", "Possible", "likely", "may not have")
    for promise in promises:
        assert promise not in said and promise not in headline
    assert f'Policy says: "{QUOTE["eligibility.approval_required"]}"' in card_quotes(result)
    assert pages_of("eligibility.approval_required") == "10"


def test_the_discount_band_says_what_the_table_shows_with_its_limit():
    said = senior_message(answer(200), NAME)
    assert said.startswith(
        "At your income, the hospital's table shows a 59% discount. "
        f"{QUALIFY} This discount applies to the hospital's full charges."
    )
    assert APPROVAL_CONDITION in said and "Possible" not in said
    headline = caregiver_summary(answer(200), NAME).split("\n")[0]
    assert headline == (
        f"{NAME}'s table shows a 59% discount at this income, for people who qualify."
    )


# Reading A against reading B: both in the policy's words, and the hospital decides


def test_the_exclusion_is_said_as_the_policy_says_it_beside_the_cases_it_lists():
    said = senior_message(answer(120), NAME)
    assert EXCLUSION in said and STATE_QUALIFIED_CONDITION in said
    assert said.index(EXCLUSION) < said.index(STATE_QUALIFIED_CONDITION)
    assert "The hospital decides." in said
    summary = caregiver_summary(answer(120), NAME)
    assert QUOTE["eligibility.other_coverage_excluded"] in summary
    assert "only to the extent that the patients or the specific services" in summary
    assert "(d) Patients who are enrolled in State Programs" in summary
    assert pages_of("eligibility.state_qualified_cases") == "7, 10"
    assert pages_of("eligibility.other_coverage_excluded") == "9"


NEVER = ("cannot use this hospital", "state coverage", "not for people with job coverage")


@pytest.mark.parametrize("percent", [100, 150, 200, 300, 320, 450])
@pytest.mark.parametrize("county", ["Hampden", "other", "unsure", None])
@pytest.mark.parametrize("employer", ["no", "yes", "unsure", None])
def test_no_baystate_answer_reads_not_eligible_or_takes_a_side(percent, county, employer):
    result = answer(percent, county, employer)
    words = outside_quotes(senior_message(result, NAME) + caregiver_summary(result, NAME))
    for said in ("not eligible", "does not qualify", "Likely", "denied", *NEVER):
        assert said not in words, (said, words)


# Above the top of the table: no row, not a denial; the routes the policy names


def test_above_the_table_says_the_table_has_no_row_and_names_the_routes():
    result = answer(320)
    assert result.tier is Tier.UNKNOWN
    said = senior_message(result, NAME)
    assert said == (
        "The hospital's table has no row above 300%. The policy names hardship help and a "
        "prompt-payment discount you can ask about."
    )
    headline = caregiver_summary(result, NAME).split("\n")[0]
    assert headline == f"{NAME}'s table has no row at this income."
    [beside] = card_quotes(result)
    assert "(g) Patients who meet Health Safety Net income criteria for Medical Hardship" in beside
    assert "may be eligible for BH Hospitals Prompt Payment Discounts" in beside
    assert selfcheck([baystate()]).ok  # the self-check expects no row above the table


# Insurance seen on the bill, at or under 150%: the hospital decides for private insurance


@pytest.mark.parametrize("percent", [120, 150])
def test_a_bill_showing_insurance_says_the_policy_ties_cost_sharing_to_state_programs(percent):
    result = answer(percent, insured=True)
    said = senior_message(result, NAME)
    assert COST_SHARING_CONDITION in said
    assert not re.search(r"\b(not )?covered\b", outside_quotes(said).replace("covered list", ""))
    assert QUOTE["eligibility.cost_sharing_scope"] in caregiver_summary(result, NAME)
    assert COST_SHARING_CONDITION not in senior_message(answer(percent), NAME)


# Job coverage answered Yes: the owner's wording, in one place, with the policy's words


def test_job_coverage_yes_says_the_program_may_not_be_available_and_to_ask():
    said = senior_message(answer(120, employer="yes"), NAME)
    assert said.startswith(
        'This program may not be available to you. The policy says: "'
        f'{QUOTE["eligibility.other_coverage_excluded"]}" You can still apply and ask the hospital.'
    )
    assert "Massachusetts residents can still apply to MassHealth or the Health Safety Net." in said
    assert "payment plan" in said
    headline = caregiver_summary(answer(120, employer="yes"), NAME).split("\n")[0]
    assert "may not be available to people who can get job coverage" in headline


# Not sure of the county: the policy's counseling office, with its page 4 line


def test_not_sure_of_the_county_points_to_the_counseling_office_the_policy_names():
    result = answer(120, county="unsure")
    said = senior_message(result, NAME)
    assert said.endswith(COUNSELING_CONDITION) and "town hall" not in said
    assert any("Financial Counseling Department" in line for line in card_quotes(result))
    assert pages_of("apply.counseling_office") == "4"


# The folded conditions: under the card on the result page, in full on the other pages


def test_the_folded_conditions_are_off_the_card_and_on_every_other_page():
    folded = [POLICY_CONDITIONS[path] for path in sorted(FOLDED_CONDITIONS)]
    said = senior_message(answer(120), NAME)
    assert all(text not in said for text in folded)
    summary = caregiver_summary(answer(120), NAME)
    assert all(text in summary for text in folded)
    client, _ = seeded(baystate())
    base, result = typed(client, "Hampden")
    assert 'id="more-conditions"' in result and "More from the hospital's policy" in result
    atlas = client.get(f"/atlas/{HOSPITAL['ccn']}").text
    for text in folded:
        assert text.replace("'", "&#39;") in result and text.replace("'", "&#39;") in atlas
    packet = packet_and_reminders(client, base)
    assert all(text in packet for text in folded)
    assert all(count <= 14 for count in words_per_sentence(card(result)))


# The Social Security number: the hospital or the state may ask "(if available)", Waive never


def test_the_packet_never_implies_the_hospital_or_the_state_will_not_ask_for_it():
    assert SSN_LINE == (
        "If the hospital or a state application asks for a Social Security number, give it to "
        "them directly. Waive never asks for it."
    )


# Every quote in the file carries its page


def test_every_baystate_entry_carries_its_pages():
    entries = json.loads(corrections_file("ma-baystate-tiers").read_text())["corrections"]
    assert all(re.fullmatch(r"\d+(, \d+)*", entry["pages"]) for entry in entries)


# The second-check label: bound to the version it covered; history kept


def published_and_approved(client, engine):
    with session_scope(engine) as session:
        repo.upsert_hospital(session, REAL_HOSPITAL)
        build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)  # waits
        approve_sheet(session, "220031", CHECKER, NOW, kind="person")
    assert "Second check by" in client.get("/atlas/220031").text


def test_the_label_goes_when_a_later_write_changes_the_sheet_and_the_history_stays(gated):  # noqa: F811
    client, engine = make_client()
    published_and_approved(client, engine)
    with session_scope(engine) as session:
        sheet, _ = repo.latest_sheet(session, "220031")
        free = sheet.eligibility.free_care_max_fpl
        changed = sheet.eligibility.model_copy(
            update={"free_care_max_fpl": free.model_copy(update={"quote": free.quote + " "})}
        )
        # A write that names a check (as `correct` does) publishes a new version.
        repo.add_sheet_version(
            session,
            sheet.model_copy(update={"eligibility": changed, "version": sheet.version + 1}),
            None,
            checked_by="a corrections file checked against the policy body",
        )
        assert repo.second_check(session, "220031")["by"] == CHECKER  # the history
        assert repo.second_check(session, "220031", version=sheet.version + 1) is None
    assert "Second check by" not in client.get("/atlas/220031").text
    assert client.get("/atlas/220031.json").json()["second_check"] is None


def test_a_rebuild_held_for_a_check_hides_the_label_until_a_new_approve(gated):  # noqa: F811
    client, engine = make_client()
    published_and_approved(client, engine)
    with session_scope(engine) as session:
        sheet, _ = repo.latest_sheet(session, "220031")
        free = sheet.eligibility.free_care_max_fpl
        rules = sheet.eligibility.model_copy(
            update={"free_care_max_fpl": free.model_copy(update={"value": Decimal(200)})}
        )
        publish_sheet(session, sheet.model_copy(update={"eligibility": rules}))  # a rebuild
        assert repo.second_check(session, "220031", version=sheet.version) is not None
        assert repo.awaiting_check(session, "220031") is not None  # waits; the old one is live
        approve_sheet(session, "220031", "B. Person", NOW, kind="person")
        version = repo.published_sheet(session, "220031")[0].version
        assert repo.second_check(session, "220031", version=version)["by"] == "B. Person"
    assert "Second check by B. Person" in client.get("/atlas/220031").text


# The evidence of an AI check: a file in the repository, or a URL to it, nothing else

# Any file in the repository: the real readings live in docs/reviews/, which never leaves the
# private repository (scripts/publish_public.sh), so the test uses a file both repositories have.
GOOD = "docs/runbooks/atlas-baystate-tiers.md"


@pytest.mark.parametrize(
    "evidence",
    [
        "/opt/elsewhere/reading.md",
        "~/reading.md",
        "../outside.md",
        "docs/../../outside.md",
        "https://example.org/reading.md",
        "file:///etc/passwd",
        "docs/reviews/second-read/missing.md",
    ],
)
def test_evidence_outside_the_repository_is_refused(evidence):
    assert evidence_problem(evidence) is not None
    assert check_problem("ai", "second reader", "claude-opus-5-5", evidence) is not None


def test_evidence_in_the_repository_or_a_url_to_it_passes():
    assert evidence_problem(GOOD) is None
    url = f"https://github.com/Fluffy-SHIBAINU/waive-data/blob/main/{GOOD}"
    assert evidence_problem(url) is None
    assert evidence_problem("README.md") is None
