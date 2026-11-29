"""Baystate's full-charges band (corrections-ma-baystate-tiers) under WAIVE_REVIEW_REQUIRED_STATES=MA
and the shipped rejected readings (findings-ma-2026-11-27): `correct` still publishes for a
published hospital and refuses a held one, a later machine rebuild waits for a person, approve
refuses a copy that quotes a rejected reading, and the self-check passes. The order the runbook
gives for the four held sheets is release, approve, correct (docs/runbooks/atlas-baystate-tiers.md).
The stored policy is a short stand-in for Exhibit 1, stored under the id and sha256 the file pins,
as the server stores the real one since PR #18."""

from datetime import date
from decimal import Decimal

import pytest

from waive.atlas import repo
from waive.atlas.corrections import (
    CorrectionRefused,
    apply_corrections,
    corrections_file,
    load_corrections,
)
from waive.atlas.findings import findings_file, load_findings, record_findings
from waive.atlas.holds import approve_sheet, hold, release
from waive.atlas.publish import publish_sheet
from waive.atlas.schema import (
    Cited,
    Eligibility,
    ProcedureSheet,
    SheetStatus,
    SourceDoc,
    SourceKind,
    TierScope,
)
from waive.atlas.scout import source_id_for
from waive.atlas.selfcheck import selfcheck
from waive.db import init_db, make_engine, session_scope

from tests.unit.test_atlas_guard import CHECKER, NOW
from tests.unit.test_publish_public import skip_without

skip_without(corrections_file("ma-baystate-tiers"), findings_file("ma-2026-11-27"))
TODAY = date(2026, 11, 28)
TIERS = load_corrections(corrections_file("ma-baystate-tiers"))
[SPEC] = {c.source for c in TIERS}
POLICY_ID = source_id_for("fap", SPEC.sha256)
EXHIBIT = (
    "BH HOSPITALS FINANCIAL ASSISTANCE PROGRAM AND AGB PERCENTAGES Effective Date 1/1/2026\n"
    "Income as a percentage of Federal Poverty Income Guidelines BH Financial Assistance applied "
    "to gross charges for Medically Necessary Service BH Financial Assistance applied to Co- "
    "payments, Deductibles or Co- Insurance\n"
    "0%-150% 100% 100%\n"
    "151%-300% Baystate Medical Center 59%**\n"
    "Baystate Franklin Medical Center 64%**\n"
    "Baystate Wing Hospital Corp. 60%**\n"
    "Baystate Noble Hospital Corp. 64%**\n"
    "0%\n"
    # Page 9, and pages 11 to 12 as the stored text reads them: broken spacing and the printed
    # page number between "before" and "seeking".
    "ensure the financial assistance is provided where most needed. Patients eligible for \n"
    "health coverage through their (or a family member\u2019s) employer or State Programs will \n"
    "not be eligible for the Hospital Supplemental Financial Assistance Program. Patients \n"
    "1. Hospital Supplemental Financial Assistance Program Eligible Patients \n"
    "The Hospital Supplemental Financial Assistance Program is available to certain \n"
    "patients who reside in the BH Hospitals primary service area which includes \n"
    "Franklin, Hampden, Hampshire and Worcester counties.\n\n-10-  \n"
    "Because patient eligibility under the Hospital Supplemental \n"
    "Financial Assistance Program is contingent  upon the patient not being eligible \n"
    "under a State Program or the  \n"
    "Health Safety Net, patients must first apply u nde  r those programs  b e fo  re\n\n-12-  \n"
    "seeking assistance under the Hospital Supplemental Financial Assistance Program. \n"
    "Patients will not be required to submit a separate application to participate  in the \n"
    "Hospital Supplemental Financial Assistance Program. Rather, a patient\u2019s application \n"
    "for a State Program or the Health Safety Net will serve as the patient\u2019s application \n"
    "for assistance under the Hospital Supplemental Financial Assistance Program. \n"
)
HOSPITALS = dict.fromkeys((c.ccn, c.hospital) for c in TIERS if not c.prepared)
# The passages of pages 4, 7, 9, 10, 13, 14 and 15 the other conditions quote, word for word.
EXHIBIT += "\n".join(
    span.strip()
    for c in TIERS
    if c.ccn == "220077" and c.field not in ("programs.state_first", "eligibility.discount_tiers")
    for span in c.quote.split(" || ")
)
# The Health Safety Net sentence the audit upheld as wrong for 220077 (findings-ma-2026-11-27).
HSN = (
    "generally provides payment for certain Medically Necessary Services provided to uninsured "
    'patients whose MassHealth Modified Adjusted Gross Income ("MAGI") Household Income or Medical '
    "Hardship Family Countable Income is equal to or less than 150% of the Federal Poverty Income "
    "Guidelines"
)
FREE_ROW = "0%-150% 100% 100%"


