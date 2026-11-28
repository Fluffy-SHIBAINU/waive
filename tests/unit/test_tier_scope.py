"""A discount band that says what it applies to (full charges only, Baystate's Exhibit 1) or a
condition (Mass General Brigham's "70% IF medical expenses exceed 30% of income"): every reader
says the limit in plain words, no message promises that it lowers what an insured person owes,
and a band without the new fields reads, dumps and answers exactly as before."""

import base64
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from waive.atlas import repo
from waive.atlas.holds import income_rule
from waive.atlas.publish import publish_sheet
from waive.atlas.samples import st_example_sheet
from waive.atlas.schema import GROSS_CHARGES_LIMIT, DiscountTier, ProcedureSheet, TierScope
from waive.cases.service import CaseContext, confirm_bill, set_household, start_case
from waive.cases.vault import FieldCipher, TokenSigner, new_key
from waive.db import CaseRow, init_db, make_engine, session_scope
from waive.learning.outcomes import Decision, DenialReason, OutcomeExtract
from waive.learning.triage import LIMITED_DENIED_HELP, Triage, triage
from waive.rules.eligibility import INSURED_WARNING, Household, Tier, evaluate_eligibility
from waive.rules.explain import caregiver_summary, senior_message
from waive.web.plain import plain_lines

from tests.unit.test_case_service import TODAY, FakeAI
from tests.unit.test_web_app import make_client
from tests.unit.test_web_senior import HOSPITAL
from tests.unit.test_web_typed import pdf_text, start

CONDITION = "medical expenses exceed 30% of income"
# St. Example's 250-400% band is 60%; at three times the 1-person guideline income is 300%.
AT_300 = Decimal("47880")
NAME = HOSPITAL["name"]


def limited_sheet(applies_to=TierScope.GROSS_CHARGES, condition=None) -> ProcedureSheet:
    """St. Example with its one band limited the way the arguments say."""
    sheet = st_example_sheet()
    tiers = sheet.eligibility.discount_tiers
    band = tiers.value[0].model_copy(update={"applies_to": applies_to, "condition": condition})
    rules = sheet.eligibility.model_copy(
        update={"discount_tiers": tiers.model_copy(update={"value": [band]})}
    )
    return sheet.model_copy(update={"eligibility": rules})


def words_per_sentence(message: str) -> list[int]:
    """Words in each of Waive's own sentences; the policy's words quoted in one are as written."""
    own = re.sub(r'The policy says: "[^"]*"', "", message)
    return [len(part.split()) for part in re.split(r"[.!?]\s*", own) if part.strip()]


# Schema


def test_a_band_without_the_new_fields_dumps_exactly_as_before():
    band = DiscountTier(min_fpl_exclusive=250, max_fpl_inclusive=400, discount_percent=60)
    assert band.model_dump(mode="json") == {
        "min_fpl_exclusive": "250",
        "max_fpl_inclusive": "400",
        "discount_percent": 60,
    }
    assert band.limit is None


def test_a_limited_band_round_trips_and_says_its_limits():
    band = DiscountTier.model_validate(
        {
            "min_fpl_exclusive": "300",
            "max_fpl_inclusive": "600",
            "discount_percent": 70,
            "applies_to": "gross_charges",
            "condition": CONDITION,
        }
    )
    assert DiscountTier.model_validate(band.model_dump(mode="json")) == band
    assert (
        band.limit == f"{GROSS_CHARGES_LIMIT} The policy gives this discount only if {CONDITION}."
    )
    with pytest.raises(ValueError):
        DiscountTier(min_fpl_exclusive=0, max_fpl_inclusive=1, discount_percent=5, applies_to="x")


def test_every_stored_band_in_the_state_exports_dumps_unchanged():
    exports = sorted(Path("data/atlas").glob("*.json"))
    if not exports:
        pytest.skip("data/atlas is private and not in this checkout")
    bands = 0
    for path in exports:
        for raw in json.loads(path.read_text(encoding="utf-8"))["sheets"]:
            if raw["eligibility"].get("discount_tiers"):
                sheet = ProcedureSheet.model_validate(raw)
                dumped = sheet.model_dump(mode="json")["eligibility"]["discount_tiers"]
                assert dumped == raw["eligibility"]["discount_tiers"], raw["hospital"]["ccn"]
                bands += 1
    assert bands > 0


# The evaluator


def test_an_unlimited_band_answers_as_before():
    result = evaluate_eligibility(st_example_sheet(), Household(1, AT_300, "MA", insured=True))
    assert (result.tier, result.discount_percent, result.limit) == (Tier.DISCOUNT, 60, None)
    assert result.warnings == ()


