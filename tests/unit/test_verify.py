from datetime import date
from decimal import Decimal

import pytest

from waive.atlas.samples import SAMPLE_POLICY_TEXT, SAMPLE_SOURCE_ID, st_example_sheet
from waive.atlas.schema import Cited, DiscountTier
from waive.atlas.verify import (
    AGB_CAP_REASON,
    PATIENT_SHARE_REASON,
    looks_serialised,
    matched_span,
    normalize,
    quote_found,
    quotes_only_the_agb_cap,
    quotes_patient_share,
    value_in_quote,
    verify_sheet,
)

DOCS = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT}


def test_sample_sheet_verifies_completely():
    sheet = st_example_sheet()
    report = verify_sheet(sheet, DOCS)
    assert report.ok, report.rejected
    assert len(report.accepted) == len(sheet.field_paths())


def test_tampered_value_is_rejected():
    sheet = st_example_sheet()
    cited = sheet.eligibility.free_care_max_fpl.model_copy(update={"value": Decimal("300")})
    sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"free_care_max_fpl": cited})}
    )
    report = verify_sheet(sheet, DOCS)
    assert ("eligibility.free_care_max_fpl", "value not in quote") in report.rejected


def test_invented_quote_is_rejected():
    sheet = st_example_sheet()
    cited = sheet.contacts.phone.model_copy(
        update={"quote": "Call our billing team any time at 617-555-0100"}
    )
    sheet = sheet.model_copy(
        update={"contacts": sheet.contacts.model_copy(update={"phone": cited})}
    )
    report = verify_sheet(sheet, DOCS)
    assert ("contacts.phone", "quote not found in source") in report.rejected


def test_values_written_out_as_a_list_or_object_are_rejected():
    # Anna Jaques (CCN 220029): the model returned phone as a list of objects, the structurer
    # stringified it and the quote check let it through, since strings were never inspected.
    sheet = st_example_sheet()
    serialised = "[{'kind': 'main', 'number': '617-555-0100'}, {'kind': 'main', 'number': '0101'}]"
    cited = sheet.contacts.phone.model_copy(update={"value": serialised})
    sheet = sheet.model_copy(
        update={"contacts": sheet.contacts.model_copy(update={"phone": cited})}
    )
    report = verify_sheet(sheet, DOCS)
    assert ("contacts.phone", "value is a list or object written as text") in report.rejected
    assert looks_serialised(serialised) and looks_serialised(" {'name': 'MassHealth'}")
    # One serialised item spoils a list of strings too.
    assert looks_serialised(["MassHealth", "{'name': 'SNAP'}"])
    assert not looks_serialised("617-555-0100") and not looks_serialised(["MassHealth", "SNAP"])
    assert not looks_serialised(Decimal("250")) and not looks_serialised(True)


def test_missing_source_text_is_rejected():
    report = verify_sheet(st_example_sheet(), {})
    assert not report.ok
    assert all(reason == "source text missing" for _, reason in report.rejected)


def test_typography_and_line_breaks_do_not_break_matching():
    document = (
        "Patients enrolled in MassHealth or SNAP are presump-\ntively eligible for “free care”."
    )
    quote = 'enrolled in MassHealth or SNAP are presumptively eligible for "free care"'
    assert quote_found(quote, document)


def test_short_quotes_are_not_trusted():
    assert not quote_found("250%", SAMPLE_POLICY_TEXT)


def test_numbers_must_match_whole_tokens():
    assert value_in_quote(Decimal("250"), "at or below 250% of the guidelines")
    assert not value_in_quote(Decimal("250"), "at or below 2500 dollars")
    assert value_in_quote(1000, "balances over $1,000 qualify")


# The Tufts Medicine table quoted for MelroseWakefield (220070) and Lowell General (220063).
TUFTS_TABLE = (
    "Family Size 100% FPL Up to 150% FPL Up to 300% FPL Greater than 301% FPL 1 $13,596 $20,388 "
    "$40,776 $40,777 TM Lowell General Hospital Inpatient Discount 100% 63.28% 30% TM Lowell "
    "General Hospital Outpatient Discount 70.54% TM Melrose Wakefield Hospital Inpatient Discount "
    "100% 36.84% 30% TM Melrose Wakefield Hospital Outpatient Discount 65.91%"
)


def test_a_number_never_matches_the_integer_part_of_a_decimal():
    from waive.atlas.verify import anchored_span, widened_span

    # Task 7.15a: MelroseWakefield (220070) published a 65% inpatient tier read from the
    # outpatient "65.91%", Lowell General (220063) 63 from "63.28%", Brigham and Women's (220110) a
    # free-care limit of 150 from a Chinese table row that starts at 150.1.
    assert not value_in_quote(Decimal(65), TUFTS_TABLE)
    assert not value_in_quote(Decimal(63), TUFTS_TABLE)
    assert not value_in_quote(Decimal(150), "150.1 至 250% 85%")
    # A whole number still matches before a sign, a space or the end of a sentence, and a decimal
    # matches itself.
    assert value_in_quote(Decimal(65), "Patients in this band receive a 65% discount.")
    assert value_in_quote(Decimal(250), "household income of up to 250.")
    assert value_in_quote(Decimal("65.91"), TUFTS_TABLE)
    assert value_in_quote(Decimal("63.28"), TUFTS_TABLE)
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + TUFTS_TABLE + "\n"}
    melrose = with_tiers_quote(TUFTS_TABLE, [(100, 150, 65), (150, 300, 30)])
    assert ("eligibility.discount_tiers", "value not in quote") in verify_sheet(
        melrose, docs
    ).rejected
    # The anchoring helpers read "137.5%" whole: it is not a limit of 137.
    passage = "Free care is available to patients at or below 137.5% of the Federal Poverty Level."
    assert anchored_span(passage, Decimal(137)) is None
    assert anchored_span(passage, Decimal("137.5")) == passage
    lead = "Our counselors will help you apply."
    document = f"{lead} {passage}"
    assert widened_span(lead, document, Decimal(137)) is None
    assert widened_span(lead, document, Decimal("137.5")) == document


def test_a_decimal_discount_verifies_against_its_quote_and_trailing_zeros_match():
    # Chenango (330033): the table states 83.5%; the tier keeps it and verifies.
    chenango = (
        "Annual Family Income Amount of Discount Less than 200% of FPG 100% 201% to 250% of FPG "
        "83.5% 251% to 300% of FPG 67%"
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + chenango + "\n"}
    sheet = with_tiers_quote(chenango, [(200, 250, Decimal("83.5")), (250, 300, 67)])
    assert verify_sheet(sheet, docs).ok, verify_sheet(sheet, docs).rejected
    # A whole value matches with trailing zeros after it ("$25.00", "200.00%"), never a decimal.
    from waive.atlas.verify import states_income_limit

    assert value_in_quote(Decimal(25), "Balances of $25.00 or more qualify.")
    assert not value_in_quote(Decimal(25), "Balances of $25.50 or more qualify.")
    assert value_in_quote(Decimal("63.2"), "Inpatient Discount 63.20%")
    assert states_income_limit(
        "Patients at or below 200.00% of the FPL receive free care.", Decimal(200)
    )
    assert not states_income_limit(
        "Patients at or below 200.05% of the FPL receive free care.", Decimal(200)
    )


MERCY_TABLE = (
    "Level 1 Level 2 Level 3 Qualifying Criterion Less than 100% FPL 101 - 200% FPL "
    "201 - 250% FPL Patient Responsibility None Co-Pay Co-Pay + 15% of total charges"
)


def with_tier_quote(quote, low=201, high=250, percent=15):
    sheet = st_example_sheet()
    tier = DiscountTier(
        min_fpl_exclusive=Decimal(low), max_fpl_inclusive=Decimal(high), discount_percent=percent
    )
    cited = sheet.eligibility.discount_tiers.model_copy(update={"value": [tier], "quote": quote})
    return sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"discount_tiers": cited})}
    )


def test_a_table_of_the_patients_share_is_not_a_discount_table():
    # Mercy Medical Center (220066): "Co-Pay + 15% of total charges" is what the patient pays,
    # yet 15 passed as a discount because every number appears in the quote.
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + MERCY_TABLE + "\n"}
    report = verify_sheet(with_tier_quote(MERCY_TABLE), docs)
    assert ("eligibility.discount_tiers", PATIENT_SHARE_REASON) in report.rejected
    assert quotes_patient_share(MERCY_TABLE)
    assert quotes_patient_share("patients pay 15% of charges between 201 and 250")
    # Real discount wording passes, even when the patient's share is mentioned alongside it.
    assert not quotes_patient_share("between 201% and 250% patients receive a 15% discount")
    assert not quotes_patient_share("patient responsibility is 15% after an 85% discount")
    assert not quotes_patient_share("Lowell General: Inpatient Discount 100% 63.28% 30%")
    discount = (
        "between 201% and 250% of the Federal Poverty Guidelines patients receive a 15% discount"
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + discount + "\n"}
    assert verify_sheet(with_tier_quote(discount), docs).ok


def test_trim_quotes_keeps_the_sentence_that_is_really_in_the_source():
    from waive.atlas.verify import matched_span, trim_quotes

    stitched = (
        "Patients with household income at or below 250% of the Federal Poverty Guidelines are "
        "eligible for free care. This sentence was invented by the model."
    )
    assert matched_span(stitched, SAMPLE_POLICY_TEXT).startswith("Patients with household income")
    assert matched_span("Entirely invented words here.", SAMPLE_POLICY_TEXT) is None
    sheet = st_example_sheet()
    cited = sheet.eligibility.free_care_max_fpl.model_copy(update={"quote": stitched})
    sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"free_care_max_fpl": cited})}
    )
    assert not verify_sheet(sheet, DOCS).ok
    trimmed = trim_quotes(sheet, DOCS)
    assert verify_sheet(trimmed, DOCS).ok
    assert "invented" not in trimmed.eligibility.free_care_max_fpl.quote


def test_markdown_links_and_bold_do_not_break_quotes():
    document = (
        "income is below 301% of the**[Federal Poverty Guidelines](https://x.gov/fpl)** per year."
    )
    assert quote_found("income is below 301% of the Federal Poverty Guidelines", document)


def test_normalize_collapses_whitespace_and_case():
    assert normalize("  Free CARE \n here ") == "free care here"


def test_a_quote_must_start_at_a_word_boundary():
    # UMass Memorial (220163): "Phone: [508-334-9300](tel:...)" verified against a page that says
    # "Telephone:" because the normalized quote is a mid-word substring of the normalized page.
    document = (
        "UMass Memorial Health patient financial counseling contact information:\n\n"
        "* Telephone:\xa0[508-334-9300](tel:508-334-9300)\n* Email: needinsurance@example.org"
    )
    assert quote_found("Telephone: 508-334-9300", document)
    assert not quote_found("Phone: [508-334-9300](tel:508-334-9300)", document)
    # The hyphen- and space-insensitive fallback applies the same rule.
    assert quote_found("telephone: 508 334 9300", document)
    assert not quote_found("phone: 508 334 9300", document)
    # trim_quotes then falls back to the span the page really has.
    assert matched_span("Phone: [508-334-9300](tel:508-334-9300)", document) == (
        "[508-334-9300](tel:508-334-9300)"
    )


AGB_SENTENCE = (
    "If you qualify, you will not be billed more than the amount generally billed to patients "
    "with insurance coverage."
)


def with_insured(quote, value=True):
    sheet = st_example_sheet()
    cited = Cited(
        value=value, quote=quote, source_id=SAMPLE_SOURCE_ID, checked_on=date(2026, 10, 2)
    )
    return sheet.model_copy(
        update={
            "eligibility": sheet.eligibility.model_copy(update={"insured_patients_covered": cited})
        }
    )


def test_the_amounts_generally_billed_cap_does_not_say_who_may_apply():
    # UMass Memorial (220163): the 501(r) cap prices care for whoever qualifies; one run read it
    # as insured patients covered, the next as not covered. Only that clause mentions insurance.
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + AGB_SENTENCE + "\n"}
    report = verify_sheet(with_insured(AGB_SENTENCE), docs)
    assert ("eligibility.insured_patients_covered", AGB_CAP_REASON) in report.rejected
    assert quotes_only_the_agb_cap(AGB_SENTENCE)
    # A sentence that says who qualifies passes, even with the cap in the same breath.
    both = (
        "Uninsured and underinsured patients who qualify will not be charged more than the "
        "amounts generally billed to insured patients."
    )
    assert not quotes_only_the_agb_cap(both)
    assert not quotes_only_the_agb_cap(
        "Whether patients are uninsured or underinsured, they can apply for financial assistance."
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + both + "\n"}
    assert verify_sheet(with_insured(both, value=True), docs).ok


ADVENTIST_TABLE = (
    "> 200% to 300% of the Federal Poverty Level 50% of the Amount Generally Billed > 300% to 350% "
    "of the Federal Poverty Level 75% of the Amount Generally Billed > 350% to 400% of the Federal "
    "Poverty Level 75% of the Amount Generally Billed"
)


def tiers_of(bands):
    return [
        DiscountTier(
            min_fpl_exclusive=Decimal(low), max_fpl_inclusive=Decimal(high), discount_percent=pct
        )
        for low, high, pct in bands
    ]


def with_tiers_quote(quote, bands):
    sheet = st_example_sheet()
    cited = sheet.eligibility.discount_tiers.model_copy(
        update={"value": tiers_of(bands), "quote": quote}
    )
    return sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"discount_tiers": cited})}
    )


def test_a_fraction_of_the_amount_generally_billed_is_the_patients_share():
    # Adventist Health (050013 and five siblings, 7.9): the "Patient Responsibility" column of
    # the Hawaii policy's table was published as discount tiers 50/75/75, because the quote
    # dropped the header and "of the Amount Generally Billed" was not a patient-share phrase.
    assert quotes_patient_share(ADVENTIST_TABLE)
    assert quotes_patient_share("patients pay 50% of the AGB between 201% and 300%")
    assert not quotes_patient_share("a 50% discount off the amount generally billed")
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + ADVENTIST_TABLE + "\n"}
    sheet = with_tiers_quote(ADVENTIST_TABLE, [(200, 300, 50), (300, 350, 75), (350, 400, 75)])
    assert ("eligibility.discount_tiers", PATIENT_SHARE_REASON) in verify_sheet(
        sheet, docs
    ).rejected


def test_a_discount_that_rises_with_income_is_upside_down():
    from waive.atlas.verify import tiers_rise_with_income

    # No sliding scale gives a bigger discount to a richer household: a rising table is the
    # patient's share read as a discount, whatever words surround it.
    rising = "above 200% to 300% 50% discount; above 300% to 400% 75% discount"
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + rising + "\n"}
    sheet = with_tiers_quote(rising, [(200, 300, 50), (300, 400, 75)])
    assert tiers_rise_with_income(sheet.eligibility.discount_tiers.value)
    assert ("eligibility.discount_tiers", PATIENT_SHARE_REASON) in verify_sheet(
        sheet, docs
    ).rejected
    falling = "above 200% to 300% 75% discount; above 300% to 400% 50% discount"
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + falling + "\n"}
    sheet = with_tiers_quote(falling, [(200, 300, 75), (300, 400, 50)])
    assert not tiers_rise_with_income(sheet.eligibility.discount_tiers.value)
    assert verify_sheet(sheet, docs).ok
    flat = with_tiers_quote(falling, [(200, 300, 50), (300, 400, 50)])
    assert not tiers_rise_with_income(flat.eligibility.discount_tiers.value)


def test_a_rising_table_is_the_patients_share_before_its_benchmark_is_read():
    # The patient's share holds the sheet; another benchmark or another state's heading only
    # drops the table, so the share is read first, as before those rules.
    rising = (
        "Patients with household income above 200% and at or below 300% of the area median "
        "income receive a 25% discount; above 300% and at or below 400% of the area median "
        "income, a 50% discount."
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + rising + "\n"}
    sheet = with_tiers_quote(rising, [(200, 300, 25), (300, 400, 50)])
    rejected = dict(verify_sheet(sheet, docs).rejected)
    assert rejected["eligibility.discount_tiers"] == PATIENT_SHARE_REASON


ARNOT_SENTENCE = (
    "Whether you are uninsured or insured, you may qualify for full or partial financial "
    "assistance if your household income is at or below 400% of the Federal Poverty Level for "
    "the 48 Contiguous States & D.C."
)


def test_full_or_partial_assistance_wording_is_a_ceiling_not_a_free_care_band():
    from waive.atlas.verify import CEILING_REASON, quotes_assistance_ceiling

    # Arnot Ogden (330090, 7.9): published free care up to 400% from a sentence that promises
    # "full or partial" help up to that income; sheet_inconsistencies only fires above 400%.
    assert quotes_assistance_ceiling(ARNOT_SENTENCE)
    assert quotes_assistance_ceiling(
        "Patients with income up to 300% FPL may qualify for financial assistance."
    )
    # Free-care wording passes, even next to the word "partial".
    assert not quotes_assistance_ceiling(
        "covers (i) 100% of charges for patients with family gross income less than or equal to "
        "200% of the federal poverty level; and (ii) a portion of charges above that"
    )
    assert not quotes_assistance_ceiling(
        "If your household income is 150% of the federal poverty guidelines or below, you may be "
        "eligible for free care"
    )
    assert not quotes_assistance_ceiling(
        "patients with family income of 200% of the Federal Poverty Level or less may be eligible "
        "for a discount of 100%"
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + ARNOT_SENTENCE + "\n"}
    sheet = st_example_sheet()
    cited = sheet.eligibility.free_care_max_fpl.model_copy(
        update={"value": Decimal(400), "quote": ARNOT_SENTENCE}
    )
    sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"free_care_max_fpl": cited})}
    )
    assert ("eligibility.free_care_max_fpl", CEILING_REASON) in verify_sheet(sheet, docs).rejected


def with_bool(path, value, quote):
    section_name, field_name = path.split(".")
    sheet = st_example_sheet()
    cited = Cited(
        value=value, quote=quote, source_id=SAMPLE_SOURCE_ID, checked_on=date(2026, 10, 2)
    )
    section = getattr(sheet, section_name).model_copy(update={field_name: cited})
    return sheet.model_copy(update={section_name: section})


def verdict(path, value, quote):
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
    report = verify_sheet(with_bool(path, value, quote), docs)
    return next((reason for p, reason in report.rejected if p == path), "accepted")


ADVENTIST_ASSETS = (
    "Furthermore, the first ten thousand dollars ($10,000) of a patient's monetary assets shall "
    "not be counted in determining eligibility, nor shall 50 percent of patient's monetary assets "
    "over the first ten thousand dollars ($10,000) be counted in determining eligibility."
)


def test_an_asset_test_value_must_be_supported_by_its_quote():
    from waive.atlas.verify import ASSET_REASON, quote_supports_asset_test

    path = "eligibility.asset_test"
    # 7.9: value_in_quote accepted any boolean, so 21 sheets carried asset_test values whose
    # quotes said the opposite or nothing at all.
    assert verdict(path, False, ADVENTIST_ASSETS) == ASSET_REASON  # a partial exemption
    assert (
        verdict(path, False, "an asset means test may also be applied to Medicare recipients only.")
        == ASSET_REASON
    )
    assert (
        verdict(
            path, False, "Proof of Assets does not apply to applicants at or below 200% of the FPL."
        )
        == ASSET_REASON
    )
    assert (
        verdict(path, False, "Eligibility is determined on the patient's family household income.")
        == ASSET_REASON
    )
    assert (
        verdict(
            path,
            False,
            "will never charge patients eligible for financial assistance more than AGB.",
        )
        == ASSET_REASON
    )
    assert (
        verdict(
            path,
            False,
            "Asset determinations will never include the primary residence or the primary automobile.",
        )
        == ASSET_REASON
    )
    assert (
        verdict(
            path,
            True,
            "Patients enrolled in MassHealth or SNAP are presumptively eligible for free care",
        )
        == ASSET_REASON
    )
    # Quotes that say what the value says pass.
    assert (
        verdict(
            path,
            False,
            "Assets and employment status are not considered in qualifying for this program.",
        )
        == "accepted"
    )
    assert (
        verdict(
            path,
            False,
            "AHMC does NOT consider your monetary assets in determining your eligibility for Charity Care.",
        )
        == "accepted"
    )
    # The NHSC clinics' waiver says what false says, but it is not the hospital's policy
    # (publication audit 2, ThedaCare 521326): asset_test_problem drops it after this check.
    assert quote_supports_asset_test(
        "Asset testing is not required for financial assistance for NHSC facilities.", False
    )
    assert (
        verdict(
            path,
            False,
            "There are no income or asset criteria requirements associated with this discount.",
        )
        == "accepted"
    )
    assert (
        verdict(path, True, "an asset means test may also be applied to Medicare recipients only.")
        == "accepted"
    )
    assert (
        verdict(
            path,
            True,
            "Asset limits for eligibility may not exceed $3,000 for applicant and $3,000 for spouse.",
        )
        == "accepted"
    )
    assert (
        verdict(
            path,
            True,
            "such individual is not eligible for assistance under this policy until such assets are exhausted.",
        )
        == "accepted"
    )
    assert quote_supports_asset_test(
        "Assets will also be used when: residency is outside the U.S.", True
    )
    assert not quote_supports_asset_test(
        "Assets will also be used when: residency is outside the U.S.", False
    )


def test_an_insured_patients_value_needs_a_quote_about_insured_patients():
    from waive.atlas.verify import INSURED_LEFT_OUT_REASON, INSURED_REASON

    path = "eligibility.insured_patients_covered"
    # 7.9: eight sheets took the value from sentences about uninsured patients only, EMTALA or
    # physician fees; the AGB-cap rule caught just one shape of that.
    assert (
        verdict(
            path,
            True,
            "This Policy also provides guidelines for discounted amounts that may be charged to all uninsured patients.",
        )
        == INSURED_REASON
    )
    assert (
        verdict(
            path,
            True,
            "Financial assistance is available for emergency care or medically necessary care.",
        )
        == INSURED_REASON
    )
    assert (
        verdict(
            path,
            False,
            "Financial assistance and discounts are available only for necessary hospital care.",
        )
        == INSURED_LEFT_OUT_REASON
    )
    assert (
        verdict(
            path,
            False,
            "In order to receive CCP financial assistance, the patient must apply for Medicaid and be denied.",
        )
        == INSURED_LEFT_OUT_REASON
    )
    # A false value needs the quote to exclude insured patients, not merely to mention them.
    assert (
        verdict(
            path,
            False,
            "Financial Assistance is offered to patients who are uninsured and underinsured.",
        )
        == INSURED_LEFT_OUT_REASON
    )
    # Holyoke (220024, held): an applicant's requirement that reads as a definition of the
    # uninsured patient, not a rule that leaves insured patients out.
    assert (
        verdict(
            path,
            False,
            "Does not have any form of insurance to cover services rendered that are medically necessary",
        )
        == INSURED_LEFT_OUT_REASON
    )
    # Leaving out co-pays and deductibles leaves insured patients in for the rest (Tufts, 220116).
    assert (
        verdict(
            path,
            False,
            "It is also not intended to provide discounts on insurance co-payments, co-insurance, or deductibles.",
        )
        == INSURED_LEFT_OUT_REASON
    )
    assert (
        verdict(
            path, True, "Both insured and uninsured patients are eligible for financial assistance."
        )
        == "accepted"
    )
    assert (
        verdict(
            path,
            True,
            "Financial assistance for insured patients is available once a patient receives a bill.",
        )
        == "accepted"
    )
    assert (
        verdict(
            path,
            True,
            "Whether patients are uninsured or underinsured, they can apply for financial assistance.",
        )
        == "accepted"
    )
    assert (
        verdict(
            path,
            True,
            "For patients that have insurance coverage, assistance is limited to deductible, coinsurance, co-pay.",
        )
        == "accepted"
    )


MIZELL_INSURED = (
    "If an individual has sufficient insurance coverage or assets available to pay for care, "
    "he/she may be deemed ineligible for financial assistance."
)
WRMC_STATEMENT = (
    "Insured patients will receive a statement for their applicable out-of-pocket responsibility "
    "as determined by their insurance company."
)
# (quote, stored value, the reason insured_field_problem gives: None to accept, or a key below)
_INSURED_CASES = [
    # The 2026-10-24 audit. False stored where the policy helps underinsured patients or only
    # says insured patients "may be deemed ineligible" (Mizell, 010007; Caldwell, 181322) or
    # where the quote is the uninsured self-pay discount (Mackinac, 231306).
    (MIZELL_INSURED, False, "left out"),
    ("Patients shall be able to get financial assistance if uninsured, underinsured, not eligible "
     "for a government program, or not qualify for governmental assistance (for example, Medicare "
     "or Medicaid).", False, "left out"),
    ("Uninsured patients who do not qualify for Mackinac Straits Health System's financial "
     "assistance program (e.g., due to income and family size) will receive a discount of 30% on "
     "gross charges for medically necessary services to ensure they do not pay more for care than "
     "insured individuals.", False, "price cap"),
    # True cited to a billing statement (Washington Regional, 040004), a payment plan (Western
    # Maryland, 210027), the AGB cap (Hutchinson Health, 240187) or a bare heading (Madelia,
    # 241323).
    (WRMC_STATEMENT, True, "payment"),
    ("Payment plans are available to patients with family income between 200 and 500 percent of "
     "the Federal Poverty Level for those patients who request assistance, regardless of their "
     "insurance status.", True, "payment"),
    ("After a patient’s eligibility for financial assistance under this policy is determined, a "
     "financial assistance-eligible patient will not be charged more than AGB to insured patients "
     "by the HealthPartners care delivery location for emergency or other medically necessary "
     "care.", True, "price cap"),
    ("Underinsured:", True, "label"),
    # A genuine exclusion still supports false; insured patients named as helped support true.
    ("Patients with insurance are not eligible for financial assistance", False, None),
    ("Insured patients who do not have the ability to pay for emergent or medically necessary "
     "portions not covered by insurance who meet the eligibility criteria outlined in this "
     "policy.", True, None),
    # Not a rule about financial assistance: a self-pay rate, a conditional, a criterion that
    # admits inadequate coverage, public insurance programs.
    ("Insured patients are not eligible for uninsured/true self pay rates.", False, "left out"),
    ("If you have insurance or assets to pay for your care, you may not be eligible for financial "
     "assistance.", False, "left out"),
    ("Have no insurance or inadequate insurance coverage (high deductible plan)", False,
     "left out"),
    ("You may qualify if: * You do not qualify for public insurance programs in your home state, "
     "and", False, "left out"),
    ("If you qualify for fnancial assistance, you will not be charged more for emergency or other "
     "medically necessary care than patients who are covered by Medicare or other insurance.",
     True, "price cap"),
    ("Montefiore Medical Center also provides payment arrangements to patients that have "
     "insurance coverage but have an out-of-pocket expense that they cannot afford or deem a "
     "hardship.", True, "payment"),
    # Exclusions of insured patients, including the "only uninsured" wording that has no insured
    # word of its own.
    ("Financial assistance is available only to uninsured patients.", False, None),
    ("This policy applies only to uninsured patients who meet the income criteria.", False, None),
    ("Insured patients are not eligible for financial assistance under this policy.", False, None),
    ("Patients with health insurance are not eligible for the charity care program.", False, None),
    ("The program is not available to patients with insurance.", False, None),
    ("Applicants must be uninsured.", False, None),
    ("Applicant cannot be covered by private insurance", False, None),  # Bacon County, 111327
    ("*Must be self-pay", False, None),  # Rockcastle County, 180115
    # The amounts-generally-billed cap, whichever value it was read as (UMass Memorial, 220163).
    (AGB_SENTENCE, True, "agb"),
    (AGB_SENTENCE, False, "agb"),
    # Insured patients named as helped, with or beside an AGB clause.
    ("Uninsured and underinsured patients who qualify will not be charged more than the amounts "
     "generally billed to insured patients.", True, None),
    ("Eligible patients with insurance coverage are not personally responsible to pay more than "
     "AGB after all payments by the health insurer have been applied.", True, None),
    ("The Financial Assistance Adjustment based on the AGB percentage will also be applied to the "
     "outstanding balance, after payments by insurance, if any, of patients with Catastrophic "
     "Medical Expenses, as defined above, who are not eligible for financial assistance based on "
     "the other provisions of this policy.", True, None),
    ("Insured patients with family income less than 450% of current Federal Poverty Level and "
     "excessive medical costs, may qualify for partially discounted care and extended payment "
     "plans.", True, None),
    ("Underinsured: The patient has some level of insurance or third-party assistance but still "
     "has out-of-pocket expenses that exceed his/her financial abilities.", True, None),
    ("Insured Patient Free And Discounted Care (set forth on Appendix B)", True, None),
    ("Insured patients will not have the AGB applied 2. The FA discount will be applied directly "
     "to the balance", True, None),
    ("Underinsured patients will not be charged more than amounts generally billed to patients "
     "with insurance.", True, None),
    ("Only patients with active insurance coverage are eligible for financial assistance.", True,
     None),
    # Leaving insured patients out of a self-pay, uninsured, prompt-pay or cash price says nothing
    # about financial assistance (231306, 141332, 310041); "not only" is no exclusion.
    ("Self-pay discounts are offered only to uninsured patients.", False, "left out"),
    ("The uninsured discount is available only to uninsured patients.", False, "left out"),
    ("Patients with insurance are not eligible for the 40% self-pay discount.", False, "left out"),
    ("Insured patients are not eligible for the prompt pay discount.", False, "left out"),
    ("The Discounted Cash Price is NOT available to governmentally covered or commercially "
     "insured patients.", False, "left out"),
    ("Financial assistance is offered not only to the uninsured but also to insured patients with "
     "high deductibles.", False, "left out"),
    # The price-cap clause stops at ", and ...".
    ("Patients who qualify will pay no more than 10% of charges, and insured patients may also "
     "qualify.", True, None),
    # Insurance named only as absent, or as something to buy (Geisinger, 390006; Houston
    # Methodist, 450358), against coverage that pays only part of the bill (Maine).
    ("Patient does not have insurance coverage and was denied Medicaid or any other Medical "
     "Assistance benefits.", True, "absent"),
    ("Individuals with the financial capacity to purchase health insurance will be encouraged to "
     "do so, as a means of providing access to health care services.", True, "absent"),
    ("Have no health insurance coverage or have coverage that pays only part of the bill; and",
     True, None),
    ("Have limited or no health insurance", True, None),
    ("We encourage patients to apply for financial assistance and patients with or without "
     "insurance are eligible.", True, None),
    ("If you do not have insurance and/or will have difficulty in paying your portion of the bill, "
     "we will review your eligibility for financial assistance", True, None),
    ("If you are not insured or insured for only part of your expenses, please talk with one of "
     "our financial counselors. They can help you establish a payment plan or apply for financial "
     "assistance.", True, None),
    ("Patients without insurance or with Medicare may qualify for financial assistance.", True,
     None),
    ("Payment in full is required at the time of service from all patients who owe co-pays, "
     "coinsurance, have not met their deductible, or do not have insurance coverage.", True,
     "payment"),  # 250094
    ("Financial assistance is available regardless of insurance status.", True, None),
    ("care for all uninsured patients", True, "insured"),
    ("even if you have some insurance", True, None),
    # Plain exclusions in other words.
    ("Patients with insurance coverage are not eligible for financial assistance.", False, None),
    ("Patients who are insured are not eligible for financial assistance.", False, None),
    ("This policy does not apply to insured patients.", False, None),
    # Cabell Huntington (510055, published v2, and its v1 draft): anyone whose bill any payor,
    # health insurance included, pays a portion of is not eligible. McKenzie (351302, held)
    # leaves out only patients whose insurer lists it as out of network, so it stays rejected.
    ("Patients are not eligible for financial assis tance, as provided for in this Policy, if the "
     "patient is eligible to receive reimbursement for any portion of a patient’s bill from any "
     "first or third party payor, including health insurance, workers’ compensation or liability "
     "payors,", False, None),
    ("Patients are not eligible for financial assistance, as provided for in this Policy, if the "
     "patient is eligible to receive reimbursement for any portion of a patient’s bill from any "
     "first or third party payor, including health insurance", False, None),
    ("Patients are not eligible for financial assistance if the applicable health insurance lists "
     "McKenzie Health as out-of-network or if the patient’s health insurance covers services on a "
     "non-contracted basis unless the services are emergency medical care provided in an "
     "emergency department or are pre-determined to be unique to McKenzie Health and such "
     "treatment is not available at another healthcare provider;", False, "left out"),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "value", "expected"), _INSURED_CASES)
def test_insured_field_problem(quote, value, expected):
    from waive.atlas.verify import (
        ABSENT_REASON,
        BARE_LABEL_REASON,
        INSURED_LEFT_OUT_REASON,
        INSURED_REASON,
        PAYMENT_PLAN_REASON,
        PRICE_CAP_REASON,
        insured_field_problem,
    )

    reasons = {
        None: None,
        "agb": AGB_CAP_REASON,
        "insured": INSURED_REASON,
        "left out": INSURED_LEFT_OUT_REASON,
        "price cap": PRICE_CAP_REASON,
        "label": BARE_LABEL_REASON,
        "payment": PAYMENT_PLAN_REASON,
        "absent": ABSENT_REASON,
    }
    assert insured_field_problem(quote, value) == reasons[expected]
    # verify_sheet rejects the field with the same reason.
    assert verdict("eligibility.insured_patients_covered", value, quote) == (
        reasons[expected] or "accepted"
    )


# The amounts-generally-billed cap in other words (task 7.20): Owensboro Health Muhlenberg
# (180004) published insured_patients_covered=true from its plain language summary, whose only
# insured patients are the group the price is measured against. _AGB_CLAUSE wants "amounts
# generally billed" spelled out and _PRICE_CAP_CLAUSE wants "pay" or "billed" as a word, so
# "responsible for paying more than the amount we generally bill" passed both.
OWENSBORO_AGB_CAP = (
    "If OH determines that you are eligible for financial assistance, you will not be personally "
    "responsible for paying more than the amount we generally bill patients having insurance "
    "coverage for the same care."
)


def test_insured_covered_from_the_agb_cap_in_other_words_is_rejected():
    from waive.atlas.verify import PRICE_CAP_REASON, agb_cap_clause_problem, insured_field_problem

    assert agb_cap_clause_problem(OWENSBORO_AGB_CAP, True) == PRICE_CAP_REASON
    assert insured_field_problem(OWENSBORO_AGB_CAP, True) == PRICE_CAP_REASON
    path = "eligibility.insured_patients_covered"
    assert verdict(path, True, OWENSBORO_AGB_CAP) == PRICE_CAP_REASON


# One-clause caps whose only insured words are the comparison group: still rejected.
_AGB_CAP_PARAPHRASES = [
    # Kettering Health (OH)
    "If you are eligible for financial assistance under this policy, Kettering Health will not "
    "charge more for your emergency or other medically necessary care than the amounts we "
    "generally bill to individuals who have insurance for such care.",
    # PMC
    "PMC will not charge a patient who qualifies for financial assistance more for emergency or "
    "other medically necessary services than the amount that PMC generally bills patients with "
    "insurance for the same services.",
    # JTDMH
    "Notwithstanding the sliding scale described above, where there is an award of financial "
    "assistance that does not cover 100% of gross charges for the service, the amounts charged "
    "to patients eligible under this policy for discounted care will not be more than the "
    "amount JTDMH generally bills patients having insurance for such care under Medicare "
    "fee-for-service or private health insurers.",
    # MUSC
    "The amounts charged to patients eligible under this policy will not be more than the amount "
    "MUSC Health generally bills patients having insurance under Medicare.",
    # Cleveland Clinic: the plain language summary, and one bullet of its application, alone.
    "If your annual family income is between 251% and 400% of the FPG, you will receive care "
    "discounted to the amount we generally bill insured patients for such services.",
    "If you receive financial assistance under our policy, you will not be charge more for "
    "medically necessary services than the amount we generally bill patients having commercial "
    "insurance.",
    "Not more than those generally billed to individuals who have insurance covering such care.",
    "Charges to FAP-eligible patients are limited to the amount we generally bill patients with "
    "commercial insurance.",
    "Eligible patients will receive a discount equal to the average generally charged to insured "
    "patients.",
    # The comparison word may sit inside the benchmark ("equal to that generally charged").
    "Eligible patients are charged an amount equal to that generally charged to insured patients.",
    "Eligible patients will be responsible for no more than the amounts generally charged by the "
    "hospital to individuals who have health insurance coverage.",
    # A trailing period or space and a decimal point are no clause boundary.
    OWENSBORO_AGB_CAP + "   ",
    "Patients between 200.5% and 400% of the FPG will not be responsible for paying more than the "
    "amount we generally bill insured patients.",
    # The comparison forms: "greater than", "higher than", "limit of".
    "Charges to eligible patients will be no greater than the amount we generally bill insured "
    "patients.",
    "Charges to eligible patients will be no higher than the amount we generally bill insured "
    "patients.",
    "Eligible patients' charges are subject to a limit of the amount we generally bill insured "
    "patients.",
]


@pytest.mark.parametrize("quote", _AGB_CAP_PARAPHRASES)
def test_agb_cap_in_other_words_is_rejected_for_true(quote):
    from waive.atlas.verify import PRICE_CAP_REASON, agb_cap_clause_problem, insured_field_problem

    assert agb_cap_clause_problem(quote, True) == PRICE_CAP_REASON
    assert insured_field_problem(quote, True) == PRICE_CAP_REASON


@pytest.mark.parametrize("quote", [OWENSBORO_AGB_CAP, *_AGB_CAP_PARAPHRASES])
def test_agb_cap_in_other_words_never_fires_on_false(quote):
    from waive.atlas.verify import (
        INSURED_LEFT_OUT_REASON,
        agb_cap_clause_problem,
        insured_field_problem,
    )

    # False is the False branch's call: these quotes leave nobody out.
    assert agb_cap_clause_problem(quote, False) is None
    assert insured_field_problem(quote, False) == INSURED_LEFT_OUT_REASON


def test_agb_cap_in_other_words_leaves_false_exclusions_to_the_false_branch():
    from waive.atlas.verify import PRICE_CAP_REASON, agb_cap_clause_problem, insured_field_problem

    # A real exclusion beside the paraphrased cap still supports false.
    excluded = (
        "Insured patients are not eligible for financial assistance. Uninsured patients are "
        "responsible for no more than the amount we generally bill insured patients."
    )
    assert agb_cap_clause_problem(excluded, False) is None
    assert insured_field_problem(excluded, False) is None
    # The 7.17 price cap still rejects an exclusion that sits beside a cap in its own verbs.
    beside = (
        "Financial assistance is available only to uninsured patients, who will not pay more than "
        "the amount we generally bill insured patients."
    )
    assert agb_cap_clause_problem(beside, False) is None
    assert insured_field_problem(beside, False) == PRICE_CAP_REASON


# Caps the 7.17 rules already reject keep their reason.
@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("Uninsured patients who qualify will be charged no more than the amount the hospital "
         "generally bills insured patients.", "price cap"),
        ("Discounted charges cannot exceed the amount we generally bill patients covered by "
         "private insurers.", "insured"),
        ("FAP-eligible members are charged no more than the amount we generally bill commercially "
         "insured members.", "price cap"),
        ("Patients whose health plan leaves a balance will not be charged more than the amount we "
         "generally bill insured patients.", "price cap"),
        ("Patients whose health plan leaves a balance qualify for care discounted to the amounts "
         "generally billed to insured patients.", "agb"),
        ("Medicare patients who qualify will not pay more than the amount the hospital generally "
         "bills patients with commercial insurance.", "price cap"),
        ("You will not pay more than the amount we generally bill for the same care.",
         "price cap"),
    ],
)  # fmt: skip
def test_agb_cap_in_other_words_keeps_the_717_reasons(quote, expected):
    from waive.atlas.verify import (
        INSURED_REASON,
        PRICE_CAP_REASON,
        agb_cap_clause_problem,
        insured_field_problem,
    )

    reasons = {"agb": AGB_CAP_REASON, "insured": INSURED_REASON, "price cap": PRICE_CAP_REASON}
    assert insured_field_problem(quote, True) == reasons[expected]
    if expected == "insured":
        assert agb_cap_clause_problem(quote, True) is None  # no insured word at all


# Kept: insured patients named outside the benchmark (in words _INSURED_WORDS lists or not, or
# past a clause boundary), a benchmark that is no comparison, and wordings the rule does not read.
_AGB_CAP_KEPT = [
    # 180004's own policy, the sentences a re-cite would use.
    "This policy establishes the Financial Assistance Program that is available to Uninsured "
    "Patients and Patients with a balance due after insurance and copays",
    "If you are uninsured or have a balance remaining after insurance, you will generally "
    "qualify for discounted Emergency and other Medically Necessary Care under OH's Financial "
    "Assistance Program",
    # Baptist Health
    "If you are uninsured or your insurance does not allow emergency or medically necessary care "
    "provided by a Baptist Health hospital, then you may be allowed a discount that limits your "
    "payment responsibility to the amounts generally billed to individuals who have insurance "
    "covering such care.",
    # 040055 (AR)
    "Insured patients receiving emergency or medically necessary care that is not allowed by the "
    "patient's insurance policy may also be given a discount from gross charges that limits "
    "payment responsibility to the amounts generally billed [AGB] by each hospital.",
    "Insured patients will not be charged more than the amount we generally bill insured "
    "patients for the same care.",
    "Underinsured patients will not pay more than the amount we generally bill patients having "
    "insurance coverage.",
    "Eligible patients will not pay more than the amount we generally bill patients having "
    "insurance, and insured patients may also apply for help with their deductibles.",
    "Services that are generally billed to insured patients are eligible for financial assistance.",
    # 301309 and 271330
    "Insured patients will not have the AGB applied 2. The FA discount will be applied directly "
    "to the balance",
    "Eligible patients with insurance coverage are not personally responsible to pay more than "
    "AGB after all payments by the health insurer have been applied.",
    # Insured patients named as a health plan, insurer, third-party payer, Medicare, coverage or
    # cost-sharing in another clause.
    "Financial assistance is available to uninsured patients and to patients with a balance after "
    "their health plan has paid. Charges to eligible patients are limited to the amount we "
    "generally bill patients with insurance for the same care.",
    "Financial assistance is available to uninsured patients and to patients with a balance "
    "remaining after their insurer pays. You will not be personally responsible for paying more "
    "than the amount we generally bill insured patients.",
    "The Financial Assistance Program is available for patient balances remaining after payment "
    "by any third-party payer. FAP-eligible patients receive care discounted to the amount the "
    "hospital generally bills to patients with insurance.",
    "Patients covered by Medicare, Medicaid or a commercial health plan who cannot pay their "
    "remaining balance may apply; approved patients' charges will not exceed the amount we "
    "generally bill insured patients.",
    "Financial assistance is available to all patients regardless of their coverage status, and "
    "an eligible patient's charges will be limited to the amount that we generally bill patients "
    "who have health insurance.",
    "Financial assistance is available for patient cost-sharing balances. Discounted charges will "
    "not exceed the amount the hospital generally bills patients having insurance coverage.",
    "OH offers financial assistance to those who have out\u2010of\u2010 pocket responsibilities "
    "they cannot afford; you will not be personally responsible for paying more than the amount "
    "we generally bill patients having insurance coverage.",
    "If you have a health plan, any balance you owe after it pays is eligible, and your charges "
    "will not exceed the amount we generally bill patients with insurance.",
    "\u2022 uninsured patients \u2022 patients whose insurer has denied the claim \u2022 care is "
    "discounted to the amount we generally bill insured patients",
    # The benchmark is what the help is applied to, not a comparison.
    "Financial assistance may be applied to the amounts we generally bill patients with insurance "
    "once their claims have been processed.",
    "Assistance is applied to the amount we generally bill insured patients, never more.",
    "Regardless of income, help is applied to the amount we generally bill insured patients.",
    # Only the comparison span is cut; an earlier benchmark keeps its insured words.
    "Help applied to the amounts we generally bill patients with insurance is never more than the "
    "amount we generally bill insured patients.",
    # Other wordings that name insured patients beside the cap.
    "Financial assistance is available to all patients regardless of insurance status || "
    "Eligible patients will not be personally responsible for paying more than the amount we "
    "generally bill insured patients.",
    "Uninsured and underinsured patients may apply. Charges are limited to the amount we "
    "generally bill patients having insurance coverage.",
    "If you are uninsured or have a balance remaining after insurance, you will not be "
    "responsible for paying more than the amount we generally bill patients having insurance "
    "coverage.",
    "Patients with high-deductible plans may qualify; charges are discounted to the amount the "
    "hospital generally bills insured patients.",
    "Both insured and uninsured patients may apply, and charges are limited to the amount that "
    "PMC generally bills patients with insurance.",
    "Assistance covers coinsurance and co-pays; you will be charged no more than the amount we "
    "generally bill patients with insurance.",
    "Patients who have insurance coverage and a remaining balance are eligible; their discounted "
    "charges will not exceed those generally billed to patients who have insurance.",
    "Eligible patients' charges are limited to the amount we generally bill patients having "
    "insurance, but insured patients must first exhaust their benefits.",
    "Financial assistance applies to charges that are generally billed to insured patients "
    "after their plan pays.",
    "Assistance is offered to those generally billed as insured patients who have a remaining "
    "balance.",
    "Under- insured patients may apply; charges are limited to the amount we generally bill "
    "patients with insurance.",
    "Charges that exceed what we generally bill insured patients are written off for patients "
    "with a health plan.",
    # The Cleveland Clinic application block cited whole: its bullets are clause boundaries.
    "If you are eligible for financial assistance under our policy, you will receive free or "
    "discounted assistance according to the following income criteria: \u2022 If your annual "
    "family income is up to 250% of the FPG, you will receive free care, \u2022 If your annual "
    "family income is between 251% and 400% of the FPG, you will receive care discounted to "
    "the amount we generally bill insured patients for such services.",
    # The second review: other list glyphs, a newline list, a colon or dash joint, ", so", and
    # spellings of out-of-pocket and co-pay that _INSURED_WORDS misses.
    "\u25cf Uninsured patients \u25cf Patients whose insurer has denied the claim \u25cf Care is discounted to "
    "the amount we generally bill insured patients",
    "Who may apply:\nUninsured patients\nPatients with a balance after their health plan pays\n"
    "Approved patients receive care discounted to the amount we generally bill insured patients",
    "Patients who cannot afford their out of pocket costs may qualify for care discounted to the "
    "amount we generally bill insured patients.",
    "Patients who cannot afford their co payments may qualify for care discounted to the amount "
    "we generally bill insured patients.",
    "Who qualifies: uninsured patients and patients whose health plan leaves a balance - care is "
    "discounted to the amount we generally bill insured patients.",
    "Financial assistance covers the balance left after a health plan pays, so eligible patients "
    "are never responsible for paying more than the amount we generally bill patients with "
    "insurance.",
    "OH helps those who have out\u2010of\u2010 pocket responsibilities they cannot afford, who will not "
    "be personally responsible for paying more than the amount we generally bill patients having "
    "insurance coverage.",
    # Not read: an OCR split, "usually bill", the acronym.
    "you will not be personally responsible for paying more than the a mount we generally bill "
    "patients having insurance coverage.",
    "you will not be personally responsible for paying more than the amount we usually bill "
    "patients having insurance coverage.",
    "Financial assistance discounts never leave the patient owing more than AGB for insured "
    "patients.",
    "Charges to eligible patients will not be in excess of the amount we generally bill insured "
    "patients.",
    # Bare "less", "equal" and "equivalent" are no comparison: only "less than", "equal to" and
    # "equivalent to" are. The benchmark phrase here is what the help is applied to.
    "Patients with income of 200% FPL or less may have financial assistance applied to the "
    "amounts we generally bill patients with insurance once their claims have been processed.",
    "Underinsured patients with income of 200% FPL or less receive care discounted to the amount "
    "we generally bill insured patients.",
    "As an equal opportunity provider, we apply financial assistance to the amounts we generally "
    "bill patients with insurance once their claims have been processed.",
    "Assistance of equivalent value is applied to the amounts we generally bill patients with "
    "insurance once their claims have been processed.",
    # The task 1 review. A tab list and one-character list markers are clause boundaries.
    "Who may apply\tUninsured patients\tPatients whose health plan pays part of the bill\t"
    "Approved patients receive care discounted to the amount we generally bill insured patients",
    "Eligible patients include (a) uninsured patients (b) patients whose health plan leaves a "
    "balance (c) all of whom receive care discounted to the amount we generally bill insured "
    "patients.",
    "Eligible patients include 1) uninsured patients 2) patients whose health plan leaves a "
    "balance 3) all of whom receive care discounted to the amount we generally bill insured "
    "patients.",
    "Eligible patients include (1) uninsured patients (2) patients whose health plan leaves a "
    "balance (3) all of whom receive care discounted to the amount we generally bill insured "
    "patients.",
    # Insured words split by a PDF line-end hyphen.
    "Patients who cannot afford their co- payments may qualify for care discounted to the amount "
    "we generally bill insured patients.",
    "Patients who cannot afford their co -pays may qualify for care discounted to the amount we "
    "generally bill insured patients.",
    "Patients who cannot afford a co- pay may qualify for care discounted to the amount we "
    "generally bill insured patients.",
    "Patients who cannot afford their deduct- ibles may qualify for care discounted to the amount "
    "we generally bill insured patients.",
    "Patients whose insur- ance leaves a balance qualify for care discounted to the amount we "
    "generally bill insured patients.",
    "Patients who are in- sured and cannot pay their balance qualify for care discounted to the "
    "amount we generally bill insured patients.",
    "Patients who cannot afford their coin- surance may qualify for care discounted to the amount "
    "we generally bill insured patients.",
    # "limited income" and "for more information" are no comparison.
    "Patients with limited income may have financial assistance applied to the amounts we "
    "generally bill patients with insurance once their claims have been processed.",
    "For more information about the amounts we generally bill insured patients, call Patient "
    "Financial Services.",
    # Insured patients named as helped in coverage words (S5 among them).
    "Patients with or without coverage who qualify receive care discounted to the amount we "
    "generally bill insured patients.",
    "Patients with or without health coverage who qualify will not be personally responsible for "
    "paying more than the amount we generally bill patients having insurance coverage.",
    "Regardless of coverage, qualifying patients receive care discounted to the amount we "
    "generally bill insured patients.",
    "Regardless of coverage status, qualifying patients are never responsible for paying more "
    "than the amount we generally bill patients with insurance.",
    "Regardless of insurance status, qualifying patients receive care discounted to the amount "
    "we generally bill insured patients.",
    "Every FAP-eligible patient, whether or not they have health coverage, will receive care "
    "discounted to the amount the hospital generally bills patients with insurance.",
    "Whether or not you have coverage, you will not be personally responsible for paying more "
    "than the amount we generally bill patients having insurance coverage.",
    "Whether or not the patient has health coverage, charges are limited to the amount we "
    "generally bill insured patients.",
    "All eligible patients, including those with a health plan, receive care discounted to the "
    "amount we generally bill insured patients.",
    "All eligible patients, including patients with commercial coverage, receive care discounted "
    "to the amount we generally bill insured patients.",
    "All eligible patients, including patients with insurance, receive care discounted to the "
    "amount we generally bill insured patients.",
    # Close variants: a possessive, "are covered by a health plan", "with or without a health
    # plan", "including those with coverage".
    "Patients may apply regardless of their coverage and will not be responsible for paying more "
    "than the amount we generally bill insured patients.",
    "Regardless of the patient\u2019s coverage status, charges are limited to the amount we generally "
    "bill insured patients.",
    "Every FAP-eligible patient, whether or not they are covered by a health plan, will receive "
    "care discounted to the amount the hospital generally bills patients with insurance.",
    "Whether or not the patient is covered by insurance, charges are limited to the amount we "
    "generally bill patients having insurance coverage.",
    "Eligible patients with or without a health plan will receive care discounted to the amount "
    "we generally bill insured patients.",
    "Eligible patients, including those with coverage, receive care discounted to the amount we "
    "generally bill insured patients.",
    # "* " and "+ " list marks.
    "* Uninsured patients * Patients whose health plan leaves a balance * Care is discounted to "
    "the amount we generally bill insured patients",
    "+ Uninsured patients + Patients whose health plan leaves a balance + Care is discounted to "
    "the amount we generally bill insured patients",
]


@pytest.mark.parametrize("quote", _AGB_CAP_KEPT)
def test_agb_cap_in_other_words_keeps_insured_named_elsewhere(quote):
    from waive.atlas.verify import agb_cap_clause_problem, insured_field_problem

    assert agb_cap_clause_problem(quote, True) is None
    assert insured_field_problem(quote, True) is None


# List glyphs, written as escapes so none can vanish: the bullets, the middle dot, the Symbol
# font's Private Use Area bullets (U+F0B7 in 256 stored documents, U+F0A7, U+F0FC, U+F0D8,
# U+F076), the check mark, the white circle, the pointer, the diamond and the bullet operator.
_LIST_GLYPHS = [
    "\u2022", "\u25cf", "\u25aa", "\u25e6", "\u25a0", "\u27a2", "\u00b7", "\uf0b7", "\uf0a7",
    "\uf0fc", "\uf0d8", "\uf076", "\u2713", "\u25cb", "\u25ba", "\u2756", "\u2219",
]  # fmt: skip


@pytest.mark.parametrize("glyph", _LIST_GLYPHS, ids=[f"U+{ord(g):04X}" for g in _LIST_GLYPHS])
def test_agb_cap_in_other_words_keeps_a_glyph_list(glyph):
    from waive.atlas.verify import agb_cap_clause_problem, insured_field_problem

    quote = (
        f"{glyph} Uninsured patients {glyph} Patients whose insurer has denied the claim {glyph} "
        "Care is discounted to the amount we generally bill insured patients"
    )
    assert agb_cap_clause_problem(quote, True) is None
    assert insured_field_problem(quote, True) is None


@pytest.mark.parametrize(
    "joint",
    [". ", "; ", " || ", *(f" {glyph} " for glyph in _LIST_GLYPHS), ": ", " - ", "\n", "\t",
     " (a) ", " 1) ", " (1) ", " * ", " + ", ", and ", ", but ", ", while ", ", however ",
     ", although ",
     ", so "],
)  # fmt: skip
def test_agb_cap_in_other_words_steps_aside_at_a_clause_boundary(joint):
    from waive.atlas.verify import agb_cap_clause_problem, insured_field_problem

    # A second clause may name insured patients in words _INSURED_WORDS does not list.
    quote = OWENSBORO_AGB_CAP.rstrip(".") + joint + "patients whose health plan leaves a balance."
    assert agb_cap_clause_problem(quote, True) is None
    assert insured_field_problem(quote, True) is None


@pytest.mark.xfail(
    strict=True, reason="residual: one clause naming insured patients by payer words"
)
@pytest.mark.parametrize(
    "quote",
    [
        "Patients whose health plan leaves a balance qualify for care discounted to the amount we "
        "generally bill insured patients.",
        "Medicare patients who qualify will receive care discounted to the amount the hospital "
        "generally bills patients with commercial insurance.",
    ],
)
def test_agb_cap_in_other_words_residual_payer_words_in_one_clause(quote):
    from waive.atlas.verify import insured_field_problem

    assert insured_field_problem(quote, True) is None


def test_a_discount_given_as_a_range_or_a_floor_is_not_one_tier():
    from waive.atlas.verify import RANGE_REASON, discount_range_in_quote

    # Alliance (360131) and ACMH (390163), 7.9: "a reduction of 55% to 75%" became a 55% tier and
    # "a discount of at least 25%" a 25% tier. The caster rejects a range in the value; the quote
    # had the range all along.
    alliance = (
        "Patients that have a household income between 100% and 400% of the Federal Poverty "
        "Guidelines may qualify for a reduction of 55% to 75% of total charges."
    )
    acmh = (
        "Generally, patients with family income of 200% of the Federal Poverty Level or less may "
        "be eligible for a discount of 100%. Patients with family income up to 400% of the Federal "
        "Poverty Level may be eligible for a discount of at least 25%."
    )
    assert discount_range_in_quote(alliance) == {Decimal(55), Decimal(75)}
    assert discount_range_in_quote(acmh) == {Decimal(25)}
    assert discount_range_in_quote("receive a 60% discount") == set()
    assert (
        discount_range_in_quote("Up to 200% of the Federal Poverty Guidelines 100% (free care)")
        == set()
    )
    assert discount_range_in_quote("a 30% to 50% discount off charges") == {
        Decimal(30),
        Decimal(50),
    }
    for quote, bands in ((alliance, [(100, 400, 55)]), (acmh, [(200, 400, 25)])):
        docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
        report = verify_sheet(with_tiers_quote(quote, bands), docs)
        assert ("eligibility.discount_tiers", RANGE_REASON) in report.rejected
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + acmh + "\n"}
    report = verify_sheet(with_tiers_quote(acmh, [(200, 400, 40)]), docs)
    assert ("eligibility.discount_tiers", RANGE_REASON) not in report.rejected


def test_a_discount_ranging_from_one_percentage_to_another_is_a_range():
    from waive.atlas.verify import RANGE_REASON, discount_range_in_quote

    # Mercyhealth Crystal Lake (140308), 7.15: "a sliding scale discount ranging from 20% to 80%"
    # was published as a 20% band, because only "discount of 20% to 80%" read as a range.
    mercyhealth = (
        "Patients with household gross income above 250% but at or below 350% of the FPL will "
        "get a sliding scale discount ranging from 20% to 80%."
    )
    assert discount_range_in_quote(mercyhealth) == {Decimal(20), Decimal(80)}
    assert discount_range_in_quote("discounts from 25% to 100% of charges") == {
        Decimal(25),
        Decimal(100),
    }
    assert discount_range_in_quote("a discount that ranges from 10% to 90%") == {
        Decimal(10),
        Decimal(90),
    }
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + mercyhealth + "\n"}
    report = verify_sheet(with_tiers_quote(mercyhealth, [(250, 350, 20)]), docs)
    assert ("eligibility.discount_tiers", RANGE_REASON) in report.rejected


# (quote, stored tier percents, the stored percents read as a range endpoint). The tiers field is
# rejected exactly when the last is not empty.
_ONE_SIGN_AND_SCALE_RANGES = [
    # Hartford HealthCare (070011, 070017, 070021, 070035): one percent sign, after the second
    # number. The sheets stored a flat 75, or 15 for MidState (070017).
    (
        "(ii) If family income is verified between 250% and 550% of the Federal\nPoverty Level "
        "Guidelines, the patient will qualify for a 15-75%\ndiscount against the patient’s "
        "account balance.",
        (75,),
        (75,),
    ),
    (
        "(ii) If family income is verified between 250% and 550% of the Federal Poverty Level "
        "Guidelines, the patient will qualify for a 15-75% discount against the patient’s account "
        "balance.",
        (15,),
        (15,),
    ),
    # Holton (171319): a scale phrase between the discount word and the range.
    (
        "Patients with a household income of 100% – 200% of the FPL may qualify for a discount "
        "from a scale of 10% to 75%.",
        (75,),
        (75,),
    ),
    (
        "Patients with a household income of 100% – 200% of the FPL may qualify for a discount "
        "from a scale of 10% to 75%.",
        (10,),
        (10,),
    ),
    ("will qualify for a 15-75% discount", (40,), ()),  # not an endpoint
    ("a discount of 15-75% off the balance", (15,), (15,)),
    ("a discount on a sliding scale from 25% to 75%", (25,), (25,)),
    ("a discount based on a sliding scale of 20%-80%", (80,), (80,)),
    # Income bands and fixed discounts, which are no discount range.
    ("Patients 201-300% FPL receive a 75% discount", (75,), ()),
    ("201-300% discount 75%", (75,), ()),
    ("0-100% of federal poverty level 100% discount", (100,), ()),
    (
        "0-100% of federal poverty level 100% discount ii. 101% - 200% of federal poverty level "
        "75% discount",
        (75,),
        (),
    ),  # Day Kimball (070003)
    (
        "- 100% financial assistance for income levels at or below 250% - 95% financial "
        "assistance for income levels between 251% and 275%",
        (95,),
        (),
    ),  # HealthSource Saginaw (230275)
    ("receive a 60% discount", (60,), ()),
    ("FPL 0-100% 100% 101-140% 90% 141-160% 80% 161-180% 75%", (90, 80, 75), ()),
    ("a discount of 2023-24% applies", (24,), ()),
    # The ranges the existing patterns already read.
    ("may qualify for a reduction of 55% to 75% of total charges.", (55,), (55,)),  # Alliance
    ("may be eligible for a discount of at least 25%.", (25,), (25,)),  # ACMH
    ("a 30% to 50% discount off charges", (30,), (30,)),
    # Range wordings found in stored hospital documents.
    (
        "Patients ... between 201% and 500% of the federal poverty guidelines. The discount will "
        "be between 25% and 75%.",
        (75,),
        (75,),
    ),
    (
        "reduced-cost care (35%-75%) adjustment to the initial gross charges",
        (35,),
        (35,),
    ),  # Johns Hopkins Medicine
    (
        "other discounts ranging from 40 to 90 percent apply if the patient's total household "
        "income is over 200 percent",
        (90,),
        (90,),
    ),
    ("discounts off charges from 60 percent to 96 percent : any eligible patient", (60,), (60,)),
    (
        "receive adjustments ranging from 35-100% of the patient portion of the bill",
        (35,),
        (35,),
    ),  # Freeman
    (
        "the financial assistance adjustment can be from 20% to 100% of your patient balance",
        (20,),
        (20,),
    ),
    (
        "the amount of the discount varies between 25 and 100 percent of the patient's portion",
        (25,),
        (25,),
    ),
    (
        "generally receive a sliding scale discount ranging from 100 % to 60 % for emergency",
        (60,),
        (60,),
    ),
    ("will receive discounts ranging between 95% and 5%.", (95,), (95,)),
    ("discounts ranging from 100 percent to 60 percent", (60,), (60,)),
    ("a discount of 75 to 25 percent", (25,), ()),  # runs downward without "ranging"
    ("a 15 to 75 percent discount", (15,), (15,)),
    ("a 15 to 75 per cent discount", (15,), (15,)),
    # Lists, patient shares, tables and dollar amounts, which are no discount range.
    ("when 90% and 80% discounts apply: for uninsured patients", (90, 80), ()),
    (
        "a. up to $100 - 5% discount b. $101 to $999 - 10% discount c. $1,000 - 20% discount",
        (5, 10, 20),
        (),
    ),
    (
        "if patients on the 20% to 80% sliding fee scale are responsible for qualified "
        "out-of-pocket",
        (80, 60, 40, 20),
        (),
    ),
    (
        "medical financial hardship adjustment medical bill as % of annual family income "
        "adjustment 20 - 29% 15% 30 - 39% 20%",
        (15, 20),
        (),
    ),
    (
        "a. patients that qualify for 0-20% will receive a 20% adjustment b. patients that "
        "qualify for 21-50% will receive a 50% adjustment.",
        (20, 50),
        (),
    ),
    (
        "total household income discount from gross charges less than 100% of fpl 100% discount "
        "between 101% - 150% of fpl 90% discount between 151% - 200% of fpl 75% discount",
        (90, 75),
        (),
    ),
    (
        "annual family income maximum discount 200% or less fpl 100% 201% - 250% 75% 251% - 300% "
        "50% 301% - 350% 24%",
        (75, 50, 24),
        (),
    ),
    ("fpl 0-50% 51-100% discount 100% 90%", (90,), ()),
    (
        "income (of fpg) % of poverty level uninsured charity discount insured charity discount "
        "0 - 100% 100% 100% 100% - 200% 100% 100% 200% - 300% 80%/agb 80%/agb",
        (80,),
        (),
    ),  # Atrium (360076)
    ("a 50% discount from 201-300% fpl", (50,), ()),
    # A numbered label, or an income band, before a dash and one discount.
    ("tier 2 - 75% discount", (75,), ()),
    ("level 2 - 75% discount", (75,), ()),
    ("category 3 - 40% discount", (40,), ()),
    ("section 4.2 - 50% discount", (50,), ()),
    ("0-50% fpl 51-75% discount", (75,), ()),
    ("0-50% 51-75% discount", (75,), ()),
    ("will qualify for a 15–75% discount", (75,), (75,)),  # an en dash, as Hartford's may be
]


@pytest.mark.parametrize(("quote", "stored", "expected"), _ONE_SIGN_AND_SCALE_RANGES)
def test_discount_range_in_quote_reads_one_sign_ranges_and_scale_phrases(quote, stored, expected):
    from waive.atlas.verify import discount_range_in_quote

    # Hartford HealthCare's "a 15-75% discount" and Holton's "a discount from a scale of 10% to
    # 75%" (task 7.17) were each published as one flat percent: the range was written with one
    # percent sign, or behind a scale phrase, and read as nothing.
    stored_percents = {Decimal(percent) for percent in stored}
    assert discount_range_in_quote(quote) & stored_percents == {Decimal(p) for p in expected}


def test_a_true_asset_test_is_not_supported_by_a_quote_that_rules_assets_out():
    from waive.atlas.verify import ASSET_REASON

    # Review of 7.9: the True branch only looked for a "tested" word, and "considered" is one, so
    # "Assets are not considered" verified asset_test=True as well as False.
    path = "eligibility.asset_test"
    assert (
        verdict(path, True, "Assets are not considered in determining eligibility.") == ASSET_REASON
    )
    assert (
        verdict(path, True, "The hospital does not consider assets when deciding eligibility.")
        == ASSET_REASON
    )
    assert (
        verdict(path, False, "Assets are not considered in determining eligibility.") == "accepted"
    )
    # A partial exemption still means the rest of the assets are looked at.
    assert verdict(path, True, ADVENTIST_ASSETS) == "accepted"


# Publication audit 2 (task 7.20): asset_test read from the wrong place. ThedaCare New London
# (521326) published false from the NHSC clinics' sliding-fee waiver, which covers the listed
# clinics, not the hospital; Providence Holy Family (500077) published true from a general
# sentence whose own paragraph leaves assets out for households under 300% FPL. Excerpts verbatim
# from the stored documents named beside them.

# fap-a60df6ebc3267ca9, ThedaCare Caring Hearts policy, Appendix B.
THEDACARE_APPENDIX_B = (
    "2. Appendix B- National Health Service Corp (NHSC)\n1. ThedaCare only reviews household size "
    "and income for Primary Care\nand Behavioral Health services at the following ThedaCare "
    "facilities in accordance with this\nPolicy. ... Rural\nfacilities include:\n3. TC Physicians - "
    "Eastridge TC Physicians - Berlin Family Practice\n... TC Physicians - Wild Rose\n4. NHSC certified "
    'Clinics: "Asset testing is not required for financial assistance for NHSC\nfacilities. Patients '
    "will not be denied based on ability to qualify for or participation in\ngovernment programs "
    'such as Medicaid"\n\n3. Appendix C- 2026 AGB CALCULATION'
)
THEDACARE_QUOTE = (
    "Asset testing is not required for financial assistance for NHSC facilities. Patients will not "
    "be denied based on ability to qualify for or participation in government programs such as "
    "Medicaid"
)
# application-84fffcfe618d9206, Southern Illinois Healthcare application (Herrin Hospital, 140011).
SIH_QUOTE = (
    "*Assets are not required for National Health Services Corps (NHSC) Location at SIH Primary "
    "Care Harrisburg, Eldorado Primary Care, HMC Marion Clinic, Logan Primary Care-West Frankfort"
)

# fap-c6623441d6342973, Providence Washington policy (PSJH RCM 002 WA).
PROVIDENCE_WA = (
    "Individual Financial Situation: A patient\u2019s income, certain assets, and expenses will be used "
    "in assessing the patient\u2019s individual financial situation. Additionally, Providence will "
    "consider and collect information related to assets as required by the Centers for Medicare "
    "and Medicaid Services (CMS) for Medicare cost reporting, which applies to Medicare patients "
    "who do not also have Medicaid insurance. ... Any asset information obtained by the hospital in "
    "evaluating a patient for charity care will not be used for collection activities. Also, assets "
    "will not be considered for households under 300% of the \nfederal poverty level, except for "
    "Medicare patients who do not also have Medicaid insurance, as required by CMS \nfor Medicare "
    "cost reporting. \nIncome Qualifications: The patient\u2019s income, based on FPL, may be used to "
    "determine eligibility for financial assistance."
)
PROVIDENCE_QUOTE = (
    "Individual Financial Situation: A patient\u2019s income, certain assets, and expenses will be used "
    "in assessing the patient\u2019s individual financial situation."
)
# fap-e677840d69c767e5, Providence Montana policy: the same paragraph without the 300% band.
PROVIDENCE_MT = (
    "Individual Financial Situation: A patient\u2019s income, certain assets, and expenses will be used "
    "in assessing the patient\u2019s individual financial situation. ... Only one current account "
    "statement will be required to verify monetary assets. Income Qualifications: The patient\u2019s "
    "income, based on FPL, may be used to determine eligibility for financial assistance."
)
# fap-2c006d5c8b5c4aeb, Gundersen Boscobel (521344): the quote carries the exemption itself.
GUNDERSEN_QUOTE = (
    "Based on an assessment of an applicant's family income, assets, and medical obligations, "
    "eligible applicants may receive the following assistance.  (An asset test is not applicable "
    "to families with annual income at or below 200% of the most current FPG)."
)
# fap-3bd68eeaad37e599, Indiana Regional Medical Center (390173).
IRMC_QUOTE = (
    "**Proof of Assets does not apply to applicants at or below 200% of the current Federal "
    "Poverty Level.**"
)
# fap-4cddbe3bffcdf9ea, Catholic Health (330279): assets left out ABOVE 150%.
CATHOLIC_QUOTE = (
    "For those individuals where income is greater than 150% of the FPL, liquid assets will not be "
    "considered when determining eligibility for financial assistance."
)
# fap-78d722f99fdbff5d, Catholic Health Long Island (330141, published true): the skeptic's false
# positive. Assets count from 100% FPL; above 150% only LIQUID assets are left out, and business
# equity, real estate and (100-150%) savings over six months' income still count.
CATHOLIC_LI_QUOTE = (
    "Assets, subject to the exclusions listed below, may be considered for individuals with income "
    "greater than or equal to the federal poverty level to 'upgrade' the amount owed, up to the "
    "maximum payment amount, but not to deny financial assistance."
)
CATHOLIC_LI = (
    CATHOLIC_LI_QUOTE + " Therefore, Catholic Health will convert available assets to income for "
    "comparison to poverty guidelines, on a dollar for dollar basis; however, it will exclude from "
    "consideration the following assets in considering whether the patient meets the financial "
    "assistance criteria:\n\n* Savings accounts and other liquid assets with balances of less than "
    "six months of income\n* Assets held in a tax-deferred or comparable retirement savings "
    "account\n* College savings accounts\n* All personal property, including but not limited to, "
    "household goods, wedding/engagement rings and medical equipment\n* Available business equity "
    "below $50,000\n* Automobiles used regularly by a patient or immediate family members\n* Other "
    "assets at Catholic Health\u2019s discretion that is believed to be in the patient\u2019s best interest "
    "to exempt\n\nFor those individuals where income is greater than 150% of the FPL, liquid assets "
    "will not be considered when determining eligibility for financial assistance.\n\nc. Deposits"
)
# fap-5634a81a5da7d3a1, TidalHealth.
TIDAL = (
    "TidalHealth will provide free medically necessary care to patients with family income at or "
    "below 200% of the federal poverty level . TidalHealth will not perform asset testing on "
    "patients with based incomes at or below 200% Federal poverty levels when determining "
    "eligibility for sliding fee schedule."
)
# fap-4afe161bca6f3e85, Bellin: the band belongs to NHSC service areas.
BELLIN = (
    "An asset test is not applicable to families w ith annual income at or below 200% of the most "
    "current FPG for those service areas that participate in the National Health Service Corps "
    "Program (NHSC)."
)
# fap-849172864f0b3d8d, AdventHealth: the 200% sentence belongs to rural facilities and clinics.
ADVENT = (
    "o Rural facilities and clinics shall ensure that no patient is denied access to services due "
    "to inability to pay, and that a discounted/sliding fee schedule is available based solely on "
    "family size and household income in accordance with current Federal Poverty Guidelines. "
    "Eligibility for sliding fee discounts for patients at or below 200% of the Federal Poverty "
    "Guidelines shall not require asset verification, credit checks, or application for Medicaid, "
    "Medicare, or third-party insurance coverage, except where patients are covered by Medicare "
    "that have specific requirements that apply. Facilities must maintain accurate documentation."
)
ADVENT_QUOTE = (
    "In addition to evaluation of income level outlined above, an asset means test may also be "
    "applied to Medicare recipients only."
)
# fap-9071f38f72b1cc2c, Aspirus: a band for the listed NHSC facilities.
ASPIRUS = (
    "For the purpose of NHSC participation at Aspirus Iron River, Aspirus Ironwood, Aspirus "
    "Keweenaw, Aspirus Langlade, and Aspirus Ontonagon, patients applying for assistance with "
    "services at these facilities are not required to provide asset information if their income "
    "is below 200% of the federal poverty limit."
)


WAIVER, BAND, CONTESTED = "clinic waiver", "income band", "contested"


def asset_clause(quote, value, document, state=None):
    """Which clause of asset_test_problem drops an asset_test field: WAIVER (false read from an
    NHSC clinic waiver), BAND (true against the policy's own income-band exemption) or None."""
    from waive.atlas.verify import (
        ASSET_CLINIC_WAIVER_REASON,
        ASSET_INCOME_BAND_REASON,
        asset_test_problem,
    )

    reason = asset_test_problem(quote, value, document, state)
    return {None: None, ASSET_CLINIC_WAIVER_REASON: WAIVER, ASSET_INCOME_BAND_REASON: BAND}[reason]


def test_asset_test_reasons_fit_the_notes_and_never_hold():
    from waive.atlas.verify import (
        ASSET_CLINIC_WAIVER_REASON,
        ASSET_INCOME_BAND_REASON,
        HOLDING_REASONS,
    )
    from waive.cli import NOTES_CHARS

    assert ASSET_CLINIC_WAIVER_REASON == (
        "quote is the asset waiver of the NHSC clinics' sliding fee, not the hospital's policy"
    )
    assert ASSET_INCOME_BAND_REASON == (
        "the policy leaves assets out for some incomes; a yes-or-no asset test misstates it"
    )
    for reason in (ASSET_CLINIC_WAIVER_REASON, ASSET_INCOME_BAND_REASON):
        assert len(f"eligibility.asset_test: {reason}") <= NOTES_CHARS
        # asset_test is not an income rule: the field goes, the sheet stays.
        assert reason not in HOLDING_REASONS


# --- clause A: an NHSC clinic waiver read as the hospital's "no asset test" -----------------------


def test_asset_test_from_thedacares_nhsc_waiver_is_dropped():  # 521326, flagged
    assert asset_clause(THEDACARE_QUOTE, False, THEDACARE_APPENDIX_B, "WI") == WAIVER


def test_asset_waiver_for_clinics_only_reads_sihs_nhsc_footnote():  # 140011 Herrin Hospital
    from waive.atlas.verify import asset_waiver_for_clinics_only

    assert asset_waiver_for_clinics_only(SIH_QUOTE, False)


def test_asset_waiver_for_clinics_only_keeps_a_quote_cut_before_nhsc():
    # The quote is read alone, never widened into its sentence in the document: no stored sheet
    # quotes a cut-off waiver, and widening dropped hospital-wide sentences followed by an NHSC
    # one (edge A02).
    quote = "Asset testing is not required for financial assistance"
    assert asset_clause(quote, False, THEDACARE_APPENDIX_B) is None


def test_asset_waiver_for_clinics_only_does_not_read_nhsc_elsewhere_in_the_document():
    document = "Assets are not considered. " + THEDACARE_APPENDIX_B
    assert asset_clause("Assets are not considered.", False, document) is None


def test_asset_waiver_for_clinics_only_keeps_a_joined_quote_with_a_hospital_wide_span():
    quote = "Asset testing is not required for financial assistance || Patients will not be denied"
    assert asset_clause(quote, False, THEDACARE_APPENDIX_B) is None


def test_asset_waiver_for_clinics_only_drops_a_joined_quote_whose_waivers_all_name_the_sites():
    from waive.atlas.verify import asset_waiver_for_clinics_only

    quote = THEDACARE_QUOTE + " || Assets are not considered for the NHSC program."
    assert asset_waiver_for_clinics_only(quote, False)


def test_asset_waiver_for_clinics_only_keeps_a_waiver_naming_the_hospital():
    from waive.atlas.verify import asset_waiver_for_clinics_only

    quote = "Asset testing is not required for NHSC sites, which include Grand County Hospital."
    assert not asset_waiver_for_clinics_only(quote, False)


@pytest.mark.parametrize(
    "quote",
    [
        "Assets are not considered in the means-test.",  # 050139
        "There is no asset test used for this determination, and the size of the outstanding "
        "medical debt will not be considered in the determination.",  # 231310 Scheurer
        "Monetary assets are not considered in determining eligibility for Charity Care or "
        "Discount Payment. Eligibility is based solely on family income and family size under "
        "current FPL guidelines.",  # 050738
        "Legacy Health does not consider assets to reduce the charity care discount.",  # 380007
        "Patients assets are not considered when reviewing eligibility for financial "
        "assistance.",  # 330014
        "Assets and employment status are not considered in qualifying for this program.",  # 360131
    ],
)
def test_asset_waiver_for_clinics_only_keeps_a_hospital_wide_no_asset_test(quote):
    from waive.atlas.verify import asset_waiver_for_clinics_only

    assert asset_waiver_for_clinics_only(quote, False) is False
    assert asset_clause(quote, False, quote) is None


def test_asset_waiver_for_clinics_only_never_touches_true():
    from waive.atlas.verify import asset_waiver_for_clinics_only

    assert asset_waiver_for_clinics_only(SIH_QUOTE, True) is False


# --- clause B: true against the policy's own income-band exemption --------------------------------


def test_asset_test_against_providences_300_percent_band_is_dropped():  # 500077, flagged
    assert asset_clause(PROVIDENCE_QUOTE, True, PROVIDENCE_WA, "WA") == BAND


def test_assets_left_out_for_an_income_band_reads_a_quoted_band():  # 521344, 390173
    from waive.atlas.verify import assets_left_out_for_an_income_band

    assert assets_left_out_for_an_income_band(GUNDERSEN_QUOTE, True, GUNDERSEN_QUOTE, "WI")
    assert assets_left_out_for_an_income_band(IRMC_QUOTE, True, IRMC_QUOTE, "PA")


def test_assets_left_out_above_a_band_are_left_for_the_owner():  # 330279, New York's 150% rule
    # Band-first sentences and above-type comparators never fire: 330279 (held) and 330141 go to
    # the owner.
    from waive.atlas.verify import assets_left_out_for_an_income_band

    assert not assets_left_out_for_an_income_band(CATHOLIC_QUOTE, True, CATHOLIC_QUOTE, "NY")


def test_asset_test_keeps_catholic_health_long_islands_partial_exemption():  # 330141, published
    # A liquid-only exemption above 150% FPL: under the 7.9 principle a partial exemption means
    # assets ARE tested, so true is not a misreading.
    assert asset_clause(CATHOLIC_LI_QUOTE, True, CATHOLIC_LI, "NY") is None


def test_assets_left_out_for_an_income_band_reads_tidalhealths_band():
    from waive.atlas.verify import assets_left_out_for_an_income_band

    assert assets_left_out_for_an_income_band("Assets will be reviewed.", True, TIDAL, "MD")


def test_asset_test_keeps_the_same_quote_without_the_band():  # 270014 Providence Montana
    assert asset_clause(PROVIDENCE_QUOTE, True, PROVIDENCE_MT, "MT") is None


def test_assets_left_out_for_an_income_band_never_touches_false():
    from waive.atlas.verify import assets_left_out_for_an_income_band

    assert assets_left_out_for_an_income_band(CATHOLIC_QUOTE, False, PROVIDENCE_WA, "WA") is False


def test_assets_left_out_for_an_income_band_skips_another_states_addendum():
    document = (
        "Washington addendum. Assets will not be considered for households under 300% of the "
        "federal poverty level."
    )
    assert asset_clause("Assets will be reviewed.", True, document, "OR") is None
    # For WA the scope-heading guard skips it too: "addendum" names the sentence before.
    assert asset_clause("Assets will be reviewed.", True, document, "WA") is None
    # The other-state guard alone, the state named in the sentence after.
    document = (
        "Assets will not be considered for households under 300% of the federal poverty level. "
        "These terms cover Washington."
    )
    assert asset_clause("Assets will be reviewed.", True, document, "OR") is None
    assert asset_clause("Assets will be reviewed.", True, document, "WA") == BAND


@pytest.mark.parametrize(
    "document",
    [
        BELLIN,  # NHSC service areas
        ADVENT,  # rural facilities and clinics, named in the sentence before
        ASPIRUS,  # "at these facilities", NHSC participation
    ],
)
def test_assets_left_out_for_an_income_band_skips_a_clinic_band(document):
    from waive.atlas.verify import assets_left_out_for_an_income_band

    quote = "Certain assets will be considered."
    assert assets_left_out_for_an_income_band(quote, True, document) is False


@pytest.mark.parametrize(
    "document",
    [
        # fap-47a625b08e1929af: an asset limit written in FPL units, not an income band.
        "Free Care: a 100% waiver ... with annualized family incomes at or below 200% of the "
        "Federal Poverty Level, provided, however, that patients who satisfy the FPL threshold but "
        "have family assets in excess of 600% of the FPL do not qualify for full free care.",
        # fap-b1189a4600c9f82d (Touro): an asset condition.
        "Full Free Care: the full amount ... for any uninsured or underinsured patient, or patient "
        "guarantor, whose gross family income is at or below 250% of the current federal poverty "
        "level and assets are not available to pay.",
        # fap-e06f13c6f4405bd3 (431313): assets count at every income.
        "Patient\u2019s assets will be taken into account for eligibility even if his or her "
        "income/family income is at or below 400% of the Federal Poverty Guidelines.",
        # fap-1a5960c80b07ceb1: presumptive criteria, the patient has no assets.
        "Your household income is at or below 150% of the FPG and you do not have assets.",
        # fap-111a492d2aab30fc (220035): a hardship declaration.
        "The patient family must be less than 201% of the FPG, the patient must issue a "
        "declaration that they are unable to pay the balances, including use of assets.",
        # fap-bb5e6209bfd8721e (110031): an asset limit in billed charges.
        "Patients may be eligible for additional charitable allowances based upon household "
        "income and in certain situations, if qualifying assets do not exceed an amount equal to "
        "200% of his or her billed charges for services rendered.",
        # A run-on page: "assets not considered" far from any income band.
        "assets not considered when you apply " + "x " * 80 + "patients at or below 300% FPL",
    ],
)
def test_assets_left_out_for_an_income_band_needs_an_income_band_exemption(document):
    from waive.atlas.verify import assets_left_out_for_an_income_band

    quote = "Certain assets will be considered."
    assert assets_left_out_for_an_income_band(quote, True, document) is False


def test_asset_test_leaves_a_medicare_only_asset_test_to_the_owner():
    # AdventHealth's Medicare-only asset test is a population, not an income band; the 7.9 rule
    # (_ASSET_PARTIAL "may also be applied") accepts it as true on purpose.
    assert asset_clause(ADVENT_QUOTE, True, ADVENT, "FL") is None


# --- edge wordings: the first skeptic's 61 (synthetic) ----------------------------------------------

ASSET_GENERAL = (
    "Assets, including checking and savings accounts, are considered when determining eligibility "
    "for financial assistance."
)
# (id, value, quote, document, sheet state, expected)
# fmt: off
ASSET_EDGES = [
    ('A01', False, 'Asset testing is not required for financial assistance for NHSC facilities.', 'Appendix B. 4. NHSC certified Clinics: "Asset testing is not required for financial assistance for NHSC facilities. Patients will not be denied based on ability to qualify for Medicaid"', 'OR', WAIVER),  # ThedaCare baseline
    ('A02', False, 'Assets are not considered when determining eligibility for financial assistance.', 'Eligibility is based on household income and family size. Assets are not considered when determining eligibility for financial assistance. Patients of our National Health Service Corps (NHSC) approved clinics receive the same sliding fee discount.', 'OR', None),  # hospital-wide sentence, NHSC clinics named in the NEXT sentence
    ('A03', False, 'does not consider assets when determining eligibility for financial assistance', 'As an approved National Health Service Corps site, Grand County Hospital does not consider assets when determining eligibility for financial assistance for any service it provides.', 'OR', None),  # hospital-wide sentence, the CAH itself is an NHSC site
    ('A04', False, 'Assets are not considered by Memorial Hospital or its NHSC-approved clinics', 'Assets are not considered by Memorial Hospital or its NHSC-approved clinics when determining eligibility for financial assistance.', 'OR', None),  # hospital and its NHSC clinics alike
    ('A05', False, 'Assets are not considered for hospital services. || Asset testing is not required at NHSC sites.', 'Assets are not considered for hospital services. The Corps program is separate. Asset testing is not required at NHSC sites.', 'OR', None),  # joined quote: hospital span + NHSC span
    ('A06', False, 'Asset testing is not required for financial assistance', '4. NHSC certified Clinics: Asset testing is not required for financial assistance for NHSC facilities.', 'OR', WAIVER),  # quote cut before 'for NHSC facilities'
    ('A07', False, 'Assets are not considered in determining eligibility', 'Assets are not considered in determining eligibility (see Appendix B for the National Health Service Corps sliding fee program).', 'OR', None),  # hospital statement with a parenthetical pointer to the NHSC appendix
    ('A08', False, 'assets are not considered for patients seen at MSLRP clinic sites', 'For Michigan State Loan Repayment Program (MSLRP) clinics, assets are not considered for patients seen at MSLRP clinic sites.', 'OR', WAIVER),  # MSLRP clinic waiver
    ('A09', False, 'assets are not considered', 'FINANCIAL ASSISTANCE APPLICATION\nHousehold income\nassets are not considered\nMonthly expenses\nRent\nUtilities\nClinic locations\nFamily Medicine North (NHSC site)\nFamily Medicine South', 'OR', None),  # hospital-wide in a form with no punctuation, NHSC far down the same ru
    ('B01', True, "A patient's income, certain assets, and expenses will be used in assessing the patient's individual financial situation.", "A patient's income, certain assets, and expenses will be used in assessing the patient's individual financial situation. Also, assets will not be considered for households under 300% of the federal poverty level, except for Medicare patients who do not also have Medicaid insurance.", 'OR', BAND),  # Providence baseline
    ('B02', True, ASSET_GENERAL, ASSET_GENERAL + ' For patients with household income at or below 400% of the FPL, retirement assets and the primary residence will not be considered.', 'OR', None),  # partial category exemption (retirement, residence) with a band
    ('B03', True, ASSET_GENERAL, ASSET_GENERAL + ' The first $10,000 of assets will not be counted for households under 250% of the federal poverty level.', 'OR', None),  # dollar floor with a band
    ('B04', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets up to $25,000 will not be considered for patients with income at or below 300% of the FPL.', 'OR', None),  # dollar floor, assets-first wording
    ('B05', True, ASSET_GENERAL, ASSET_GENERAL + ' Proof of assets is not required at the time of application, but patients with income above 200% of the FPL must provide bank statements before approval.', 'OR', None),  # documentation timing only
    ('B06', True, ASSET_GENERAL, ASSET_GENERAL + ' Patients presumed eligible because their income is below 100% of the FPL, as estimated by a third-party scoring tool, will not be required to provide asset documentation.', 'OR', None),  # presumptive path
    ('B07', True, ASSET_GENERAL, ASSET_GENERAL + ' For facilities located in Washington, assets will not be considered for households under 300% of the federal poverty level.', 'OR', None),  # multi-state system policy, another state's addendum
    ('B08', True, ASSET_GENERAL, ASSET_GENERAL + ' Patients with income below 138% of the FPL may qualify for Medicaid, for which assets will not be counted.', 'OR', None),  # Medicaid aside
    ('B09', True, ASSET_GENERAL, ASSET_GENERAL + ' Liquid assets will not be counted for patients with income below 200% of the FPL, provided total household assets do not exceed $100,000.', 'OR', None),  # liquid assets exempt but an overall cap remains
    ('B10', True, ASSET_GENERAL, ASSET_GENERAL + ' Applicants with income at or below 150% of the FPL are not required to submit asset verification but must list all assets on the application.', 'OR', None),  # verification waived, attestation kept
    ('B11', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients with income above 400% of the FPL who apply for catastrophic assistance.', 'OR', None),  # exemption above a band the sheet never reaches
    ('B12', True, ASSET_GENERAL, ASSET_GENERAL + ' Asset information will not be requested again at renewal, and patients with income below 200% of the FPL are renewed automatically.', 'OR', None),  # renewal procedure
    ('B13', True, ASSET_GENERAL, ASSET_GENERAL + ' Uninsured patients with income above 400% of the FPL receive a 40% self-pay discount, and no asset test is required.', 'OR', None),  # uninsured self-pay discount has no asset test
    ('B14', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for applicants with income below 200% of the FPL who are enrolled in SNAP or WIC.', 'OR', CONTESTED),  # SNAP/WIC presumptive
    ('B15', True, ASSET_GENERAL, ASSET_GENERAL + ' Under the Hospital Care Assurance Program (HCAP), assets are not considered for patients with income at or below 100% of the federal poverty level.', 'OR', CONTESTED),  # Ohio HCAP band
    ('B16', True, ASSET_GENERAL, ASSET_GENERAL + ' There is no asset test for Health Safety Net eligibility for residents with income up to 300% of the FPL.', 'OR', CONTESTED),  # MA Health Safety Net
    ('B17', True, ASSET_GENERAL, ASSET_GENERAL + ' Patients with income between 201% and 400% of the FPL and assets below the equivalent of 600% of the FPL receive a sliding discount.', 'OR', None),  # asset limit in FPL units (must not fire)
    ('B18', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets shall not be considered in determining assistance for patients at or below 200% of the federal poverty guidelines.', 'OR', BAND),  # hospital-wide band without scope words (should fire)
    ('B19', True, ASSET_GENERAL, ASSET_GENERAL + ' Our community health centers use a sliding fee scale. Eligibility for sliding fee discounts for patients at or below 200% of the federal poverty guidelines shall not require asset verification. Health center patients must reapply annually.', 'OR', None),  # AdventHealth-type clinic band, neighbours without the clinic words
    ('B20', True, ASSET_GENERAL, ASSET_GENERAL + ' Patients with income at or below 133% of the FPL who are pending Medicaid will not be asked to provide asset information until Medicaid is decided.', 'OR', None),  # exemption for presumptive Medicaid-pending, comma joined
    ('B21', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients at or below 200% of the FPL, except that assets exceeding $250,000 will be reviewed.', 'OR', CONTESTED),  # 'except' clause keeps an asset test inside the band
    ('R01', False, 'Asset testing is not required for financial assistance for NHSC sites, which include Grand County Hospital and its clinics.', 'Asset testing is not required for financial assistance for NHSC sites, which include Grand County Hospital and its clinics.', 'WA', None),  # CAH that is an NHSC site, named
    ('R02', False, 'Assets are not considered for the NHSC program or for any other financial assistance under this policy.', 'Assets are not considered for the NHSC program or for any other financial assistance under this policy.', 'WA', None),  # NHSC program and the FAP alike
    ('R03', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients with income below 200% of the FPL who are Medicare beneficiaries.', 'WA', None),  # Medicare-only exemption after the band
    ('R04', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for applicants with income below 200% of the FPL for services at Memorial Family Clinic.', 'WA', None),  # named clinic, no scope words
    ('R05', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients at or below 200% of the FPL who receive care at the Tacoma campus.', 'WA', None),  # one campus of a system policy
    ('R06', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients at or below 200% of the FPL who are enrolled in SNAP or WIC.', 'WA', None),  # SNAP/WIC enrolment
    ('R07', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for households under 300% of the FPL; above 300%, the first $5,000 of assets is excluded.', 'WA', BAND),  # band then a different asset rule after a semicolon (should fire)
    ('R08', True, ASSET_GENERAL, ASSET_GENERAL + ' Proof of assets does not apply to applicants at or below 200% of the FPL; all other applicants with assets over $10,000 do not qualify.', 'PA', BAND),  # IRMC-like with the asset limit after a semicolon (should fire)
    ('R09', True, ASSET_GENERAL, ASSET_GENERAL + ' As required by Washington law, assets will not be considered for households under 300% of the federal poverty level.', 'WA', BAND),  # same-state law reference (should fire)
    ('R10', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be used to set a deposit for patients with income below 200% of the FPL.', 'WA', None),  # assets not considered for a deposit only
    ('R11', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets are not required to be listed on the application for patients at or below 200% of the FPL; Memorial will verify assets through a credit report.', 'WA', None),  # assets not required to be listed, but verified by credit report
    ('R12', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients with income below 250% of the FPL for dates of service before January 1, 2025.', 'WA', None),  # time-limited (until a date)
    ('R13', True, ASSET_GENERAL, ASSET_GENERAL + ' No asset test applies to interest-free payment plans for patients with income up to 400% of the FPL.', 'WA', None),  # no asset test for a payment plan
    ('R14', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets are not counted for children with family income up to 300% of the FPL.', 'WA', None),  # assets not counted for children's coverage
    ('R15', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for emergency services to patients with income at or below 200% of the FPL.', 'WA', None),  # emergency services only
    ('T01', True, ASSET_GENERAL, ASSET_GENERAL + ' Sliding Fee Discount Program: assets are not considered for patients with income at or below 200% of the FPL.', 'WA', None),  # exemption in a 'Definitions' entry for a separate program
    ('T02', True, ASSET_GENERAL, ASSET_GENERAL + '\n\nRURAL HEALTH CLINIC SLIDING FEE\n\nAssets are not considered for patients at or below 200% of the FPL.', 'WA', None),  # heading then exemption (heading names the clinic)
    ('T03', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients with household income at or below 250% of the federal poverty guidelines.', 'WA', BAND),  # table row 'Assets not considered' under a hospital band (should fire)
    ('T04', True, ASSET_GENERAL, ASSET_GENERAL + ' Revision history: 2023 - assets will not be considered for households under 300% of the FPL (removed 2025).', 'WA', None),  # prior-year policy text quoted in a revision history
    ('T05', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients with income below 200% of the FPL and no other insurance.', 'WA', None),  # exemption for patients with income below 200% FPL 'and no other insura
    ('T06', False, 'assets are not considered for patients seen at MSLRP clinic sites', 'For Michigan State Loan Repayment Program (MSLRP) clinics, assets are not considered for patients seen at MSLRP clinic sites.', 'MI', WAIVER),  # MSLRP clinic waiver
    ('T07', False, 'Asset testing is not required for financial assistance for NHSC facilities and the hospital.', 'Asset testing is not required for financial assistance for NHSC facilities and the hospital.', 'WI', None),  # NHSC waiver followed by 'and the hospital'
    ('T08', True, ASSET_GENERAL, 'State law summary. Under this law, assets will not be considered for patients whose income is less than 150% of the FPL.', 'WA', None),  # exemption 'for patients whose income is less than 150% of FPL' in a st
    ('T09', True, ASSET_GENERAL, ASSET_GENERAL + ' For professional fees billed by Memorial Physician Group, assets will not be considered for patients at or below 200% of the FPL.', 'WA', None),  # separate page for the physician group
    ('T10', True, ASSET_GENERAL, ASSET_GENERAL + ' Proof of assets does not apply to applicants at or below 200% of the FPL; all other applicants with assets over $10,000 do not qualify.', 'PA', BAND),  # IRMC-like with semicolon (should fire)
    ('U01', True, ASSET_GENERAL, ASSET_GENERAL + ' Clinics will not perform asset testing on patients with incomes at or below 200% of the FPL.', 'WA', None),  # 'Clinics will not perform asset testing'
    ('U02', True, ASSET_GENERAL, 'PHYSICIAN GROUP SLIDING FEE. This section applies to professional fees. It is reviewed yearly. Assets will not be considered for patients at or below 200% of the FPL.', 'WA', None),  # heading two sentences up names the physician group
    ('U03', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets will not be considered for patients at or below 200% of the FPL, except at hospitals outside the Pacific region.', 'WA', None),  # 'except' tail that restricts the exemption to one site
    ('U04', True, ASSET_GENERAL, ASSET_GENERAL + ' Also, assets will not be considered for households under 300% of the federal poverty level, except for Medicare patients who do not also have Medicaid insurance, as required by CMS for Medicare cost reporting.', 'WA', BAND),  # Providence verbatim (should fire)
    ('U05', True, ASSET_GENERAL, ASSET_GENERAL + ' Assets shall not be considered in determining assistance for patients at or below 200% of the Federal Poverty Guidelines.', 'WA', BAND),  # BronxCare verbatim (should fire)
    ('U06', True, ASSET_GENERAL, ASSET_GENERAL + ' TidalHealth will not perform asset testing on patients with based incomes at or below 200% Federal poverty levels when determining eligibility for sliding fee schedule.', 'WA', BAND),  # TidalHealth verbatim (should fire)
]
# fmt: on
ASSET_EDGE = {case[0]: case for case in ASSET_EDGES}
# The 40 correct fields the first draft of the rule dropped (9 under A, 31 under B). U02 (a
# heading three sentences above the band) is still dropped: scope set further away than one
# sentence is not mechanically reachable; it costs a lost asset warning, never a wrong value.
ASSET_FALSE_REJECTIONS = (
    "A02 A03 A04 A05 A07 A09 R01 R02 T07 "
    "B02 B03 B04 B05 B06 B07 B08 B09 B10 B11 B12 B13 B19 R03 R04 R05 R06 R10 R11 R12 R13 R14 R15 "
    "T01 T04 T05 T08 T09 U01 U02 U03"
).split()
ASSET_KNOWN_FALSE_REJECTION = {"U02"}
# Missed by design: a quote cut before "for NHSC facilities" (A06) and a same-state law lead-in
# ("As required by Washington law, ...", R09).
ASSET_BY_DESIGN_MISSES = {"A06", "R09"}


def asset_edge(cid):
    _, value, quote, document, state, _ = ASSET_EDGE[cid]
    return asset_clause(quote, value, document, state)


def test_asset_edge_counts():
    assert len(ASSET_EDGES) == 61
    assert len(ASSET_FALSE_REJECTIONS) == 40
    assert all(ASSET_EDGE[cid][5] is None for cid in ASSET_FALSE_REJECTIONS)


@pytest.mark.parametrize(
    "cid",
    [
        pytest.param(
            cid,
            marks=pytest.mark.xfail(strict=True, reason="heading beyond one sentence (residual)"),
        )
        if cid in ASSET_KNOWN_FALSE_REJECTION
        else cid
        for cid in ASSET_FALSE_REJECTIONS
    ],
)
def test_asset_edge_once_wrongly_dropped_is_kept(cid):
    assert asset_edge(cid) is None


@pytest.mark.parametrize(
    "cid", [c[0] for c in ASSET_EDGES if c[5] is None and c[0] not in ASSET_FALSE_REJECTIONS]
)
def test_asset_edge_other_correct_wording_kept(cid):  # B17, B20, T02
    assert asset_edge(cid) is None


@pytest.mark.parametrize(
    "cid",
    [c[0] for c in ASSET_EDGES if c[5] in (WAIVER, BAND) and c[0] not in ASSET_BY_DESIGN_MISSES],
)
def test_asset_edge_wording_still_dropped(cid):
    assert asset_edge(cid) == ASSET_EDGE[cid][5]


@pytest.mark.parametrize("cid", sorted(ASSET_BY_DESIGN_MISSES))
def test_asset_edge_wording_missed_by_design(cid):
    assert asset_edge(cid) is None


@pytest.mark.parametrize("cid", [c[0] for c in ASSET_EDGES if c[5] == CONTESTED])
def test_asset_edge_contested_wording_left_for_the_owner(cid):  # SNAP/WIC, HCAP, MA HSN, except
    assert asset_edge(cid) is None


# --- edge wordings: the second skeptic's (synthetic), after its narrowing and the heading guard ----

# (id, value, quote, document, sheet state, what the skeptic expected)
# fmt: off
ASSET_SECOND_EDGES = [
    ('N01', False, 'Assets are not considered in determining eligibility under this policy. Asset testing is also not required for financial assistance for NHSC facilities.', 'Eligibility. Assets are not considered in determining eligibility under this policy. Asset testing is also not required for financial assistance for NHSC facilities.', 'WI', None),  # one span: hospital-wide sentence, then the NHSC sentence
    ('N02', False, 'Asset testing is not required for financial assistance for NHSC facilities. || Eligibility is determined by household income and family size only.', 'Eligibility is determined by household income and family size only. Appendix B. Asset testing is not required for financial assistance for NHSC facilities.', 'WI', None),  # joined quote: NHSC waiver || income-only span (no _ASSET_NEGATED words)
    ('N03', False, 'Assets are not considered in determining eligibility for financial assistance, in keeping with the sliding fee requirements for NHSC sites.', 'Assets are not considered in determining eligibility for financial assistance, in keeping with the sliding fee requirements for NHSC sites.', 'MN', None),  # hospital-wide sentence ending in an NHSC compliance reference
    ('N04', False, 'For NHSC sites, asset testing is not required.', 'Clinic sliding fee. For NHSC sites, asset testing is not required.', 'WI', WAIVER),  # program-first clinic waiver (positive control)
    ('N05', False, 'Assets are not required for NHSC sites: Memorial Hospital Family Clinic, Lakeside Clinic.', 'Assets are not required for NHSC sites: Memorial Hospital Family Clinic, Lakeside Clinic.', 'IL', WAIVER),  # clinic waiver whose site list names a 'Hospital' clinic
    ('N06', True, ASSET_GENERAL, ASSET_GENERAL + ' Physician Practice Sliding Fee Program: o Assets will not be considered for patients at or below 200% of the FPL.', 'WA', None),  # bullet under a program heading in the same sentence
    ('N07', True, ASSET_GENERAL, ASSET_GENERAL + ' Professional fees - assets will not be considered for patients at or below 200% of the FPL.', 'WA', None),  # dash-labelled row: professional fees only
    ('N08', True, ASSET_GENERAL, ASSET_GENERAL + ' The following applies to the Community Health Center only: 1. Assets will not be considered for patients at or below 200% of the FPL.', 'WA', None),  # numbered item under 'Community Health Center only:'
    ('N09', True, ASSET_GENERAL, ASSET_GENERAL + ' Medicaid pending accounts - assets will not be considered for patients at or below 138% of the FPL.', 'WA', None),  # dash-labelled row: Medicaid-pending accounts
    ('N10', True, ASSET_GENERAL, ASSET_GENERAL + ' Exhibit C: Providence Centralia Hospital. Assets will not be considered for households under 300% of the federal poverty level.', 'WA', None),  # sibling hospital's exhibit heading one sentence up (same state)
    ('V02a', False, 'Asset testing is not required for financial assistance for NHSC facilities. || The Medical Center does not perform an asset test for any applicant.', 'The Medical Center does not perform an asset test for any applicant. Appendix B. Asset testing is not required for financial assistance for NHSC facilities.', 'WI', None),  # N02 with span 2 'does not perform an asset test'
    ('V02b', False, 'Asset testing is not required for financial assistance for NHSC facilities. || We do not ask about savings or property.', 'We do not ask about savings or property. Appendix B. Asset testing is not required for financial assistance for NHSC facilities.', 'WI', None),  # N02 with span 2 'We do not ask about savings or property'
]
# fmt: on
# Missed by design: a program-first waiver ("For NHSC sites, asset testing is not required"), as
# the waiver sentence needs the program after its negation (N04), and a site list naming a
# "Hospital" clinic (N05). No stored document words a waiver either way.
ASSET_SECOND_BY_DESIGN_MISSES = {"N04", "N05"}


@pytest.mark.parametrize(
    "case",
    [c for c in ASSET_SECOND_EDGES if c[0] not in ASSET_SECOND_BY_DESIGN_MISSES],
    ids=lambda case: case[0],
)
def test_asset_second_edge_correct_wording_kept(case):
    cid, value, quote, document, state, expected = case
    assert expected is None
    assert asset_clause(quote, value, document, state) is None


@pytest.mark.parametrize(
    "case",
    [c for c in ASSET_SECOND_EDGES if c[0] in ASSET_SECOND_BY_DESIGN_MISSES],
    ids=lambda case: case[0],
)
def test_asset_second_edge_wording_missed_by_design(case):
    cid, value, quote, document, state, expected = case
    assert expected == WAIVER
    assert asset_clause(quote, value, document, state) is None


@pytest.mark.parametrize(
    "heading",
    [
        "Exhibit C: Providence Centralia Hospital.",
        "Addendum for the Centralia campus.",
        "See Appendix D.",
        "Attachment 2.",
        "This exhibit applies to Swedish Edmonds only.",
        "The following applies only to the physician group.",
        "These rules apply to professional fees.",
    ],
)
def test_assets_left_out_for_an_income_band_skips_a_band_under_a_scope_heading(heading):
    band = " Assets will not be considered for households under 300% of the federal poverty level."
    assert asset_clause(ASSET_GENERAL, True, ASSET_GENERAL + " " + heading + band, "WA") is None
    # The guard reads the sentence before only, and "only" alone is no heading.
    assert (
        asset_clause(ASSET_GENERAL, True, heading + " It is reviewed yearly." + band, "WA") == BAND
    )
    assert asset_clause(ASSET_GENERAL, True, "Only one form is needed." + band, "WA") == BAND


# The review of 7.20.2 (synthetic wordings, verbatim): correct fields the reference still dropped.
# A hospital named in another sentence of the waiver quote (K01); the NHSC sites joined to the
# hospital's own by and/or/including (K06-K08); a band under a heading that a bullet split off into
# the sentence before (K16, K21, K22, K34).
# (id, value, quote, document, sheet state)
# fmt: off
ASSET_REVIEW_KEPT = [
    ('K01', False, 'Grand County Hospital is a National Health Service Corps site. Asset testing is not required for financial assistance at NHSC sites.', 'Grand County Hospital is a National Health Service Corps site. Asset testing is not required for financial assistance at NHSC sites.', 'CO'),  # hospital is itself an NHSC site, named in the quote's other sentence
    ('K06', False, 'Asset testing is not required for any patient including those seen at NHSC sites.', 'Asset testing is not required for any patient including those seen at NHSC sites.', 'WI'),  # hospital-wide, NHSC sites named as included (no comma)
    ('K07', False, 'Assets are not considered for financial assistance at all of our locations and at NHSC sites.', 'Assets are not considered for financial assistance at all of our locations and at NHSC sites.', 'WI'),  # hospital-wide, all locations and NHSC sites
    ('K08', False, 'Assets are not considered for financial assistance at the main campus or for NHSC sites.', 'Assets are not considered for financial assistance at the main campus or for NHSC sites.', 'WI'),  # hospital-wide, main campus or NHSC sites
    ('K16', True, ASSET_GENERAL, ASSET_GENERAL + ' Medicaid Pending Accounts: \u2022 Assets will not be considered for patients at or below 138% of the FPL.', 'WA'),  # Medicaid-pending exemption, heading then a bullet
    ('K21', True, ASSET_GENERAL, ASSET_GENERAL + ' Physician Practice Sliding Fee Program: \u2022 Assets will not be considered for patients at or below 200% of the FPL.', 'WA'),  # program heading then a bullet: \u2022
    ('K22', True, ASSET_GENERAL, ASSET_GENERAL + ' Physician Practice Sliding Fee Program: \u25aa Assets will not be considered for patients at or below 200% of the FPL.', 'WA'),  # program heading then a bullet: \u25aa
    ('K34', True, ASSET_GENERAL, ASSET_GENERAL + ' Emergency Department Visits: \u2022 Assets will not be considered for patients at or below 200% of the FPL.', 'WA'),  # emergency department heading then a bullet
]
# The controls: a clinic waiver over a bullet list, and a hospital-wide band as a bullet.
ASSET_REVIEW_DROPPED = [
    ('K10', False, 'Asset testing is not required for financial assistance at NHSC sites \u2022 Family Clinic North \u2022 Family Clinic South', 'Asset testing is not required for financial assistance at NHSC sites \u2022 Family Clinic North \u2022 Family Clinic South', 'WI', WAIVER),  # true clinic waiver with bullets (control: should drop)
    ('K26', True, ASSET_GENERAL, ASSET_GENERAL + ' \u2022 Assets will not be considered for households under 300% of the federal poverty level.', 'WA', BAND),  # hospital-wide band as a \u2022 bullet (control: should drop)
]
# fmt: on


@pytest.mark.parametrize("case", ASSET_REVIEW_KEPT, ids=lambda case: case[0])
def test_asset_review_correct_wording_kept(case):
    cid, value, quote, document, state = case
    assert asset_clause(quote, value, document, state) is None


@pytest.mark.parametrize("case", ASSET_REVIEW_DROPPED, ids=lambda case: case[0])
def test_asset_review_control_still_dropped(case):
    cid, value, quote, document, state, expected = case
    assert asset_clause(quote, value, document, state) == expected


@pytest.mark.parametrize(
    ("heading", "percent"),
    [("Physician Practice Sliding Fee Program:", 200), ("Medicaid Pending Accounts:", 138)],
)
def test_asset_band_quoted_without_its_heading_is_kept(heading, percent):
    # K21 and K16 quoted from the band on (final review of 7.20, I1): the quote alone has no
    # sentence before the band, so only the cited document shows the heading it sits under.
    quote = (
        f"Assets will not be considered for patients at or below {percent}% of the FPL. "
        "Assets are considered for all other services."
    )
    document = f"{ASSET_GENERAL} {heading} \u2022 {quote}"
    assert asset_clause(quote, True, document, "WA") is None
    sheet = with_bool("eligibility.asset_test", True, quote)
    assert verify_sheet(sheet, {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document}).ok


@pytest.mark.xfail(strict=True, reason="an NHSC-site hospital the waiver does not name (residual)")
def test_asset_waiver_for_clinics_only_keeps_an_unnamed_nhsc_site_hospital():
    # K02, the accepted risk of rule.md ("risks (revised)"): a critical access hospital that is
    # itself an NHSC site, quoted as "... not required ... for NHSC sites" without naming the
    # hospital, still loses a possibly correct false. That costs a field, never a wrong value.
    quote = "As an approved NHSC site, asset testing is not required for financial assistance at NHSC sites."
    assert asset_clause(quote, False, quote, "CO") is None


# --- every sheet the diagnosis hit (latest versions), from the stored atlas ------------------------

# billing-d9d2531eac55d004, Adena Pike (361334): the same waiver, in its NHSC section.
ADENA_NHSC = (
    "5. Financial Application will be marked as NHSC and separate approval letter "
    "will be awarded. 6. Patients may attest to income, but must supply to proof of "
    'income to be awarded adjustment. NHSC certified Clinics: "Asset testing is not '
    "required for financial assistance for NHSC facilities. Patients will not be "
    "denied based on ability to qualify for or participation in government programs "
    'such as Medicaid"'
)
# 140011 Herrin Hospital: the stored quote, whole.
SIH_STORED_QUOTE = (
    "*Assets are not required for National Health Services Corps (NHSC) Location at "
    "SIH Primary Care Harrisburg, Eldorado Primary Care, HMC Marion Clinic, Logan "
    "Primary Care-West Frankfort, Benton Community Healthcare, Logan Primary "
    "Care-Herrin, Center for Medical Arts, Anna Primary Care, Medical Arts "
    "Clinic-Murphysboro, West Frankfort Family Medicine"
)
# 500002 Providence St. Mary (held): two sentences of the same paragraph.
PROVIDENCE_HELD_QUOTE = (
    "Individual Financial Situation: A patient\u2019s income, certain assets, and "
    "expenses will be used in assessing the \npatient\u2019s individual financial "
    "situation. Additionally, Providence will consider and collect information "
    "related to assets \nas required by the Centers for Medicare and Medicaid "
    "Services (CMS) for Medicare cost reporting, which applies to \nMedicare patients "
    "who do not also have Medicaid insurance."
)
# fap-079f65bd92fff9d1, cited by Iredell (340039): IRMC's application, the band after the list
# marks "4 o".
IREDELL_IRMC_FORM = (
    "\u25aa Payments from personal insurance policies that provide additional income or "
    "payment \nto defray medical related incident costs. \n\u25aa Current Photo ID "
    "(Driver\u2019s license, State issued ID, Work Visa)\n\n4 \no Proof of Assets does not "
    "apply to applicants at or below 200% of the current Federal Poverty \nLevel. \no "
    "Proof of Assets: **(Balance over $10,000/person or $15,000/couple not qualified "
    "for Financial \nAssistance."
)
# 340039's stored quote: the asset limit two marks below the band.
IREDELL_QUOTE = (
    "Proof of Assets: **(Balance over $10,000/person or $15,000/couple not qualified "
    "for Financial Assistance."
)
# fap-4cddbe3bffcdf9ea, cited by Mercy Buffalo (330279): CATHOLIC_LI's paragraph with its U+F0B7
# bullets.
CATHOLIC_HEALTH = (
    "Assets, subject to the exclusions listed below, may be considered for "
    "individuals with income greater than or equal to the federal poverty level to "
    "'upgrade' the amount owed, up to the maximum payment amount, but not to deny "
    "financial assistance. Therefore, Catholic Health will convert available assets "
    "to income for comparison to poverty guidelines, on a dollar for dollar basis; "
    "however, it will exclude from consideration the following assets in considering "
    "whether the patient meets the financial assistance criteria: \uf0b7 Savings accounts "
    "and other liquid assets with balances of less than six months of income \uf0b7 "
    "Assets held in a tax-deferred or comparable retirement savings account \uf0b7 "
    "College savings accounts \uf0b7 All personal property, including but not limited to, "
    "household goods, wedding/engagement rings and medical equipment \uf0b7 Available "
    "business equity below $50,000 \uf0b7 Automobiles used regularly by a patient or "
    "immediate family members \uf0b7 Other assets at Catholic Health\u2019s discretion that is "
    "believed to be in the patient\u2019s best interest to exempt For those individuals "
    "where income is greater than 150% of the FPL, liquid assets will not be "
    "considered when determining eligibility for financial assistance. c. Deposits"
)
ASSET_ATLAS_HITS = {
    # clause A: ThedaCare x7, Adena Pike, SIH Herrin (the quote is read alone)
    **{
        ccn: (THEDACARE_QUOTE, False, THEDACARE_APPENDIX_B, "WI", WAIVER)
        for ccn in "521326 521303 521355 520045 520160 521334 521346".split()
    },
    "361334": (THEDACARE_QUOTE, False, ADENA_NHSC, "OH", WAIVER),
    "140011": (SIH_STORED_QUOTE, False, SIH_STORED_QUOTE, "IL", WAIVER),
    # clause B: Providence WA x2, IRMC, Gundersen Boscobel, Iredell (IRMC's application)
    "500077": (PROVIDENCE_QUOTE, True, PROVIDENCE_WA, "WA", BAND),
    "500002": (PROVIDENCE_HELD_QUOTE, True, PROVIDENCE_WA, "WA", BAND),
    "390173": (IRMC_QUOTE, True, IRMC_QUOTE, "PA", BAND),
    "521344": (GUNDERSEN_QUOTE, True, GUNDERSEN_QUOTE, "WI", BAND),
    "340039": (IREDELL_QUOTE, True, IREDELL_IRMC_FORM, "NC", BAND),
    # not hit: New York Catholic Health, an above-150% liquid-only exemption (the owner's call)
    "330141": (CATHOLIC_LI_QUOTE, True, CATHOLIC_LI, "NY", None),
    "330279": (CATHOLIC_QUOTE, True, CATHOLIC_HEALTH, "NY", None),
}


@pytest.mark.parametrize("ccn", sorted(ASSET_ATLAS_HITS))
def test_asset_test_problem_on_every_sheet_the_diagnosis_hit(ccn):
    quote, value, document, state, expected = ASSET_ATLAS_HITS[ccn]
    assert asset_clause(quote, value, document, state) == expected


def test_verify_sheet_drops_only_thedacares_asset_test():  # 521326
    from waive.atlas.verify import ASSET_CLINIC_WAIVER_REASON

    sheet = with_bool("eligibility.asset_test", False, THEDACARE_QUOTE)
    report = verify_sheet(sheet, {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + THEDACARE_APPENDIX_B})
    assert report.rejected == [("eligibility.asset_test", ASSET_CLINIC_WAIVER_REASON)]
    assert verdict("eligibility.asset_test", False, THEDACARE_QUOTE) == ASSET_CLINIC_WAIVER_REASON


def test_verify_sheet_drops_only_providences_asset_test():  # 500077
    from waive.atlas.verify import ASSET_INCOME_BAND_REASON

    sheet = with_bool("eligibility.asset_test", True, PROVIDENCE_QUOTE)
    report = verify_sheet(sheet, {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + PROVIDENCE_WA})
    assert report.rejected == [("eligibility.asset_test", ASSET_INCOME_BAND_REASON)]
    # Without the band sentence the same field passes: the quote alone says assets are used.
    assert verify_sheet(sheet, {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + PROVIDENCE_MT}).ok


WAUCHULA_TABLE = (
    "Patients with household incomes that exceed two hundred fifty percent (250%) of the current "
    "Federal Poverty Guidelines but are less than four hundred one percent (401%) shall be granted "
    "the below discounts: Uninsured patients with household incomes between two hundred fifty-one "
    "percent (251%) and four hundred percent (400%) of Federal Poverty Guidelines would be granted "
    "a ninety-eight percent (98%) discount on applicable balances. Patients with household incomes "
    "that exceed four hundred one percent (401%) of the Federal Poverty Guidelines shall be granted "
    "the below discounts: For Illinois facilities - Uninsured patients with household incomes "
    "between four hundred one percent (401%) and six hundred percent (600%) of Federal Poverty "
    "Guidelines would be granted an eighty-five percent (85%) discount on applicable balances."
)


def test_a_band_stated_for_another_states_facilities_is_not_the_hospitals():
    from waive.atlas.verify import OTHER_STATE_REASON, bands_under_another_state

    # AdventHealth Wauchula, Florida (101300, review of 7.9): the 400-600% / 85% tier is granted
    # to Illinois facilities only, inside the system-wide policy.
    both = [
        DiscountTier(min_fpl_exclusive=250, max_fpl_inclusive=400, discount_percent=98),
        DiscountTier(min_fpl_exclusive=400, max_fpl_inclusive=600, discount_percent=85),
    ]
    assert bands_under_another_state(WAUCHULA_TABLE, "FL", both)
    assert not bands_under_another_state(WAUCHULA_TABLE, "IL", both)
    assert not bands_under_another_state(WAUCHULA_TABLE, "FL", both[:1])
    # The free-care limit too, and a quote without such a heading never trips.
    illinois_free = (
        "For Illinois facilities, patients at or below 300% of the Federal Poverty Guidelines "
        "receive a 100% reduction."
    )
    assert bands_under_another_state(illinois_free, "FL", Decimal(300))
    assert not bands_under_another_state(illinois_free, "IL", Decimal(300))
    assert not bands_under_another_state(
        "household income at or below 250% of the Federal Poverty Guidelines are eligible for free care",
        "FL",
        Decimal(250),
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + WAUCHULA_TABLE + "\n"}
    sheet = st_example_sheet()  # a Massachusetts hospital
    cited = sheet.eligibility.discount_tiers.model_copy(
        update={"value": both, "quote": WAUCHULA_TABLE}
    )
    sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"discount_tiers": cited})}
    )
    assert ("eligibility.discount_tiers", OTHER_STATE_REASON) in verify_sheet(sheet, docs).rejected


UMMS_FREE_CARE = (
    "Those with income up to 200% of the income eligibility limits established by the Maryland "
    "Department of Health are eligible for free care."
)
# (quote, value, whether the value is a percentage of a benchmark other than the poverty level)
_OTHER_BASIS_CASES = [
    # University of Maryland Medical System (task 7.17): Maryland's Medicaid limits, not the FPL.
    ("200% of the income eligibility limits established by the Maryland Department of Health", 200, True),
    (UMMS_FREE_CARE, 200, True),
    ("Free Care - " + UMMS_FREE_CARE, 200, True),
    ("Reduced Cost Care - Those between 200% and 300% of the income eligibility limits established "
     "by the Maryland Department of Health are eligible for discounts on a sliding scale", 300, True),
    ("Those between 200% and 300% of the income eligibility limits established by the Maryland "
     "Department of Health are eligible for discounts", 200, False),  # the next number comes first
    ("Those with income up to two hundred percent (200%) of the income eligibility limits "
     "established by the Maryland Department of Health", 200, True),
    ("Those with income up to 200% of the limits established by the Maryland Department of Health",
     200, True),
    # Other benchmarks, after "of" or right after the percent sign.
    ("Free care is available to households with income at or below 80% of the Area Median Income "
     "(AMI).", 80, True),
    ("Patients with income up to 250% of the State Median Income qualify for a full write-off.",
     250, True),
    ("Free care for income at or below 150% of the Medicaid income limit.", 150, True),
    ("Free care for incomes up to 200% of MDH limits.", 200, True),
    ("Free care: income at or below 200% of the Maryland Medicaid limit", 200, True),
    ("Free care: income at or below 200% MDH limits", 200, True),
    ("Free care for incomes up to 80% AMI", 80, True),
    # The benchmark must start within ten words after "of".
    ("Free care up to 200% of the levels the hospital sets each year by its income eligibility "
     "standards", 200, True),
    ("Free care up to 200% of the levels the hospital sets each year by its own income eligibility "
     "standards", 200, False),
    # The poverty level, whoever publishes it, and however far its words come after the number.
    ("200% of the Federal Poverty Level", 200, False),
    ("Patients with income up to 200% of the Federal Poverty Guidelines published by the "
     "Department of Health and Human Services receive free care.", 200, False),
    ("Household income must be at or below one-hundred percent (100%) of the poverty income "
     "guidelines established by the Department of Health and Human Services.", 100, False),
    ('Household income is less than or equal to 200% of the Federal Poverty Guidelines ("FPG") '
     "established by the U.S. Department of Health and Human Services.", 200, False),
    ("at or below 200 percent of the current Federal Poverty Guidelines as established by the "
     "United States Department of Health and Human Services (USDHHS).", 200, False),
    ("Patients with income at or below 200% of the guidelines set by the Department of Health and "
     "Human Services receive free care.", 200, False),
    ("Free care for income up to 200% of the guidelines issued by the U.S. Department of Health & "
     "Human Services.", 200, False),
    ("we may be able to write off as much as 100% of your bill, based on the U.S. Department of "
     "Health and Human Services poverty guidelines.", 100, False),  # UK King's Daughters (180009)
    ("free care up to 200% of the income eligibility limits (Federal Poverty Guidelines)", 200, False),
    # An abbreviation's period ends no sentence before the poverty words.
    ("Free care up to 200% of the income eligibility levels set by the U.S. Department of Health "
     "and Human Services poverty guidelines.", 200, False),
    ("Free care up to 200% of the income eligibility limits, i.e. the Federal Poverty Guidelines.",
     200, False),
    ("A 100% discount is available to individuals and families with annual incomes at or below "
     "200% of the FPG.", 200, False),
    ("the Medicaid income limit of 133% of the federal poverty guidelines", 133, False),
    ("free care at or below 250% of the State's poverty guidelines", 250, False),
    ("at or below 400% of the FPL; patients must first apply for Medicaid", 400, False),
    ("income up to 200% of the poverty guidelines; patients eligible under the Maryland "
     "Department of Health programs", 200, False),
    # Agencies that are not an income measure of their own: California's HCAI, New Jersey's
    # Health Care for the Uninsured.
    ("Free care for income up to 400% of the guidelines published by the California Department of "
     "Health Care Access and Information", 400, False),
    ("income up to 200% of the New Jersey Department of Health Care for the Uninsured Income "
     "Criteria", 200, False),
    # No benchmark named, or one only after the sentence ends.
    ("| less than or equal to 200% | 0%", 200, False),
    ("Up to 200% Eligible for Medicaid Rates", 200, False),
    ("Patients may be eligible for free care with income up to 100% of the income limits shown in "
     "Attachment A.", 100, False),
    ("Uninsured patients pay 100% of the Medicaid rate.", 100, False),
    ("Medical debt that exceeds 25% of that family's annual income. MDH Limits refers to the "
     "income eligibility limits established by the Maryland Department of Health.", 25, False),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "value", "expected"), _OTHER_BASIS_CASES)
def test_percent_of_other_basis(quote, value, expected):
    from waive.atlas.verify import percent_of_other_basis

    assert percent_of_other_basis(quote, Decimal(value)) is expected


def test_verify_sheet_rejects_an_income_limit_on_another_benchmark():
    from waive.atlas.verify import OTHER_BASIS_REASON

    # UM Capital Region (210003), UM Baltimore Washington (210043), UM Upper Chesapeake (210049)
    # and UM Rehabilitation & Orthopaedic Institute (210058) published free care up to 200% FPL
    # from this sentence (task 7.17).
    free, tiers = "eligibility.free_care_max_fpl", "eligibility.discount_tiers"
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + UMMS_FREE_CARE + "\n"}
    assert (free, OTHER_BASIS_REASON) in verify_sheet(
        with_free_limit(200, UMMS_FREE_CARE), docs
    ).rejected
    # A tier's top or its bottom on such a benchmark is rejected the same way.
    for quote, band in (
        (
            "Those with income between 100% and 200% of the income eligibility limits established "
            "by the Maryland Department of Health receive a 75% discount.",
            (100, 200, 75),
        ),
        (
            "Those above 200% of the income eligibility limits established by the Maryland "
            "Department of Health and up to 300% of the Federal Poverty Level receive a 50% "
            "discount.",
            (200, 300, 50),
        ),
    ):
        docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
        assert (tiers, OTHER_BASIS_REASON) in verify_sheet(
            with_tiers_quote(quote, [band]), docs
        ).rejected, quote
    # The poverty level as its publisher names it stays a free-care limit.
    fpl = (
        "Patients with income up to 200% of the Federal Poverty Guidelines published by the "
        "Department of Health and Human Services receive free care."
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + fpl + "\n"}
    assert not any(p == free for p, _ in verify_sheet(with_free_limit(200, fpl), docs).rejected)


MEDSTAR_RESIDENCY = (
    "All patients must provide proof of residency within Maryland, northern Virginia, or within "
    "the District of Columbia."
)
MEDSTAR_PROOF = (
    "Proof of residency documentation would include gas and electric bills, pay stubs, bank "
    "statements, rent statements, etc. Patient must first apply for Medical Assistance, Medical "
    "Assistance Emergency Services, and other coverage program(s) eligibility."
)
# (stored states, quote, None when the quote names each one as a whole state, "missing" when it
# does not, "both" when it says residents of other states qualify too)
_RESIDENCY_CASES = [
    # MedStar §3.1.1 (210015, 210018, 210024, 210034, 210062, task 7.17): only northern Virginia.
    (["MD", "VA", "DC"], MEDSTAR_RESIDENCY, "missing"),
    (["MD", "DC"], MEDSTAR_RESIDENCY, None),
    (["MD", "DC", "VA"], "for patients who reside within Maryland, the District of \nColumbia, or "
     "northern Virginia.", "missing"),
    (["MD", "VA", "DC"], MEDSTAR_PROOF, "missing"),  # names no state at all
    (["MD"], "Patients must provide proof of residency to qualify.", "missing"),
    # A region word before the name: a part of the state.
    (["ND", "MT"], "residing in North Dakota or Northeastern Montana and have received care at a "
     "Trinity Health facility", "missing"),
    (["WV"], "Patients who reside in southern West Virginia are eligible.", "missing"),
    (["NC"], "residents of western North Carolina", "missing"),
    (["NY"], "residents of Western New York", "missing"),
    (["TX"], "residents of Central Texas counties", "missing"),
    (["TN"], "“Community” means the twelve (13) Counties of Middle Tennessee which include: "
     "Cannon, Davidson", "missing"),
    # Whole states, longest name first: West Virginia is not Virginia.
    (["NC", "SC", "GA", "AL"], "Uninsured patients who reside in North Carolina, South Carolina, "
     "Georgia, or Alabama", None),
    (["WV"], "Patients who reside in West Virginia are eligible.", None),
    (["VA"], "Patients who reside in West Virginia are eligible.", "missing"),
    (["VA", "WV"], "Financial assistance is open to residents of Virginia or West Virginia.", None),
    (["NY"], "residents of New York State", None),
    (["TX"], "residents of the State of Texas", None),
    (["CA"], "Was the patient a resident of California at the time of service?", None),
    (["MN"], "who are residents of Minnesota", None),
    (["MO", "KS"], "residents of Missouri and Kansas", None),
    (["OR", "WA"], "Financial assistance is offered to eligible residents of Oregon or Washington.",
     None),
    (["IL"], "Illinois Resident means a Patient who lives in Illinois and intends to continue "
     "living in Illinois indefinitely.", None),
    (["IL"], "Illinois residents. Hospital charges", None),
    (["NJ"], "Proof of New Jersey residence as of the date of service", None),
    (["MI", "OH"], "Having a personal residence within the state of Michigan or Ohio, within "
     "approximately 25 miles of a McLaren HealthCare facility.", None),
    (["KY"], "Service area includes the State of Kentucky. CCMH reserves the right to add to or "
     "subtract from the list in its service area.", None),
    (["MD"], "All residents of Meritus’ service area, and all Maryland residents, will be "
     "considered for financial assistance", None),
    # "non-New Jersey" still names New Jersey (RWJBarnabas, 310075, 310041).
    (["NJ"], "Charity Care may be available to non-New Jersey residents, requiring immediate "
     "medical attention", None),
    (["NJ"], "Residency Criteria Charity Care may be available to non-New Jersey residents, "
     "requiring immediate medical attention for an emergency medical condition.", None),
    # A footnote mark glued to the name does not hide it (fap-d9c5de9c9fa6dd89).
    (["IL", "WI", "NC", "SC", "GA", "AL"], "Uninsured patients who reside in Illinois, Wisconsin1, "
     "North Carolina, South Carolina, Georgia or Alabama.", None),
    # Paired North and South name both.
    (["NC", "SC"], "residents of North and South Carolina", None),
    (["ND", "SD"], "residents of North or South Dakota", None),
    # A place word after the name: a county, a city, a beach, a region, a campus, a facility.
    (["WA"], "Patients who live in Washington County are eligible for assistance.", "missing"),
    (["KS"], "Patients who live in Kansas City are eligible for assistance.", "missing"),
    (["VA"], "residents of the City of Virginia Beach", "missing"),
    (["LA"], "Verification of Louisiana Region 5 Residency is required for any financial "
     "assistance request.", "missing"),
    (["CA"], "have established residency within the CommonSpirit Entity Service Area as defined "
     "by the most recent Hospital Facility CHNA, unless the visit is urgent or emergent or occurs "
     "within a California Hospital Facility", "missing"),
    (["WI"], "“Community” means any county in Wisconsin that has an Ascension WI facility or "
     "clinic", "missing"),
    # ... and a place word before it.
    (["MO"], "You live in Kansas City, Missouri, or Jackson County, Missouri", "missing"),
    (["MO"], "The applicant must currently reside, with the intent to stay, in the City of Kansas "
     "City, Missouri or Jackson County, Missouri.", "missing"),
    (["GA"], "reside in Grady, Mitchell, Brooks or Thomas County, Georgia, or reside in a county "
     "in Georgia which does not include a hospital", "missing"),
    (["NE"], "for patients residing in Richardson County, Nebraska and for patients with "
     "established long term primary care", "missing"),
    (["WI"], "Services provided at all Vernon Health, Inc. Hospital and Clinics located in Vernon "
     "and Crawford Counties, Wisconsin.", "missing"),
    (["OR", "WA"], "You must be a resident of the state of Oregon or bordering county in the state "
     "of Washington (Benton, Clark)", "missing"),
    (["OR"], "You must be a resident of the state of Oregon or bordering county in the state of "
     "Washington (Benton, Clark)", None),
    (["VT", "NH"], "the patient/guarantor must be a resident of the State of Vermont, or Sullivan "
     "or Cheshire Counties in New Hampshire.", "missing"),
    (["DE", "PA", "MD", "NJ"], "The Financial Assistance Policy applies to residents living "
     "within ChristianaCare’s primary service areas in Delaware, Pennsylvania, Maryland and New "
     "Jersey", "missing"),
    # A beach, a region or a panhandle before the name locates a town or a part of the state.
    (["VA"], "residents of the City of Virginia Beach, Virginia", "missing"),
    (["FL"], "Patients who live in Palm Beach, Florida are eligible.", "missing"),
    (["CA"], "Patients who live in Long Beach, California are eligible.", "missing"),
    (["WV"], "residents of the northern panhandle of West Virginia", "missing"),
    (["OH"], "patients who live in our service region in Ohio", "missing"),
    (["FL"], "Florida residents, including those in Palm Beach, Florida, qualify.", None),
    (["NC"], "Care at a facility in North Carolina is open to North Carolina residents.", None),
    # An empty list would turn every household away.
    ([], "Patients who reside in Maryland are eligible.", "empty"),
    # One whole mention is enough, whatever place names follow (Phoebe Putney's "which county").
    (["GA"], "Georgia residents who are existing patients of PPG physicians will be deemed to have "
     "met the residency requirement regardless of which county in Georgia they currently reside.",
     None),
    (["KS"], "Residents of Kansas, including Kansas City, qualify for assistance.", None),
    (["VA"], "Virginia residents, including residents of Virginia Beach, qualify.", None),
    (["WA"], "Washington residents, including those in Washington County, qualify.", None),
    # Washington, D.C. is the District, not Washington; a county's own state in parentheses.
    (["DC"], "residents of Washington, D.C. and its suburbs", None),
    (["WA"], "residents of Washington, D.C. and its suburbs", "missing"),
    (["DC"], "residents of Washington, DC and its suburbs", None),
    (["MD", "DC", "VA"], "Residents of Maryland, DC or Virginia qualify for assistance.", None),
    (["VT", "WA", "NY", "MA"], "be a Vermont resident as defined in the \"Definitions\" section of "
     "this policy or a resident of the following counties located outside of Vermont Rensselaer "
     "(NY), Washington (NY) and Berkshire (MA).", "missing"),
    (["VT"], "be a Vermont resident as defined in the \"Definitions\" section of this policy or a "
     "resident of the following counties located outside of Vermont Rensselaer (NY), Washington "
     "(NY) and Berkshire (MA).", None),
    # The counties' own states in parentheses are no whole states either.
    (["VT", "NY", "MA"], "be a Vermont resident as defined in the \"Definitions\" section of "
     "this policy or a resident of the following counties located outside of Vermont Rensselaer "
     "(NY), Washington (NY) and Berkshire (MA).", "missing"),
    (["KS", "MO"], "residents of Kansas (KS) and Missouri (MO)", None),
    (["VT"], "Vermont residents must sign the Declaration of Residency (VT)", None),
    # Postal codes count only as upper-case tokens in mixed-case text, with the same guards.
    (["NJ"], "Must be a resident of the State of NJ or the crime had to occur in this State.", None),
    (["IN"], "Patients must live IN the service area.", "missing"),
    # In an all-caps quote every word is upper case, so no upper-case token is a postal code
    # there: this "MD" is a doctor.
    (["MD"], "PATIENTS REFERRED BY THEIR MD QUALIFY FOR ASSISTANCE", "missing"),
    (["MD"], "patient must reside in Cecil County, MD or one of the following surrounding "
     "counties to be eligible for charity:", "missing"),
    (["SC"], "Horry County, Lancaster County, and York County, SC.", "missing"),
    (["NH"], "Charity care is only available to residents of Southern NH Health’s primary and "
     "secondary service areas.", "missing"),
    (["NH", "VT"], "Live within UCVH’s catchment area which includes all of NH and VT and Oxford "
     "County in ME.", None),
    (["ME", "NH", "VT"], "The patient lives within our catchment area which includes all of NH "
     "and VT and Oxford County in Maine.", "missing"),
    # Residents of other states qualify too, so a list of states would turn them away (ECU, Novant).
    (["MN"], "Minnesota residents and non-Minnesota residents are eligible to apply.", "both"),
    (["ME"], "Financial assistance for Emergency Care is available to Maine Residents and "
     "non-Maine residents", "both"),
    (["NC"], "Additionally, this policy applies to North Carolina and non-North Carolina residents "
     "in accordance with their state's FPL", "both"),
    (["NC"], "All North Carolina residents and non-North Carolina residents within a Novant "
     "Health Service Area (see attached) are eligible to apply", "both"),
    # Only a listed state's "and non-" residents count: Maine's are not New Hampshire's.
    (["NH"], "New Hampshire residents qualify. Maine residents and non-Maine residents may apply.",
     None),
    (["NC"], "The applicant must be a North Carolina resident (the criteria for determining "
     "residency is attached as Appendix A to this policy);", None),
]  # fmt: skip


@pytest.mark.parametrize(("value", "quote", "expected"), _RESIDENCY_CASES)
def test_residency_problem(value, quote, expected):
    from waive.atlas.verify import (
        RESIDENCY_BOTH_REASON,
        RESIDENCY_EMPTY_REASON,
        RESIDENCY_REASON,
        residency_problem,
    )

    reasons = {
        None: None,
        "missing": RESIDENCY_REASON,
        "both": RESIDENCY_BOTH_REASON,
        "empty": RESIDENCY_EMPTY_REASON,
    }
    assert RESIDENCY_EMPTY_REASON == "the residency list names no state"
    assert residency_problem(value, quote) == reasons[expected]


def test_residency_problem_reads_state_codes_in_any_case():
    from waive.atlas.verify import RESIDENCY_REASON, residency_problem

    assert residency_problem(["md", "dc"], MEDSTAR_RESIDENCY) is None
    assert residency_problem(["md", "va", "dc"], MEDSTAR_RESIDENCY) == RESIDENCY_REASON


def test_verify_sheet_rejects_residency_the_quote_does_not_name_as_whole_states():
    from waive.atlas.verify import RESIDENCY_BOTH_REASON, RESIDENCY_REASON, prune_lists

    path = "eligibility.residency"
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + MEDSTAR_RESIDENCY + "\n"}
    # MedStar Southern Maryland (210062) published [MD, VA, DC]; Richmond and Norfolk residents
    # passed the residency step under the bare VA.
    sheet = with_list(path, ["MD", "VA", "DC"], MEDSTAR_RESIDENCY)
    report = verify_sheet(sheet, docs)
    assert report.rejected == [(path, RESIDENCY_REASON)]
    # The field is rejected, never pruned to [MD, DC]: that would turn northern Virginia away.
    pruned, notes = prune_lists(sheet, docs)
    assert pruned.eligibility.residency.value == ["MD", "VA", "DC"] and notes == []
    assert verify_sheet(with_list(path, ["MD", "DC"], MEDSTAR_RESIDENCY), docs).ok
    both = "North Carolina residents and non-North Carolina residents are eligible to apply."
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + both + "\n"}
    assert verify_sheet(with_list(path, ["NC"], both), docs).rejected == [
        (path, RESIDENCY_BOTH_REASON)
    ]


def with_list(path, value, quote):
    section_name, field_name = path.split(".")
    sheet = st_example_sheet()
    cited = Cited(
        value=value, quote=quote, source_id=SAMPLE_SOURCE_ID, checked_on=date(2026, 10, 2)
    )
    section = getattr(sheet, section_name).model_copy(update={field_name: cited})
    return sheet.model_copy(update={section_name: section})


def test_a_list_field_must_be_named_in_full_by_its_stored_quote():
    from waive.atlas.schema import DocType, SubmitMethod
    from waive.atlas.verify import LIST_REASON, prune_lists

    # Review of 7.9: the structurer's list filters ran on the model's untrimmed quote; after
    # trim_quotes the stored sentence named fewer items and nothing checked again (140202 kept
    # photo_id and bank_statements under a sentence about W-2s and pay stubs).
    sentence = "Applicants must provide a photo ID and one proof of income."
    sheet = with_list(
        "apply.documents_required",
        [DocType.PHOTO_ID, DocType.PROOF_OF_INCOME, DocType.BANK_STATEMENTS],
        sentence,
    )
    assert ("apply.documents_required", LIST_REASON) in verify_sheet(sheet, DOCS).rejected
    pruned, notes = prune_lists(sheet, DOCS)
    assert [k.value for k in pruned.apply.documents_required.value] == [
        "photo_id",
        "proof_of_income",
    ]
    assert notes == ["apply.documents_required: 1 item not named in the trimmed quote"]
    assert verify_sheet(pruned, DOCS).ok
    # A list the quote names nothing of goes, with the filter's own words.
    sheet = with_list(
        "apply.submit_methods",
        [SubmitMethod(kind="mail", detail=""), SubmitMethod(kind="fax", detail="")],
        "Questions: call 617-555-0100.",
    )
    assert (
        "apply.submit_methods",
        "none of the listed channels is named in the quote",
    ) in verify_sheet(sheet, DOCS).rejected
    pruned, notes = prune_lists(sheet, DOCS)
    assert pruned.apply.submit_methods is None
    assert notes == [
        "apply.submit_methods: none of the listed channels is named in the quote (after trimming)"
    ]
    sheet = with_list(
        "programs.presumptive",
        ["Medicaid"],
        "Applicants must provide a photo ID and one proof of income.",
    )
    assert (
        "programs.presumptive",
        "quote does not describe presumptive (automatic) eligibility",
    ) in verify_sheet(sheet, DOCS).rejected
    # The sample sheet's own lists stand on their quotes.
    assert verify_sheet(st_example_sheet(), DOCS).ok


def test_free_care_wording_next_to_partial_is_not_a_ceiling():
    from waive.atlas.verify import quotes_assistance_ceiling

    # Review of 7.9: a bare "partial" or "eligible for assistance" classed these as ceilings and
    # held sheets whose free limit was right.
    assert not quotes_assistance_ceiling(
        "Households at or below 200% FPL qualify for full charity care; 201-400% receive partial "
        "assistance"
    )
    assert not quotes_assistance_ceiling(
        "Patients at or below 250% FPL are eligible for financial assistance covering the full "
        "cost of care"
    )
    assert not quotes_assistance_ceiling(
        "Free hospital care is available to patients at or below 200 percent of the poverty level"
    )
    # The Arnot wording is still a ceiling, and so is a bare promise of some help.
    assert quotes_assistance_ceiling(ARNOT_SENTENCE)
    assert quotes_assistance_ceiling(
        "Patients up to 400% FPL are eligible for financial assistance under this policy."
    )
    assert quotes_assistance_ceiling(
        "Patients up to 400% FPL receive partial financial assistance."
    )


def test_free_care_limits_a_document_states():
    from waive.atlas.verify import free_care_limits_stated

    # AHMC Anaheim (050226, review of 7.9): the web page and the newer PDF disagree.
    assert free_care_limits_stated(
        "Patients whose family income is at or below 200 percent of the Federal Poverty Level "
        "will be eligible for a 100 percent write-off. Patients between 201 and 400 percent "
        "receive a discount."
    ) == {Decimal(200)}
    assert free_care_limits_stated(
        "No-Cost (charity care): Uninsured and underinsured patients whose family gross income "
        "is between 0% and 250% of FPL are eligible for charity care (i.e., free care)."
    ) == {Decimal(250)}
    assert free_care_limits_stated(SAMPLE_POLICY_TEXT) == {Decimal(250)}
    # Sentences about discounts, caps or programs name no free-care limit.
    assert (
        free_care_limits_stated(
            "Patients at or below 400% FPL will not be charged more than 100% of the amounts "
            "generally billed. Households up to 300% of FPL may receive help from the Health Safety Net."
        )
        == set()
    )
    assert free_care_limits_stated("Free care is available; ask a financial counselor.") == set()


# CHRISTUS Spohn (450046, national batch 2): the limit sits in the sentence before the one that
# grants the discount, and the model quoted only the second.
SPOHN = (
    "Charity care is for patients who do not qualify for state or federal assistance. In most "
    "cases, this will apply to patients who fall between 0 - 200% of the Federal Poverty Level. "
    "Federal Poverty Levels based on total household income, with sufficient supporting "
    "documentation provided by the patient, will have a 100% Charity discount processed. "
    "Our billing office is at 300 Main Street."
)
SPOHN_GRANT = (
    "Federal Poverty Levels based on total household income, with sufficient supporting "
    "documentation provided by the patient, will have a 100% Charity discount processed."
)


def with_free_limit(value, quote):
    sheet = st_example_sheet()
    cited = sheet.eligibility.free_care_max_fpl.model_copy(
        update={"value": Decimal(value), "quote": quote}
    )
    return sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"free_care_max_fpl": cited})}
    )


def test_a_free_care_quote_is_widened_to_the_neighbouring_sentence_that_states_the_limit():
    from waive.atlas.verify import trim_quotes, widened_span

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + SPOHN}
    free = "eligibility.free_care_max_fpl"
    sheet = with_free_limit(200, SPOHN_GRANT)
    assert (free, "value not in quote") in verify_sheet(sheet, docs).rejected
    trimmed = trim_quotes(sheet, docs)
    quote = trimmed.eligibility.free_care_max_fpl.quote
    assert quote.startswith("In most cases, this will apply to patients who fall between 0 - 200%")
    assert quote.endswith("will have a 100% Charity discount processed.")
    assert quote_found(quote, docs[SAMPLE_SOURCE_ID])  # verbatim source text
    assert all(path != free for path, _ in verify_sheet(trimmed, docs).rejected)
    # A bare number next door is not the limit: 300 is a street address here.
    assert widened_span(SPOHN_GRANT, docs[SAMPLE_SOURCE_ID], Decimal(300)) is None
    held = trim_quotes(with_free_limit(300, SPOHN_GRANT), docs)
    assert held.eligibility.free_care_max_fpl.quote == SPOHN_GRANT
    assert (free, "value not in quote") in verify_sheet(held, docs).rejected
    # Nothing to widen when the quote is not the source's.
    assert (
        widened_span("Entirely invented words here.", docs[SAMPLE_SOURCE_ID], Decimal(200)) is None
    )


def test_a_stitched_quote_keeps_the_sentence_that_carries_the_value():
    # Blessing Hospital (140015): the model stitched two real sentences in the wrong order; the
    # longer one is about prescriptions, the shorter one states the 275% limit.
    limit = (
        "Full financial assistance is granted when the patient has reported income below 275% "
        "of the Federal Poverty Income Guidelines."
    )
    pharmacy = (
        "Patients may receive 340b medication assistance resulting in no cost prescriptions at "
        "owned retail pharmacies after presenting an approved card."
    )
    source = f"{pharmacy} {limit}"
    stitched = f"{limit} {pharmacy}"
    assert not quote_found(stitched, source)
    assert matched_span(stitched, source) == pharmacy  # the longest, as before
    assert matched_span(stitched, source, Decimal(275)) == limit
    # No sentence carries the value: the longest real one is kept, and verification rejects it.
    assert matched_span(stitched, source, Decimal(400)) == pharmacy


# Blessing Hospital (140015): the model gave the right limit and quoted the definition of
# "financially indigent"; the limit stands two paragraphs on, under a heading.
BLESSING = (
    "Financially indigent patients are eligible for a 100% discount unless they qualify for "
    "catastrophic assistance. Payment plans are available.\n"
    "1. Full Financial Assistance a. Patient has reported income below 275% of the Federal "
    "Poverty Income Guidelines at any Blessing location. b. Patients may receive medication "
    "assistance.\n"
    "2. Catastrophic assistance: income greater than 275% of the Federal Poverty Guidelines and "
    "medical bills above 20% of income."
)
INDIGENT = (
    "Financially indigent patients are eligible for a 100% discount unless they qualify for "
    "catastrophic assistance."
)


def test_a_free_care_limit_is_re_anchored_on_the_one_passage_that_states_it():
    from waive.atlas.verify import anchored_span, trim_quotes

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + BLESSING}
    free = "eligibility.free_care_max_fpl"
    sheet = with_free_limit(275, INDIGENT)
    assert (free, "value not in quote") in verify_sheet(sheet, docs).rejected
    trimmed = trim_quotes(sheet, docs)
    assert trimmed.eligibility.free_care_max_fpl.quote == (
        "Full Financial Assistance a. Patient has reported income below 275% of the Federal "
        "Poverty Income Guidelines at any Blessing location."
    )
    assert all(path != free for path, _ in verify_sheet(trimmed, docs).rejected)
    # A limit the document does not state is not anchored anywhere.
    assert anchored_span(docs[SAMPLE_SOURCE_ID], Decimal(300)) is None
    unchanged = trim_quotes(with_free_limit(300, INDIGENT), docs)
    assert unchanged.eligibility.free_care_max_fpl.quote == INDIGENT
    # A flattened table row names several percentages: which one is free care is not ours to say.
    row = (
        "CFAP Program Guidelines Federal Poverty Level 200% 201 - 300% 400% Carle Financial "
        "Assistance Program 100% Discount 50% Discount."
    )
    assert anchored_span(row, Decimal(200)) is None
    # A paid band is not free care, even next to the words "100% and".
    band = "Patients between 100% and 275% of the Federal Poverty Level receive a 60% discount."
    assert anchored_span(band, Decimal(275)) is None
    # An invented quote is replaced too when the document states exactly this limit.
    invented = trim_quotes(with_free_limit(275, "Entirely invented words here."), docs)
    assert invented.eligibility.free_care_max_fpl.quote.startswith("Full Financial Assistance a.")


def test_free_care_at_or_below_the_poverty_guidelines_is_a_limit_of_100_percent():
    # Alliance Community Hospital (360131): Ohio's HCAP band, written without its number.
    from waive.atlas.verify import states_the_poverty_line

    quote = (
        "Individuals are eligible for medically necessary health care at no cost if their family "
        "does not exceed the Federal Poverty Income Guidelines."
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote}
    free = "eligibility.free_care_max_fpl"
    assert states_the_poverty_line(quote)
    assert all(path != free for path, _ in verify_sheet(with_free_limit(100, quote), docs).rejected)
    assert (free, "value not in quote") in verify_sheet(with_free_limit(200, quote), docs).rejected
    # A percentage of the guidelines is not the poverty line itself, and "reduced cost" is not free.
    assert not states_the_poverty_line(
        "Care is provided at no cost if income does not exceed 250% of the Federal Poverty Level."
    )
    assert not states_the_poverty_line(
        "Care is provided at a reduced cost if income does not exceed the Federal Poverty Level."
    )


# Task 7.15a: published free-care limits of 100 that were discounts, not incomes.
ONEIDA = "Sliding Scale 100% 100% 89% 89% 79% 79% 69% 69% 59% 59% 49% 49% 0%"
HOLZER = (
    "> Number of Household Members Account Balance Adjusted 100% Account Balance becomes 25% of "
    "total charges."
)
GRADY = (
    "% Federal Poverty Guidelines Discount of OP Charges 150% 100% 151 - 199% 90% 200% 75% "
    "201 – 300% 55% 301 – 400% 35%"
)
# Memorial Hospital, Carthage (141305): "100% Assistance" is the column of free care, whose
# incomes ($22,590 for one person) are 150% of the guidelines.
CARTHAGE = (
    "The household income must be at or below the guidelines listed below: Size of Family FPL "
    "Guidelines 100% Assistance *No Patient Share Tier One *Patient Share is 25% Tier Two *Patient "
    "Share is 50% 1 $15,060 $22,590 $22,591 $30,120 $30,121 $45,180"
)


def test_a_free_care_limit_must_be_quoted_as_an_income_limit():
    from waive.atlas.verify import FREE_LIMIT_UNTIED_REASON, states_income_limit

    free = "eligibility.free_care_max_fpl"
    # Oneida (330115), Holzer (360054) and Grady (360210) published free care up to 100% of the
    # poverty level from a discount column; Carthage's 100 names the help, not the income.
    for quote in (ONEIDA, HOLZER, GRADY, CARTHAGE):
        assert not states_income_limit(quote, Decimal(100)), quote
        docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
        assert (free, FREE_LIMIT_UNTIED_REASON) in verify_sheet(
            with_free_limit(100, quote), docs
        ).rejected
    # Adirondack Health (330079): "from 80% to 100% discounting" is a discount, not an income.
    assert not states_income_limit(
        "This program is based on Federal Poverty Guidelines, and allows from 80% to 100% "
        "discounting on services billed by Adirondack Health.",
        Decimal(100),
    )
    # Published limits that are incomes stay, however the policy writes them (7.15a: a rule that
    # wanted "% of the poverty level" spelled out would have dropped 69 sheets, most of them right).
    for quote, value in (
        ("Federal Poverty Guidelines Percentages Financial Assistance Discount From To 0% -200% "
         "100% Discount (Full)", 200),  # Kaiser
        ("Family Income % FPG Discount 0 to 150% 100%", 150),  # Massachusetts General
        ("| less than or equal to 200% | 0% |", 200),  # Hackensack
        ("Free Care: Insured Illinois Residents with Household Income of 250% or less of the then "
         "current Federal Poverty Guideline", 250),  # Northwestern
        ("Generally, patients with family income of 200% of the current year's federal poverty "
         "guidelines or less may be eligible for a discount of 100%", 200),  # Chan Soon-Shiong
        ("Federal Poverty Level ≤ 200%", 200),  # Carle BroMenn
        ("FPL LEVEL 200% 300% 400% 1 $30,120 $45,180 $60,240 Discount on Charges 100% 90% 80%",
         200),  # Cuba Memorial
        ("Patients with income less than or equal to 250 1% of the Federal Poverty Level income "
         '("FPL"), will be eligible for 100% charity care', 250),  # Ascension, a footnote 1
        ("100% – 200% 100% 100%", 200),  # Atrium
        ("0% - 350% 100% (Charity Care)", 350),  # Lower Bucks
        ("Less than 200%", 200),  # Lehigh Valley Hazleton
        ("Whose family incomes are at or below 200 percent of the most recent federal poverty "
         "level guidelines and", 200),  # Gateway
        ("Patients with an income up to 200% of the local poverty line - which equates to an "
         "annual income of $60,000 for a family of four - may qualify for free care", 200),  # Marietta
        ("Patients whose income does not exceed two hundred percent (200%) of the FPL receive "
         "free care.", 200),
    ):  # fmt: skip
        assert states_income_limit(quote, Decimal(value)), quote
    # A range names its end as the limit, never its start; a dollar figure is no percentage.
    assert states_income_limit("201 - 300% of the FPL: a 50% discount", Decimal(300))
    assert not states_income_limit("201 - 300% of the FPL: a 50% discount", Decimal(201))
    assert not states_income_limit(
        "Patients between 100% and 200% of the FPL receive a 50% discount", Decimal(100)
    )
    assert not states_income_limit("income less than $200 a week", Decimal(200))
    # Free care up to the poverty line itself, written without its number, still verifies.
    alliance = (
        "Individuals are eligible for medically necessary health care at no cost if their family "
        "does not exceed the Federal Poverty Income Guidelines."
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + alliance + "\n"}
    assert all(
        path != free for path, _ in verify_sheet(with_free_limit(100, alliance), docs).rejected
    )


def test_a_discount_of_100_beside_an_income_limit_is_no_free_care_limit_of_100():
    from waive.atlas.verify import states_income_limit

    # Review of 7.15b: in 173 passages of stored documents a 100 that is the discount verified as
    # a free-care limit of 100, beside the real limit or after poverty words that head a column.
    for quote in (
        "Patients at or below 200% of the FPL receive 100% charity care.",
        "Patients with income at or below 300% of the FPG will receive 100% financial assistance.",
        "Household income below 190% of the FPG qualifies for a 100% charity discount.",
        "Income Level (% of Federal Poverty Level) Discount ≤200% 100% 201-300% 75%",
        "0–250% FPL 100% 251–400% FPL 98%",
        "Up to 200% FPL = 100% Charity Write Off",
        "We cover 100% at 200% FPL.",
    ):
        assert not states_income_limit(quote, Decimal(100)), quote
    # The band's top, followed by the next band's start, is its limit: Grady's own table states
    # free care to 150% (360210), and "of poverty" names the poverty level.
    assert states_income_limit(GRADY, Decimal(150))
    assert not states_income_limit(GRADY, Decimal(100))
    assert states_income_limit(
        "Patients with household income at 200% of poverty qualify for free care.", Decimal(200)
    )
    # A range's end still reads as its limit, help word and all ("0-200% Free Care").
    assert states_income_limit("FPL 0-200% Free Care 201-300% 50% discount", Decimal(200))
    # Poverty words that head a column still count; after a verb or a benefit they do not.
    assert states_income_limit("FPL LEVEL 200% 300% 400%", Decimal(200))
    assert not states_income_limit("Federal Poverty Level Discount 100% 75% 50%", Decimal(100))


def test_trimming_never_widens_a_free_care_quote_to_a_passage_the_verifier_rejects():
    from waive.atlas.verify import FREE_LIMIT_UNTIED_REASON, trim_quotes

    free = "eligibility.free_care_max_fpl"
    # The neighbouring line names the poverty level, but not the 100 as an income: widening onto
    # it would publish a span the income-limit rule rejects.
    document = f"{ONEIDA}\nDiscounts follow the Federal Poverty Guidelines.\n"
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document}
    trimmed = trim_quotes(with_free_limit(100, ONEIDA), docs)
    assert trimmed.eligibility.free_care_max_fpl.quote == ONEIDA
    assert (free, FREE_LIMIT_UNTIED_REASON) in verify_sheet(trimmed, docs).rejected
    # A neighbour that states the limit as an income is the span to keep.
    document = (
        f"{ONEIDA}\nPatients at or below 100% of the Federal Poverty Level receive free care.\n"
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document}
    trimmed = trim_quotes(with_free_limit(100, ONEIDA), docs)
    assert trimmed.eligibility.free_care_max_fpl.quote.endswith("receive free care.")
    assert all(path != free for path, _ in verify_sheet(trimmed, docs).rejected)


def test_a_field_quoted_from_a_document_the_caller_sets_aside_is_rejected_with_its_reason():
    from waive.atlas.verify import DENTAL_REASON, OTHER_REGION_REASON, TRANSLATION_REASON

    # Review of 7.15b: the pipeline names the documents that are translations while an English
    # document states the income rules; every field quoted from one is rejected. Review of 7.16:
    # so is every field quoted from a dental program's document or another Kaiser region's.
    sheet = st_example_sheet()
    for reason in (TRANSLATION_REASON, DENTAL_REASON, OTHER_REGION_REASON):
        report = verify_sheet(sheet, DOCS, {SAMPLE_SOURCE_ID: reason})
        assert {rejected for _, rejected in report.rejected} == {reason}
        assert len(report.rejected) == len(sheet.field_paths())
    assert verify_sheet(sheet, DOCS).ok
    assert verify_sheet(sheet, DOCS, {"fap-elsewhere": DENTAL_REASON}).ok
    # A quote its document does not contain is reported as that first.
    report = verify_sheet(
        sheet, {SAMPLE_SOURCE_ID: "Nothing here."}, {SAMPLE_SOURCE_ID: DENTAL_REASON}
    )
    assert {rejected for _, rejected in report.rejected} == {"quote not found in source"}


def test_a_stitched_free_care_quote_keeps_the_sentence_that_states_the_limit():
    from waive.atlas.verify import trim_quotes

    # Review of 7.15b: of a stitched quote's real sentences, the longest carrying the value was
    # kept even when only a shorter one states it as an income limit.
    limit = "Patients with income below 275% of the Federal Poverty Guidelines pay nothing."
    dollars = (
        "Balances of more than 275 dollars may be paid in monthly installments through our "
        "business office."
    )
    document = f"{dollars}\nOur office is open on weekdays.\nParking is free.\n{limit}\n"
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document}
    trimmed = trim_quotes(with_free_limit(275, f"{limit} {dollars}"), docs)
    assert trimmed.eligibility.free_care_max_fpl.quote == limit
    free = "eligibility.free_care_max_fpl"
    assert all(path != free for path, _ in verify_sheet(trimmed, docs).rejected)


def test_a_discount_percentage_is_not_a_free_care_limit_of_the_poverty_level():
    # Adirondack Health (330079): its FAQ held the sheet as a "conflict" with the real 200% limit.
    from waive.atlas.verify import free_care_limits_stated

    faq = (
        "This program is based on Federal Poverty Guidelines, and allows from 80% to 100% "
        "discounting on services billed by Adirondack Health."
    )
    assert free_care_limits_stated(faq) == set()
    assert free_care_limits_stated(
        "Patients at or below 200 percent of the Federal Poverty Level receive free care."
    ) == {Decimal(200)}
    assert free_care_limits_stated(
        "Free care for household income between 0 - 250% FPL; a 100% discount applies."
    ) == {Decimal(250)}


# Decision 7.9a-2 (task 7.14): a policy that states only the income up to which any help is given.
CEILING_SENTENCE = (
    "Patients with household income up to 300% of the Federal Poverty Guidelines may qualify for "
    "financial assistance."
)


def with_ceiling(value, quote):
    """St. Example as a hospital whose documents state only the ceiling on any help."""
    sheet = st_example_sheet()
    cited = Cited[Decimal](
        value=Decimal(value), quote=quote, source_id=SAMPLE_SOURCE_ID, checked_on=date(2026, 10, 2)
    )
    eligibility = sheet.eligibility.model_copy(
        update={"free_care_max_fpl": None, "discount_tiers": None, "assistance_ceiling_fpl": cited}
    )
    return sheet.model_copy(update={"eligibility": eligibility})


def test_an_assistance_ceiling_is_a_percentage_the_quote_ties_to_the_poverty_level():
    from waive.atlas.verify import names_percent_of_poverty_level

    assert names_percent_of_poverty_level(CEILING_SENTENCE, Decimal(300))
    assert names_percent_of_poverty_level(ARNOT_SENTENCE, Decimal(400))
    assert names_percent_of_poverty_level(
        "household income, less than 600% of the federal poverty guidelines.", Decimal(600)
    )
    assert names_percent_of_poverty_level("Discounts are limited to 300% FPG.", Decimal(300))
    assert names_percent_of_poverty_level(
        "help is available up to 250 percent of the current poverty level", Decimal(250)
    )
    assert names_percent_of_poverty_level("eligible up to 137.5% of the FPL", Decimal("137.5"))
    # Policies write the number out with the figure in brackets, and date the guidelines.
    assert names_percent_of_poverty_level(
        "incomes up to four hundred percent (400%) of the Federal Poverty Guidelines", Decimal(400)
    )
    assert names_percent_of_poverty_level(
        "income at or below 300% of the 2026 HHS Poverty Guidelines may qualify", Decimal(300)
    )
    assert names_percent_of_poverty_level(
        "up to 250% of the U.S. Federal Poverty Level", Decimal(250)
    )
    assert names_percent_of_poverty_level(
        "up to 250% of the 2026 U.S. HHS Poverty Guidelines", Decimal(250)
    )
    # The number alone, another number of the sentence, or a discount is not the ceiling.
    assert not names_percent_of_poverty_level(
        "Financial assistance is available for incomes up to 400%.", Decimal(400)
    )
    assert not names_percent_of_poverty_level(
        "Patients between 200% and 400% of the Federal Poverty Level receive help.", Decimal(200)
    )
    assert names_percent_of_poverty_level(
        "Patients between 200% and 400% of the Federal Poverty Level receive help.", Decimal(400)
    )
    assert not names_percent_of_poverty_level(
        "This program follows the Federal Poverty Guidelines and gives a 40% discount.",
        Decimal(40),
    )
    assert not names_percent_of_poverty_level(
        "Help is available up to four times the federal poverty level.", Decimal(400)
    )


def test_a_ceiling_verifies_against_its_source_like_any_documented_value():
    from waive.atlas.verify import CEILING_UNTIED_REASON, OTHER_STATE_REASON

    ceiling = "eligibility.assistance_ceiling_fpl"
    untied = "Financial assistance is available for household incomes up to 300%."
    illinois = (
        "For Illinois facilities, patients up to 300% of the Federal Poverty Guidelines may "
        "qualify for financial assistance."
    )
    docs = {SAMPLE_SOURCE_ID: "\n".join([SAMPLE_POLICY_TEXT, CEILING_SENTENCE, untied, illinois])}
    report = verify_sheet(with_ceiling(300, CEILING_SENTENCE), docs)
    assert report.ok, report.rejected
    assert ceiling in report.accepted
    # A ceiling whose quote does not name the poverty level is dropped (verify_sheet rejects it).
    assert (ceiling, CEILING_UNTIED_REASON) in verify_sheet(
        with_ceiling(300, untied), docs
    ).rejected
    # The exact-quote and value rules apply to it as to every documented field.
    assert (ceiling, "value not in quote") in verify_sheet(
        with_ceiling(400, CEILING_SENTENCE), docs
    ).rejected
    invented = "Patients up to 300% of the Federal Poverty Guidelines always get help from us."
    assert (ceiling, "quote not found in source") in verify_sheet(
        with_ceiling(300, invented), docs
    ).rejected
    # Another state's clause of a system policy is not this Massachusetts hospital's ceiling.
    assert (ceiling, OTHER_STATE_REASON) in verify_sheet(with_ceiling(300, illinois), docs).rejected


def test_a_ceiling_quote_must_state_the_hospitals_own_top_limit_on_assistance():
    from waive.atlas.verify import (
        CEILING_FLOOR_REASON,
        CEILING_NOT_ASSISTANCE_REASON,
        CEILING_NOT_TOP_REASON,
        CEILING_OTHER_PROGRAM_REASON,
        CEILING_UNTIED_REASON,
        ceiling_problem,
    )

    # Review of 7.14. Accepted: the hospital's own help, up to its top limit.
    for quote, value in (
        (CEILING_SENTENCE, 300),
        (ARNOT_SENTENCE, 400),
        ("Financial assistance is available to household incomes less than 600% of the FPG.", 600),
        ("Discounts are limited to incomes up to 300% FPG.", 300),
        ("Charity care is available if income does not exceed 400% of the FPL.", 400),
        ("Income that is not more than 250% of the FPL qualifies for a discount.", 250),
        ("Patients up to 400% of the FPL who are not eligible for Medicaid may qualify for "
         "financial assistance.", 400),
        ("Insured patients up to 200% FPL and uninsured patients up to 400% FPL are eligible.", 400),
    ):  # fmt: skip
        assert ceiling_problem(quote, Decimal(value)) is None, quote
    # The top of the quote, not a band inside it.
    bands = (
        "Patients up to 200% of the Federal Poverty Level get an 80% discount and patients up to "
        "300% of the Federal Poverty Level get a 50% discount."
    )
    assert ceiling_problem(bands, Decimal(200)) == CEILING_NOT_TOP_REASON
    assert ceiling_problem(bands, Decimal(300)) is None
    # A floor is not a ceiling.
    for quote in (
        "Patients with income above 400% of the Federal Poverty Guidelines may apply for "
        "catastrophic assistance.",
        "Patients with income of at least 400% of the Federal Poverty Level are not eligible "
        "for assistance.",
        "Households whose income exceeds 400% of the FPL may qualify for a discount.",
        "Patients earning more than four hundred percent (400%) of the FPL are eligible for a "
        "discount.",
    ):
        assert ceiling_problem(quote, Decimal(400)) == CEILING_FLOOR_REASON, quote
    # Another program's limit, a payment plan, or no word of assistance at all.
    assert ceiling_problem(
        "Households up to 300% of the Federal Poverty Guidelines may also apply to the state's "
        "Health Safety Net.",
        Decimal(300),
    ) in (CEILING_NOT_ASSISTANCE_REASON, CEILING_OTHER_PROGRAM_REASON)
    assert (
        ceiling_problem(
            "Medicaid expansion adults up to 138% of the Federal Poverty Level are screened for "
            "Medicaid eligibility.",
            Decimal(138),
        )
        == CEILING_OTHER_PROGRAM_REASON
    )
    assert (
        ceiling_problem(
            "Patients earning less than 600% of the Federal Poverty Guidelines are eligible for "
            "payment plans only.",
            Decimal(600),
        )
        == CEILING_OTHER_PROGRAM_REASON
    )
    assert ceiling_problem(
        "A payment plan is available to patients up to 400% of the Federal Poverty Level.",
        Decimal(400),
    ) in (CEILING_NOT_ASSISTANCE_REASON, CEILING_OTHER_PROGRAM_REASON)
    assert (
        ceiling_problem(
            "Households up to 300% of the Federal Poverty Guidelines may apply to the state's "
            "Health Safety Net for financial assistance.",
            Decimal(300),
        )
        == CEILING_OTHER_PROGRAM_REASON
    )
    assert (
        ceiling_problem("Patients up to 400% of the FPL are welcome at every campus.", Decimal(400))
        == CEILING_NOT_ASSISTANCE_REASON
    )
    assert ceiling_problem("Assistance up to 400% of the cost.", Decimal(400)) == (
        CEILING_UNTIED_REASON
    )


def test_verify_sheet_rejects_a_ceiling_that_is_not_the_hospitals_own_limit():
    from waive.atlas.verify import CEILING_FLOOR_REASON, CEILING_OTHER_PROGRAM_REASON

    ceiling = "eligibility.assistance_ceiling_fpl"
    floor = (
        "Patients with income above 300% of the Federal Poverty Guidelines may apply for "
        "catastrophic assistance."
    )
    program = (
        "Households up to 300% of the Federal Poverty Guidelines may apply to the state's Health "
        "Safety Net for financial assistance."
    )
    docs = {SAMPLE_SOURCE_ID: "\n".join([SAMPLE_POLICY_TEXT, floor, program])}
    assert (ceiling, CEILING_FLOOR_REASON) in verify_sheet(with_ceiling(300, floor), docs).rejected
    assert (ceiling, CEILING_OTHER_PROGRAM_REASON) in verify_sheet(
        with_ceiling(300, program), docs
    ).rejected


def test_free_care_in_plain_words_names_a_free_care_limit():
    from waive.atlas.verify import free_care_limits_stated

    # Review of 7.14: free bands the document-conflict net did not recognise.
    for sentence, limit in (
        ("Patients with household income at or below 200% of the Federal Poverty Guidelines are "
         "not billed for services.", 200),
        ("Patients at or below 200% FPL receive Charity Care at 100%.", 200),
        ("Level 1 (up to 200% of the Federal Poverty Level): 100% of charges forgiven.", 200),
        ("Patients up to 200% of the Federal Poverty Level will not be charged.", 200),
        ("Income up to 200% of the federal poverty level qualifies for completely free services.",
         200),
        ("Patients at or below 100% of the Federal Poverty Level receive free care.", 100),
    ):  # fmt: skip
        assert free_care_limits_stated(sentence) == {Decimal(limit)}, sentence
    # The amounts-generally-billed cap and a payment plan's terms are not free care.
    assert (
        free_care_limits_stated(
            "Patients up to 400% of the FPL will not be charged more than the amounts generally "
            "billed. Patients up to 300% FPL are not charged interest on a payment plan."
        )
        == set()
    )


def test_assistance_limits_a_document_states():
    from waive.atlas.verify import assistance_limits_stated

    # Review of 7.14: what a ceiling-only sheet is checked against (publish.document_conflicts).
    assert assistance_limits_stated(
        "Patients at or below 200% of the Federal Poverty Level are eligible for financial "
        "assistance. Patients between 201% and 400% of the Federal Poverty Level receive a sliding "
        "scale discount. Call 617-555-0100 about payment plans up to 500% of the FPL."
    ) == {Decimal(200), Decimal(400)}
    assert (
        assistance_limits_stated(
            "Households up to 300% of the Federal Poverty Guidelines may also apply to the state's "
            "Health Safety Net for financial assistance. Our office is open to all."
        )
        == set()
    )


def test_reading_poverty_percentages_stays_fast_on_a_long_run_of_years():
    import time

    from waive.atlas.verify import (
        assistance_limits_stated,
        names_percent_of_poverty_level,
        states_income_limit,
    )

    # A flattened table can hold thousands of year-like numbers in one "sentence"; the reading
    # must not backtrack through them (a repeated qualifier group took 8 s for 16,000).
    run = "Financial assistance up to 400% " + "2026 " * 20_000 + "of the year"
    started = time.perf_counter()
    assert not names_percent_of_poverty_level(run, Decimal(400))
    assert assistance_limits_stated(run + ". Federal poverty level.") == set()
    # The income-limit rule reads a few words around each occurrence, never the whole table.
    assert not states_income_limit("Sliding Scale " + "100% 89% " * 2_000, Decimal(100))
    assert time.perf_counter() - started < 2


def test_the_verifier_rejects_a_covered_provider_the_quote_does_not_name():
    from waive.atlas.schema import Cited, Coverage

    sheet = st_example_sheet()
    cited = Cited[list[str]](
        value=["Example Emergency Physicians", "Harbor Hospitalists"],
        quote="providers covered by this policy: Example Emergency Physicians",
        source_id=SAMPLE_SOURCE_ID,
        checked_on=sheet.eligibility.free_care_max_fpl.checked_on,
    )
    listed = sheet.model_copy(update={"coverage": Coverage(covered_providers=cited)})
    report = verify_sheet(listed, {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT})
    assert not report.ok
    assert any(path == "coverage.covered_providers" for path, _ in report.rejected)


def test_a_free_care_limit_that_differs_for_inpatient_and_outpatient_care_is_not_one_limit():
    from waive.atlas.verify import FREE_LIMIT_SPLIT_REASON

    # OhioHealth Doctors Hospital (360152), website check 2: "up to 100% of the FPG for inpatient
    # services or 150% of the FPG for outpatient services" was published as free care to 150%,
    # which promises free inpatient care the policy does not give between 100% and 150%.
    split = (
        "If your annual family income is up to 100% of the FPG for inpatient services or 150% of "
        "the FPG for outpatient services, you will receive free care."
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + split + "\n"}
    for value in (150, 100):
        report = verify_sheet(with_free_limit(value, split), docs)
        assert ("eligibility.free_care_max_fpl", FREE_LIMIT_SPLIT_REASON) in report.rejected
    # One limit for both kinds of care stays a limit.
    both = (
        "Patients with family income at or below 200% of the Federal Poverty Level receive free "
        "care for inpatient and outpatient services."
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + both + "\n"}
    report = verify_sheet(with_free_limit(200, both), docs)
    assert not any(path == "eligibility.free_care_max_fpl" for path, _ in report.rejected)


def test_a_sliding_scale_or_another_states_program_is_no_free_care_limit():
    from waive.atlas.verify import FREE_LIMIT_NOT_FREE_REASON, OTHER_STATE_REASON

    free = "eligibility.free_care_max_fpl"
    # Website check 3 (2026-10-19): UF Health Jacksonville (100001), Summa Western Reserve
    # (360150) and UF Health Shands (100113) published free care to 200% from a sliding scale,
    # a prorated scale and a denial sentence; none of the three promises free care.
    for quote in (
        "Financial Assistance shall be granted on a sliding scale for qualified applicants for "
        "patients with income up to 200% of the poverty guidelines.",
        "For insured patients, HFA eligibility is based upon expanded income levels of up to "
        "200% of FPG and is prorated on a sliding scale.",
        "Individuals who are denied Financial Assistance, due to being over the 200% of federal "
        "poverty limit, can be reviewed for Catastrophic Reduction.",
    ):
        docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
        assert (free, FREE_LIMIT_NOT_FREE_REASON) in verify_sheet(
            with_free_limit(200, quote), docs
        ).rejected, quote
    # Thomas Jefferson University Hospital (390174, Philadelphia) quoted Jefferson's New Jersey
    # section: "100% NJ Charity Care (free care)" is New Jersey's program, not Pennsylvania's.
    nj = (
        "Patients with family gross income less than or equal to 200% of Federal Poverty Level "
        '("FPL ") are eligible for 100% NJ Charity Care (free care).'
    )
    sheet = with_free_limit(200, nj)
    pa = sheet.model_copy(update={"hospital": sheet.hospital.model_copy(update={"state": "PA"})})
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + nj + "\n"}
    assert (free, OTHER_STATE_REASON) in verify_sheet(pa, docs).rejected
    nj_sheet = sheet.model_copy(
        update={"hospital": sheet.hospital.model_copy(update={"state": "NJ"})}
    )
    assert not any(p == free for p, _ in verify_sheet(nj_sheet, docs).rejected)
    # Free care said plainly, or as a sliding scale that starts with free care, stays.
    for quote in (
        "Patients with family income at or below 200% of the Federal Poverty Level receive free "
        "care, and a sliding scale applies above it.",
        "Charity Care: The hospital bill amount that the patient is responsible for will be "
        "forgiven when an income level is 200% percent or less of the FPL.",
    ):
        docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
        assert not any(
            p == free for p, _ in verify_sheet(with_free_limit(200, quote), docs).rejected
        ), quote


def test_the_top_of_a_later_band_is_no_free_care_limit():
    from waive.atlas.verify import FREE_LIMIT_LATER_BAND_REASON

    # AHN Saint Vincent (390009), website check 4: the table "100% Discount 75% Discount Household
    # Members Federal Poverty Level - 100% 200% 201% - 300%" gives free care to 200% and 75% off
    # from 201% to 300%; it was published as free care to 300%.
    quote = "Household Members Federal Poverty Level - 100% 200% 201% - 300%"
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
    report = verify_sheet(with_free_limit(300, quote), docs)
    assert ("eligibility.free_care_max_fpl", FREE_LIMIT_LATER_BAND_REASON) in report.rejected
    # The first band's top stays a limit.
    first = (
        "Federal Poverty Guidelines Financial Assistance Discount 0% – 200% 100% 201% - 250% 80%"
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + first + "\n"}
    report = verify_sheet(with_free_limit(200, first), docs)
    assert not any(p == "eligibility.free_care_max_fpl" for p, _ in report.rejected)


def test_a_tier_lower_bound_accepts_the_written_inclusive_start() -> None:
    from waive.atlas.schema import DiscountTier
    from waive.atlas.verify import _lower_bound_in, value_in_quote

    assert _lower_bound_in(Decimal(200), "above 200% of FPL")
    assert _lower_bound_in(Decimal(200), "201% to 400% of FPL: 50% discount")
    assert _lower_bound_in(Decimal(200), "200.1 to 400% 50%")
    assert _lower_bound_in(Decimal(200), "200.01% - 400% 50%")
    assert not _lower_bound_in(Decimal(200), "250% to 400% of FPL: 50% discount")
    tier = DiscountTier(
        min_fpl_exclusive=Decimal(200), max_fpl_inclusive=Decimal(400), discount_percent=Decimal(50)
    )
    assert value_in_quote([tier], "201% to 400% of FPL: 50% discount")
    assert not value_in_quote([tier], "201% to 400% of FPL: 60% discount")


def test_a_multi_span_quote_is_found_when_every_span_is() -> None:
    from waive.atlas.verify import quote_found

    document = "Income 0 to 200% of FPL: free care. Income 201% to 400% of FPL: 50% discount."
    assert quote_found("0 to 200% of FPL: free care || 201% to 400% of FPL: 50% discount", document)
    assert not quote_found(
        "0 to 200% of FPL: free care || 401% to 500% of FPL: 25% discount", document
    )
    assert not quote_found(" || ", document)


def test_assistance_that_may_reach_up_to_100_percent_is_a_limit_not_free_care():
    from waive.atlas.verify import CEILING_REASON, quotes_assistance_ceiling

    free = "eligibility.free_care_max_fpl"
    # Decision 7.12c-1 (owner, 2026-10-23, option B): each of these promises at most full help,
    # and only maybe, so its income figure is a limit on assistance, not a free-care band.
    for value, quote in (
        (
            400,
            "If your gross (total) family income is no higher than 400 percent of the "
            "[Federal Poverty Level (FPL)](https://syfphr.oshpd.ca.gov/), you may receive a "
            "discount of up to 100 percent on the services you received.",
        ),
        (
            200,
            "If your family adjusted income is less than 200% of federal poverty guidelines, you "
            "may be eligible for up to a 100% discount.",
        ),
        (
            240,
            "If the patient's income is between 200%-240% of the Federal Poverty Income "
            "Guidelines they may qualify for Financial Assistance up to 100% of their hospital "
            "and clinic bills.",
        ),
    ):
        assert quotes_assistance_ceiling(quote), quote
        docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
        assert (free, CEILING_REASON) in verify_sheet(with_free_limit(value, quote), docs).rejected
    # No "may", or free care said in so many words: still free care.
    for value, quote in (
        (
            200,
            "Any patient whose Family Income is at or below 200% of the FPL, including, without "
            "limitation, any Uninsured or Underinsured patient, is eligible to receive Financial "
            "Assistance up to a 100% discount from his or her account balance for eligible "
            "services provided to the patient after payment, if any, by any third-party(ies).",
        ),
        (
            150,
            "Patients who are uninsured or underinsured and have a family income at or below 150% "
            "of the Federal Poverty Guidelines (FPG) may receive free care (a 100% discount).",
        ),
        (
            200,
            "Patients at or below 200% of the poverty guidelines may receive free care, a discount "
            "of up to 100% of charges.",
        ),
    ):
        assert not quotes_assistance_ceiling(quote), quote
        docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
        assert not any(
            p == free for p, _ in verify_sheet(with_free_limit(value, quote), docs).rejected
        ), quote


# Discount tables the publication audit (2026-10-24) found misread: rules R1', R2, R9, R10 and
# R11. A quote named for a hospital is the one it published, or its policy's own text.
CECIL_HARDSHIP = (
    "Patients with household income between 401-450% of FPL and with a financial hardship will "
    "receive a 40% adjustment. Patients with household income between 451-500% will receive a 35% "
    "adjustment."
)
MASS_HEALTH_PARTIAL = (
    "Patients whose MAGI Household Income or Medical Hardship Family Countable Income is between "
    "150.1% and 300% of the FPL receive a 20% discount."
)
UNITYPOINT_AGB_TABLE = (
    "2.3 Hospital bills will be further reduced by the following amounts for patients in \n"
    "each FPIG category below:   \n0-200% of FPIG :  100% discount off AGB \n"
    "201-225% of FPIG :  65% discount off AGB \n226-250% of FPIG :  45% discount off AGB \n"
    "251-300% of FPIG :  25% discount off AGB \n301-400% of FPIG :  5% discount off AGB"
)
LAKEWOOD_TIERS = (
    "B. 0-100% FPL – patient service fee\n1. Outpatient office visit $5\n"
    "2. Emergency Department $10\n3. Inpatient 100% financial assistance\n"
    "C. 101-300% FPL – patient service fee\n1. Outpatient office visit $25\n"
    "2. Emergency Department $50\n3. Inpatient $100 per inpatient day\n"
    "D. 301-400% FPL: Services will be discounted by the current Uninsured Discount amount, with "
    "an additional 25% discount on the remaining balance"
)
HENRY_FORD_INSURED_TABLE = (
    "Household Income Discount Off of Balance Due\n351% - 400% of the FPL 25%\n"
    "301% - 350% of the FPL 50%\n251% - 300% of the FPL 75%\n<250% of the FPL 100%"
)
HENRY_FORD_TABLES = (
    "Sliding Scale Discount Tables: \nUninsured Patients: \nFor qualifying uninsured patients "
    "with incomes less than 400% of FPL, patient responsibility is adjusted to \nthe percentage of "
    "the Medicare allowable amount based on the table below: \n  Household Income % of Medicare "
    "Rate \n351% - 400% of the FPL 91% \n301% - 350% of the FPL 61% \n251% - 300% of the FPL 30% "
    "\n<250% of the FPL 0% \nQualifying uninsured patients with incomes below 250% are given a "
    "100% discount \nInsured Patients: \nFor qualifying insured patients with incomes less than "
    "400% of FPL, patient responsibility is discounted \nbased on the table below \n"
    + HENRY_FORD_INSURED_TABLE
)
HENRY_FORD_BANDS = [(250, 300, 75), (300, 350, 50), (350, 400, 25)]
HEART_OF_TEXAS_TABLE = (
    "Family Income as % of FPG Discount Patient LIability Up to 300% of FPG 100% 0% Over 300% & "
    "up to 350% 75% 25%"
)
HEART_OF_TEXAS_TERMS = (
    "2. Patients whose family income is above 300% but not more than 350% of the FPL are eligible "
    "to receive services at amounts no greater than the amounts generally billed to (received by "
    "the hospital for) commercially insured [or Medicare] patients; Current levels of discount and "
    "patient liability are: " + HEART_OF_TEXAS_TABLE
)
ALEXIAN_TABLE = (
    "(FPL – Federal Poverty Level Income) Uninsured Patient Sliding Scale % Insured Patient "
    "Sliding Scale % 0% - 250% FPL 100% 0% - 250% FPL 100% 251% - 300% FPL 95% 251% - 300% FPL "
    "95% 301% - 400% FPL 90% 301% - 400% FPL 90% 401% - 600% FPL 85%"
)
MEDSTAR_REDUCED_COST_TABLE = (
    "Financial Assistance Level  \nFree / Reduced-Cost Care  \n\nAdjusted Percentage of  \n"
    "Poverty Level  \n\nHSCRC-Regulated  \nServices  \nWashington Hospitals,  \n"
    "Hospital-Based Physician  \nPractices, and non-HSCRC  \nRegulated Services  \n"
    "0% to 200% 100% 100%  \n201% to 250% 75% % 80%  \n251% to 300% 60% 60%  \n"
    "301% to 350%   40%  \n351% to 400%    20%"
)
MEDSTAR_HSCRC_COLUMN = [(200, 250, 75), (250, 300, 60), (300, 350, 40), (350, 400, 20)]
MEDSTAR_WASHINGTON_COLUMN = [(200, 250, 80), (250, 300, 60), (300, 350, 40), (350, 400, 20)]
TUFTS_SERVICE_TABLE = (
    "Family Size\n\n100% FPL\nUp to\n150% FPL\nUp to\n300% FPL\nGreater than\n301% FPL\n"
    "1 $13,596 $20,388 $40,776 $40,777\n2 $18,312 $27,468 $54,936 $54,937\n"
    "3 $23,040 $34,548 $69,096 $69,097\n4 $27,756 $41,628 $83,256 $83,257\n"
    "5 $32,472 $48,708 $97,416 $97,417\n6 $37,200 $55,788 $111,576 $111,577\n"
    "7 $41,916 $62,868 $125,736 $125,737\n8 $46,632 $69,948 $139,896 $139,897\n"
    "Each Person > 8 $4,728 $7,080 $14,160 $14,161\n\nTM Lowell General Hospital\n"
    "Inpatient Discount\n100% 63.28% 30%\nTM Lowell General Hospital\nOutpatient Discount \n"
    "70.54%\n\nTM Melrose Wakefield Hospital\nInpatient Discount\n100% 36.84% 30%\n"
    "TM Melrose Wakefield Hospital\nOutpatient Discount\n65.91%\n\n"
    "TM Tufts Medical Center Hospital\nInpatient Discount\n100% 49.50% 30%\n"
    "TM Tufts Medical Center Hospital\nOutpatient Discount\n69.50%"
)
BERKSHIRE_SERVICE_TABLE = (
    "Family Income as % of FPG\nBerkshire Medical Center\nFairview Hospital\nInpatient\n"
    "Outpatient\nInpatient\nOutpatient\n0 – 400\n46.07%\n63.14%\n48.58%\n53.17%"
)
ONE_TABLE_FOR_BOTH = (
    "Inpatient and outpatient services will be discounted by the following percentages: "
    "201-250% 80%"
)
GRANDVIEW_SPANS = (
    "Grandview Hospital 16% 95% 89% 84% 84% || Federal Poverty Level 251-300% 301-350% 351-400% "
    "Catastrophic"
)
UVM_UNINSURED = (
    "Eligible uninsured patients with modified adjusted gross household income between 250% and "
    "400% of the FPLG shall receive an additional 40% discount from the amount generally billed "
    "for the services received."
)
UVM_AWARDS = (
    UVM_UNINSURED + "\n• Eligible patients with insurance or other coverage for the services "
    "delivered and with household income between 250% and 400% of the FPLG shall receive a n "
    "additional 40% discount on the patient’s out-of-pocket costs, after insurance \npayments or "
    "payments from other coverage."
)
DARTMOUTH_INSURED_TIERS = (
    "For insured patients whose household income is: •  251%-300% of FPL, the discount will be 75% "
    "•  301%-350% of FPL, the discount will be 50% •  351%-400% of FPL, the discount will be 40%"
)
DARTMOUTH_AWARDS = (
    "If an individual is approved for financial assistance, the amount of such assistance to be "
    "\nprovided for applicable care will be as follows: \nInsured patients: Insured patients shall "
    "have a discount applied to their out-of-pocket \nexpenses. \n \nFor insured patients whose "
    "household income is at or below 250% of FPL, we will \nwaive (i.e., 100% discount) all "
    "out-of-pocket costs for emergency and medically \nnecessary services rendered (i.e., the care "
    "is free). For insured patients whose household \nincome is: \n•  251%-300% of FPL, the "
    "discount will be 75% \n•  301%-350% of FPL, the discount will be 50% \n•  351%-400% of FPL, "
    "the discount will be 40% \n \nUninsured patients: Uninsured patients who are eligible for "
    "financial assistance shall \nhave a discount applied to the amount generally billed for the "
    "emergency and medically \nnecessary services rendered. \n \nFor uninsured patients whose "
    "household income is at or below 250% of FPL, we will \nwaive (i.e., 100% discount) the amount "
    "generally billed for emergency and medically \nnecessary services rendered (i.e., the care is "
    "free). For uninsured patients whose household \nincome is: \n•  251%-300% of FPL, the "
    "discount will be 75% \n•   301%-350% of FPL, the discount will be 50% \n• 351%-400% of FPL, "
    "the discount will be 40% \n \nIn catastrophic situations, for uninsured or insured patients: "
    "If the total amount owed for emergency \nand medically necessary services rendered exceeds "
    "20% of the household income, then the amount \nowed shall be reduced so that it is equal to "
    "20% of the patient’s household’s \nincome."
)

# Novant Health: the uninsured paragraph, then the insured one, whose table its hospitals quoted
# with its heading (340014, 340171), from its lead-in (340158) or alone (340015, 340053).
NOVANT_UNINSURED = (
    "Uninsured Patients. Uninsured Patients meeting the requirements above and any uninsured "
    "patients presumed to be eligible to receive Financial Assistance under this Policy will obtain "
    "a 100% adjustment to any charges for services covered under this Policy. "
)
NOVANT_INSURED_TABLE = (
    "Income below 200% of FPL: 100% discount. Income between 200%-250% of FPL: 75% discount. "
    "Income between 250%-300% FPL: 50% discount."
)
NOVANT_INSURED_PARAGRAPH = (
    "Insured patients meeting the requirements above and any insured patients presumed to be "
    "eligible to receive Financial Assistance under this Policy will obtain a discount on the "
    "applicable patient responsibility (minus copays) as follows: " + NOVANT_INSURED_TABLE
)
NOVANT_INSURED_HEADED = (
    "Insured Patients. FOR NORTH CAROLINA RESIDENTS ONLY: " + NOVANT_INSURED_PARAGRAPH
)
NOVANT_AWARDS = "B. Financial Assistance. " + NOVANT_UNINSURED + NOVANT_INSURED_HEADED
INSURED_HELP = "Insured Patients: Insured patients receive help with copays and deductibles. "
UNINSURED_FIRST = (
    "Uninsured Patients: Uninsured patients with income at or below 300% of FPL receive a 100% "
    "adjustment. "
)
DARTMOUTH_BANDS = [(250, 300, 75), (300, 350, 50), (350, 400, 40)]
# The same policy with the uninsured 351-400% band at another discount, or left out.
_DARTMOUTH_LAST_UNINSURED = "• 351%-400% of FPL, the discount will be 40% \n \nIn catastrophic"
DARTMOUTH_UNINSURED_30 = DARTMOUTH_AWARDS.replace(
    _DARTMOUTH_LAST_UNINSURED, _DARTMOUTH_LAST_UNINSURED.replace("40%", "30%")
)
DARTMOUTH_UNINSURED_SHORT = DARTMOUTH_AWARDS.replace(
    _DARTMOUTH_LAST_UNINSURED, "\n \nIn catastrophic"
)


def with_tiers_in(quote, bands, state):
    sheet = with_tiers_quote(quote, bands)
    return sheet.model_copy(update={"hospital": sheet.hospital.model_copy(update={"state": state})})


_HARDSHIP_TIER_CASES = [
    # Union Hospital of Cecil County (210032): the 401-450% band needs a financial hardship
    # (Maryland's reduced-cost care for medical debt); both bands were published as income bands.
    (CECIL_HARDSHIP, [(400, 450, 40), (450, 500, 35)], True),
    ("Patients with a medical hardship and income between 301% and 500% of the FPL receive a 50% "
     "discount.", [(300, 500, 50)], True),
    ("Patients with medical debt above 25% of family income and income between 401% and 500% of "
     "the FPL receive a 50% discount.", [(400, 500, 50)], True),
    ("Patients with catastrophic medical expenses and income between 401% and 500% of the FPL "
     "receive a 30% discount.", [(400, 500, 30)], True),
    # MassHealth's "Medical Hardship Family Countable Income" is an income measure, no condition.
    (MASS_HEALTH_PARTIAL, [(150, 300, 20)], False),
    (UNITYPOINT_AGB_TABLE, [(200, 225, 65), (225, 250, 45), (250, 300, 25), (300, 400, 5)], False),
    # The hardship sentence states none of the tiers' discounts.
    ("Patients with a financial hardship may apply for further help. Patients between 201% and "
     "300% of the FPL receive a 50% discount.", [(200, 300, 50)], False),
    # UCHealth Grandview (060130): the spans are two rows of one table, so its "Catastrophic"
    # column header conditions none of the income tiers.
    (GRANDVIEW_SPANS, [(250, 300, 95), (300, 350, 89), (350, 400, 84)], False),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "bands", "expected"), _HARDSHIP_TIER_CASES)
def test_tiers_need_hardship(quote, bands, expected):
    from waive.atlas.verify import tiers_need_hardship

    assert tiers_need_hardship(quote, tiers_of(bands)) is expected


_ADDITIONAL_TIER_CASES = [
    # University Health Lakewood (260102): the 301-400% band gets the uninsured discount first and
    # 25% more on what is left, so 25 is not that band's discount.
    (LAKEWOOD_TIERS, [(300, 400, 25)], True),
    ("Patients between 301% and 400% of the FPL receive an additional 20 percent reduction after "
     "the self-pay discount.", [(300, 400, 20)], True),
    ("Patients between 201% and 300% of FPL receive a 50% discount. Add $5,680 for each "
     "additional person.", [(200, 300, 50)], False),
    # The added discount is not a stored tier's.
    ("Patients between 201% and 300% of the FPL receive a 75% discount, and an additional 10% "
     "discount for prompt payment.", [(200, 300, 75)], False),
    # UVM Health (470001, 470003) bases every uninsured award on the amount generally billed and
    # every insured one on the patient's out-of-pocket costs, so 40 is the band's own discount,
    # read like UnityPoint's "65% discount off AGB".
    (UVM_UNINSURED, [(250, 400, 40)], False),
    (UVM_AWARDS, [(250, 400, 40)], False),
    ("Patients between 201% and 300% of the FPL receive an additional 20% off AGB.",
     [(200, 300, 20)], False),
    ("Patients between 201% and 300% of the FPL receive an additional 20% discount off the "
     "self-pay rate.", [(200, 300, 20)], True),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "bands", "expected"), _ADDITIONAL_TIER_CASES)
def test_tier_is_additional(quote, bands, expected):
    from waive.atlas.verify import tier_is_additional

    assert tier_is_additional(quote, tiers_of(bands)) is expected


_INSURED_TABLE_CASES = [
    # Henry Ford (230047, 230053, 230092, 230302): the "Discount Off of Balance Due" table follows
    # "Insured Patients: For qualifying insured patients"; uninsured patients have their own table.
    (HENRY_FORD_INSURED_TABLE, HENRY_FORD_TABLES, True),
    (HENRY_FORD_INSURED_TABLE, "Insured Patients:\n" + HENRY_FORD_INSURED_TABLE, True),
    (HENRY_FORD_INSURED_TABLE, "Financial assistance is available to both uninsured and insured "
     "patients. Discounts are based on the table below: \n" + HENRY_FORD_INSURED_TABLE, False),
    # Heart of Texas (451348): the AGB clause's "commercially insured patients" introduces no table.
    (HEART_OF_TEXAS_TABLE, HEART_OF_TEXAS_TERMS, False),
    # Alexian Brothers (140258): the quote has an uninsured column of its own.
    (ALEXIAN_TABLE, "The sliding scale discount is as follows: " + ALEXIAN_TABLE, False),
    # The quote is not in the document: nothing comes before it.
    (HENRY_FORD_INSURED_TABLE, "Insured Patients: For qualifying insured patients the table "
     "below applies.", False),
    # Dartmouth Health (301304, 301305, 471302): the quote is the insured paragraph.
    (DARTMOUTH_INSURED_TIERS, DARTMOUTH_AWARDS, True),
    # An "Insured Patients:" heading before a table with an uninsured column of its own: the
    # quote names both populations (Alexian Brothers' two-column table, 140258).
    (ALEXIAN_TABLE, "Insured Patients:\n" + ALEXIAN_TABLE, False),
    # The last population named before the table is uninsured patients, after an insured heading
    # that leads nowhere.
    (HENRY_FORD_INSURED_TABLE, "The discounts are below. Insured Patients: N/A. Uninsured "
     "Patients:\n" + HENRY_FORD_INSURED_TABLE, False),
    # A lead-in for both populations names no insured-only table, right after an insured heading
    # too.
    (HENRY_FORD_INSURED_TABLE, "For qualifying uninsured or insured patients the table below "
     "applies:\n" + HENRY_FORD_INSURED_TABLE, False),
    (HENRY_FORD_INSURED_TABLE, "Insured Patients. Uninsured & Insured Patients:\n"
     + HENRY_FORD_INSURED_TABLE, False),
    # Not caught (7.17.10, ruled 2026-10-24): Novant 340015 and 340053 quote the table after
    # "... and any insured patients presumed to be eligible ... as follows:", and 340014 and 340171
    # quote it from its own "Insured Patients." heading. Six review rounds found that every
    # widening that catches them also rejects tables for everyone; they stay held for the owner.
    # Novant Health Brunswick (340158): the quote starts at the lead-in's first sentence.
    (NOVANT_INSURED_PARAGRAPH, NOVANT_AWARDS, True),
    # The only insured patients named since the uninsured paragraph are the amounts-generally-billed
    # clause's, which introduce no table.
    (NOVANT_INSURED_TABLE, NOVANT_UNINSURED + "Amounts generally billed are based on claims for "
     "commercially insured patients. The discount scale is as follows: " + NOVANT_INSURED_TABLE,
     False),
    # An insured heading in the quote, then a lead-in for both populations: the quote names
    # uninsured patients.
    ("Insured Patients. Uninsured and insured patients receive the following: "
     + NOVANT_INSURED_TABLE, NOVANT_UNINSURED + "Insured Patients. Uninsured and insured patients "
     "receive the following: " + NOVANT_INSURED_TABLE, False),
    # An insured heading, then another population's section, "insured or not", or the
    # amounts-generally-billed clause's commercially insured patients (reviews of 7.17.10): the
    # last population named before the table is no insured lead-in. A look-back that starts
    # inside "Uninsured" reads no heading from its tail.
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients receive a discount on copays and "
     "deductibles. Non-Insured Patients: The following discounts apply: " + NOVANT_INSURED_TABLE,
     False),
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients receive a discount on copays and "
     "deductibles. Patients Who Are Not Insured: The following discounts apply: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients who qualify may have copays, "
     "deductibles and coinsurance reduced. Discount Schedule: The discounts below apply to every "
     "eligible patient, insured or not: " + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients may receive help with their "
     "balance after insurance. Amounts Generally Billed: No eligible patient is charged more than "
     "amounts generally billed to commercially insured patients. Discount Schedule: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients receive help with copays and "
     "deductibles. Self-Pay Patients: Self-pay patients, like insured patients, receive the "
     "discounts below: " + NOVANT_INSURED_TABLE, False),
    # The 250 characters before the table start inside "Uninsured": its tail is no insured heading.
    (NOVANT_INSURED_TABLE, "B. Discounts. Uninsured patients receive discounts off the amount "
     "generally billed, computed each year by the look-back method from claims allowed by Medicare "
     "and private insurers for commercially insured patients during the past year. The discounts "
     "are as follows: " + NOVANT_INSURED_TABLE, False),
    # Thirty characters before "the insured patients" start inside "Uninsured": both get the table.
    (NOVANT_INSURED_TABLE, "Discounts. Uninsured patients and also the insured patients receive "
     "these discounts: " + NOVANT_INSURED_TABLE, False),
    # Self-pay balances, non-insured services and insured patients named again right after an
    # insured heading still make an insured-only table (reviews of 7.17.10).
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For qualifying insured patients, the "
     "self-pay balance after insurance is discounted as follows: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For qualifying insured patients, the "
     "remaining self-pay portion is discounted as follows: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For insured patients, non-insured "
     "services are discounted as follows: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "B. Insured Patients: If insured patients qualify, the "
     "discount is as follows: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "B. Insured Patients: Qualified insured patients "
     "receive the following discount: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "B. Insured Patients: insured balances are discounted "
     "as follows: " + NOVANT_INSURED_TABLE, True),
    # Insured patients named among everyone the table is for, after an insured heading.
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients must apply within 240 days of the "
     "first bill. Discount Schedule: The schedule below applies to all patients, including the "
     "insured patients described above: " + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients must apply within 240 days. All "
     "Patients: The discounts below apply to every patient, as well as to the insured patients: "
     + NOVANT_INSURED_TABLE, False),
    # The amounts-generally-billed clause names insured patients without "commercially".
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients receive help with copays. Amounts "
     "Generally Billed: No eligible patient is charged more than amounts billed to insured "
     "patients. Discount Schedule: " + NOVANT_INSURED_TABLE, False),
    # An insured heading, then a later sentence for other patients or for everyone (reviews of
    # 7.17.10): the last population named before the table decides.
    (NOVANT_INSURED_TABLE, INSURED_HELP + "Discount Schedule: The discounts below apply regardless of whether a patient is insured: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, INSURED_HELP + "Discount Schedule: The discounts below apply to a patient whether or not insured: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, INSURED_HELP + "Patients without insurance receive the same discounts as insured patients, as follows: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, INSURED_HELP + "Discount Schedule: The following discounts apply to patients excluding insured patients: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, INSURED_HELP + "Patients Not Insured: The following discounts apply: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, INSURED_HELP + "Patients who were not insured on the date of service receive the following discounts: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, INSURED_HELP + "Discount Schedule: These discounts are available to insured patients and to patients without insurance: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, INSURED_HELP + "Discount Schedule: Every eligible patient, even if insured, receives the following discount: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients may receive help with their "
     "balance after insurance. Amounts Generally Billed: No eligible patient is charged more than "
     "amounts generally billed to commercially-insured patients. Discount Schedule: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, "Insured Patients: Insured patients may receive help with their "
     "balance after insurance. Amounts Generally Billed: No eligible patient is charged more than "
     "amounts generally billed to privately-insured patients. Discount Schedule: "
     + NOVANT_INSURED_TABLE, False),
    # A patient's balance or responsibility in the lead-in names no one else.
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For qualifying insured "
     "patients, each patient's out-of-pocket balance is discounted as follows: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For qualifying insured "
     "patients, all patient responsibility is discounted as follows: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For qualifying insured "
     "patients, every patient balance after insurance is discounted as follows: " + NOVANT_INSURED_TABLE, True),
    # Insured-only tables the rule catches (reviews of 7.17.10).
    (NOVANT_INSURED_TABLE, NOVANT_AWARDS.split("Insured Patients.")[0] + "Insured Patients. "
     "Eligible insured patients meeting the requirements above will obtain a discount on the "
     "applicable patient responsibility (minus copays) as follows: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For qualifying insured patients, "
     "the self-pay patient balance remaining after insurance is discounted as follows: "
     + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients. For fully insured patients the "
     "discount is as follows: " + NOVANT_INSURED_TABLE, True),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For qualifying insured patients, "
     "the hospital will discount the amount owed after insurance. All patients must apply within "
     "240 days. " + NOVANT_INSURED_TABLE, True),
    # Tables for everyone the rule keeps (reviews of 7.17.10): an insured
    # sentence inside the quote's own words, an amounts-generally-billed clause, a quote joined
    # from a title and the rows, self-pay and insured patients alike.
    ("Insured patients may also qualify for financial assistance. Discounts are based on household "
     "income as follows: " + NOVANT_INSURED_TABLE, "Financial Assistance Discounts. Insured "
     "patients may also qualify for financial assistance. Discounts are based on household income "
     "as follows: " + NOVANT_INSURED_TABLE, False),
    ("No patient eligible for financial assistance will be charged more than the amounts generally "
     "billed for insured patients. Eligible patients receive the following discounts: "
     + NOVANT_INSURED_TABLE, "Discounts. No patient eligible for financial assistance will be "
     "charged more than the amounts generally billed for insured patients. Eligible patients "
     "receive the following discounts: " + NOVANT_INSURED_TABLE, False),
    ("Sliding Fee Scale || " + NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: Insured "
     "patients may receive a discount under the Sliding Fee Scale on their balance after "
     "insurance. Sliding Fee Scale\nThe following scale applies to every eligible patient:\n"
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: The following sliding scale "
     "applies to self-pay and insured patients alike: " + NOVANT_INSURED_TABLE, False),
    # A quote that opens with an insured heading, then gives the table to every patient.
    ("Insured Patients: Insured patients receive help with copays. All patients receive the "
     "following discounts: " + NOVANT_INSURED_TABLE, NOVANT_UNINSURED + "Insured Patients: Insured "
     "patients receive help with copays. All patients receive the following discounts: "
     + NOVANT_INSURED_TABLE, False),
    # Tables for everyone or for others the rule keeps (reviews of 7.17.10): a quote that opens
    # with an insured heading, then names others; an insured lead-in
    # whose sentence also names others, or that a later sentence follows; bullets; an
    # amounts-generally-billed clause at the window's edge.
    ("Insured Patients: Insured patients receive a discount on copays and deductibles. Non-Insured Patients: The following discounts apply: "
     + NOVANT_INSURED_TABLE, "Insured Patients: Insured patients receive a discount on copays and deductibles. Non-Insured Patients: The following discounts apply: "
     + NOVANT_INSURED_TABLE, False),
    ("Insured Patients: Insured patients must apply within 240 days of the first bill. Discount Schedule: The schedule below applies to all patients, including the insured patients described above: "
     + NOVANT_INSURED_TABLE, "Insured Patients: Insured patients must apply within 240 days of the first bill. Discount Schedule: The schedule below applies to all patients, including the insured patients described above: "
     + NOVANT_INSURED_TABLE, False),
    ("Insured Patients: Insured patients are eligible for the same discounts as all other patients, as follows: "
     + NOVANT_INSURED_TABLE, "Uninsured Patients: Uninsured patients may apply for financial assistance for their total charges. "
     "Insured Patients: Insured patients are eligible for the same discounts as all other patients, as follows: " + NOVANT_INSURED_TABLE, False),
    ("Insured Patients: Insured patients receive the discounts that apply to any eligible patient: "
     + NOVANT_INSURED_TABLE, "Uninsured Patients: Uninsured patients may apply for financial assistance for their total charges. "
     "Insured Patients: Insured patients receive the discounts that apply to any eligible patient: " + NOVANT_INSURED_TABLE, False),
    ("Insured Patients: Discounts apply to everyone who qualifies: "
     + NOVANT_INSURED_TABLE, "Uninsured Patients: Uninsured patients may apply for financial assistance for their total charges. "
     "Insured Patients: Discounts apply to everyone who qualifies: " + NOVANT_INSURED_TABLE, False),
    ("Insured Patients: Insured patients receive discounts regardless of insurance status: "
     + NOVANT_INSURED_TABLE, "Uninsured Patients: Uninsured patients may apply for financial assistance for their total charges. "
     "Insured Patients: Insured patients receive discounts regardless of insurance status: " + NOVANT_INSURED_TABLE, False),
    ("Insured Patients: Insured patients and patients without insurance receive the following discounts: "
     + NOVANT_INSURED_TABLE, "Uninsured Patients: Uninsured patients may apply for financial assistance for their total charges. "
     "Insured Patients: Insured patients and patients without insurance receive the following discounts: " + NOVANT_INSURED_TABLE, False),
    ("Insured Patients: " + NOVANT_INSURED_TABLE, "Discounts. Uninsured and Insured Patients: " + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, "No eligible patient pays more than amounts generally billed for insured patients. "
     + "x" * 199 + " The discounts are as follows: " + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured patients and self-pay patients meeting the requirements above and any insured patients presumed to be eligible will obtain the following discount: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured patients meeting the requirements above, patients without insurance, and any insured patients presumed to be eligible will obtain the following discount: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured patients meeting the requirements above and any insured patients presumed eligible receive help with copays and deductibles. Patients with no insurance receive the following discounts: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients\n• For eligible insured patients, copays are reduced\n• Deductibles are reduced and all insured patients are billed at AGB\nDiscount Schedule for All Patients\n"
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured patients meeting the requirements above and any insured patients presumed eligible, as well as patients regardless of insurance status, will obtain a discount as follows: "
     + NOVANT_INSURED_TABLE, False),
    (NOVANT_INSURED_TABLE, UNINSURED_FIRST + "Insured Patients: For qualifying insured patients, copays are reduced, and all insured patients are billed no more than AGB. Patients without insurance receive the following discounts: "
     + NOVANT_INSURED_TABLE, False),
]  # fmt: skip


def test_a_lead_window_starting_inside_uninsured_reads_no_insured_heading():
    """The 250 characters before the table start inside "Uninsured", with no other population
    named after it: its tail "insured patients" is no heading of an insured table."""
    from waive.atlas.verify import insured_only_table, normalize

    opening = "Uninsured patients receive the discounts in this section. "
    tail = " The discounts are as follows: "
    filler = "x" * (252 - len(opening) - len(tail))
    document = opening + filler + tail + NOVANT_INSURED_TABLE
    text = normalize(document)
    assert text.find(normalize(NOVANT_INSURED_TABLE)) - text.find("uninsured") == 252
    assert insured_only_table(NOVANT_INSURED_TABLE, document) is False


@pytest.mark.parametrize(("quote", "document", "expected"), _INSURED_TABLE_CASES)
def test_insured_only_table(quote, document, expected):
    from waive.atlas.verify import insured_only_table

    assert insured_only_table(quote, document) is expected


_SAME_TIERS_CASES = [
    # Dartmouth Health's policy gives uninsured patients the insured patients' 75/50/40 for the
    # same bands, so the insured paragraph's tiers are everyone's.
    (DARTMOUTH_AWARDS, DARTMOUTH_BANDS, True),
    # Henry Ford's uninsured patients pay a share of the Medicare rate instead.
    (HENRY_FORD_TABLES, HENRY_FORD_BANDS, False),
    (DARTMOUTH_UNINSURED_30, DARTMOUTH_BANDS, False),
    (DARTMOUTH_UNINSURED_SHORT, DARTMOUTH_BANDS, False),
    (DARTMOUTH_AWARDS, [], False),
]


@pytest.mark.parametrize(("document", "bands", "expected"), _SAME_TIERS_CASES)
def test_uninsured_get_same_tiers(document, bands, expected):
    from waive.atlas.verify import uninsured_get_same_tiers

    assert DARTMOUTH_UNINSURED_30 != DARTMOUTH_AWARDS != DARTMOUTH_UNINSURED_SHORT
    assert uninsured_get_same_tiers(document, tiers_of(bands)) is expected


_REGULATED_COLUMN_CASES = [
    # MedStar Montgomery (210018) and MedStar Southern Maryland (210062) published 80 for the
    # 201-250% band, read from the Washington hospitals' column; a Maryland hospital's is 75.
    (MEDSTAR_REDUCED_COST_TABLE, "MD", MEDSTAR_WASHINGTON_COLUMN, True),
    (MEDSTAR_REDUCED_COST_TABLE, "MD", MEDSTAR_HSCRC_COLUMN, False),
    # A Washington, D.C. hospital (MedStar Washington, 090011) reads the last column.
    (MEDSTAR_REDUCED_COST_TABLE, "DC", MEDSTAR_WASHINGTON_COLUMN, False),
    (MEDSTAR_REDUCED_COST_TABLE, "DC", MEDSTAR_HSCRC_COLUMN, True),
    # Two columns without the HSCRC headers: no rule says which one is the hospital's.
    ("201% to 250% 75% 80%", "MD", [(200, 250, 80)], False),
]


@pytest.mark.parametrize(("quote", "state", "bands", "expected"), _REGULATED_COLUMN_CASES)
def test_wrong_regulated_column(quote, state, bands, expected):
    from waive.atlas.verify import wrong_regulated_column

    assert wrong_regulated_column(quote, state, tiers_of(bands)) is expected


_SPLIT_BY_SERVICE_CASES = [
    # Tufts Medical Center (220116) published 30% for 150-300%, one hospital's inpatient column;
    # its outpatients get 69.50%. Berkshire Medical Center (220046) published 46.07%, its
    # inpatient column; outpatients get 63.14%.
    (TUFTS_SERVICE_TABLE, True),
    (BERKSHIRE_SERVICE_TABLE, True),
    ("Income In-patient: Out-patient 201-300% 50% 60%", True),
    (ONE_TABLE_FOR_BOTH, False),
    (LAKEWOOD_TIERS, False),
]


@pytest.mark.parametrize(("quote", "expected"), _SPLIT_BY_SERVICE_CASES)
def test_tiers_split_by_service(quote, expected):
    from waive.atlas.verify import tiers_split_by_service

    assert tiers_split_by_service(quote) is expected


# --- a discount table with a column for each size of bill (audit 2, table structure) -------------
# Columbus Community Hospital (521338, WI) published 70/60/57/57, the "$ 1 - 1000" column of a
# table whose discount depends on both the income band and the size of the bill. Henry Mayo
# Newhall's grid (050624) stays the owner's call from 7.17, and Madison Valley's horizontal scale
# (271329) goes to the upheld findings: neither of their rules is ported. Passages of stored
# documents are copied from the atlas by a script, characters outside ASCII as escapes.

# fap-28b5f633119f7434: Prairie Ridge Health's Community Care Program, cited by Columbus
# Community Hospital (521338), around item 4's sliding scale.
PRAIRIE_RIDGE_POLICY = (
    "3. Patients whose family income exceeds 400% of the FPL may be eligible to receive \n"
    "discounted rates on a case-by-case basis based on their specific circumstances, such as\n"
    "\n"
    "Community Care Program - Page 6 of 8 \n"
    " \n"
    "catastrophic illness or medical indigence, at the discretion of PRH; however the \n"
    "discounted rates shall not be greater than the amounts generally billed to (received by \n"
    "PRH for) patients covered by Medicare, Medicaid and all private health insurers. \n"
    "4. The sliding scale used, and the discount percentages, is as follows: \n"
    " \n"
    "Income as Discount Discount Discount Discount \n"
    "Percent of Federal   Amount Over Amount Over Amount Over \n"
    "Poverty Guidelines $ 1 \u2013 1000 $ 1001 \u2013 3500 $ 3501 \u2013 10,000 $ 10,000+ \n"
    "400% or greater 0% 0% 0% 0% \n"
    "351% - 400% 57% 57% 65% 100% \n"
    "301% - 350% 57% 60% 80% 100% \n"
    "251% - 300% 60% 70% 90% 100% \n"
    "201% - 250% 70% 85% 95% 100% \n"
    "200% or Less 100% 100% 100% 100% \n"
    " \n"
    "Communication of the Community Care Program to Patients and Within the Community  "
)

# fap-2fee6b2401ab6f51: Madison Valley Medical Center's (271329) policy, around its scale.
MADISON_VALLEY_POLICY = (
    "FPG income level. FPG guidelines are updated in February of each year.\n"
    "\n"
    "Eligibility for financial assistance is determined by the most recently published Federal Poverty \n"
    "Guidelines (FPG). 2023 FPG are listed below. \n"
    " \n"
    "Discount Amount 100% 90% 80% 70%  60% 50% 40% 30% 20% \n"
    " % of FPG 100% 115% 125% 135% 138% 150% 175% 185% 200% 250% \n"
    "Family Size           \n"
    "1  14,580   16,767   18,225   19,683   20,120   21,870   25,515   26,973   29,160   36,450  "
)

# fap-72005f2f88880818: Henry Mayo Newhall's (050624) policy, around Appendix C's grid.
HENRY_MAYO_POLICY = (
    "APPENDIX C \n"
    "\n"
    "SLIDING SCALE FINANCIAL ASSISTANCE \n"
    "\n"
    "Income / Net Asset \n"
    "\n"
    "Levels Discount from Total Charges \n"
    "\n"
    "<\n"
    "\n"
    "$1,000 \n"
    "\n"
    "$1,000 -\n"
    "\n"
    "$2,500 \n"
    "\n"
    "$2,501 -\n"
    "\n"
    "$5,000 \n"
    "\n"
    "$5,001 -\n"
    "\n"
    "$10,000 \n"
    "\n"
    "$10,001 -\n"
    "\n"
    "$25,000 \n"
    "\n"
    "$25,001 -\n"
    "\n"
    "$50,000 \n"
    "\n"
    "$50,001 -\n"
    "\n"
    "$100,000 >$100,000 \n"
    "\n"
    "0 - 200% FPL Net assets: \n"
    "\n"
    "<$100,000 \n"
    "\n"
    "$100,000 -$150,000 \n"
    "\n"
    "$150,001 - 250,000 \n"
    "\n"
    "100% 100% 100% 100% 100% 100% 100% 100% \n"
    "\n"
    "85% 85% 85% 85% 100% 100% 100% 100% \n"
    "\n"
    "75% 75% 75% 75% 75% 100% 100% 100% \n"
    "\n"
    "201 - 400% FPL Net \n"
    "\n"
    "assets: \n"
    "\n"
    "<$100,000 \n"
    "\n"
    "$100,000 -$150,000 \n"
    "\n"
    "$150,001 - 250,000 \n"
    "\n"
    "75% 75% 75% 100% 100% 100% 100% 100% \n"
    "\n"
    "75% 75% 75% 75% 75% 75% 75% 75% \n"
    "\n"
    "50% 50% 50% 50% 50% 50% 50% 50% \n"
    "\n"
    "NOTE: The AGB is the maximum amount that can be collected from patients that qualify for financial "
)

# fap-939ee2e8cfd7d868: Cameron Regional Medical Center's (260057) policy, around its table.
CAMERON_POLICY = (
    "ineligible for any discount. \n"
    " \n"
    "3. Available Discounts.  Using the information provided by the individual as well as \n"
    "information obtained from a credit reporting agency (if available), the Patient \n"
    "Accounts Department shall make an initial determination of  the percentage \n"
    "discount available on the balance owing by the individual ( the amount the \n"
    "individual is actual responsible for paying, i.e., self-pay, co-insurance, deductible) \n"
    "based on the following chart: \n"
    "Available Discount \n"
    "Income Level Account Balance \n"
    "    0 \u2013 100% of FPL <$1,000 $1,001 - $2,500 $2,501 - $5,000 $5,001-$10,000 $10,001 - $25,000 $25,001 - $50,000  >$50,000 \n"
    "101 \u2013 150% of FPL 60% 65% 70% 75% 80% 85% 90% \n"
    "151 \u2013 200% of FPL 50% 55% 60% 65% 70% 75% 80% \n"
    "201 \u2013 250% of FPL 40% 45% 50% 55% 60% 65% 70% \n"
    "251 \u2013 300% of FPL 30% 35% 40% 45% 50% 55% 60% \n"
    " \n"
    "The Administrator/CEO may approve a higher percentage discount for an \n"
    "individual based on documentation of individual or family net worth ( e.g., "
)

# fap-c373295e7f0050d0: Tomah Health's (521320) policy, around its table.
TOMAH_POLICY = (
    "10 $63,480.00  $63,480.00  $126,960.00  $190,440.00  $253,920.00  \n"
    "**FOR FAMILIES OVER 10 MEMBERS, ADD $5,380.00 FOR EACH ADDITIONAL MEMBER** \n"
    " \n"
    "Table II  Income Level \n"
    " \n"
    "Income Level Under \n"
    "$1,000 \n"
    "$1,000 - $2,500 $2,500 - $5,000 $5,000 - \n"
    "$10,000 \n"
    "Over $10,000 \n"
    "      \n"
    "0 \u2013 100% of FPL 100% 100% 100% 100% 100% \n"
    "101% to 200% of FPL 40% 50% 60% 70% 80% \n"
    "201% to 300% of FPL 42% 42% 42% 50% 60% \n"
    "301% to 400% of FPL 42% 42% 42% 42% 42%\n"
    "\n"
    "Tomah Health will make a determination of whether Financial Assistance will be awarded with 10 "
)

# fap-b95c0699bae1032f: MedStar Health's policy (MedStar Franklin Square, 210015), around its table.
MEDSTAR_FRANKLIN_SQUARE_POLICY = (
    "District of Columbia, and northern Virginia residents, regardless of immigration  status.. \n"
    " \n"
    "5.2 Basis for Calculating Amounts Charged to Patients: Free Care or Reduced -Cost Care Sliding Scale Levels: \n"
    " \n"
    " Financial Assistance Level \n"
    "Free / Reduced-Cost Care \n"
    " \n"
    "Adjusted Percentage of \n"
    "Poverty Level \n"
    " \n"
    "HSCRC-Regulated \n"
    "Services \n"
    "Washington Hospitals, \n"
    "Hospital-Based Physician \n"
    "Practices, and non-HSCRC \n"
    "Regulated Services \n"
    "0% to 200% 100% 100% \n"
    "201% to 250% 75% % 80% \n"
    "251% to 300% 60% 60% \n"
    "301% to 350%  40% \n"
    "351% to 400%  20% \n"
    "   \n"
    " \n"
    "5.3 MedStar Health Hospitals and Hospital-Based Physician Practices will comply with IRS 501(r) "
)

# web-2f59dd85b236789e: Mercy's financial-assistance page (Mercy Hospital Kingfisher, 371313).
MERCY_KINGFISHER_PAGE = (
    "Family Size\n"
    "1\n"
    "2\n"
    "3\n"
    "4\n"
    "5\n"
    "6\n"
    "7\n"
    "8\n"
    "9\n"
    "10\n"
    "Level\n"
    "% of Poverty Level\n"
    "Hospital Discount\n"
    "Physician Discount\n"
    "Range\n"
    "Range\n"
    "Range\n"
    "Range\n"
    "Range\n"
    "Range\n"
    "Range\n"
    "Range\n"
    "Range\n"
    "Range\n"
    "I\n"
    "0 - 200%\n"
    "100%\n"
    "100%\n"
    "$0 - $31,920\n"
    "$0 - $43,280\n"
    "$0- $54,640\n"
    "$0 - $66,000\n"
    "$0 - $77,360\n"
    "$0 - $88,720\n"
    "$0 - $100,080\n"
    "$0 - $111,440\n"
    "$0 - $122,800\n"
    "$0 - $134,160\n"
    "II\n"
    "201% - 300%\n"
    "80%\n"
    "70%\n"
    "$31,921-$47,880\n"
    "$43,281-$64,920\n"
    "$54,641- $81,960\n"
    "$66,001-$99,000\n"
    "$77,361-$116,040\n"
    "$88,721-$133,080\n"
    "$100,081-$150,120\n"
    "$111,441-$167,160\n"
    "$122,801-$184,200\n"
    "$134,161-$201,240\n"
    "For family units with more than 10 persons, add $5,680 to household income range for each additional person. *Effective 02.01.2026"
)

# fap-5a96573db187a58f: Madelia Health's (241323) policy, around its sliding fee schedule.
MADELIA_POLICY = (
    "Services (HHS). Eligibility determinations shall be based on the guidelines in effect on the date a \n"
    "completed Financial Assistance application is received unless otherwise required by applicable \n"
    "law. \n"
    " \n"
    "Sliding Fee Discount Schedule \n"
    "Household Income \n"
    "(% of Federal \n"
    "Poverty Guidelines) \n"
    "Financial Assistance Patient Responsibility \n"
    "Up to 200% FPG 100% Discount 0% \n"
    "201%\u2013250% FPG 80% Discount 20% \n"
    "251%\u2013300% FPG 60% Discount 40% \n"
    "301%\u2013350% FPG 40% Discount 60% \n"
    "351%\u2013400% FPG 20% Discount 80% \n"
    "Above 400% FPG Case-by-Case Financial Hardship Review Determined by Review\n"
    "\n"
    "Attachment B: Providers That Operate Within Madelia Health "
)

# Columbus Community Hospital (521338, WI), stored quote (v2, published), fap-28b5f633119f7434.
PRAIRIE_RIDGE_TABLE = (
    "Income as Discount Discount Discount Discount \nPercent of Federal   Amount Over Amount Over "
    "Amount Over \nPoverty Guidelines $ 1 \u2013 1000 $ 1001 \u2013 3500 $ 3501 \u2013 10,000 $ 10,000+ \n"
    "400% or greater 0% 0% 0% 0% \n351% - 400% 57% 57% 65% 100% \n301% - 350% 57% 60% 80% 100% \n"
    "251% - 300% 60% 70% 90% 100% \n201% - 250% 70% 85% 95% 100% \n200% or Less 100% 100% 100% 100%"
)
PRAIRIE_RIDGE_BANDS = [
    ("200", "250", 70),
    ("250", "300", 60),
    ("300", "350", 57),
    ("350", "400", 57),
]
# Madison Valley Medical Center (271329, MT), stored quote, source fap-2fee6b2401ab6f51.
MADISON_VALLEY_ROWS = (
    "Discount Amount\n100% 90% 80% 70%  60% 50% 40% 30% 20%\n % of FPG\n"
    "100% 115% 125% 135% 138% 150% 175% 185% 200% 250%"
)
# Henry Mayo Newhall (050624, CA), stored quote (v1-v3), fap-72005f2f88880818.
HENRY_MAYO_GRID = (
    "0 - 200% FPL Net assets: \n<$100,000\n$100,000 -$150,000\n$150,001 - 250,000\n"
    "100% 100% 100% 100% 100% 100% 100% 100%\n85% 85% 85% 85% 100% 100% 100% 100%\n"
    "75% 75% 75% 75% 75% 100% 100% 100%\n\n201 - 400% FPL Net \nassets: \n<$100,000\n"
    "$100,000 -$150,000\n$150,001 - 250,000\n75% 75% 75% 100% 100% 100% 100% 100%\n"
    "75% 75% 75% 75% 75% 75% 75% 75%\n50% 50% 50% 50% 50% 50% 50% 50%"
)


def balance_tiers(*bands):
    return tiers_of(bands)


def test_balance_tables_flagged_quotes_are_in_their_documents():
    assert quote_found(PRAIRIE_RIDGE_TABLE, PRAIRIE_RIDGE_POLICY)
    assert quote_found(MADISON_VALLEY_ROWS, MADISON_VALLEY_POLICY)
    assert quote_found(HENRY_MAYO_GRID, HENRY_MAYO_POLICY)


def test_balance_columns_reason_fits_the_notes_and_holds_the_sheet():
    from waive.atlas.verify import BALANCE_COLUMNS_REASON, HOLDING_REASONS
    from waive.cli import NOTES_CHARS

    assert BALANCE_COLUMNS_REASON == (
        "the table gives each income band a different discount for each size of bill"
    )
    assert len(BALANCE_COLUMNS_REASON) < 100
    assert len(f"eligibility.discount_tiers: {BALANCE_COLUMNS_REASON}") <= NOTES_CHARS
    # Without its tiers 521338 would publish "free care to 200%" alone and tell a family of 4 at
    # $90,000 it is not eligible, where the table gives it 60-100%: the patient-share precedent.
    assert BALANCE_COLUMNS_REASON in HOLDING_REASONS


def test_balance_tables_port_neither_the_grid_nor_the_misaligned_rows():
    from waive.atlas import verify

    # The grid rule (Henry Mayo, 050624) stays the owner's call, and the misaligned-rows rule
    # (Madison Valley, 271329) was judged unsafe: a merged cell reads exactly like its error.
    assert not hasattr(verify, "tiers_split_by_balance_grid")
    assert not hasattr(verify, "horizontal_rows_misaligned")
    assert not hasattr(verify, "MISALIGNED_ROWS_REASON")


def test_balance_tables_leave_madison_valley_to_the_upheld_findings():
    # 271329 is a re-cite of its packet (fap-3a2aa9c4bdd7e054), not a rule: this rule reads no
    # horizontal rows, so neither the stored left pairing nor the auditors' reading fires.
    from waive.atlas.verify import tiers_split_by_balance

    stored = balance_tiers(
        ("100", "115", 90), ("115", "125", 80), ("125", "135", 70), ("135", "138", 60),
        ("138", "150", 50), ("150", "175", 40), ("175", "185", 30), ("185", "200", 20),
        ("200", "250", 20),
    )  # fmt: skip
    auditors = balance_tiers(
        ("100", "115", 90), ("115", "125", 80), ("125", "135", 70), ("138", "150", 60),
        ("150", "175", 50), ("175", "185", 40), ("185", "200", 30), ("200", "250", 20),
    )  # fmt: skip
    assert not tiers_split_by_balance(MADISON_VALLEY_ROWS, stored, MADISON_VALLEY_POLICY)
    assert not tiers_split_by_balance(MADISON_VALLEY_ROWS, auditors, MADISON_VALLEY_POLICY)


def test_balance_tables_reject_prairie_ridges_first_column():
    from waive.atlas.verify import tiers_split_by_balance

    tiers = balance_tiers(*PRAIRIE_RIDGE_BANDS)
    assert tiers_split_by_balance(PRAIRIE_RIDGE_TABLE, tiers)
    assert tiers_split_by_balance(PRAIRIE_RIDGE_TABLE, tiers, PRAIRIE_RIDGE_POLICY)


def test_balance_tables_read_prairie_ridges_structure():
    from waive.atlas.verify import dollar_columns, row_cells

    text = normalize(PRAIRIE_RIDGE_TABLE)
    tiers = balance_tiers(*PRAIRIE_RIDGE_BANDS)
    assert dollar_columns(text) == 4
    assert row_cells(text, tiers[0]) == [Decimal(n) for n in (70, 85, 95, 100)]
    assert row_cells(text, tiers[3]) == [Decimal(n) for n in (57, 57, 65, 100)]


@pytest.mark.parametrize(
    "column",
    [
        (70, 60, 57, 57),  # $ 1 - 1000 (stored)
        (85, 70, 60, 57),  # $ 1001 - 3500
        (95, 90, 80, 65),  # $ 3501 - 10,000
    ],
)
def test_balance_tables_reject_any_one_column_of_prairie_ridge(column):
    # One percentage per band holds one column only, whichever it is. (The "$ 10,000+" column is
    # 100% in every band, which the schema cannot store as tiers: discount_percent is at most 99.)
    from waive.atlas.verify import tiers_split_by_balance

    bands = (("200", "250"), ("250", "300"), ("300", "350"), ("350", "400"))
    tiers = balance_tiers(*[(low, high, d) for (low, high), d in zip(bands, column, strict=True)])
    assert tiers_split_by_balance(PRAIRIE_RIDGE_TABLE, tiers)


def test_balance_tables_quote_of_the_rows_only_reads_the_header_from_the_document():
    from waive.atlas.verify import tiers_split_by_balance

    rows = "351% - 400% 57% 57% 65% 100% \n301% - 350% 57% 60% 80% 100%"
    tiers = balance_tiers(("300", "350", 57), ("350", "400", 57))
    assert not tiers_split_by_balance(rows, tiers)
    # The rows follow "400% or greater 0% 0% 0% 0%", not the header, so the look-back finds none
    # (accepted miss: a quote of the rows alone that starts below the table's first row).
    assert not tiers_split_by_balance(rows, tiers, PRAIRIE_RIDGE_POLICY)
    whole = "Poverty Guidelines $ 1 \u2013 1000 $ 1001 \u2013 3500 $ 3501 \u2013 10,000 $ 10,000+ \n400% or greater"
    assert tiers_split_by_balance(whole + " 0% 0% 0% 0% \n" + rows, tiers, PRAIRIE_RIDGE_POLICY)


def test_balance_tables_prairie_ridge_draft_of_joined_rows_is_an_accepted_miss():
    # 521338 v1 (draft, superseded by v2), stored quote: three rows joined from spans.
    from waive.atlas.verify import tiers_split_by_balance

    quote = "201% - 250% 70% 85% 95% 100% || 251% - 300% 60% 70% 90% 100% || 301% - 350% 57% 60% 80% 100%"
    tiers = balance_tiers(*PRAIRIE_RIDGE_BANDS)
    assert not tiers_split_by_balance(quote, tiers, PRAIRIE_RIDGE_POLICY)


def test_balance_tables_reject_camerons_draft_first_column():
    # Cameron Regional (260057, MO) v1 draft, stored quote: the rows only; the header
    # "Account Balance <$1,000 ... >$50,000" is in the document right before the quote.
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "101 \u2013 150% of FPL 60% 65% 70% 75% 80% 85% 90% 151 \u2013 200% of FPL 50% 55% 60% 65% 70% 75% "
        "80% 201 \u2013 250% of FPL 40% 45% 50% 55% 60% 65% 70% 251 \u2013 300% of FPL 30% 35% 40% 45% 50% "
        "55% 60%"
    )
    tiers = balance_tiers(
        ("100", "150", 60), ("150", "200", 50), ("200", "250", 40), ("250", "300", 30)
    )
    assert quote_found(quote, CAMERON_POLICY)
    assert not tiers_split_by_balance(quote, tiers)
    assert tiers_split_by_balance(quote, tiers, CAMERON_POLICY)


def test_balance_tables_not_yet_quoted_by_a_sheet():
    # Cameron Regional (260057, MO) and Tomah Health (521320, WI) store no tiers today; a
    # rebuild that stores one column of either table is caught.
    from waive.atlas.verify import tiers_split_by_balance

    cameron = (
        "Available Discount \nIncome Level Account Balance \n    0 \u2013 100% of FPL <$1,000 $1,001 - "
        "$2,500 $2,501 - $5,000 $5,001-$10,000 $10,001 - $25,000 $25,001 - $50,000  >$50,000 \n"
        "101 \u2013 150% of FPL 60% 65% 70% 75% 80% 85% 90% \n151 \u2013 200% of FPL 50% 55% 60% 65% 70% 75% 80%"
    )
    assert quote_found(cameron, CAMERON_POLICY)
    assert tiers_split_by_balance(cameron, balance_tiers(("100", "150", 60), ("150", "200", 50)))
    tomah = (
        "Income Level Under \n$1,000 \n$1,000 - $2,500 $2,500 - $5,000 $5,000 - \n$10,000 \nOver $10,000 \n"
        "      \n0 \u2013 100% of FPL 100% 100% 100% 100% 100% \n101% to 200% of FPL 40% 50% 60% 70% 80% \n"
        "201% to 300% of FPL 42% 42% 42% 50% 60% \n301% to 400% of FPL 42% 42% 42% 42% 42%"
    )
    assert quote_found(tomah, TOMAH_POLICY)
    assert tiers_split_by_balance(
        tomah, balance_tiers(("100", "200", 40), ("200", "300", 42), ("300", "400", 42))
    )


# Tomah's 301-400% row is 42% whatever the bill: a tier for that band alone is right.
TOMAH_AGREEING_ROW = (
    "Income Level Under $1,000 $1,000 - $2,500 $2,500 - $5,000 $5,000 - $10,000 Over $10,000 "
    "0 \u2013 100% of FPL 100% 100% 100% 100% 100% 301% to 400% of FPL 42% 42% 42% 42% 42%"
)


def test_balance_tables_keep_a_band_whose_columns_all_agree():
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance(TOMAH_AGREEING_ROW, balance_tiers(("300", "400", 42)))


def test_balance_tables_leave_henry_mayos_grid_to_the_owner():
    # The grid's eight bill-size columns sit in the document just before the quote, but each
    # band holds three net-asset sub-rows of eight: only the grid rule, which is not ported,
    # would reject its flat 75% for 201-400%.
    from waive.atlas.verify import dollar_columns, tiers_split_by_balance

    tiers = balance_tiers(("200", "400", 75))
    assert dollar_columns(normalize(HENRY_MAYO_GRID), HENRY_MAYO_POLICY) == 8
    assert not tiers_split_by_balance(HENRY_MAYO_GRID, tiers, HENRY_MAYO_POLICY)
    assert not tiers_split_by_balance(HENRY_MAYO_GRID, tiers)


def test_balance_tables_keep_medstars_regulated_columns():
    # MedStar (210015, MD), stored quote: two columns by kind of service, no dollar header (R10).
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "Financial Assistance Level\nFree / Reduced-Cost Care\n\nAdjusted Percentage of\nPoverty Level"
        "\n\nHSCRC-Regulated\nServices\nWashington Hospitals,\nHospital-Based Physician\nPractices, and "
        "non-HSCRC\nRegulated Services\n0% to 200%\n100%\n100%\n201% to 250%\n75%\n%\n80%\n251% to "
        "300%\n60%\n60%\n301% to 350%\n  40%\n\n351% to 400%\n  20%"
    )
    tiers = balance_tiers(
        ("200", "250", 75), ("250", "300", 60), ("300", "350", 40), ("350", "400", 20)
    )
    assert quote_found(quote, MEDSTAR_FRANKLIN_SQUARE_POLICY)
    assert not tiers_split_by_balance(quote, tiers, MEDSTAR_FRANKLIN_SQUARE_POLICY)


def test_balance_tables_keep_mercys_income_dollars_inside_the_rows():
    # Mercy (371313, OK), stored quote: hospital and physician columns, then income by family
    # size in dollars inside each row. No dollar header sits above a row.
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "I\n0 - 200%\n100%\n100%\n$0 - $31,920\n$0 - $43,280\n$0- $54,640\n$0 - $66,000\n$0 - $77,360\n"
        "$0 - $88,720\n$0 - $100,080\n$0 - $111,440\n$0 - $122,800\n$0 - $134,160\nII\n201% - 300%\n80%\n"
        "70%\n$31,921-$47,880\n$43,281-$64,920\n$54,641- $81,960\n$66,001-$99,000\n$77,361-$116,040\n"
        "$88,721-$133,080\n$100,081-$150,120\n$111,441-$167,160\n$122,801-$184,200\n$134,161-$201,240"
    )
    assert quote_found(quote, MERCY_KINGFISHER_PAGE)
    assert not tiers_split_by_balance(
        quote, balance_tiers(("200", "300", 80)), MERCY_KINGFISHER_PAGE
    )


def test_balance_tables_keep_a_discount_and_patient_share_column():
    # Madelia Health (241323, MN), stored quote: a discount column and the patient's share beside it.
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "Sliding Fee Discount Schedule\nHousehold Income (% of Federal Poverty Guidelines)\nFinancial "
        "Assistance Patient Responsibility\nUp to 200% FPG 100% Discount 0%\n201%\u2013250% FPG 80% "
        "Discount 20%\n251%\u2013300% FPG 60% Discount 40%\n301%\u2013350% FPG 40% Discount 60%\n"
        "351%\u2013400% FPG 20% Discount 80%"
    )
    tiers = balance_tiers(
        ("200", "250", 80), ("250", "300", 60), ("300", "350", 40), ("350", "400", 20)
    )
    assert quote_found(quote, MADELIA_POLICY)
    assert not tiers_split_by_balance(quote, tiers, MADELIA_POLICY)


def test_balance_tables_keep_income_dollars_by_family_size():
    # Lawrence County (141344, IL), stored quote: income dollars by family size under the bands.
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "<138% 139-200% 250% 300% 350% 375-400%\n1 $21,597.00 $28,952.00 $39,125.00 $46,950.00 "
        "$54,775.00 $58,687.00 $62,600.00\n2 $29,187.00 $39,127.00 $52,875.00 $63,450.00 $74,025.00 "
        "$79,312.00 $84,600.00\nLCMH Financial Assistance %\n100% 90% 80% 70% 60% 58%"
    )
    tiers = balance_tiers(("138", "200", 90), ("200", "250", 80), ("250", "300", 70))
    assert not tiers_split_by_balance(quote, tiers)


def test_balance_tables_keep_dollar_amounts_in_prose():
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "Patients with a balance over $500 and income from 201% to 300% of the FPL receive a 50% "
        "discount; balances under $500 receive a 25% discount."
    )
    assert not tiers_split_by_balance(quote, balance_tiers(("200", "300", 50)))


def test_balance_tables_keep_a_family_size_header_over_bands():
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "Family Size 1 2 3 4 Annual Income $15,650 $21,150 $26,650 $32,150 "
        "201% - 300% 75% 301% - 400% 50%"
    )
    assert not tiers_split_by_balance(quote, balance_tiers(("200", "300", 75), ("300", "400", 50)))


# The first skeptic's false positives: correct fields the diagnosis's first draft rejected. An
# income table with two dollar columns (100% and 200% FPL by family size) in the document.
BALANCE_INCOME_2COL = (
    "Federal Poverty Guidelines Family Size 100% FPL 200% FPL 1 $15,650 $31,300 2 $21,150 $42,300 "
    "3 $26,650 $53,300 4 $32,150 $64,300 5 $37,650 $75,300 6 $43,150 $86,300 7 $48,650 $97,300 "
    "8 $54,150 $108,300 "
)

BALANCE_SKEPTIC_FALSE_POSITIVES = [
    pytest.param(
        "% FPL Discount Patient Pays 0% - 200% 100% 0% 201% - 250% 80% 20% 251% - 300% 60% 40% 301% - 400% 40% 60%",
        BALANCE_INCOME_2COL + "Sliding Scale: % FPL Discount Patient Pays 0% - 200% 100% 0% 201% - 250% 80% 20% "
        "251% - 300% 60% 40% 301% - 400% 40% 60% Applications are",
        [("200", "250", 80), ("250", "300", 60), ("300", "400", 40)],
        id="E1-income-table-before-discount-patient-pays",
    ),
    pytest.param(
        "Hospital Physician 0% - 200% 100% 100% 201% - 300% 75% 50% 301% - 400% 50% 25%",
        BALANCE_INCOME_2COL + "Discount Hospital Physician 0% - 200% 100% 100% 201% - 300% 75% 50% 301% - 400% 50% 25% Applications",
        [("200", "300", 75), ("300", "400", 50)],
        id="E2-income-table-before-hospital-physician",
    ),
    pytest.param(
        "FPL Discount Patient Responsibility Individual Family of Four 0% - 200% 100% 0% $0 - $31,300 $0 - $64,300 "
        "201% - 250% 75% 25% $31,301 - $39,125 $64,301 - $80,375 251% - 300% 50% 50% $39,126 - $46,950 $80,376 - $96,450",
        None,
        [("200", "250", 75), ("250", "300", 50)],
        id="E3-two-income-ranges-ending-each-row",
    ),
    pytest.param(
        "Income Level Discount Amount Owed Income From Income To 0% - 200% 100% 0% $0 $64,300 201% - 250% 75% 25% $64,301 $80,375 "
        "251% - 300% 50% 50% $80,376 $96,450",
        None,
        [("200", "250", 75), ("250", "300", 50)],
        id="E4-income-from-to-cells",
    ),
    pytest.param(
        "FPL Hospital Discount Clinic Discount Hospital Minimum Clinic Nominal Fee 0% - 100% 100% 100% $0 $0 101% - 150% 80% 75% $25 $20 "
        "151% - 200% 60% 50% $50 $30",
        None,
        [("100", "150", 80), ("150", "200", 60)],
        id="E5-fees-ending-each-row",
    ),
    pytest.param(
        "deductibles above $1,500 $3,000 || 201% - 300% 75% 50% 301% - 400% 50% 25%",
        None,
        [("200", "300", 75), ("300", "400", 50)],
        id="E9-span-join-puts-dollars-before-the-rows",
    ),
    pytest.param(
        "Standard Discount Prompt Pay 201% - 250% 75% 80% 251% - 300% 50% 55%",
        BALANCE_INCOME_2COL + "Standard Discount Prompt Pay 201% - 250% 75% 80% 251% - 300% 50% 55% Applications",
        [("200", "250", 75), ("250", "300", 50)],
        id="E11-income-table-before-standard-prompt-pay",
    ),
    pytest.param(
        "Hospital Physician 201% - 300% 75% 50% 301% - 400% 50% 25% Patients above 400% of FPL may receive a 10% discount or 20%",
        BALANCE_INCOME_2COL + "Hospital Physician 201% - 300% 75% 50% 301% - 400% 50% 25% Patients above 400% of FPL "
        "may receive a 10% discount or 20% ",
        [("200", "300", 75), ("300", "400", 50)],
        id="E15-income-table-before-hospital-physician-with-prose",
    ),
    pytest.param(
        "0% - 200% 100% 100% 100% $31,300 $42,300 $53,300 201% - 300% 75% 60% 50% $46,950 $63,450 $79,950 "
        "301% - 400% 50% 40% 25% $62,600 $84,600 $106,600",
        None,
        [("200", "300", 75), ("300", "400", 50)],
        id="E17-three-incomes-ending-each-row-over-three-columns",
    ),
    pytest.param(
        "Prompt Pay Discount Balance $1 - $999 $1,000 and over 30% 50% Sliding Scale Hospital Physician "
        "201% - 300% 75% 50% 301% - 400% 50% 25%",
        None,
        [("200", "300", 75), ("300", "400", 50)],
        id="N1-prompt-pay-by-balance-before-hospital-physician",
    ),
    pytest.param(
        "Family of 4 income $64,301 - $80,375 $80,376 - $96,450 201% - 250% 75% 25% 251% - 300% 50% 50%",
        None,
        [("200", "250", 75), ("250", "300", 50)],
        id="N3-family-of-4-income-header-over-discount-patient-pays",
    ),
    pytest.param(
        "Patient balances considered: $1 - $499 $500 and over Hospital Physician 201% - 300% 75% 50% 301% - 400% 50% 25%",
        None,
        [("200", "300", 75), ("300", "400", 50)],
        id="R3b-balance-line-then-column-labels",
    ),
    pytest.param(
        "Copay $0 $0 0% to 200% 100% 100% 201% to 250% 75% 80%",
        None,
        [("200", "250", 75)],
        id="R5-copay-pair-before-two-columns",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "document", "bands"), BALANCE_SKEPTIC_FALSE_POSITIVES)
def test_balance_tables_keep_the_first_skeptics_false_positives(quote, document, bands):
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance(quote, balance_tiers(*bands), document)


BALANCE_FLAT_TABLES = [
    pytest.param(
        "Account balance under $1,000 $1,000 and over 0% - 200% 100% 100% 201% - 300% 50% 50% 301% - 400% 25% 25% "
        "over 400% 0% 0% amounts generally billed apply (AGB 38%)",
        [("200", "300", 50), ("300", "400", 25)],
        id="G1-flat-two-column-table-with-a-trailing-note",
    ),
    pytest.param(
        "Balance under $1,000 $1,000 - $5,000 over $5,000 201% - 300% 50% 50% 50% 301% - 400% 25% 25% 25% "
        "400% or greater 0% 0% prompt pay discount 50%",
        [("200", "300", 50), ("300", "400", 25)],
        id="G2-flat-three-column-table-with-a-prompt-pay-note",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "bands"), BALANCE_FLAT_TABLES)
def test_balance_tables_keep_a_flat_table_with_trailing_percentages(quote, bands):
    # The header is a real bill-size header, but every row agrees across the columns.
    from waive.atlas.verify import dollar_columns, tiers_split_by_balance

    assert dollar_columns(normalize(quote)) >= 2
    assert not tiers_split_by_balance(quote, balance_tiers(*bands))


# The first skeptic's other correct wordings, which no version rejects: pinned so a later change
# does not start rejecting them.
BALANCE_OTHER_CORRECT_WORDINGS = [
    pytest.param(
        "Income as % of FPL Balance $1 - $1,000 $1,001 - $5,000 $5,001+ 201% - 250% 75% 75% 75% 251% - 300% 50% 50% 50%",
        None, [("200", "250", 75), ("250", "300", 50)], id="E6-balance-columns-that-agree",
    ),
    pytest.param(
        "Household Size 1 2 3 4 200% FPL $31,300 $42,300 $53,300 $64,300 201% - 250% 75% 251% - 300% 50% 301% - 400% 25%",
        None, [("200", "250", 75), ("250", "300", 50), ("300", "400", 25)], id="E7-family-size-income-header",
    ),
    pytest.param(
        "Patients with balances of $500 $1,000 or more may apply. Uninsured Underinsured 201% - 300% 75% 50% 301% - 400% 50% 25%",
        None, [("200", "300", 75), ("300", "400", 50)], id="E8-prose-dollars-then-two-columns",
    ),
    pytest.param(
        "0% - 200% 100% 0% $0 - $64,300 201% - 250% 75% 25% $64,301 - $80,375 251% - 300% 50% 50% $80,376 - $96,450",
        None, [("200", "250", 75), ("250", "300", 50)], id="E12-one-income-range-per-row",
    ),
    pytest.param(
        "% FPL 0% - 200% 201% - 250% 251% - 300% Family of 4 $0 - $64,300 $64,301 - $80,375 $80,376 - $96,450 Discount 100% 75% 50%",
        None, [("200", "250", 75), ("250", "300", 50)], id="E13-horizontal-table-with-an-income-row",
    ),
    pytest.param(
        "Annual income 100% FPL 200% FPL 8 $54,150 $108,300 201% - 300% 75% 351% - 400% 20% patients above 400% may receive 10% off.",
        None, [("200", "300", 75), ("350", "400", 20)], id="E14-income-thresholds-then-single-column",
    ),
    pytest.param(
        "Annual income for a family of 4 $0 - $64,300 $64,301 - $80,375 $80,376 - $96,450 0% - 200% 100% 201% - 250% 75% 251% - 300% 50%",
        None, [("200", "250", 75), ("250", "300", 50)], id="N2-family-of-4-ranges-over-single-discounts",
    ),
    pytest.param(
        "under $1,000 $1,000 - $2,500 $2,500 - $5,000 over $5,000 301% to 400% of fpl 42% 42% 42% 42%",
        None, [("300", "400", 42)], id="N4-band-whose-columns-agree",
    ),
    pytest.param(
        "Assets $0 - $10,000 $10,001 - $25,000 over $25,000 0% - 200% 100% 75% 50% 201% - 300% 50% 50% 50%",
        None, [("200", "300", 50)], id="N6-asset-header-band-that-agrees",
    ),
    pytest.param(
        "Income (1 person) $0 - $15,650 $15,651 - $23,475 $23,476 - $31,300 0-100% 101-150% 151-200% Discount 100% 75% 50%",
        None, [("100", "150", 75), ("150", "200", 50)], id="R1-income-ranges-over-a-horizontal-table",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "document", "bands"), BALANCE_OTHER_CORRECT_WORDINGS)
def test_balance_tables_keep_other_correct_wordings(quote, document, bands):
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance(quote, balance_tiers(*bands), document)


# The first skeptic's correct readings of horizontal tables (the misaligned-rows rule's false
# positives): with that rule not ported, nothing here rejects them.
BALANCE_HORIZONTAL_TABLES = [
    pytest.param("% of FPL 0-100% 101-138% 139-200% 201-250% 251-300% Discount Apply for Medicaid 100% 75% 50%",
                 [("200", "250", 75), ("250", "300", 50)], id="H1"),
    pytest.param("Poverty Guideline 0-100% 101-138% 139-200% 201-250% 251-300% 301-400% Adjustment Medicaid "
                 "Presumptive Charity 60% 40% 20%",
                 [("200", "250", 60), ("250", "300", 40), ("300", "400", 20)], id="H9"),
    pytest.param("FPL 100% 200% 250% 300% 350% 400% Assistance Full Charity 80% 60% 40% 20%",
                 [("200", "250", 80), ("250", "300", 60), ("300", "350", 40), ("350", "400", 20)], id="H10"),
    pytest.param("FPL 100% 133% 150% 200% 250% 300% Discount Medicaid 90% 75% 50% 25%",
                 [("133", "150", 90), ("150", "200", 75), ("200", "250", 50), ("250", "300", 25)], id="H15"),
    pytest.param("Poverty Level 0-100% 101-138% 139-250% 251-300% 301-400% Discount Medicaid Free 50% 30% 10%",
                 [("250", "300", 30), ("300", "400", 10)], id="H16"),
    pytest.param("Hospital FPL 0-200% 201-250% 251-300% 301-400% Discount 100% 75% 50% 25% Clinic FPL 0-100% "
                 "101-150% 151-200% 201-250% 251-300% 301-400% Sliding Fee Discount 100% 75% 50% 25% Nominal fee $20 $40",
                 [("200", "250", 75), ("250", "300", 50), ("300", "400", 25)], id="H17"),
    pytest.param("Poverty Level 0-100% 101-138% 139-250% 251-300% 301-400% Medicaid Free Discount 50% 30% 10%",
                 [("250", "300", 30), ("300", "400", 10)], id="H18"),
    pytest.param("FPL 100% 150% 200% 250% 300% 350% Discount 100% 75% 50% 25%",
                 [("100", "150", 75), ("150", "200", 50), ("200", "250", 25), ("250", "300", 25)], id="H19"),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "bands"), BALANCE_HORIZONTAL_TABLES)
def test_balance_tables_keep_horizontal_table_readings(quote, bands):
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance(quote, balance_tiers(*bands))


# The first skeptic's true positives: one column of a bill-size table, still rejected.
BALANCE_TRUE_POSITIVES = [
    pytest.param(
        "Income as Percent of Federal Poverty Guidelines $ 1 \u2013 1000 $ 1001 \u2013 3500 $ 3501 \u2013 10,000 $ 10,000+ "
        "351% - 400% 57% 57% 65% 100% 301% - 350% 57% 60% 80% 100%",
        [("300", "350", 80), ("350", "400", 65)], id="E16-third-column-stored",
    ),
    pytest.param(
        "FPL Charges less than $1,000 $1,000 or more 201% - 300% 50% 75% 301% - 400% 25% 50%",
        [("200", "300", 50), ("300", "400", 25)], id="E18-less-than-or-more-heads",
    ),
    pytest.param(
        "Charges $0 - $4,999 $5,000+ 201% - 250% 75% 80% 251% - 300% 50% 60%",
        [("200", "250", 75), ("250", "300", 50)], id="N7-charges-header",
    ),
    pytest.param(
        "Out-of-pocket balance $0 - $999 $1,000 - $4,999 $5,000+ 201% - 300% 40% 60% 80% 301% - 400% 20% 40% 60%",
        [("200", "300", 40), ("300", "400", 20)], id="R4-out-of-pocket-balance",
    ),
    pytest.param(
        "Balance $0.00 to $999.99 $1,000.00 and above 201% - 300% 50% 75% 301% - 400% 25% 50%",
        [("200", "300", 50), ("300", "400", 25)], id="R6-heads-with-to-and-cents",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "bands"), BALANCE_TRUE_POSITIVES)
def test_balance_tables_reject_one_column_of_a_bill_size_table(quote, bands):
    from waive.atlas.verify import tiers_split_by_balance

    assert tiers_split_by_balance(quote, balance_tiers(*bands))


@pytest.mark.parametrize(
    ("quote", "document", "bands"),
    [
        pytest.param(
            "Income Assets under $10,000 $10,000 - $50,000 over $50,000 201% - 250% 75% 50% 25% 251% - 300% 50% 25% 0%",
            None, [("200", "250", 75), ("250", "300", 50)], id="E10-asset-grid-from-10000 (D keeps 'size of bill' true)",
        ),
        pytest.param(
            "Balance up to $1,000 up to $5,000 over $5,000 201% - 300% 50% 60% 75%",
            None, [("200", "300", 50)], id="N5-cumulative-up-to-heads (B)",
        ),
        pytest.param(
            "351% - 400% 57% 57% 65% 100% 301% - 350% 57% 60% 80% 100%",
            "Poverty Guidelines $ 1 - 1000 $ 1001 - 3500 $ 3501 - 10,000 $ 10,000+ 400% or greater 0% 0% 0% 0% "
            "351% - 400% 57% 57% 65% 100% 301% - 350% 57% 60% 80% 100% end",
            [("300", "350", 57), ("350", "400", 57)], id="N8-rows-only-quote-below-a-non-header-row",
        ),
    ],
)  # fmt: skip
def test_balance_tables_accepted_misses(quote, document, bands):
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance(quote, balance_tiers(*bands), document)


def test_balance_tables_a_bare_balance_line_over_the_rows_still_fires():
    # R3, accepted over-reach: a bare balance line directly over the rows, which any reader would
    # take as the table's header.
    from waive.atlas.verify import tiers_split_by_balance

    quote = "Patient balances considered: $1 - $499 $500 and over 201% - 300% 75% 50% 301% - 400% 50% 25%"
    assert tiers_split_by_balance(quote, balance_tiers(("200", "300", 75), ("300", "400", 50)))


@pytest.mark.parametrize(
    ("header", "tiles"),
    [
        ("$ 1 - 1000 $ 1001 - 3500 $ 3501 - 10,000 $ 10,000+", True),  # Prairie Ridge
        ("<$1,000 $1,001 - $2,500 $2,501 - $5,000 >$50,000", True),  # Cameron (shortened)
        ("under $1,000 $1,000 - $2,500 $2,500 - $5,000 over $10,000", True),  # shared endpoints
        ("$54,150 $108,300", False),  # B: bare amounts are never heads
        ("$1,000 $5,000 and over", False),  # B: a bare first head
        ("$1 - $999 <$5,000", False),  # B: open-low only first
        ("$10,000+ $1 - $999", False),  # B: open-high only last
        ("$1 - $1,000 $500 - $2,000", False),  # B: overlapping heads
        ("$1,000 - $500 $1,001+", False),  # B: a range must rise
        ("$0 - $31,300 $0 - $64,300", False),  # B: family-size ranges both from $0
        ("$1,001 - $5,000 $5,001+", False),  # D: first head above $1,000
        ("<$1,500 $1,500+", False),  # D: open-low head above $1,000
        ("$10,000 - $50,000 over $50,000", False),  # D: an asset grid from $10,000
        ("$64,301 - $80,375 $80,376 - $96,450", False),  # D: family-of-4 income bands
        ("<$1,000 $1,000+", True),  # D: exactly $1,000 counts
        ("$0 - $31,300 $31,301 - $62,600", False),  # D2: a first range ending above $10,000
        ("$1 - $10,000 $10,001+", True),  # D2: a first range ending at exactly $10,000 counts
    ],
)
def test_balance_heads_tile(header, tiles):
    from waive.atlas.verify import heads_tile

    assert heads_tile(normalize(header)) is tiles


def test_balance_a_dollar_runs_after_the_first_row_with_cells_are_not_a_header():
    # A: the income ranges that end row 1 sit right before row 2's label.
    from waive.atlas.verify import dollar_columns, tiers_split_by_balance

    quote = "0% - 100% 100% 100% $0 - $999 $1,000+ 101% - 200% 75% 50%"
    assert dollar_columns(normalize(quote)) == 0
    assert not tiers_split_by_balance(quote, balance_tiers(("100", "200", 75)))


def test_balance_c_a_bare_percentage_is_not_a_row_label():
    # C: "$1 - $999 $1,000 and over 30% 50%" is a prompt-pay line, not the scale's header.
    from waive.atlas.verify import dollar_columns

    quote = "Balance $1 - $999 $1,000 and over 30% 50% Sliding Scale Hospital Physician 201% - 300% 75% 50%"
    assert dollar_columns(normalize(quote)) == 0


def test_balance_c_each_label_form_is_matched_on_its_own():
    # "$1,000 and over 0% - 200%": the header still ends right before the band label.
    from waive.atlas.verify import dollar_columns, tiers_split_by_balance

    quote = "Account balance under $1,000 $1,000 and over 0% - 200% 100% 100% 201% - 300% 50% 75%"
    assert dollar_columns(normalize(quote)) == 2
    assert tiers_split_by_balance(quote, balance_tiers(("200", "300", 50)))


def test_balance_c_look_back_only_when_the_quote_starts_at_a_row_label():
    from waive.atlas.verify import tiers_split_by_balance

    rows = "201% - 300% 50% 75% 301% - 400% 25% 50%"
    doc = "Charges under $1,000 $1,000 and over " + rows + " end"
    tiers = balance_tiers(("200", "300", 50), ("300", "400", 25))
    assert tiers_split_by_balance(rows, tiers, doc)
    heads = "Hospital Physician " + rows
    assert not tiers_split_by_balance(
        heads, tiers, "Charges under $1,000 $1,000 and over " + heads + " end"
    )


def test_balance_tables_quote_found_only_through_squashing_never_reads_the_document():
    # The document writes the bands without spaces ("201%-300%"): quote_found finds the rows only
    # in its hyphen- and space-squashed form, so the quote has no position in the document and the
    # header before it is never read. The same rows written as quoted are read through it.
    from waive.atlas.verify import BALANCE_COLUMNS_REASON, tiers_split_by_balance

    rows = "201% - 300% 50% 75% 301% - 400% 25% 50%"
    bands = [("200", "300", 50), ("300", "400", 25)]
    tiers = balance_tiers(*bands)
    spaced = "Charges under $1,000 $1,000 and over " + rows + " end"
    squashed = "Charges under $1,000 $1,000 and over 201%-300% 50% 75% 301%-400% 25% 50% end"
    assert quote_found(rows, spaced) and tiers_split_by_balance(rows, tiers, spaced)
    assert quote_found(rows, squashed)
    assert normalize(squashed).find(normalize(rows)[:80]) == -1
    assert not tiers_split_by_balance(rows, tiers, squashed)
    for document, expected in ((spaced, [BALANCE_COLUMNS_REASON]), (squashed, [])):
        docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document + "\n"}
        report = verify_sheet(with_tiers_in(rows, bands, "WI"), docs)
        tiers_reasons = [r for path, r in report.rejected if path == "eligibility.discount_tiers"]
        assert tiers_reasons == expected


def test_balance_f_no_words_between_the_header_and_the_label():
    from waive.atlas.verify import tiers_split_by_balance

    tiers = balance_tiers(("200", "300", 50), ("300", "400", 25))
    assert tiers_split_by_balance("Charges under $1,000 $1,000 and over 201% - 300% 50% 75%", tiers)
    assert not tiers_split_by_balance(
        "Charges under $1,000 $1,000 and over Hospital Physician 201% - 300% 50% 75%", tiers
    )


@pytest.mark.parametrize("bands", [[], [("200", "300", 50)]])
def test_balance_tables_degenerate_inputs(bands):
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance("no table here at all", balance_tiers(*bands))
    assert not tiers_split_by_balance("", balance_tiers(*bands), "")


# Income written as $0-based ranges for each family size, and a two-column scale.
BALANCE_INCOME_RANGES = "Family Size 0-100% FPL 101-200% FPL 1 $0 - $15,650 $15,651 - $31,300 8 $0 - $54,150 $54,151 - $108,300 "
BALANCE_SCALE = "0% - 200% 100% 100% 201% - 300% 75% 50% 301% - 400% 50% 25%"


def test_balance_tables_keep_income_ranges_with_the_scales_heading_between():
    # The scale's own heading and column heads sit between the income table and the rows.
    from waive.atlas.verify import tiers_split_by_balance

    doc = BALANCE_INCOME_RANGES + "Discount Schedule Hospital Physician " + BALANCE_SCALE + " end"
    tiers = balance_tiers(("200", "300", 75), ("300", "400", 50))
    assert not tiers_split_by_balance(BALANCE_SCALE, tiers, doc)


# --- the second skeptic's narrowings: G (the header sits over a row with cells of its own), H
# (the stored percentage is one of its own row's cells), D2 (a first range ends at or below
# $10,000). Each wording below is a correct field the first narrowing still rejected.


def test_balance_tables_keep_income_ranges_right_before_the_rows():
    # D2: the last family's two $0-based income ranges sit right before a two-column scale, with
    # no heading or column heads between. The first narrowing read them as a bill-size header
    # (the reviser's residual); "$0 - $54,150" ends above $10,000, so it is no bill size.
    from waive.atlas.verify import tiers_split_by_balance

    tiers = balance_tiers(("200", "300", 75), ("300", "400", 50))
    assert not tiers_split_by_balance(
        BALANCE_SCALE, tiers, BALANCE_INCOME_RANGES + BALANCE_SCALE + " end"
    )
    assert not tiers_split_by_balance(BALANCE_INCOME_RANGES + BALANCE_SCALE, tiers)


# Monthly income limits as $0-based ranges for each household size: every range ends below
# $10,000, so D2 does not apply.
BALANCE_MONTHLY_INCOME_RANGES = (
    "Monthly Income Limits Household Size Free Care Discounted Care 1 $0 - $2,660 $2,661 - $5,320 "
    "2 $0 - $3,607 $3,608 - $7,213 "
)


@pytest.mark.xfail(strict=True, reason="rule.md, risks after the narrowing, item 1")
@pytest.mark.parametrize("in_quote", [True, False], ids=["in-the-quote", "look-back"])
def test_balance_tables_monthly_income_ranges_right_before_the_rows_are_a_residual(in_quote):
    # rule.md's "risks after the narrowing", item 1: $0-based income ranges followed directly by a
    # two-column scale, with no heading or column heads between, read as a bill-size header. D2
    # removes the annual ranges above; monthly ones end below $10,000 and still hold the sheet.
    # No stored document has this layout.
    from waive.atlas.verify import tiers_split_by_balance

    tiers = balance_tiers(("200", "300", 75), ("300", "400", 50))
    if in_quote:
        assert not tiers_split_by_balance(BALANCE_MONTHLY_INCOME_RANGES + BALANCE_SCALE, tiers)
    else:
        document = BALANCE_MONTHLY_INCOME_RANGES + BALANCE_SCALE + " end"
        assert not tiers_split_by_balance(BALANCE_SCALE, tiers, document)


def test_balance_tables_keep_tiling_income_ranges_for_two_family_sizes():
    # D2 (R2, contrived): income ranges for 1 and 2 persons that tile from $0 by accident, over
    # a two-column scale. The first range ends at $15,650, above any bill-size head.
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "Income 1 person 2 persons $0 - $15,650 $15,651 - $21,150 0% - 100% 100% 100% 101% - 200% 75% 50% "
        "201% - 300% 50% 25%"
    )
    assert not tiers_split_by_balance(quote, balance_tiers(("100", "200", 75), ("200", "300", 50)))


# A free/discounted-care income grid (8 family sizes, ranges from $0), and a hospital|physician
# scale.
BALANCE_FAMILY_GRID = (
    "Annual Household Income Family Size Free Care Discounted Care 1 $0 - $31,300 $31,301 - $62,600 "
    "2 $0 - $42,300 $42,301 - $84,600 3 $0 - $53,300 $53,301 - $106,600 4 $0 - $64,300 $64,301 - $128,600 "
    "5 $0 - $75,300 $75,301 - $150,600 6 $0 - $86,300 $86,301 - $172,600 7 $0 - $97,300 $97,301 - $194,600 "
    "8 $0 - $108,300 $108,301 - $216,600 "
)
BALANCE_TWO_COLUMN_ROWS = (
    "0% - 200% 100% 100% 201% - 250% 80% 60% 251% - 300% 60% 40% 301% - 400% 40% 20%"
)

BALANCE_SECOND_SKEPTIC_KEPT = [
    pytest.param(
        "Household Income (Family of 4) % of FPL Discount $0 - $64,300 $64,301 - $80,375 $80,376 - $96,450 $96,451 - $128,600 "
        "0% - 200% 201% - 250% 251% - 300% 301% - 400% 100% 75% 50% 25%",
        None, [("200", "250", 75), ("250", "300", 50), ("300", "400", 25)],
        id="X1-G-D2-column-major-table-income-fpl-discount",
    ),
    pytest.param(
        "Income (Family of 4) % FPL Hospital Physician $0 - $64,300 $64,301 - $80,375 $80,376 - $96,450 0% - 200% 201% - 250% 251% - 300% "
        "100% 75% 50% 100% 50% 25%",
        None, [("200", "250", 75), ("250", "300", 50)],
        id="X3-G-D2-column-major-table-income-fpl-hospital-physician",
    ),
    pytest.param(
        "$0 - $15,650 $15,651 - $31,300 $31,301 - $39,125 $39,126 - $46,950 0% - 100% 101% - 200% 201% - 250% 251% - 300% 100% 100% 60% 40% "
        "Annual income (1 person) Income as % of FPL Discount",
        None, [("200", "250", 60), ("250", "300", 40)],
        id="X4-G-D2-horizontal-table-with-its-row-labels-after-the-cells",
    ),
    pytest.param(
        BALANCE_TWO_COLUMN_ROWS,
        BALANCE_FAMILY_GRID + BALANCE_TWO_COLUMN_ROWS + " Applications are available at registration.",
        [("200", "250", 80), ("250", "300", 60), ("300", "400", 40)],
        id="X5-D2-income-grid-right-before-the-rows-quoted-alone",
    ),
    pytest.param(
        "Insured patients (balance after insurance) $1 - $999 $1,000 - $4,999 $5,000+ 201% - 250% 50% 60% 70% 251% - 300% 30% 40% 50% "
        "Uninsured patients Income as % of FPL Discount 201% - 250% 80% 251% - 300% 60%",
        None, [("200", "250", 80), ("250", "300", 60)],
        id="X8-H-uninsured-tiers-after-an-insured-table-by-balance",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "document", "bands"), BALANCE_SECOND_SKEPTIC_KEPT)
def test_balance_tables_keep_the_second_skeptics_wordings(quote, document, bands):
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance(quote, balance_tiers(*bands), document)


@pytest.mark.parametrize(
    ("quote", "bands"),
    [
        pytest.param(
            "Monthly Household Income (Family of 4) % of FPL Discount $0 - $5,358 $5,359 - $6,698 $6,699 - $8,038 $8,039 - $10,717 "
            "0% - 200% 201% - 250% 251% - 300% 301% - 400% 100% 75% 50% 25%",
            [("200", "250", 75), ("250", "300", 50), ("300", "400", 25)],
            id="X1-monthly-income",
        ),
        pytest.param(
            "$0 - $1,304 $1,305 - $2,608 $2,609 - $3,260 $3,261 - $3,912 0% - 100% 101% - 200% 201% - 250% 251% - 300% 100% 100% 60% 40% "
            "Monthly income (1 person) Income as % of FPL Discount",
            [("200", "250", 60), ("250", "300", 40)],
            id="X4-monthly-income",
        ),
    ],
)  # fmt: skip
def test_balance_g_a_header_over_a_band_row_is_another_row_of_that_table(quote, bands):
    # G alone: X1 and X4 with monthly incomes, whose first range ends below $10,000. The income
    # ranges sit right before a band label that has no cells of its own before the next label: a
    # table extracted column by column, or a horizontal one, not a header over a row.
    from waive.atlas.verify import dollar_columns, tiers_split_by_balance

    assert dollar_columns(normalize(quote)) == 0
    assert not tiers_split_by_balance(quote, balance_tiers(*bands))


def test_balance_h_the_insured_tables_own_column_is_still_rejected():
    # H: the same quote as X8, with the insured table's first column stored: the stored
    # percentages are cells of their own rows, so the tiers are one column of a bill-size table.
    from waive.atlas.verify import tiers_split_by_balance

    quote = BALANCE_SECOND_SKEPTIC_KEPT[4].values[0]
    assert tiers_split_by_balance(quote, balance_tiers(("200", "250", 50), ("250", "300", 30)))


# Task 4 review, case 06b: an insured patients' table by balance after insurance, then the
# uninsured patients' one-column table, whose 80/60/40 is stored. H read only the tier that
# fires: 40 is a cell of the insured 301-400% row ("20% 30% 40%"), so the sheet was held.
BALANCE_INSURED_THEN_UNINSURED = (
    "Insured patients balance after insurance $1 - $999 $1,000 - $4,999 $5,000+ "
    "201% - 250% 50% 60% 70% 251% - 300% 30% 40% 50% 301% - 400% 20% 30% 40% "
    "Uninsured patients 201% - 250% 80% 251% - 300% 60% 301% - 400% 40%"
)
BALANCE_UNINSURED_BANDS = [("200", "250", 80), ("250", "300", 60), ("300", "400", 40)]


@pytest.mark.parametrize(
    "quote",
    [
        pytest.param(BALANCE_INSURED_THEN_UNINSURED, id="06b-40-is-an-insured-cell"),
        pytest.param(
            BALANCE_INSURED_THEN_UNINSURED.replace("30% 40% 50% 301%", "30% 60% 50% 301%"),
            id="06b-60-and-40-are-insured-cells",
        ),
    ],
)
def test_balance_h_every_stored_tier_reads_its_own_row(quote):
    # H, every tier: the stored 80 is no cell of the insured 201-250% row, so the tiers come from
    # another table in the quote, however many of the other values the insured cells share.
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance(quote, balance_tiers(*BALANCE_UNINSURED_BANDS))


# Task 4 review, case 06c: the insured rows hold 80 and 60 as well, so every stored tier is a cell
# of its own insured row, and H alone reads the uninsured tiers as the insured "$1,000+" column.
BALANCE_INSURED_CELLS_SHARED = (
    "Insured $1 - $999 $1,000+ 201% - 250% 50% 80% 251% - 300% 30% 60% "
    "Uninsured 201% - 250% 80% 251% - 300% 60%"
)


def test_balance_tables_keep_an_uninsured_single_column_table_after_an_insured_one():
    # Every stored tier's band labels a later row whose only cell is the stored percentage: the
    # uninsured patients' one-column table holds every stored value.
    from waive.atlas.verify import tiers_split_by_balance

    tiers = balance_tiers(("200", "250", 80), ("250", "300", 60))
    assert not tiers_split_by_balance(BALANCE_INSURED_CELLS_SHARED, tiers)


def test_balance_tables_reject_insured_tiers_a_later_single_column_table_holds_only_in_part():
    # Every stored tier must be in the later one-column table: without its 251-300% row, the 60
    # is the insured table's "$1,000+" cell alone, and the tiers stay one column of it.
    from waive.atlas.verify import tiers_split_by_balance

    quote = BALANCE_INSURED_CELLS_SHARED.removesuffix(" 251% - 300% 60%")
    tiers = balance_tiers(("200", "250", 80), ("250", "300", 60))
    assert tiers_split_by_balance(quote, tiers)


def test_balance_tables_count_a_one_cell_row_only_after_the_tiers_own_row():
    # The insured table's own 251-300% row has one cell (60): it is the tier's own row, not a
    # later table, so the 60 is not held by a one-column table after the insured one.
    from waive.atlas.verify import tiers_split_by_balance

    quote = (
        "Insured $1 - $999 $1,000+ 201% - 250% 50% 80% 251% - 300% 60% Uninsured 201% - 250% 80%"
    )
    tiers = balance_tiers(("200", "250", 80), ("250", "300", 60))
    assert tiers_split_by_balance(quote, tiers)


# Task 4 re-review: close variants of 06c, the uninsured patients' table after the insured one.
BALANCE_INSURED_ROWS = "Insured $1 - $999 $1,000+ 201% - 250% 50% 80% 251% - 300% 30% 60% "
# K2: the uninsured rows labelled from the low end of each band.
BALANCE_UNINSURED_LOW_START = BALANCE_INSURED_ROWS + "Uninsured 200% - 250% 80% 250% - 300% 60%"
# K3: the uninsured table with the patient's share beside each discount.
BALANCE_UNINSURED_PATIENT_PAYS = (
    BALANCE_INSURED_ROWS + "Uninsured Discount Patient pays 201% - 250% 80% 20% 251% - 300% 60% 40%"
)
# K6: the word "discount" between each uninsured row's label and its percentage.
BALANCE_UNINSURED_DISCOUNT_WORD = (
    BALANCE_INSURED_ROWS + "Uninsured 201% - 250% discount 80% 251% - 300% discount 60%"
)
BALANCE_UNINSURED_TIERS = [("200", "250", 80), ("250", "300", 60)]

BALANCE_UNINSURED_TABLE_KEPT = [
    pytest.param(BALANCE_UNINSURED_LOW_START, BALANCE_UNINSURED_TIERS, id="K2-labels-from-the-low-end"),
    pytest.param(BALANCE_UNINSURED_PATIENT_PAYS, BALANCE_UNINSURED_TIERS, id="K3-patient-pays-column"),
    pytest.param(BALANCE_UNINSURED_DISCOUNT_WORD, BALANCE_UNINSURED_TIERS, id="K6-the-word-discount"),
    # Kept already before the re-review, pinned as they are.
    pytest.param(
        "Uninsured 201% - 250% 80% 251% - 300% 60% Insured $1 - $999 $1,000+ 201% - 250% 50% 80% 251% - 300% 30% 60%",
        BALANCE_UNINSURED_TIERS, id="K1-uninsured-table-before-the-insured-one",
    ),
    pytest.param(
        BALANCE_INSURED_ROWS + "Uninsured 201% to 250% of FPL 80% 251% to 300% of FPL 60%",
        BALANCE_UNINSURED_TIERS, id="K4-labels-with-to-and-of-fpl",
    ),
    pytest.param(
        "Insured $1 - $999 $1,000+ 201% - 250% 50% 80% 251% - 300% 30% 60% || Uninsured 201% - 250% 80% || 251% - 300% 60%",
        BALANCE_UNINSURED_TIERS, id="K5-uninsured-table-joined-from-spans",
    ),
    pytest.param(
        "Hospital Balance $1 - $999 $1,000+ 201% - 300% 50% 75% 301% - 400% 25% 50% Physician 201% - 300% 40% 301% - 400% 20%",
        [("200", "300", 40), ("300", "400", 20)], id="K7-physician-table-after-a-hospital-one-by-balance",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "bands"), BALANCE_UNINSURED_TABLE_KEPT)
def test_balance_tables_keep_close_variants_of_an_uninsured_table_after_an_insured_one(
    quote, bands
):
    from waive.atlas.verify import tiers_split_by_balance

    assert not tiers_split_by_balance(quote, balance_tiers(*bands))


BALANCE_LATER_ROWS_HELD = [
    pytest.param(
        "Hospital Balance $1 - $999 $1,000+ 201% - 300% 50% 75% 301% - 400% 25% 50% Physician 201% - 300% 40% 301% - 400% 20%",
        [("200", "300", 50), ("300", "400", 25)], id="K8-hospital-column-beside-a-physician-table-that-differs",
    ),
    pytest.param(
        PRAIRIE_RIDGE_TABLE + " Summary 201% - 250% 70%",
        PRAIRIE_RIDGE_BANDS, id="K10-a-later-summary-row-holds-one-stored-percentage",
    ),
    pytest.param(
        PRAIRIE_RIDGE_TABLE + " " + PRAIRIE_RIDGE_TABLE,
        PRAIRIE_RIDGE_BANDS, id="K12-the-table-printed-twice",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "bands"), BALANCE_LATER_ROWS_HELD)
def test_balance_tables_still_reject_one_column_beside_later_rows_that_are_no_other_table(
    quote, bands
):
    # K12: a later row that repeats the tier's own row is the same table printed again, not an
    # uninsured table after it, even though its first cell is the stored percentage.
    from waive.atlas.verify import tiers_split_by_balance

    assert tiers_split_by_balance(quote, balance_tiers(*bands))


def test_balance_tables_read_the_word_discount_only_in_a_later_row():
    # K6's word is read only where the uninsured table is sought: H still reads a row's cells
    # right after its label.
    from waive.atlas.verify import row_cells

    tier = balance_tiers(("200", "250", 80))[0]
    assert row_cells(normalize("201% - 250% discount 80%"), tier) == []


_MISREAD_TIER_SHEETS = [
    ("HARDSHIP_TIER_REASON", CECIL_HARDSHIP, [(400, 450, 40), (450, 500, 35)], "MD",
     CECIL_HARDSHIP),
    ("ADDITIONAL_TIER_REASON", LAKEWOOD_TIERS, [(300, 400, 25)], "MO", LAKEWOOD_TIERS),
    ("INSURED_TABLE_REASON", HENRY_FORD_INSURED_TABLE, HENRY_FORD_BANDS, "MI", HENRY_FORD_TABLES),
    ("INSURED_TABLE_REASON", DARTMOUTH_INSURED_TIERS, DARTMOUTH_BANDS, "NH",
     DARTMOUTH_UNINSURED_30),
    ("REGULATED_COLUMN_REASON", MEDSTAR_REDUCED_COST_TABLE, MEDSTAR_WASHINGTON_COLUMN, "MD",
     MEDSTAR_REDUCED_COST_TABLE),
    ("TIERS_SPLIT_REASON", TUFTS_SERVICE_TABLE, [(150, 300, 30)], "MA", TUFTS_SERVICE_TABLE),
    ("TIERS_SPLIT_REASON", BERKSHIRE_SERVICE_TABLE, [(0, 400, "46.07")], "MA",
     BERKSHIRE_SERVICE_TABLE),
    ("BALANCE_COLUMNS_REASON", PRAIRIE_RIDGE_TABLE, PRAIRIE_RIDGE_BANDS, "WI",
     PRAIRIE_RIDGE_POLICY),
]  # fmt: skip


@pytest.mark.parametrize(("reason", "quote", "bands", "state", "document"), _MISREAD_TIER_SHEETS)
def test_verify_sheet_rejects_a_misread_discount_table(reason, quote, bands, state, document):
    from waive.atlas import verify

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document + "\n"}
    report = verify_sheet(with_tiers_in(quote, bands, state), docs)
    assert ("eligibility.discount_tiers", getattr(verify, reason)) in report.rejected


_TIER_SHEETS_READ_RIGHT = [
    (MEDSTAR_REDUCED_COST_TABLE, MEDSTAR_HSCRC_COLUMN, "MD", MEDSTAR_REDUCED_COST_TABLE),
    (MEDSTAR_REDUCED_COST_TABLE, MEDSTAR_WASHINGTON_COLUMN, "DC", MEDSTAR_REDUCED_COST_TABLE),
    (MASS_HEALTH_PARTIAL, [(150, 300, 20)], "MA", MASS_HEALTH_PARTIAL),
    (ONE_TABLE_FOR_BOTH, [(200, 250, 80)], "ID", ONE_TABLE_FOR_BOTH),
    (HENRY_FORD_INSURED_TABLE, HENRY_FORD_BANDS, "MI", "Financial assistance is available to both "
     "uninsured and insured patients. Discounts are based on the table below: \n"
     + HENRY_FORD_INSURED_TABLE),
    (DARTMOUTH_INSURED_TIERS, DARTMOUTH_BANDS, "NH", DARTMOUTH_AWARDS),
    (UVM_AWARDS, [(250, 400, 40)], "VT", UVM_AWARDS),
    (GRANDVIEW_SPANS, [(250, 300, 95), (300, 350, 89), (350, 400, 84)], "CO", GRANDVIEW_SPANS),
    (TOMAH_AGREEING_ROW, [(300, 400, 42)], "WI", TOMAH_AGREEING_ROW),
    (BALANCE_UNINSURED_LOW_START, [(200, 250, 80), (250, 300, 60)], "WI",
     BALANCE_UNINSURED_LOW_START),
    (BALANCE_UNINSURED_PATIENT_PAYS, [(200, 250, 80), (250, 300, 60)], "WI",
     BALANCE_UNINSURED_PATIENT_PAYS),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "bands", "state", "document"), _TIER_SHEETS_READ_RIGHT)
def test_verify_sheet_keeps_a_discount_table_read_right(quote, bands, state, document):
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document + "\n"}
    report = verify_sheet(with_tiers_in(quote, bands, state), docs)
    assert not [r for r in report.rejected if r[0] == "eligibility.discount_tiers"]


def test_verify_sheet_holds_columbus_communitys_bill_size_table():
    # 521338's table is rejected for its bill-size columns and for nothing else, so no earlier
    # tiers reason drops it without holding the sheet.
    from waive.atlas.verify import BALANCE_COLUMNS_REASON, HOLDING_REASONS

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + PRAIRIE_RIDGE_POLICY + "\n"}
    report = verify_sheet(with_tiers_in(PRAIRIE_RIDGE_TABLE, PRAIRIE_RIDGE_BANDS, "WI"), docs)
    assert report.rejected == [("eligibility.discount_tiers", BALANCE_COLUMNS_REASON)]
    assert BALANCE_COLUMNS_REASON in HOLDING_REASONS


# Novant Health (340085, 340158, 340190, 340195): uninsured patients get a 100% adjustment up to
# 300%, and the insured patients' paragraph after it gives 100% below 200% and 75% and 50% above.
NOVANT_BANDS = [(200, 250, 75), (250, 300, 50)]
DARTMOUTH_INSURED_AWARDS = (
    "For insured patients whose household income is at or below 250% of FPL, we will waive (i.e., "
    "100% discount) all out-of-pocket costs for emergency and medically necessary services "
    "rendered (i.e., the care is free). " + DARTMOUTH_INSURED_TIERS
)


def with_free_limit_and_tiers(value, free_quote, tiers_quote, bands, state):
    sheet = with_tiers_in(tiers_quote, bands, state)
    cited = sheet.eligibility.free_care_max_fpl.model_copy(
        update={"value": Decimal(value), "quote": free_quote}
    )
    return sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"free_care_max_fpl": cited})}
    )


# Novant Brunswick (340158) quoted free care to 300% from the insured patients' table, where 300%
# tops a 50% band; its siblings free care to 200% from the whole paragraph.
_FREE_LIMITS_IN_AN_INSURED_TABLE = [
    (300, NOVANT_INSURED_TABLE),
    (200, NOVANT_INSURED_PARAGRAPH),
    (200, "Income below 200% of FPL: 100% discount."),
]


@pytest.mark.parametrize(("value", "quote"), _FREE_LIMITS_IN_AN_INSURED_TABLE)
def test_verify_sheet_rejects_free_care_quoted_from_a_table_for_insured_patients_only(value, quote):
    from waive.atlas.verify import INSURED_TABLE_REASON

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + NOVANT_AWARDS + "\n"}
    sheet = with_free_limit_and_tiers(value, quote, NOVANT_INSURED_PARAGRAPH, NOVANT_BANDS, "NC")
    report = verify_sheet(sheet, docs)
    assert ("eligibility.discount_tiers", INSURED_TABLE_REASON) in report.rejected
    assert ("eligibility.free_care_max_fpl", INSURED_TABLE_REASON) in report.rejected


_FREE_LIMITS_BESIDE_A_TABLE_READ_RIGHT = [
    # A table for both populations: the free band in it is everyone's.
    (200, "Income below 200% of FPL: 100% discount.", NOVANT_INSURED_TABLE,
     "Financial assistance is available to both uninsured and insured patients, as follows: "
     + NOVANT_INSURED_TABLE),
    # Dartmouth Health (301304, 301305, 471302): uninsured patients get the insured patients' free
    # band and tiers too.
    (250, "For insured patients whose household income is at or below 250% of FPL, we will waive "
     "(i.e., 100% discount) all out-of-pocket costs", DARTMOUTH_INSURED_AWARDS, DARTMOUTH_AWARDS),
]  # fmt: skip


@pytest.mark.parametrize(
    ("value", "free_quote", "tiers_quote", "document"), _FREE_LIMITS_BESIDE_A_TABLE_READ_RIGHT
)
def test_verify_sheet_keeps_free_care_from_a_table_everyone_gets(
    value, free_quote, tiers_quote, document
):
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document + "\n"}
    bands = DARTMOUTH_BANDS if tiers_quote == DARTMOUTH_INSURED_AWARDS else NOVANT_BANDS
    sheet = with_free_limit_and_tiers(value, free_quote, tiers_quote, bands, "NH")
    report = verify_sheet(sheet, docs)
    assert not [r for r in report.rejected if r[0].startswith("eligibility.")]


# A free limit quoted from a sentence before the insured table, naming uninsured patients or no
# population at all: it ends before the table starts.
@pytest.mark.parametrize(
    "uninsured",
    [
        "Uninsured patients with income at or below 300% of FPL will obtain a 100% adjustment.",
        "Patients with income at or below 300% of FPL will obtain a 100% adjustment.",
    ],
)
def test_free_care_quoted_before_an_insured_table_is_not_rejected_for_it(uninsured):
    from waive.atlas.verify import INSURED_TABLE_REASON

    docs = {
        SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT
        + "\n"
        + uninsured
        + " Insured Patients. FOR NORTH CAROLINA RESIDENTS ONLY: "
        + NOVANT_INSURED_PARAGRAPH
        + "\n"
    }
    sheet = with_free_limit_and_tiers(300, uninsured, NOVANT_INSURED_PARAGRAPH, NOVANT_BANDS, "NC")
    report = verify_sheet(sheet, docs)
    assert ("eligibility.discount_tiers", INSURED_TABLE_REASON) in report.rejected
    assert ("eligibility.free_care_max_fpl", INSURED_TABLE_REASON) not in report.rejected


INSURED_LEAD_300 = (
    "For qualifying insured patients with incomes less than 300% of FPL, patient responsibility is "
    "discounted based on the table below."
)
# Free-care limits from elsewhere in the document, beside an insured table (reviews of 7.17.10):
# a general sentence beside a table quoted from spans, a short free-care span that also occurs in
# the table, and the uninsured paragraph joined to the table's first row.
_FREE_LIMITS_ELSEWHERE_BESIDE_AN_INSURED_TABLE = [
    (200, "Patients with income at or below 200% of FPL receive free care for all services.",
     INSURED_LEAD_300 + " || Household Income || " + NOVANT_INSURED_TABLE,
     "Definitions. Household Income: the income of everyone in the patient's family. Free Care. "
     "Patients with income at or below 200% of FPL receive free care for all services. Insured "
     "Patients: " + INSURED_LEAD_300 + " Household Income Discount " + NOVANT_INSURED_TABLE),
    (200, "Patients with income at or below 200% of FPL qualify for free care, a || 100% discount",
     NOVANT_INSURED_PARAGRAPH,
     "Free Care. Patients with income at or below 200% of FPL qualify for free care, a\n- Page 3 -\n"
     "100% discount off all charges. " + NOVANT_UNINSURED + NOVANT_INSURED_HEADED),
    (300, "Uninsured patients with income at or below 300% of FPL will obtain a 100% adjustment. || "
     "Income below 200% of FPL: 100% discount.", NOVANT_INSURED_PARAGRAPH,
     "Uninsured Patients. Uninsured patients with income at or below 300% of FPL will obtain a "
     "100% adjustment. " + NOVANT_INSURED_HEADED),
]  # fmt: skip


@pytest.mark.parametrize(
    ("value", "free_quote", "tiers_quote", "document"),
    _FREE_LIMITS_ELSEWHERE_BESIDE_AN_INSURED_TABLE,
)
def test_free_care_from_elsewhere_beside_an_insured_table_is_not_rejected_for_it(
    value, free_quote, tiers_quote, document
):
    from waive.atlas.verify import INSURED_TABLE_REASON

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document + "\n"}
    sheet = with_free_limit_and_tiers(value, free_quote, tiers_quote, NOVANT_BANDS, "NC")
    report = verify_sheet(sheet, docs)
    assert ("eligibility.discount_tiers", INSURED_TABLE_REASON) in report.rejected
    assert ("eligibility.free_care_max_fpl", INSURED_TABLE_REASON) not in report.rejected


INSURED_REMAINING = (
    "Insured Patients: For qualifying insured patients, the remaining balance after insurance is "
    "discounted as follows: "
)
# Free-care limits beside an insured table that the rule keeps (reviews of 7.17.10): a general
# sentence that states the limit and runs into the table, a limit in
# words beside a row's "100% discount", and short spans that also occur in the table.
_FREE_LIMITS_STATED_OUTSIDE_AN_INSURED_TABLE = [
    (200, "Patients with income at or below 200% of FPL receive free care. " + INSURED_REMAINING
     + "Income below 200% of FPL: 100% discount.",
     "Patients with income at or below 200% of FPL receive free care. " + INSURED_REMAINING
     + NOVANT_INSURED_TABLE),
    (100, "Patients whose household income is at or below the federal poverty level receive free "
     "care. || Income below 200% of FPL: 100% discount.",
     "Free Care. Patients whose household income is at or below the federal poverty level "
     "receive free care. " + INSURED_REMAINING + NOVANT_INSURED_TABLE),
    (200, "Income below 200% of FPL || All services are free of charge.",
     "Free Care Eligibility\nIncome below 200% of FPL\nAll services are free of charge.\n"
     + INSURED_REMAINING + NOVANT_INSURED_TABLE),
]  # fmt: skip


@pytest.mark.parametrize(
    ("value", "free_quote", "document"), _FREE_LIMITS_STATED_OUTSIDE_AN_INSURED_TABLE
)
def test_free_care_stated_outside_an_insured_table_is_not_rejected_for_it(
    value, free_quote, document
):
    from waive.atlas.verify import INSURED_TABLE_REASON

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document + "\n"}
    sheet = with_free_limit_and_tiers(value, free_quote, NOVANT_INSURED_TABLE, NOVANT_BANDS, "NC")
    report = verify_sheet(sheet, docs)
    assert ("eligibility.discount_tiers", INSURED_TABLE_REASON) in report.rejected
    assert ("eligibility.free_care_max_fpl", INSURED_TABLE_REASON) not in report.rejected


def test_free_care_from_an_insured_table_in_another_document_is_not_rejected_for_it():
    from waive.atlas.verify import INSURED_TABLE_REASON

    docs = {
        SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + NOVANT_AWARDS + "\n",
        "fap-uninsured": "Uninsured patients: Income below 200% of FPL: 100% discount.",
    }
    sheet = with_free_limit_and_tiers(
        200,
        "Income below 200% of FPL: 100% discount.",
        NOVANT_INSURED_PARAGRAPH,
        NOVANT_BANDS,
        "NC",
    )
    free = sheet.eligibility.free_care_max_fpl.model_copy(update={"source_id": "fap-uninsured"})
    sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"free_care_max_fpl": free})}
    )
    report = verify_sheet(sheet, docs)
    assert ("eligibility.discount_tiers", INSURED_TABLE_REASON) in report.rejected
    assert not [r for r in report.rejected if r[0] == "eligibility.free_care_max_fpl"]


# Free-care limits the publication audit (2026-10-24) found misread: rules R3' and R8'. A quote
# named for a hospital is the one it published, or its policy's own text.
LAKEWOOD_FREE_BAND = (
    "0-100% FPL – patient service fee\n1. Outpatient office visit $5\n"
    "2. Emergency Department $10\n3. Inpatient 100% financial assistance"
)
CAYUGA_NOMINAL = (
    "A patient whose household income, as determined by the application income worksheet, is "
    "equal to or less than 100% of the most recent Federal Poverty Guidelines qualifies for a "
    "nominal payment limit as designated by major service category, the rest will be written off."
)
EMORY_FREE_LIMIT = (
    "If Family Income of a patient not enrolled in Medicaid is less than \nor equal to 200% of the "
    "Federal Poverty Guidelines, the patient will \nreceive 100% charity care adjustment for "
    "Eligible Health Care \nServices (consistent with Indigent Care Trust Fund requirements)."
)
EMORY_AWARDS = (
    "b. " + EMORY_FREE_LIMIT + "  \nc. If Family Income of a patient who is not enrolled in "
    "Medicaid and \nis uninsured is at least 201 % but less than or equal to 350% of the \nFederal "
    "Poverty Guidelines, the patient will receive 100% financial \nassistance for the patient’s "
    "personal responsibility for Eligible \nHealth Care Services. \n3. Family Income must be "
    "verified through either the Application Process or \nthe External Screening Process, as "
    "further described below. \n6. NOTE: Uninsured patients whose Family Income is greater than "
    "350% of \nthe U.S. Federal Poverty Guidelines may qualify for a 65% self-pay \ndiscount on "
    "Gross Charges when payment arrangements are established \nwith Emory Healthcare."
)
ENLOE_FREE_LIMIT = "Families with income less than 150% of the Federal Poverty Level may be eligible for free care."
ENLOE_HOSPITAL_CHARGES = (
    "## Hospital Charges\n\nFinancially qualified families:\n\n*   " + ENLOE_FREE_LIMIT + "\n*   "
    "Families with incomes between 151% and 300% of the Federal Poverty Level are eligible for "
    "free care after a $100 per visit co-pay.\n*   Families with incomes between 301% and 400% of "
    "the Federal Poverty Level are eligible for Medicare pricing or the self-pay discount of 55%, "
    "whichever is less.\n"
)
LIMA_FREE_LIMIT = (
    "offers emergency and other medically necessary hospital-level services free of charge if the "
    "patient is a resident of Ohio and the patient’s income is at or below 100% of the Federal "
    "Poverty Guidelines (the FPG)"
)
LIMA_AWARDS = (
    "As a participant in the HCAP Program, LMHS " + LIMA_FREE_LIMIT + ". • General Financial "
    "Assistance Policy In addition to HCAP, under LMHS’s Financial Assistance Policy, LMHS "
    "provides financial assistance for emergency and other medically necessary care as a discount "
    "from our gross hospital charges if the patient is a resident in the Hospital Service Area "
    "and meets one of the following criteria as determined by the patient’s insurance status: "
    "Insured vs. Uninsured o Insured. For those patients who have insurance and do not qualify "
    "for HCAP but fall within 101-200% of the FPG, they will be eligible for a 100% discount on "
    "any co-pay, co-insurance, and deductible after insurance. o Uninsured. For patients without "
    "insurance, a discount of up to 100% will be extended to those whose family income is at or "
    "below 200% of the FPG. Patients whose family income falls between 200% and 400% of the FPG "
    "will receive a standard discount of 95%"
)


_FREE_BAND_FEE_CASES = [
    # University Health Lakewood (260102) published free care to 100% from its 0-100% band, which
    # still charges $5 an office visit and $10 in the emergency department.
    (LAKEWOOD_FREE_BAND, True),
    ("Patients at or below 100% of the FPL pay $5 per outpatient visit and nothing for inpatient "
     "care.", True),
    # Cayuga Medical Center (330307): at or below 100% the patient still owes a nominal payment.
    (CAYUGA_NOMINAL, True),
    ("Patients at or below 200% FPL receive free care; patient fees are waived.", False),
    ("Patients at or below 100% of the FPL receive free care, but patient fees are not waived.",
     True),
    ("Patients at or below 200% of the FPL receive free care with no patient fees.", False),
    ("For incomes up to 200% of the FPL, service fees will not be charged and care is free.",
     False),
    ("For patients with incomes below 200% of the FPL, BronxCare will waive all charges and no "
     "nominal payment will be collected.", False),
    ("For eligible individuals with incomes up to 200% of the FPL: charges waived, no nominal "
     "payments due.", False),
    ("Family gross income at 0 to 200% of FPL Full Financial Assistance; $0 is billable to the "
     "patient.", False),
    ("Patients at or below 200% of the FPL receive a 100% discount. Add $5,680 per person for "
     "families larger than 8 people.", False),
    # Advocate Lutheran General (140223) and Good Samaritan (140288): the dollar figure is an income.
    ("Patients with household income at or below 300% FPL (~$47,880/yr single) qualify for full "
     "financial assistance, meaning zero out-of-pocket cost", False),
    ("Patients at or below 200% of the FPL, about $31,920 per year for one person, receive free "
     "care.", False),
    ("Patients at or below 200% of the FPL, $62,400 per calendar year for four, receive free care.",
     False),
    # A fee priced per period still charges: Exeter (300023) bills "$15.00 per 30 day period".
    ("Patients at or below 100% of the FPL pay a $10 per month fee.", True),
    ("Recurring (such as $15.00 per 30 day \nperiod Oncology/Radiation, Rehab, Sleep, Wound)", True),
    # Lake Charles Memorial (190060): free care "subject to a minimal fee".
    ("Patients whose gross family income does not exceed 201% of the current Federal Poverty "
     "Guidelines (FPG) will qualify for full coverage of any hospital and/or physician charges, "
     "subject to a minimal fee based on a sliding scale.", True),
    # North Shore University (330106): "at no charge or at the nominal payment level" may charge.
    ("Patients whose family income is at or below 100% of the FPG are eligible to receive "
     "emergency or medically necessary services at no charge or at the nominal payment level "
     "defined by the NYSDOH;", True),
    # Linton Regional (351328): "Patients will not be required a nominal fee."
    ("Patients will not be required a nominal fee.", False),
    ("Patients at or below 200% of the FPL will not be charged a nominal fee.", False),
    ("Patients at or below 200% of the FPL will not be charged any patient fees.", False),
    # A clinic's copay with no amount is not caught (Mizell, 010007: hospital care is free).
    ("If the patient's income is under 200% of the FPG, the patient is approved for financial "
     "assistance at 100% with no patient financial responsibility except for any applicable "
     "clinic visit copays.", False),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "expected"), _FREE_BAND_FEE_CASES)
def test_free_band_charges_patient(quote, expected):
    from waive.atlas.verify import free_band_charges_patient

    assert free_band_charges_patient(quote) is expected


_FULL_HELP_ABOVE_CASES = [
    # Emory (110069, and St Francis-Emory, 110129) published free care to 200% from clause b,
    # while clause c of the same policy gives uninsured patients at 201%-350% 100% financial
    # assistance.
    (200, EMORY_AWARDS, True),
    (250, EMORY_AWARDS, False),
    (200, "Patients between 201% and 300% of the FPL receive a 100% discount.", True),
    (100, "Uninsured patients between 101% and 200% of the FPL receive a 100% discount.", True),
    # Enloe (050039): the 151%-300% band is free only after a $100 co-pay a visit.
    (150, ENLOE_HOSPITAL_CHARGES, False),
    # Lima Memorial (360009): the 101%-200% band waives an insured patient's co-pays only.
    (100, LIMA_AWARDS, False),
    # Decision B: "may ... up to 100%" is no free band.
    (200, "Patients whose income is between 201% and 300% of the FPL may be eligible for up to a "
     "100% discount.", False),
    (200, "Patients between 201% and 300% of the FPL may receive up to 100% financial assistance.",
     False),
    (200, "Insured patients between 201% and 300% of the FPL receive a 100% discount.", False),
    (200, "Non-insured patients between 201% and 300% of the FPL receive free care.", True),
    (200, "Patients between 201% and 300% of the FPL receive a 100% discount on deductibles.",
     False),
    (200, "Patients between 201% and 300% of the FPL receive a 100% discount after a $25 per "
     "visit fee.", False),
    (200, "Income 0-200% of FPL: 100% discount. Income 201-300% of FPL: 75% discount. Income "
     "301-400% of FPL: 50% discount.", False),
    # A band that starts well above the limit is no free band next to it, though a flattened
    # table header puts a full-help column right after it: SVMC (470012), Hampton Regional
    # (420072) and Holland (230072) publish these limits rightly.
    (250, "income requirements are: family size <=250% fpl 251%-300% 300%-400% fpl 100% discount "
     "75% discount 70% discount", False),
    (200, "100% 200% 201% - 300% 301% - 400% family size poverty level maximum income for 100% "
     "write off", False),
]  # fmt: skip


@pytest.mark.parametrize(("value", "document", "expected"), _FULL_HELP_ABOVE_CASES)
def test_full_help_band_above(value, document, expected):
    from waive.atlas.verify import full_help_band_above

    assert full_help_band_above(Decimal(value), document) is expected


def with_free_limit_in(value, quote, state):
    sheet = with_free_limit(value, quote)
    return sheet.model_copy(update={"hospital": sheet.hospital.model_copy(update={"state": state})})


_MISREAD_FREE_LIMITS = [
    ("FREE_BAND_FEE_REASON", 100, LAKEWOOD_FREE_BAND, "MO", LAKEWOOD_TIERS),
    ("FREE_BAND_FEE_REASON", 100, CAYUGA_NOMINAL, "NY", CAYUGA_NOMINAL),
    ("FREE_LIMIT_BELOW_FULL_HELP_REASON", 200, EMORY_FREE_LIMIT, "GA", EMORY_AWARDS),
]


@pytest.mark.parametrize(("reason", "value", "quote", "state", "document"), _MISREAD_FREE_LIMITS)
def test_verify_sheet_rejects_a_misread_free_care_limit(reason, value, quote, state, document):
    from waive.atlas import verify

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document + "\n"}
    report = verify_sheet(with_free_limit_in(value, quote, state), docs)
    assert ("eligibility.free_care_max_fpl", getattr(verify, reason)) in report.rejected


_FREE_LIMITS_READ_RIGHT = [
    (150, ENLOE_FREE_LIMIT, "CA", ENLOE_HOSPITAL_CHARGES),
    (100, LIMA_FREE_LIMIT, "OH", LIMA_AWARDS),
    (200, "Patients at or below 200% of the FPL receive free care. Patients between 201% and 300% "
     "of the FPL may receive up to 100% financial assistance.", "MA", ""),
    # SVMC (470012): the 300%-400% band before the table's full-help column is not the free band.
    (250, "Patients with household income at or below 250% of the Federal Poverty Guidelines "
     "receive a 100% discount.", "VT", "Income requirements are: Family Size <=250% FPL "
     "251%-300% 300%-400% FPL 100% Discount 75% Discount 70% Discount"),
]  # fmt: skip


@pytest.mark.parametrize(("value", "quote", "state", "document"), _FREE_LIMITS_READ_RIGHT)
def test_verify_sheet_keeps_a_free_care_limit_read_right(value, quote, state, document):
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + document + "\n" + quote + "\n"}
    report = verify_sheet(with_free_limit_in(value, quote, state), docs)
    assert not [r for r in report.rejected if r[0] == "eligibility.free_care_max_fpl"]


# Owensboro Health Muhlenberg (180004, and its sisters 180038 and 180070) published free care to
# 300% from the system's FAQ page, an Eve import, while policy 100-317, effective 1/6/26, which the
# same sheets cite, gives "100% assistance" up to 400%. Verbatim from the stored documents.
OWENSBORO_FAQ_ID = "web-378082c0ab26ee03"
OWENSBORO_POLICY_ID = "fap-738db57f691c27d1"
OWENSBORO_FREE_LIMIT = (
    "Incomes up to 300% of the federal poverty level are eligible for 100% financial assistance."
)
OWENSBORO_FAQ = (
    "Q. What income level qualifies?\nA. Incomes up to 300% of the federal poverty level are "
    "eligible for 100% financial assistance. A minimum of 80% assistance is available for incomes "
    "up to 400% of the federal poverty level.\nQ. How much co"
)
OWENSBORO_POLICY = (
    "5. Complies with the Patient Responsibilities listed in Section III.E. \nUnder the Financial "
    "Assistance Program, Uninsured Patients and Patients with a balance due after insurance that "
    "\nhave a household income (including Assets such as checking or savings accounts) at or "
    "below 400% of the Federal \nPoverty Guidelines are eligible for 100% assistance. \n"
)
OWENSBORO_DOCS = {OWENSBORO_FAQ_ID: OWENSBORO_FAQ, OWENSBORO_POLICY_ID: OWENSBORO_POLICY}
# Cape Fear Valley (340028, 340071, 340188, 341315), verbatim: the bracketed "100% assistance"
# sentence follows the 200% one, and the discount band "between 201% and 400%" follows it.
CAPE_FEAR_PAGE_ID = "web-d2c67f8bfff0fbae"
CAPE_FEAR_POLICY = (
    "Definitions: \nCharity (Indigent) means household income that is equal to or less than 200% "
    "of the Federal \nPoverty Guidelines.  (Qualifying applicants will receive 100% assistance "
    "with their hospital \nobligation.) \n \nDiscount means a sliding scale reduction in patient "
    "balances when household income is between \n201% and 400% of the federal poverty "
    "guidelines.  The discount will be between 25% and 75%. \n"
)
CAPE_FEAR_PAGE = (
    "Charity (indigent) - household income that is equal to or less than 200% of the Federal "
    "Poverty Guidelines. (Qualifying applicants will receive 100% assistance with their hospital "
    "obligation.)\nDiscount - a sliding scale reduction in patient balances when household income "
    "is between 201% and 500% of the federal poverty guidelines. The discount will be between 25% "
    "and 75%."
)
# A current policy that agrees with the FAQ (constructed).
POLICY_AGREEING_AT_300 = (
    "Patients at or below 300% of the Federal Poverty Guidelines are eligible for 100% assistance."
)


def test_policy_free_care_limits_reads_100_percent_assistance():
    from waive.atlas.verify import free_care_limits_stated, policy_free_care_limits

    assert policy_free_care_limits(OWENSBORO_POLICY) == {Decimal("400")}
    # The shared reading is unchanged, so publish.document_conflicts still keeps The Outer Banks
    # Hospital (341324), whose older page alone gives "100% assistance" below 200%.
    assert free_care_limits_stated(OWENSBORO_POLICY) == set()


def test_policy_free_care_limits_ends_a_sentence_after_a_closing_bracket():
    from waive.atlas.verify import policy_free_care_limits

    assert policy_free_care_limits(CAPE_FEAR_POLICY) == set()


@pytest.mark.parametrize(
    "policy",
    [
        # Decision B: a hedged "up to 100% assistance" names no free-care limit (constructed).
        "Patients with income at or below 400% of the Federal Poverty Guidelines may be eligible "
        "for up to 100% assistance.",
        "Patients at or below 400% of the Federal Poverty Guidelines receive up to 100% "
        "assistance.",
        # Cost sharing waived is no free band (constructed, Lima's shape).
        "Insured patients at or below 400% of the Federal Poverty Guidelines receive 100% "
        "assistance with co-pays and deductibles.",
    ],
)
def test_policy_free_care_limits_skips_hedged_help_and_cost_sharing(policy):
    from waive.atlas.verify import policy_free_care_limits

    assert policy_free_care_limits(policy) == set()


def test_policy_contradicts_web_limit_holds_owensboros_faq():
    from waive.atlas.verify import policy_contradicts_web_limit

    assert policy_contradicts_web_limit(Decimal("300"), OWENSBORO_FAQ_ID, OWENSBORO_DOCS)


@pytest.mark.parametrize(
    "source_id",
    [
        "fap-378082c0ab26ee03",
        "summary-378082c0ab26ee03",
        "billing-378082c0ab26ee03",
        "application-378082c0ab26ee03",
        "src-st-example-fap",
    ],
)
def test_policy_contradicts_web_limit_reads_only_web_pages(source_id):
    # The same two texts, the FAQ's under any other class: only a page of the hospital's site is
    # weighed against its policy. The Outer Banks Hospital (341324) quotes its 300 from ECU
    # Health's policy, and its older page saying 200 never holds it.
    from waive.atlas.verify import policy_contradicts_web_limit

    docs = {source_id: OWENSBORO_FAQ, OWENSBORO_POLICY_ID: OWENSBORO_POLICY}
    assert not policy_contradicts_web_limit(Decimal("300"), source_id, docs)


@pytest.mark.parametrize(
    ("value", "policies"),
    [
        # The page agrees with the policy.
        (400, [OWENSBORO_POLICY]),
        (300, [POLICY_AGREEING_AT_300]),
        # The policy names the value among its limits (constructed).
        (300, ["Patients at or below 300% of the FPL receive free care; patients at 301% to 400% "
               "of the FPL receive an 80% discount."]),
        # The policy names no free-care limit (constructed), or only hedged help.
        (300, ["A sliding scale of discounted charges is available up to 450% of the FPL."]),
        (300, ["Patients with income at or below 400% of the Federal Poverty Guidelines may be "
               "eligible for up to 100% assistance."]),
        # No policy at all.
        (300, []),
        # An older stored policy disagrees, the current one agrees (constructed): every policy
        # that names a limit must disagree.
        (300, [OWENSBORO_POLICY, POLICY_AGREEING_AT_300]),
    ],
)  # fmt: skip
def test_policy_contradicts_web_limit_keeps(value, policies):
    from waive.atlas.verify import policy_contradicts_web_limit

    docs = {OWENSBORO_FAQ_ID: OWENSBORO_FAQ}
    docs |= {f"fap-{number:016x}": policy for number, policy in enumerate(policies)}
    assert not policy_contradicts_web_limit(Decimal(value), OWENSBORO_FAQ_ID, docs)


def test_policy_contradicts_web_limit_needs_the_page_to_name_the_policys_limit():
    # An accepted miss (constructed from the FAQ): a page that names only its own 300 does not show
    # that it and the policy describe one scale.
    from waive.atlas.verify import policy_contradicts_web_limit

    page = OWENSBORO_FAQ.replace(
        " A minimum of 80% assistance is available for incomes up to 400% of the federal poverty "
        "level.",
        "",
    )
    docs = {OWENSBORO_FAQ_ID: page, OWENSBORO_POLICY_ID: OWENSBORO_POLICY}
    assert not policy_contradicts_web_limit(Decimal("300"), OWENSBORO_FAQ_ID, docs)
    # Nor is a page held whose text is not among the documents.
    assert not policy_contradicts_web_limit(
        Decimal("300"), OWENSBORO_FAQ_ID, {OWENSBORO_POLICY_ID: OWENSBORO_POLICY}
    )


def test_policy_contradicts_web_limit_keeps_cape_fear_valley():
    # A rebuild quoting the page's 200 is right: the policy's bracketed "100% assistance" names no
    # poverty level, and its 400 tops the discount band.
    from waive.atlas.verify import policy_contradicts_web_limit

    docs = {CAPE_FEAR_PAGE_ID: CAPE_FEAR_PAGE, "fap-dcd1ac5a6c7aa5c1": CAPE_FEAR_POLICY}
    assert not policy_contradicts_web_limit(Decimal("200"), CAPE_FEAR_PAGE_ID, docs)


@pytest.mark.xfail(strict=True, reason="residual hold the skeptic accepted (C20)")
def test_policy_contradicts_web_limit_holds_a_right_page_beside_a_county_band():
    # The skeptic's residual C20 (constructed): the policy's only sentence that is read is a county
    # residents' "100% assistance" to 400%, the page's own discount top, while its general free
    # band ("owe nothing") is not read. The right page's 200 is held for the admin, never
    # rewritten; the shape is not in the corpus. Strict, so a change in reach shows.
    from waive.atlas.verify import policy_contradicts_web_limit

    page = (
        "Free care up to 200% of the federal poverty level; discounts up to 400% of the federal "
        "poverty level."
    )
    policy = (
        "Patients at or below 200% of the FPL owe nothing. Residents of Daviess County at or below "
        "400% of the FPL are eligible for 100% assistance."
    )
    docs = {OWENSBORO_FAQ_ID: page, OWENSBORO_POLICY_ID: policy}
    assert not policy_contradicts_web_limit(Decimal("200"), OWENSBORO_FAQ_ID, docs)


def with_web_free_limit(value, quote, listed):
    """with_free_limit quoted from the Owensboro FAQ, with the FAQ and the `listed` source ids among
    the sheet's sources."""
    sheet = with_free_limit(value, quote)
    cited = sheet.eligibility.free_care_max_fpl.model_copy(update={"source_id": OWENSBORO_FAQ_ID})
    sources = [
        *sheet.sources,
        *(sheet.sources[0].model_copy(update={"id": id_}) for id_ in [OWENSBORO_FAQ_ID, *listed]),
    ]
    return sheet.model_copy(
        update={
            "eligibility": sheet.eligibility.model_copy(update={"free_care_max_fpl": cited}),
            "sources": sources,
        }
    )


def test_verify_sheet_holds_a_web_free_care_limit_the_policy_contradicts():
    from waive.atlas.verify import HOLDING_REASONS, WEB_LIMIT_CONTRADICTED_REASON

    sheet = with_web_free_limit(300, OWENSBORO_FREE_LIMIT, [OWENSBORO_POLICY_ID])
    report = verify_sheet(sheet, DOCS | OWENSBORO_DOCS)
    assert report.rejected == [("eligibility.free_care_max_fpl", WEB_LIMIT_CONTRADICTED_REASON)]
    assert WEB_LIMIT_CONTRADICTED_REASON in HOLDING_REASONS
    # Without the policy the same field passes: no other rule reads the FAQ's 300 as wrong.
    assert verify_sheet(sheet, DOCS | {OWENSBORO_FAQ_ID: OWENSBORO_FAQ}).ok


def test_verify_sheet_gives_a_web_page_ceiling_its_ceiling_reason():
    # The web-limit hold is the last free-care reason (final review of 7.20, M1): a page's quote
    # worded as a ceiling on any help keeps CEILING_REASON beside a policy it contradicts
    # (constructed).
    from waive.atlas.verify import CEILING_REASON, policy_contradicts_web_limit

    quote = (
        "Free or discounted care is available to patients with household income at or below 400% "
        "of the federal poverty level."
    )
    page = quote + " Patients at or below 200% of the federal poverty level receive the most help."
    policy = (
        "Patients at or below 200% of the Federal Poverty Guidelines are eligible for 100% "
        "assistance."
    )
    docs = {OWENSBORO_FAQ_ID: page, OWENSBORO_POLICY_ID: policy}
    assert policy_contradicts_web_limit(Decimal(400), OWENSBORO_FAQ_ID, docs)
    sheet = with_web_free_limit(400, quote, [OWENSBORO_POLICY_ID])
    report = verify_sheet(sheet, DOCS | docs)
    assert report.rejected == [("eligibility.free_care_max_fpl", CEILING_REASON)]


def test_verify_sheet_weighs_a_web_limit_only_against_the_sheets_own_policies():
    from waive.atlas.verify import TRANSLATION_REASON

    docs = DOCS | OWENSBORO_DOCS
    # A policy set aside contradicts nothing.
    sheet = with_web_free_limit(300, OWENSBORO_FREE_LIMIT, [OWENSBORO_POLICY_ID])
    assert verify_sheet(sheet, docs, {OWENSBORO_POLICY_ID: TRANSLATION_REASON}).ok
    # Nor does a stored policy the sheet does not list.
    assert verify_sheet(with_web_free_limit(300, OWENSBORO_FREE_LIMIT, []), docs).ok
    # A current policy that agrees beside the older one keeps the page's limit.
    agreeing = "fap-0000000000000300"
    sheet = with_web_free_limit(300, OWENSBORO_FREE_LIMIT, [OWENSBORO_POLICY_ID, agreeing])
    assert verify_sheet(sheet, docs | {agreeing: POLICY_AGREEING_AT_300}).ok


# Russell Regional (171350) published an assistance ceiling of 70 from its free-care line, while
# its table runs on to 200%, the policy's real ceiling.
RUSSELL_FREE_LINE = (
    "Patient/guarantors that fall below Level 1, 70% of FPL, will receive a 100% discount."
)
RUSSELL_FREE_CARE_LINE = (
    "Patient/guarantors that fall below Level 1, 70% of FPL, will receive free care."
)
_CEILING_FREE_BAND_CASES = [
    (RUSSELL_FREE_LINE, 70, True),
    # The same misread worded with no assistance word is still the free band, not a sentence
    # about something other than the hospital's help.
    (RUSSELL_FREE_CARE_LINE, 70, True),
    ("Patients with household income at or below 250% of the Federal Poverty Guidelines are "
     "eligible for free care.", 250, True),
    # Decision B: "may ... up to 100%" is a ceiling on help, not a free-care band.
    ("You may qualify for a discount of up to 100% if your income is at or below 400% of the "
     "Federal Poverty Level.", 400, False),
    ("You may receive a discount of up to 100 percent if your household income is at or below "
     "400% of the Federal Poverty Level.", 400, False),
    # The same hedge beside free-care words: only decision B's guard keeps these (Flagler, 100090,
    # one of the quotes decision B names; Holy Family, 161346).
    ("Patients with income at or below 400% of the FPL may be eligible for up to 100% free care.",
     400, False),
    ("Uninsured patients at or below 250% of the FPL may qualify for free care of up to 100% of "
     "the bill.", 250, False),
    ("If your family adjusted income is less than 200% of federal poverty guidelines, you may be "
     "eligible for up to a 100% discount.", 200, False),
    ("who have family incomes not in excess of 150% of the Federal Poverty Guidelines may be "
     "eligible to receive up to 100% Charity care based on their financial assistance "
     "application", 150, False),
    # A sentence that gives the free band and partial help too still states the ceiling: Dameron
    # (050122), NYU (330214), MDI (201304), 140101 and a sliding scale.
    ("You may qualify for a discount if your family income is at or below 400% of the Federal "
     "Poverty Level, and for free care if your family income is below 150% of the Federal "
     "Poverty Level.", 400, False),
    ("The hospital provides 100% discounts for eligible patients up to 600% FPL and lower "
     "discounts for eligible patients up to 800% FPL.", 800, False),
    ("MDI Hospital gives free care to Maine residents with family income at 200% or less of the "
     "Federal Poverty Income Guidelines and reduced care to those at 201-250% of the Federal "
     "Poverty Level.", 250, False),
    ("Generally speaking, patients eligible for discounted charges must have family incomes under "
     "600% of the Federal Poverty Guidelines, while patients eligible for free care must have "
     "family incomes under 200% of the Federal Poverty Guidelines.", 600, False),
    ("Patients at or below 400% of the Federal Poverty Level qualify for a sliding scale; those "
     "at or below 200% of the Federal Poverty Level receive free care.", 400, False),
    ("Patients at or below 400% of the Federal Poverty Level receive a 100% write-off below 200% "
     "and a 50% reduction above it.", 400, False),
    # "Discounted" in any form is partial help: stored documents (fap-cd9ff81781f7678d,
    # summary-521291f8eee52a63, fap-aeade0445a4616b8).
    ("Public safety-net hospital, free care up to 200% FPL, discounted to 250% FPL", 250, False),
    ("Discounted or free care is available up to 400% of the Federal Poverty guidelines below.",
     400, False),
    ("| Household Size | 100% FPL | 200% FPL (Free Care) | 400% FPL (Discounted) |", 400, False),
    ("Patients who are uninsured and whose family income is at or below 300% of the FPG are "
     "eligible to receive care at a fully discounted rate.", 300, True),
    # A ceiling quote that ties another percentage to the poverty level states more than the free
    # band, and an AGB price is partial help.
    ("FPL Tier 0% – 200% FPL 201% - 400% FPL Expected Patient Payment $0 PMT / 100% write-off "
     "AGB Percentage times remaining self-pay balance", 400, False),
    ("Financial assistance is available to patients with income up to 300% of the federal "
     "poverty level, with free care below 200% of the federal poverty level.", 300, False),
    ("Patients at or below 300% of the FPL receive a 100% discount; amounts generally billed apply "
     "to the rest.", 300, False),
    # Real ceilings read from the free band, which stay rejected: Cherokee (161362), NMC Health
    # (170103) and West Allis (520139).
    ("Full charity care shall be provided to underinsured and uninsured patients earning 200% or "
     "less of the Federal Poverty Income Guideline (FPIG).", 200, True),
    ("Patients who are determined to be financially indigent with a gross household income of 0% "
     "to 275% of Federal Poverty Guidelines, as updated by the U.S. Department of Health and Human "
     "Services, may be eligible for a financial assistance discount of 100% less the nominal flat "
     "fee outlined in section 6.0.", 275, True),
    ("Uninsured patients meeting all the above criteria with a household income between 0% and "
     "300% of the Federal Poverty Guidelines (FPG) are eligible for 100% ﬁnancial assistance.",
     300, True),
    # Ceiling wording names every kind of help, so it is no free band either.
    ("Generally, patients with family income at or below 400% of the federal poverty level will "
     "be eligible for charity (free) care or discounted (reduced) care.", 400, False),
    (CEILING_SENTENCE, 300, False),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "value", "free_band"), _CEILING_FREE_BAND_CASES)
def test_a_ceiling_quoted_from_the_free_care_band_is_rejected(quote, value, free_band):
    from waive.atlas.verify import CEILING_FREE_BAND_REASON, ceiling_problem

    expected = CEILING_FREE_BAND_REASON if free_band else None
    assert ceiling_problem(quote, Decimal(value)) == expected


@pytest.mark.parametrize(
    ("quote", "reason"),
    [
        (RUSSELL_FREE_CARE_LINE, "CEILING_NOT_ASSISTANCE_REASON"),
        ("Patients at or below 200% of the FPL may qualify for Medicaid.",
         "CEILING_OTHER_PROGRAM_REASON"),
        ("Patients at or below 300% of the FPL may qualify for assistance from the Health Safety "
         "Net.", "CEILING_OTHER_PROGRAM_REASON"),
        (RUSSELL_FREE_LINE, None),
        ("Patients who are not eligible for Medicaid and earn up to 400% of the FPL qualify for "
         "financial assistance.", None),
    ],
)  # fmt: skip
def test_ceiling_assistance_problem(quote, reason):
    # The tests ceiling_problem runs after the free-band reading, which the pipeline runs again
    # on an owner's ruled ceiling (pipeline._keep_owner_ruled_ceiling).
    from waive.atlas import verify

    expected = getattr(verify, reason) if reason else None
    assert verify.ceiling_assistance_problem(quote) == expected


def test_verify_sheet_keeps_a_hedged_ceiling_beside_free_care_words():
    # Decision B: the sheet is neither rejected nor held for it.
    quote = (
        "Patients with income at or below 400% of the FPL may be eligible for up to 100% free care."
    )
    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + quote + "\n"}
    report = verify_sheet(with_ceiling(400, quote), docs)
    assert "eligibility.assistance_ceiling_fpl" in report.accepted


def test_verify_sheet_rejects_a_ceiling_quoted_from_the_free_care_band():
    from waive.atlas.verify import CEILING_FREE_BAND_REASON

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + RUSSELL_FREE_LINE + "\n"}
    report = verify_sheet(with_ceiling(70, RUSSELL_FREE_LINE), docs)
    assert ("eligibility.assistance_ceiling_fpl", CEILING_FREE_BAND_REASON) in report.rejected


# UnityPoint's policy (fap-ec276fb294e1a7f3) gives its Illinois hospitals a Schedule B of their
# own, and Trinity Bettendorf (160104), in Iowa, published free care to 200% from it.
UNITYPOINT_IL_SCHEDULE = (
    "B.  An IL UPH Hospital shall provide a charitable discount of 100% of its charges\nfor all "
    "medically necessary health care services exceeding $ 150 in any one \ninpatient admission "
    "or outpatient encounter to any Uninsured Patient who \napplies for a discount and has family "
    "income of not more than 200% of the \nfederal poverty income guidelines."
)
_OTHER_STATE_FACILITY_CASES = [
    (UNITYPOINT_IL_SCHEDULE, "IA", True),
    (UNITYPOINT_IL_SCHEDULE, "IL", False),
    ("Each IL UPH Hospital shall provide a discount of 65% to incomes from 201% to 225% of the "
     "FPIG.", "IA", True),
    # Lower-case words are never postal codes.
    ("An in UPH Hospital shall provide a charitable discount of 100% of its charges.", "IA", False),
    ("Care at any or UPH Hospital is free up to 200% of the FPL.", "IA", False),
    ("Patients of all me UPH Hospitals receive free care up to 200% of the FPL.", "IA", False),
    # Capitals with no determiner and acronym: Northwestern's NM hospitals (IL), Northern Light's
    # CA Dean and A.R. Gould (ME), a VA facility (Veterans Affairs), Aultman's capital OR (OH).
    ("9. NM Huntley, NM McHenry and NM Woodstock Hospitals 10. Palos Community Hospital", "IL",
     False),
    ("Acadia Hospital A.R. Gould Hospital Blue Hill Hospital CA Dean Hospital Eastern Maine "
     "Medical Center", "ME", False),
    ("services are provided to Veterans Administration recipients who refuse transfer to a VA "
     "facility", "GA", False),
    ("Aultman/Aultman Orrville OR Aultman Alliance Hospital Patient Outreach Services", "OH",
     False),
    ("CARE PROVIDED IN HOSPITAL FACILITIES OR CLINICS is covered for patients at or below 200% of "
     "FPL.", "OH", False),
]  # fmt: skip


@pytest.mark.parametrize(("quote", "state", "expected"), _OTHER_STATE_FACILITY_CASES)
def test_names_other_state_facility(quote, state, expected):
    from waive.atlas.verify import names_other_state_facility

    assert names_other_state_facility(quote, state) is expected


def test_verify_sheet_rejects_an_income_limit_from_another_states_facility_section():
    from waive.atlas.verify import OTHER_STATE_FACILITY_REASON, OTHER_STATE_REASON

    docs = {SAMPLE_SOURCE_ID: SAMPLE_POLICY_TEXT + "\n" + UNITYPOINT_IL_SCHEDULE + "\n"}
    free = "eligibility.free_care_max_fpl"
    report = verify_sheet(with_free_limit_in(200, UNITYPOINT_IL_SCHEDULE, "IA"), docs)
    assert (free, OTHER_STATE_FACILITY_REASON) in report.rejected
    assert OTHER_STATE_FACILITY_REASON != OTHER_STATE_REASON
    report = verify_sheet(with_free_limit_in(200, UNITYPOINT_IL_SCHEDULE, "IL"), docs)
    assert not [rejected for rejected in report.rejected if rejected[0] == free]


def test_the_set_aside_reasons_fit_the_withdraw_table():
    # `waive atlas recheck --withdraw` cuts each sheet's notes at NOTES_CHARS: the first note,
    # "<path>: <reason>", must read whole for the longest path (Clarke County, 161348, and
    # St. Francis-Emory, 110129, lost the end of FOREIGN_OWNER_REASON).
    from waive import cli
    from waive.atlas import verify
    from waive.atlas.schema import SECTIONS, ProcedureSheet

    reasons = [
        verify.TRANSLATION_REASON,
        verify.DENTAL_REASON,
        verify.OTHER_REGION_REASON,
        verify.OTHER_STATE_DOCUMENT_REASON,
        verify.LENT_DOCUMENT_REASON,
        verify.FOREIGN_OWNER_REASON,
        verify.SCHEDULE_OWNER_REASON,
        verify.SIBLING_POLICY_REASON,
    ]
    sections = {name: ProcedureSheet.model_fields[name].annotation for name in SECTIONS}
    paths = [f"{name}.{field}" for name, model in sections.items() for field in model.model_fields]
    longest = max(paths, key=len)
    assert longest == "eligibility.insured_patients_covered"
    assert all(len(f"{longest}: {reason}") <= cli.NOTES_CHARS for reason in reasons)


def test_holding_reasons():
    from waive.atlas.verify import (
        AUDIT_FINDING_HOLD_REASON,
        BALANCE_COLUMNS_REASON,
        CEILING_FREE_BAND_REASON,
        HOLDING_REASONS,
        OTHER_STATE_FACILITY_REASON,
        OTHER_STATE_REASON,
        WEB_LIMIT_CONTRADICTED_REASON,
    )

    assert HOLDING_REASONS == (
        PATIENT_SHARE_REASON,
        CEILING_FREE_BAND_REASON,
        OTHER_STATE_FACILITY_REASON,
        WEB_LIMIT_CONTRADICTED_REASON,
        BALANCE_COLUMNS_REASON,
        AUDIT_FINDING_HOLD_REASON,
    )
    assert CEILING_FREE_BAND_REASON == "quote states the free-care band, not the ceiling"
    assert OTHER_STATE_FACILITY_REASON == (
        "quote states the band for another state's facilities, named by its postal code"
    )
    assert WEB_LIMIT_CONTRADICTED_REASON == (
        "the free-care limit is quoted from a web page; the hospital's policy states another"
    )
    assert OTHER_STATE_REASON not in HOLDING_REASONS


def test_free_band_reasons_hold_only_beside_a_table():
    from waive.atlas.verify import (
        FREE_BAND_FEE_REASON,
        FREE_LIMIT_BELOW_FULL_HELP_REASON,
        HOLDING_BESIDE_A_TABLE_REASONS,
        HOLDING_REASONS,
    )

    assert HOLDING_BESIDE_A_TABLE_REASONS == (
        FREE_BAND_FEE_REASON,
        FREE_LIMIT_BELOW_FULL_HELP_REASON,
    )
    assert not set(HOLDING_BESIDE_A_TABLE_REASONS) & set(HOLDING_REASONS)


# --- upheld audit findings (task 7.20.5) ------------------------------------------------------
# An audit upheld that one field of one sheet reads its policy wrong, in a way no safe rule
# catches. The finding rejects that field for as long as the sheet quotes the same words.

AUDIT_TIERS = "eligibility.discount_tiers"
AUDIT_REASON_WORDS = (
    "the table is for insured patients only; uninsured patients get a 100% adjustment"
)


def upheld_on(quote, hold=False):
    from waive.atlas.findings import Finding, quote_key

    return Finding(
        quote_sha256=quote_key(quote),
        reason=AUDIT_REASON_WORDS,
        hold=hold,
        audit="task 7.17.10",
        upheld_by="six review rounds",
    )


def test_the_audit_finding_reasons():
    from waive import cli
    from waive.atlas.verify import AUDIT_FINDING_HOLD_REASON, AUDIT_FINDING_REASON, HOLDING_REASONS

    assert AUDIT_FINDING_REASON == "an audit upheld that this reading is wrong"
    assert AUDIT_FINDING_HOLD_REASON == (
        "an audit upheld that this reading is wrong; a person must fix it"
    )
    assert AUDIT_FINDING_HOLD_REASON in HOLDING_REASONS
    assert AUDIT_FINDING_REASON not in HOLDING_REASONS
    # The withdraw table's notes read whole for the longest field path.
    longest = "eligibility.insured_patients_covered"
    assert len(f"{longest}: {AUDIT_FINDING_HOLD_REASON}") <= cli.NOTES_CHARS


def test_an_upheld_finding_rejects_its_field_for_as_long_as_the_quote_stands():
    from waive.atlas.verify import AUDIT_FINDING_HOLD_REASON, AUDIT_FINDING_REASON

    sheet = st_example_sheet()
    tiers = sheet.eligibility.discount_tiers
    report = verify_sheet(sheet, DOCS, upheld={AUDIT_TIERS: upheld_on(tiers.quote)})
    assert report.rejected == [(AUDIT_TIERS, AUDIT_FINDING_REASON)]
    assert len(report.accepted) == len(sheet.field_paths()) - 1
    # Only a finding that says so holds the sheet.
    held = verify_sheet(sheet, DOCS, upheld={AUDIT_TIERS: upheld_on(tiers.quote, hold=True)})
    assert held.rejected == [(AUDIT_TIERS, AUDIT_FINDING_HOLD_REASON)]
    # The same words in other typography are the same quote.
    retyped = tiers.model_copy(update={"quote": tiers.quote.upper().replace(" ", "\n", 2)})
    retyped_sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"discount_tiers": retyped})}
    )
    assert verify_sheet(
        retyped_sheet, DOCS, upheld={AUDIT_TIERS: upheld_on(tiers.quote)}
    ).rejected == [(AUDIT_TIERS, AUDIT_FINDING_REASON)]
    # A rebuild that quotes something else is judged afresh: the finding no longer applies.
    wider = tiers.model_copy(update={"quote": "Patients with household income " + tiers.quote})
    rebuilt = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"discount_tiers": wider})}
    )
    assert verify_sheet(rebuilt, DOCS, upheld={AUDIT_TIERS: upheld_on(tiers.quote)}).ok
    # A finding names one field: the same words cited for another field are not its reading.
    free = "eligibility.free_care_max_fpl"
    assert verify_sheet(sheet, DOCS, upheld={free: upheld_on(tiers.quote)}).ok
    assert verify_sheet(sheet, DOCS, upheld={}).ok
    assert verify_sheet(sheet, DOCS).ok


def test_a_finding_comes_right_after_the_set_aside_check():
    from waive.atlas.verify import AUDIT_FINDING_REASON, TRANSLATION_REASON

    sheet = st_example_sheet()
    free = "eligibility.free_care_max_fpl"
    quote = sheet.eligibility.free_care_max_fpl.quote
    # A document set aside keeps its own reason, which says what a rebuild changes.
    set_aside = {SAMPLE_SOURCE_ID: TRANSLATION_REASON}
    report = verify_sheet(sheet, DOCS, set_aside, upheld={free: upheld_on(quote)})
    assert (free, TRANSLATION_REASON) in report.rejected
    # Before every rule after it: a value its quote does not hold gets the finding's reason.
    tampered = sheet.eligibility.free_care_max_fpl.model_copy(update={"value": Decimal("300")})
    tampered_sheet = sheet.model_copy(
        update={"eligibility": sheet.eligibility.model_copy(update={"free_care_max_fpl": tampered})}
    )
    assert verify_sheet(tampered_sheet, DOCS).rejected == [(free, "value not in quote")]
    report = verify_sheet(tampered_sheet, DOCS, upheld={free: upheld_on(quote)})
    assert report.rejected == [(free, AUDIT_FINDING_REASON)]