@pytest.fixture
def gated(monkeypatch):
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "MA")


def policy() -> SourceDoc:
    return SourceDoc(
        id=POLICY_ID,
        kind=SourceKind.HOSPITAL_WEB,
        url=SPEC.url,
        title=SPEC.title,
        fetched_on=date(2026, 11, 27),
        sha256=SPEC.sha256,
        effective_date=date(2026, 1, 1),
    )


def sheet_for(ccn: str, name: str, quote: str = FREE_ROW) -> ProcedureSheet:
    hospital = {
        "ccn": ccn,
        "name": name,
        "city": "SPRINGFIELD",
        "state": "MA",
        "zip": "01199",
        "ownership": "Voluntary non-profit - Private",
        "website_domain": "baystatehealth.org",
    }
    free = Cited[Decimal](
        value=Decimal(150), quote=quote, source_id=POLICY_ID, checked_on=date(2026, 11, 27)
    )
    return ProcedureSheet(
        hospital=hospital,
        version=1,
        status=SheetStatus.PUBLISHED,
        eligibility=Eligibility(free_care_max_fpl=free),
        sources=[policy()],
    )


def seeded(quotes: dict[str, str] | None = None):
    """The four Baystate sheets published as PR #18 left them (free care to 150% under the
    Exhibit row), the policy stored, and the thirteen rejected readings recorded. `quotes` gives
    a hospital another free-care quote (the old Health Safety Net sentence)."""
    engine = make_engine("sqlite+pysqlite:///:memory:")
    init_db(engine)
    with session_scope(engine) as session:
        for ccn, name in HOSPITALS:
            sheet = sheet_for(ccn, name, (quotes or {}).get(ccn, FREE_ROW))
            repo.upsert_hospital(
                session,
                {**sheet.hospital.model_dump(), "hospital_type": "Acute Care Hospitals"},
            )
            repo.save_source(session, policy(), EXHIBIT, ccn)
            # Live before the gate was switched on: published, not waiting for anyone.
            repo.add_sheet_version(session, sheet, None, checked_by="live on 2026-11-27")
        record_findings(session, load_findings(findings_file("ma-2026-11-27")))
    return engine


def correct(engine, *ccns):
    with session_scope(engine) as session:
        return apply_corrections(session, TIERS, TODAY, lambda url, domain: None, list(ccns))


def band(session, ccn):
    sheet, row = repo.latest_sheet(session, ccn)
    tiers = sheet.eligibility.discount_tiers
    return row.status, (tiers.value if tiers else None)


def test_correct_publishes_the_band_and_a_later_machine_rebuild_waits_for_a_person(gated):
    engine = seeded()
    lines = correct(engine, "220077")
    assert lines[0] == "220077 BAYSTATE MEDICAL CENTER: version 1 published -> version 2 published"
    with session_scope(engine) as session:
        status, [tier] = band(session, "220077")
        assert (status, tier.discount_percent, tier.applies_to) == (
            "published",
            59,
            TierScope.GROSS_CHARGES,
        )
        assert repo.awaiting_check(session, "220077") is None
        corrected = repo.published_sheet(session, "220077")[0]
        assert selfcheck([corrected]).ok
        # The two conditions of Baystate's own program go live in the same version as the band.
        counties = corrected.eligibility.residency_counties
        assert counties.value == ["Franklin", "Hampden", "Hampshire", "Worcester"]
        assert corrected.programs.state_first.value is True
        assert {counties.source_id, corrected.programs.state_first.source_id} == {POLICY_ID}

        # A machine rebuild (build, refresh, rebuild: all write through publish_sheet) that reads
        # the band without its limit and drops both conditions, as the structurer does today, is
        # stored held for a person.
        stripped = corrected.eligibility.discount_tiers.value[0].model_copy(
            update={"applies_to": None}
        )
        rules = corrected.eligibility.model_copy(
            update={
                "discount_tiers": corrected.eligibility.discount_tiers.model_copy(
                    update={"value": [stripped]}
                ),
                "residency_counties": None,
            }
        )
        programs = corrected.programs.model_copy(update={"state_first": None})
        publish_sheet(
            session, corrected.model_copy(update={"eligibility": rules, "programs": programs})
        )
        status, [tier] = band(session, "220077")
        assert (status, tier.applies_to) == ("held", None)
        rebuilt, _ = repo.latest_sheet(session, "220077")
        assert (
            rebuilt.eligibility.residency_counties is None and rebuilt.programs.state_first is None
        )
        assert repo.awaiting_check(session, "220077") is not None
        # Nothing unlimited, and nothing without the conditions, goes live.
        assert repo.published_sheet(session, "220077") is None