def test_a_full_charges_band_says_its_limit_when_insurance_is_unknown():
    result = evaluate_eligibility(limited_sheet(), Household(1, AT_300, "MA"))
    assert (result.tier, result.discount_percent) == (Tier.DISCOUNT, 60)
    assert result.limit == GROSS_CHARGES_LIMIT
    assert result.reasons[0].text.endswith(GROSS_CHARGES_LIMIT)
    assert INSURED_WARNING not in result.warnings


def test_a_full_charges_band_warns_when_the_bill_shows_an_insurance_payment():
    result = evaluate_eligibility(limited_sheet(), Household(1, AT_300, "MA", insured=True))
    assert result.tier is Tier.DISCOUNT and result.limit == GROSS_CHARGES_LIMIT
    assert INSURED_WARNING in result.warnings


def test_a_known_uninsured_household_gets_the_band_with_its_limit_and_no_warning():
    result = evaluate_eligibility(limited_sheet(), Household(1, AT_300, "MA", insured=False))
    assert result.limit == GROSS_CHARGES_LIMIT and INSURED_WARNING not in result.warnings


def test_a_conditional_band_says_its_condition():
    sheet = limited_sheet(applies_to=None, condition=CONDITION)
    result = evaluate_eligibility(sheet, Household(1, AT_300, "MA", insured=True))
    assert result.limit == f"The policy gives this discount only if {CONDITION}."
    assert INSURED_WARNING not in result.warnings  # the condition, not insurance, limits it


# Messages (rules/explain.py)


@pytest.mark.parametrize("insured", [None, True])
def test_no_message_promises_a_full_charges_band_lowers_the_bill(insured):
    result = evaluate_eligibility(limited_sheet(), Household(1, AT_300, "MA", insured=insured))
    senior = senior_message(result, "St. Example")
    summary = caregiver_summary(result, "St. Example")
    for message in (senior, summary):
        assert "off this bill" not in message and "Likely 60%" not in message
        assert GROSS_CHARGES_LIMIT in message
        assert "$" not in message  # never a dollar amount of savings
    assert all(count <= 14 for count in words_per_sentence(senior)), senior
    assert summary.startswith("Possible 60% discount at St. Example.")
    lowers = "So this discount likely does not lower what you owe." in senior
    assert lowers is bool(insured)


def test_the_unlimited_discount_message_is_unchanged():
    result = evaluate_eligibility(st_example_sheet(), Household(1, AT_300, "MA"))
    assert senior_message(result, "St. Example").startswith(
        "Good news. You likely get 60% off this bill."
    )
    assert caregiver_summary(result, "St. Example").startswith("Likely 60% discount")


# The atlas sheet page and its JSON (web/plain.py, routes_atlas.py)


def test_the_plain_line_for_a_limited_band_says_its_limit():
    [band] = limited_sheet().eligibility.discount_tiers.value
    assert plain_lines([band], "eligibility.discount_tiers") == [
        f"Above 250% up to 400% of FPL: 60% discount. {GROSS_CHARGES_LIMIT}"
    ]
    [old] = st_example_sheet().eligibility.discount_tiers.value
    assert plain_lines([old], "eligibility.discount_tiers") == [
        "Above 250% up to 400% of FPL: 60% discount"
    ]


def seeded(sheet):
    client, engine = make_client()
    with session_scope(engine) as session:
        repo.upsert_hospital(session, HOSPITAL)
        publish_sheet(session, sheet)
    return client, engine


def test_the_atlas_page_and_json_say_the_limit_and_store_no_sentence():
    client, engine = seeded(limited_sheet())
    page = client.get(f"/atlas/{HOSPITAL['ccn']}").text
    assert "60% discount. This discount applies to the hospital&#39;s full charges." in page
    data = client.get(f"/atlas/{HOSPITAL['ccn']}.json").json()
    [band] = data["eligibility"]["discount_tiers"]["value"]
    assert band["applies_to"] == "gross_charges" and band["limit"] == GROSS_CHARGES_LIMIT
    with session_scope(engine) as session:
        _, row = repo.latest_sheet(session, HOSPITAL["ccn"])
        assert "limit" not in row.body["eligibility"]["discount_tiers"]["value"][0]


def test_an_unlimited_band_json_has_no_limit_key():
    client, _ = seeded(st_example_sheet())
    data = client.get(f"/atlas/{HOSPITAL['ccn']}.json").json()
    [band] = data["eligibility"]["discount_tiers"]["value"]
    assert set(band) == {"min_fpl_exclusive", "max_fpl_inclusive", "discount_percent"}


