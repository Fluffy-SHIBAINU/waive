import json
from decimal import Decimal
from pathlib import Path

import pytest

from waive.atlas.samples import st_example_sheet
from waive.atlas.schema import (
    SECTIONS,
    DiscountTier,
    DocType,
    ProcedureSheet,
    StateProgram,
    SubmitMethod,
)
from waive.web.plain import FIELD_LABELS, field_label, plain_lines


def test_every_sheet_field_has_a_plain_label_and_no_label_is_a_key():
    paths = {
        f"{section}.{name}"
        for section in SECTIONS
        for name in ProcedureSheet.model_fields[section].annotation.model_fields
    }
    assert set(FIELD_LABELS) == paths
    assert all("." not in label and "_" not in label for label in FIELD_LABELS.values())
    assert field_label("eligibility.asset_test") == "Counts savings and other assets"
    # A field added later reads as words until it gets its own label.
    assert field_label("apply.some_new_field") == "Some new field"


PUBLISHED_ATLAS = Path(__file__).resolve().parents[2] / "data" / "atlas" / "ma.json"
# Sheets published before the structurer refused lists where the schema wants text held
# stringified lists (Anna Jaques, contacts.phone). Those were rebuilt with `--reuse-sources` and
# re-exported; the set stays empty unless a new case slips through.
PENDING_REBUILD: set[tuple[str, str]] = set()


def test_fpl_limit_reads_as_a_share_of_the_poverty_level():
    path = "eligibility.free_care_max_fpl"
    assert plain_lines(Decimal("250"), path) == ["250% of the federal poverty level"]
    # No trailing zeros and no exponent, whatever the Decimal's internal form.
    assert plain_lines(Decimal("137.50"), path) == ["137.5% of the federal poverty level"]
    assert plain_lines(Decimal("1E+2"), path) == ["100% of the federal poverty level"]


def test_an_assistance_ceiling_says_the_hospital_decides_the_amount():
    # Decision 7.9a-2 (task 7.14): the policy states only the income up to which help is given.
    path = "eligibility.assistance_ceiling_fpl"
    assert plain_lines(Decimal("400"), path) == [
        "Assistance up to 400% of the federal poverty level; the hospital decides the amount"
    ]
    assert plain_lines(Decimal("137.50"), path) == [
        "Assistance up to 137.5% of the federal poverty level; the hospital decides the amount"
    ]


def test_money_reads_as_dollars_and_cents():
    assert plain_lines(Decimal("1234"), "eligibility.min_balance") == ["$1,234.00"]
    assert plain_lines(Decimal("50.5"), "eligibility.min_balance") == ["$50.50"]


def test_discount_tiers_one_line_per_tier():
    tiers = [
        DiscountTier(
            min_fpl_exclusive=Decimal("200"), max_fpl_inclusive=Decimal("300"), discount_percent=60
        ),
        DiscountTier(
            min_fpl_exclusive=Decimal("300"), max_fpl_inclusive=Decimal("400"), discount_percent=40
        ),
    ]
    assert plain_lines(tiers, "eligibility.discount_tiers") == [
        "Above 200% up to 300% of FPL: 60% discount",
        "Above 300% up to 400% of FPL: 40% discount",
    ]


def test_a_tier_starting_at_zero_reads_up_to():
    # Berkshire Medical Center (CCN 220046): one band, 0 to 400% of FPL. "Above 0%" is accurate
    # but odd for a senior reader.
    tier = DiscountTier(
        min_fpl_exclusive=Decimal("0"), max_fpl_inclusive=Decimal("400"), discount_percent=46
    )
    assert plain_lines([tier], "eligibility.discount_tiers") == ["Up to 400% of FPL: 46% discount"]


def test_a_decimal_discount_reads_as_written():
    # Lowell General (220063): 63.28% between 100% and 150% of FPL.
    tier = DiscountTier(
        min_fpl_exclusive=Decimal("100"),
        max_fpl_inclusive=Decimal("150"),
        discount_percent=Decimal("63.28"),
    )
    assert plain_lines([tier], "eligibility.discount_tiers") == [
        "Above 100% up to 150% of FPL: 63.28% discount"
    ]


