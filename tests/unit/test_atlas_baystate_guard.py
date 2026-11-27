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
        for correction in TIERS:
            sheet = sheet_for(
                correction.ccn, correction.hospital, (quotes or {}).get(correction.ccn, FREE_ROW)
            )
            repo.upsert_hospital(
                session,
                {**sheet.hospital.model_dump(), "hospital_type": "Acute Care Hospitals"},
            )
            repo.save_source(session, policy(), EXHIBIT, correction.ccn)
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

        # A machine rebuild (build, refresh, rebuild: all write through publish_sheet) that reads
        # the band without its limit, as the structurer does today, is stored held for a person.
        stripped = corrected.eligibility.discount_tiers.value[0].model_copy(
            update={"applies_to": None}
        )
        rules = corrected.eligibility.model_copy(
            update={
                "discount_tiers": corrected.eligibility.discount_tiers.model_copy(
                    update={"value": [stripped]}
                )
            }
        )
        publish_sheet(session, corrected.model_copy(update={"eligibility": rules}))
        status, [tier] = band(session, "220077")
        assert (status, tier.applies_to) == ("held", None)
        assert repo.awaiting_check(session, "220077") is not None
        assert repo.published_sheet(session, "220077") is None  # nothing unlimited goes live


def test_correct_is_refused_for_a_held_hospital_and_for_one_waiting_for_a_person(gated):
    engine = seeded()
    with session_scope(engine) as session:
        hold(session, ["220016"], "tiers missing", "owner", NOW)
    with pytest.raises(CorrectionRefused, match="on hold"):
        correct(engine, "220016")
    with session_scope(engine) as session:
        assert "wait for a person's check" in release(session, "220016", "owner", NOW)
    with pytest.raises(CorrectionRefused, match="its newest sheet is not published"):
        correct(engine, "220016")
    with session_scope(engine) as session:
        assert band(session, "220016") == ("held", None)


def test_the_runbook_order_release_approve_correct_brings_a_held_sheet_back_with_its_band(gated):
    engine = seeded()
    with session_scope(engine) as session:
        hold(session, ["220030"], "tiers missing", "owner", NOW)
        assert "nothing published" in release(session, "220030", "owner", NOW)
        line = approve_sheet(session, "220030", CHECKER, NOW)
        assert line.startswith(f"220030 BAYSTATE WING HOSPITAL: version 2 checked by {CHECKER}")
    correct(engine, "220030")
    with session_scope(engine) as session:
        status, [tier] = band(session, "220030")
        assert (status, tier.discount_percent, tier.applies_to) == (
            "published",
            60,
            TierScope.GROSS_CHARGES,
        )
        published = [
            found[0] for c in TIERS if (found := repo.published_sheet(session, c.ccn)) is not None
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
            approve_sheet(session, "220077", CHECKER, NOW)
    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220077") is None