def test_correct_is_refused_for_a_held_hospital_and_corrects_one_waiting_for_a_check(gated):
    engine = seeded()
    with session_scope(engine) as session:
        hold(session, ["220016"], "tiers missing", "owner", NOW)
    with pytest.raises(CorrectionRefused, match="on hold"):
        correct(engine, "220016")
    with session_scope(engine) as session:
        assert "wait for a person's check" in release(session, "220016", "owner", NOW)
    # Waiting for a second check, the copy is corrected, and its correction waits in turn: the
    # second check then covers what goes live.
    lines = correct(engine, "220016")
    assert lines[0] == (
        "220016 BAYSTATE FRANKLIN MEDICAL CENTER: version 2 waiting for a second check -> "
        "version 3 waiting for a second check"
    )
    with session_scope(engine) as session:
        status, [tier] = band(session, "220016")
        assert (status, tier.discount_percent) == ("held", 64)
        assert repo.awaiting_check(session, "220016").detail["version"] == 3
        assert repo.published_sheet(session, "220016") is None  # nothing live in between


def test_mercy_is_prepared_and_never_applied_while_held(gated):
    engine = seeded()
    mercy = [c for c in TIERS if c.ccn == "220066"]
    assert mercy and all(c.prepared and "not to be applied" in c.prepared for c in mercy)
    [band_entry] = [c for c in mercy if c.field == "eligibility.discount_tiers"]
    assert band_entry.value[0]["discount_percent"] == 61
    lines = correct(engine)  # no --ccn: Mercy is skipped, the four are corrected
    assert any(
        line.startswith("220066 MERCY MEDICAL CTR: skipped: Prepared only") for line in lines
    )
    with session_scope(engine) as session:
        repo.upsert_hospital(
            session,
            {
                "ccn": "220066",
                "name": "MERCY MEDICAL CTR",
                "city": "SPRINGFIELD",
                "state": "MA",
                "zip": "01104",
                "ownership": "Voluntary non-profit - Private",
                "hospital_type": "Acute Care Hospitals",
            },
        )
        repo.save_source(session, policy(), EXHIBIT, "220066")
        repo.add_sheet_version(
            session, sheet_for("220066", "MERCY MEDICAL CTR"), None, checked_by="x"
        )
        hold(session, ["220066"], "rebuild from Baystate's documents", "owner", NOW)
    with pytest.raises(CorrectionRefused, match="on hold"):
        correct(engine, "220066")


def test_the_runbook_order_release_correct_approve_brings_a_held_sheet_back_with_its_band(gated):
    engine = seeded()
    with session_scope(engine) as session:
        hold(session, ["220030"], "tiers missing", "owner", NOW)
        assert "nothing published" in release(session, "220030", "owner", NOW)
    correct(engine, "220030")  # the waiting copy, version 2, becomes version 3, still waiting
    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220030") is None
        line = approve_sheet(session, "220030", CHECKER, NOW, kind="person")
        assert line.startswith(f"220030 BAYSTATE WING HOSPITAL: version 3 checked by {CHECKER}")
        # The check covers the version that goes live: its label shows on that version.
        published = repo.published_sheet(session, "220030")[0]
        assert repo.second_check(session, "220030", version=published.version)["by"] == CHECKER
    with session_scope(engine) as session:
        status, [tier] = band(session, "220030")
        assert (status, tier.discount_percent, tier.applies_to) == (
            "published",
            60,
            TierScope.GROSS_CHARGES,
        )
        published = [
            found[0]
            for c, _ in HOSPITALS
            if (found := repo.published_sheet(session, c)) is not None
        ]
        report = selfcheck(published)
        assert report.ok and report.sheets == 4


def test_approve_refuses_a_copy_that_still_quotes_a_rejected_reading(gated):
    # A sheet still under the old Health Safety Net quote (the reading the audit upheld as wrong)
    # cannot come back through approve, whoever checked it; it needs PR #18's correction first.
    engine = seeded({"220077": HSN})
    with session_scope(engine) as session:
        hold(session, ["220077"], "tiers missing", "owner", NOW)
        release(session, "220077", "owner", NOW)
    with pytest.raises(ValueError, match="audit upheld as wrong"):
        with session_scope(engine) as session:
            approve_sheet(session, "220077", CHECKER, NOW, kind="person")
    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220077") is None