# The result page, the check page and the packet letter, through the typed path


def test_result_check_and_packet_say_the_limit():
    client, _ = seeded(limited_sheet())
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    client.post(f"{base}/household", data={"size": "1", "programs": "none"})
    result = client.post(
        f"{base}/income", data={"amount": "3,990", "period": "month"}, follow_redirects=True
    ).text
    assert f"{NAME} may give you a 60% discount." in result
    assert "This discount applies to the hospital&#39;s full charges." in result
    assert "off this bill" not in result
    check = client.get(base).text
    assert "Possible 60% discount" in check
    assert "does not reduce an insured patient&#39;s co-payments" in check
    client.post(f"{base}/approve")
    packet = pdf_text(client.get(f"{base}/packet.pdf").content)
    assert "Possible 60% discount" in packet and "off this bill" not in packet
    limit = "It does not reduce an insured patient's co-payments, deductibles or co-insurance."
    assert limit in packet


def test_the_check_page_keeps_the_limit_beside_the_sent_step():
    # PR #20's "I sent my application" step sits on the same check page as the result card.
    client, _ = seeded(limited_sheet())
    base = start(client)
    client.post(f"{base}/type", data={"hospital_ccn": HOSPITAL["ccn"], "amount_due": "1850"})
    client.post(f"{base}/household", data={"size": "1", "programs": "none"})
    client.post(f"{base}/income", data={"amount": "3,990", "period": "month"})
    client.post(f"{base}/approve")
    sent_on = datetime.now(UTC).date()
    saved = client.post(f"{base}/sent", data={"on": sent_on.isoformat(), "back": "review"})
    check = saved.text
    assert "You told us you sent your application to the hospital on" in check
    assert "Possible 60% discount" in check and "off this bill" not in check
    assert "does not reduce an insured patient&#39;s co-payments" in check


# The case service and triage: an insurance payment on the bill, and no false hospital slip


@pytest.fixture
def ctx():
    engine = make_engine("sqlite+pysqlite:///:memory:")
    init_db(engine)
    with session_scope(engine) as session:
        repo.upsert_hospital(session, {**HOSPITAL, "hospital_type": "Acute Care Hospitals"})
        publish_sheet(session, limited_sheet())
        yield CaseContext(
            session=session,
            ai=FakeAI(),
            cipher=FieldCipher(base64.b64decode(new_key())),
            signer=TokenSigner("x" * 40),
            today=TODAY,
        )


def test_the_service_warns_an_insured_household_and_flags_the_prediction(ctx):
    links = start_case(ctx, "MA")
    bill = {"statement_date": "2026-09-03", "amount_due": "300.00", "insurance_paid": "4200.00"}
    confirm_bill(ctx, links.case_id, bill, ccn=HOSPITAL["ccn"])
    shown = set_household(ctx, links.case_id, 1, AT_300, ())
    assert shown.tier is Tier.DISCOUNT and INSURED_WARNING in shown.caregiver_text
    assert "So this discount likely does not lower what you owe." in shown.senior_text
    prediction = ctx.session.get(CaseRow, links.case_id).prediction
    assert prediction["tier"] == "discount" and prediction["limited"] is True


def test_no_insurance_payment_on_the_bill_proves_nothing(ctx):
    links = start_case(ctx, "MA")
    confirm_bill(ctx, links.case_id, {"amount_due": "300.00"}, ccn=HOSPITAL["ccn"])
    shown = set_household(ctx, links.case_id, 1, AT_300, ())
    assert INSURED_WARNING not in shown.caregiver_text
    assert GROSS_CHARGES_LIMIT in shown.senior_text


def test_a_denial_of_a_limited_band_is_no_hospital_slip():
    denied = OutcomeExtract(decision=Decision.DENIED, reasons=[DenialReason.OTHER])
    found = triage({"tier": "discount", "sheet_version": 1, "limited": True}, denied, 1)
    assert found.kind is Triage.CASE_ISSUE and found.matched is None and not found.rescout
    assert LIMITED_DENIED_HELP in (found.help_text or "")
    assert triage({"tier": "discount", "sheet_version": 1}, denied, 1).kind is Triage.HOSPITAL_SLIP


# The release line (holds.income_rule)


def test_the_release_line_says_a_band_is_limited():
    assert income_rule(limited_sheet()) == (
        "free care to 250%, discounts to 400% (some limited: see the sheet)"
    )
    assert income_rule(st_example_sheet()) == "free care to 250%, discounts to 400%"