def test_state_programs_name_then_how_to_apply():
    programs = [
        StateProgram(
            name="Health Safety Net (Massachusetts)",
            how_to_apply="Apply through the MassHealth application.",
        )
    ]
    assert plain_lines(programs, "programs.state_programs") == [
        "Health Safety Net (Massachusetts): Apply through the MassHealth application."
    ]
    # No way to apply given: the name alone, never a dangling colon.
    assert plain_lines([StateProgram(name="WIC", how_to_apply=" ")], "programs.state_programs") == [
        "WIC"
    ]


def test_submit_methods_capitalise_the_kind():
    methods = [
        SubmitMethod(kind="mail", detail="1 Example Way, Boston, MA 02118"),
        SubmitMethod(kind="fax", detail="617-555-0199"),
        SubmitMethod(kind="in_person", detail="Patient Financial Services, 2nd floor"),
    ]
    assert plain_lines(methods, "apply.submit_methods") == [
        "Mail: 1 Example Way, Boston, MA 02118",
        "Fax: 617-555-0199",
        "In person: Patient Financial Services, 2nd floor",
    ]


def test_every_document_type_has_a_readable_label():
    assert plain_lines(list(DocType), "apply.documents_required") == [
        "Photo ID",
        "Proof of income",
        "Social Security letter",
        "Tax return",
        "Pay stubs",
        "Bank statements",
        "Proof of residency",
        "Insurance card",
        "Medicaid denial letter",
        "Other documents",
    ]
    # The reported-documents field uses the same labels.
    assert plain_lines([DocType.PAY_STUBS], "apply.documents_reported") == ["Pay stubs"]


def test_repeated_items_are_listed_once():
    docs = [DocType.OTHER, DocType.PHOTO_ID, DocType.OTHER]
    assert plain_lines(docs, "apply.documents_required") == ["Other documents", "Photo ID"]


def test_booleans_read_yes_or_no():
    assert plain_lines(True, "eligibility.asset_test") == ["Yes"]
    assert plain_lines(False, "eligibility.insured_patients_covered") == ["No"]


def test_day_counts_say_days():
    assert plain_lines(240, "apply.window_days_from_first_bill") == ["240 days"]
    assert plain_lines(30, "apply.decision_days") == ["30 days"]
    assert plain_lines(45, "apply.decision_days_reported") == ["45 days"]
    assert plain_lines(1, "collections.eca_wait_days") == ["1 day"]


def test_other_integers_stay_plain_numbers():
    assert plain_lines(7, "some.count") == ["7"]


def test_string_lists_one_item_per_line():
    assert plain_lines(["MassHealth", "SNAP"], "programs.presumptive") == ["MassHealth", "SNAP"]
    assert plain_lines(["English", "Spanish"], "contacts.languages") == ["English", "Spanish"]


def test_strings_are_unchanged():
    assert plain_lines("617-555-0100", "contacts.phone") == ["617-555-0100"]
    url = "https://example.org/form.pdf"
    assert plain_lines(url, "apply.form_url") == [url]


def test_empty_and_unknown_values():
    assert plain_lines([], "programs.presumptive") == []
    assert plain_lines(None, "contacts.phone") == []
    assert plain_lines(1.5, "some.ratio") == ["1.5"]


def test_the_sample_sheet_renders_without_repr_markers():
    for path, cited in st_example_sheet().field_paths():
        lines = plain_lines(cited.value, path)
        assert lines, path
        for line in lines:
            assert "[" not in line and "]" not in line, (path, line)
            assert "=" not in line and "DocType" not in line and "Decimal" not in line, (path, line)


def test_the_published_atlas_renders_without_repr_markers():
    """Every cited value in the atlas export reads as plain text on /atlas/{ccn}. The
    renderer passes strings through, so a stringified list in the data shows its brackets; the
    set of such fields must be exactly the ones already waiting for a rebuild."""
    if not PUBLISHED_ATLAS.exists():
        pytest.skip("the atlas exports are private data, not in the public repository")
    payload = json.loads(PUBLISHED_ATLAS.read_text(encoding="utf-8"))
    showing_reprs: set[tuple[str, str]] = set()
    for data in payload["sheets"]:
        sheet = ProcedureSheet.model_validate(data)
        for path, cited in sheet.field_paths():
            for line in plain_lines(cited.value, path):
                if any(marker in line for marker in ("[", "]", "{", "}", "Decimal(", "DocType.")):
                    showing_reprs.add((sheet.hospital.ccn, path))
    assert showing_reprs == PENDING_REBUILD
