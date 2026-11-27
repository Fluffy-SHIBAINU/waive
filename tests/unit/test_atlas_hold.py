"""`waive atlas hold` and `waive atlas release`: a published hospital taken off every public page,
with a neutral notice and no figures, until it is rechecked (docs/runbooks/atlas-hold.md)."""

import re
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from waive.atlas import repo
from waive.atlas.holds import UnknownHospitals, hold, release
from waive.atlas.metrics import atlas_metrics
from waive.atlas.publish import drop_fields, export_state, publish_sheet, tender_row
from waive.atlas.refresh import refresh_hospital
from waive.atlas.samples import st_example_sheet
from waive.atlas.schema import SheetStatus
from waive.cli import app
from waive.db import AtlasHoldRow, SheetRow, init_db, make_engine, session_scope
from waive.dbcopy import HospitalsOnHold, copy_database
from waive.learning.contributions import rebuild_from_sources
from waive.learning.evidence import DOCUMENTS_PATH, add_evidence, publish_reported
from waive.web.routes_metrics import public_stats

from tests.unit.test_ledger_web import seeded as seeded_with_ledger
from tests.unit.test_pipeline import TODAY, FakeAI
from tests.unit.test_refresh import (
    LATER,
    POLICY_URL,
    REVISED_TEXT,
    RefreshGateway,
    RevisedAI,
    seeded_engine,
)
from tests.unit.test_web_app import make_client
from tests.unit.test_web_atlas import seed
from tests.unit.test_web_senior import HOSPITAL, photo
from tests.unit.test_web_senior import FakeAI as BillAI

NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)
REASON = "Policy says 200 percent; the sheet says 150 (check of 2026-11-27)"
NOTICE = (
    "We are rechecking this hospital's financial assistance policy, so no figures are shown "
    "right now."
)
WEBSITE = (
    "For current information, see the hospital's own website: "
    '<a href="https://www.example.org" rel="noopener noreferrer">www.example.org</a>'
)
UNDER_REVIEW_JSON = {
    "ccn": "220031",
    "name": "REAL GENERAL HOSPITAL",
    "city": "WORCESTER",
    "state": "MA",
    "status": "under_review",
    "ledger": None,
}


def hold_now(engine, *ccns):
    with session_scope(engine) as session:
        return hold(session, list(ccns), REASON, "owner", NOW)


def release_now(engine, ccn):
    with session_scope(engine) as session:
        return release(session, ccn, "owner", NOW)


def newest(engine, ccn):
    with session_scope(engine) as session:
        sheet, row = repo.latest_sheet(session, ccn)
        return sheet, row.status, row.version


def test_a_held_hospital_shows_the_recheck_notice_and_no_figures_anywhere():
    client, engine = make_client()
    seed(engine)
    assert "250%" in client.get("/atlas/220031").text
    with session_scope(engine) as session:
        stats = public_stats(session)["sheets"]
        metrics = atlas_metrics(session, TODAY)
        checked = repo.latest_sheet(session, "220031")[1].created_at.date().isoformat()

    assert hold_now(engine, "220031") == [
        "220031 REAL GENERAL HOSPITAL: held; published version 1 taken down, version 2 stored held"
    ]

    page = client.get("/atlas/220031")
    assert page.status_code == 200
    assert NOTICE in page.text and WEBSITE in page.text
    assert "Under review." not in page.text  # the recheck wording, not the pipeline's
    assert not re.search(r"\d\s*%|percent", page.text)  # no income figure, no percentage
    assert "250" not in page.text and "version" not in page.text
    assert REASON not in page.text and checked not in page.text
    data = client.get("/atlas/220031.json").json()
    assert data == UNDER_REVIEW_JSON  # what a sheet the pipeline holds answers, keys and all
    assert REASON not in client.get("/atlas/220031.json").text
    listing = client.get("/atlas?q=real").text
    assert "under review" in listing and "published" not in listing
    start = client.get("/start?ccn=220031").text
    assert "Waive is still checking" in start and "Read the policy" not in start

    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220031") is None
        after = public_stats(session)["sheets"]
        assert (after["published"], after["held"]) == (stats["published"] - 1, stats["held"] + 1)
        counted = atlas_metrics(session, TODAY)
        assert (counted.published, counted.held) == (metrics.published - 1, metrics.held + 1)
        hospital = repo.get_hospital(session, "220031")
        assert tender_row(hospital, repo.latest_sheet(session, "220031"))["status"] == "held"
        hold_row = session.scalars(select(AtlasHoldRow)).one()
        assert (hold_row.ccn, hold_row.reason, hold_row.held_by) == ("220031", REASON, "owner")
        assert hold_row.held_at.replace(tzinfo=UTC) == NOW and hold_row.released_at is None
        # Nothing is deleted: version 1 is still there under the held copy.
        assert [row.status for row in repo.sheet_versions(session, "220031")] == [
            "held",
            "published",
        ]


def test_the_export_leaves_a_held_hospital_out(tmp_path):
    _, engine = make_client()
    seed(engine)
    hold_now(engine, "220031")
    with session_scope(engine) as session:
        assert export_state(session, "MA", tmp_path / "ma.json") == 0  # the demo never counts
        assert "220031" not in (tmp_path / "ma.json").read_text()


def test_the_website_line_needs_a_website_the_registry_is_sure_of():
    client, engine = make_client()
    seed(engine)
    hold_now(engine, "220031")
    with session_scope(engine) as session:
        repo.get_hospital(session, "220031").domain_confidence = 0.5
    page = client.get("/atlas/220031").text
    assert NOTICE in page and "own website" not in page
    with session_scope(engine) as session:
        repo.get_hospital(session, "220031").website_domain = None
    assert "own website" not in client.get("/atlas/220031").text


def test_release_restores_the_last_published_sheet():
    client, engine = make_client()
    seed(engine)
    before, _, _ = newest(engine, "220031")
    hold_now(engine, "220031")
    assert release_now(engine, "220031") == (
        "220031 REAL GENERAL HOSPITAL: released; version 3 published: the sheet published "
        "before the hold (version 1); goes live: free care to 250%, discounts to 400%; before "
        "the hold: free care to 250%, discounts to 400%"
    )
    sheet, status, version = newest(engine, "220031")
    assert (status, sheet.status, version) == ("published", SheetStatus.PUBLISHED, 3)
    assert sheet.eligibility == before.eligibility
    assert "250%" in client.get("/atlas/220031").text
    assert client.get("/atlas/220031.json").json()["status"] == "published"
    with session_scope(engine) as session:
        hold_row = session.scalars(select(AtlasHoldRow)).one()
        assert hold_row.released_by == "owner" and hold_row.released_at is not None
    # Released twice: nothing more happens.
    assert release_now(engine, "220031").endswith("not on hold; unchanged")
    assert newest(engine, "220031")[2] == 3


def test_three_hospitals_with_one_unknown_ccn_change_nothing():
    _, engine = make_client()
    seed(engine)
    with session_scope(engine) as session:
        versions = session.scalar(select(func.count()).select_from(SheetRow))
    with pytest.raises(UnknownHospitals, match="000000"), session_scope(engine) as session:
        hold(session, ["229999", "000000", "220031"], REASON, "owner", NOW)
    with session_scope(engine) as session:
        assert session.scalar(select(func.count()).select_from(SheetRow)) == versions
        assert session.scalars(select(AtlasHoldRow)).all() == []
        assert repo.published_sheet(session, "229999") is not None
        assert repo.published_sheet(session, "220031") is not None


def test_a_refresh_does_not_republish_a_held_hospital_and_release_publishes_what_it_built():
    engine = seeded_engine()  # 229999 published as version 1 by a build
    hold_now(engine, "229999")
    gateway = RefreshGateway({POLICY_URL: REVISED_TEXT})
    with session_scope(engine) as session, httpx.Client() as http:
        result = refresh_hospital(session, gateway, RevisedAI(), "229999", LATER, http)
        assert result.outcome == "restructured"
        assert result.build.outcome == "held" and result.build.version == 3
        assert any("on hold" in note for note in result.build.notes)
    sheet, status, version = newest(engine, "229999")
    assert (status, sheet.status, version) == ("held", SheetStatus.HELD, 3)
    assert sheet.eligibility.free_care_max_fpl.value == 300  # the revision is kept, held
    # An unchanged refresh adds no version while the hold lasts.
    with session_scope(engine) as session, httpx.Client() as http:
        gateway = RefreshGateway({POLICY_URL: REVISED_TEXT})
        refresh_hospital(session, gateway, RevisedAI(), "229999", LATER, http)
    assert newest(engine, "229999")[2] == 3
    assert release_now(engine, "229999") == (
        "229999 ST. EXAMPLE MEDICAL CENTER: released; version 4 published: the sheet built "
        "while on hold (version 3); goes live: free care to 300%; before the hold: free care "
        "to 250%"
    )
    sheet, status, _ = newest(engine, "229999")
    assert (status, sheet.status, sheet.eligibility.free_care_max_fpl.value) == (
        "published",
        SheetStatus.PUBLISHED,
        300,
    )


def test_a_rebuild_does_not_republish_a_held_hospital():
    engine = seeded_engine()
    hold_now(engine, "229999")
    ai = FakeAI()  # reads 300%: unheld, this rebuild publishes a new version
    ai.free_limits = {"reason": "300", "fast": "300", "tiebreak": "300"}
    with session_scope(engine) as session:
        result = rebuild_from_sources(session, ai, "229999", TODAY)
        assert (result.outcome, result.version) == ("held", 3)
        assert repo.published_sheet(session, "229999") is None
    sheet, status, _ = newest(engine, "229999")
    assert (status, sheet.status) == ("held", SheetStatus.HELD)
    assert sheet.eligibility.free_care_max_fpl.value == 300


def test_an_import_or_any_direct_write_of_a_published_version_is_stored_held():
    engine = seeded_engine()
    hold_now(engine, "229999")
    with session_scope(engine) as session:
        sheet, _ = repo.latest_sheet(session, "229999")
        published = sheet.model_copy(update={"version": 9, "status": SheetStatus.PUBLISHED})
        row = repo.add_sheet_version(session, published, None)  # as import-eve writes
        assert (row.status, row.body["status"]) == ("held", "held")
        assert repo.open_hold(session, "229999").blocked_version == 9


def test_publish_reported_while_held_stays_held_and_release_still_publishes():
    # A writer that copies the newest version forward with its status must not turn the
    # blocked version into one the pipeline held: release would then publish nothing.
    _, engine = make_client()
    with session_scope(engine) as session:
        repo.upsert_hospital(session, HOSPITAL)
        publish_sheet(session, st_example_sheet())
    hold_now(engine, "229999")
    with session_scope(engine) as session:
        for index in range(5):
            add_evidence(
                session, "229999", DOCUMENTS_PATH, "proof_of_residency", f"c{index}", TODAY
            )
        written = publish_reported(session, "229999", TODAY)
        assert written is not None and (written.version, written.status) == (3, "held")
        assert repo.published_sheet(session, "229999") is None
    # Built while on hold, but the income rule is the old one: the line says so.
    assert release_now(engine, "229999").endswith(
        "goes live: free care to 250%, discounts to 400%; before the hold: free care to 250%, "
        "discounts to 400%"
    )
    sheet, status, _ = newest(engine, "229999")
    assert status == "published" and sheet.apply.documents_reported is not None


def test_release_leaves_a_sheet_the_pipeline_held_for_its_own_reason():
    _, engine = make_client()
    seed(engine)
    hold_now(engine, "220031")
    with session_scope(engine) as session:
        sheet, _ = repo.latest_sheet(session, "220031")
        changed = drop_fields(sheet, ["contacts.phone"]).model_copy(
            update={"status": SheetStatus.HELD}
        )
        assert publish_sheet(session, changed).version == 3  # a build held it: a conflict
    assert release_now(engine, "220031") == (
        "220031 REAL GENERAL HOSPITAL: released; nothing published: version 3 is held by the "
        "pipeline, an admin decides"
    )
    assert newest(engine, "220031")[1] == "held"


def test_a_case_for_a_held_hospital_takes_the_under_review_path():
    client, engine = make_client(ai=BillAI())
    with session_scope(engine) as session:
        repo.upsert_hospital(session, HOSPITAL)
        publish_sheet(session, st_example_sheet())
    created = client.post("/cases", data={"state": "MA"})
    caregiver = created.url.path.removesuffix("/bill")
    senior = re.search(r'id="share-link" data-link="(/s/[^"]+)"', created.text).group(1)
    client.post(f"{senior}/bill", files=photo())
    answered = client.post(
        f"{caregiver}/correct",
        data={
            "hospital_ccn": "229999",
            "amount_due": "1850.00",
            "statement_date": "2026-09-03",
            "size": "1",
            "annual_income": "22800",
            "programs": "",
        },
        follow_redirects=True,
    )
    assert "Likely free care" in answered.text and "250%" in answered.text
    client.post(f"{caregiver}/approve")
    assert client.get(f"{caregiver}/packet.pdf").status_code == 200

    hold_now(engine, "229999")
    review = client.get(caregiver).text
    assert "still being checked" in review and "250%" not in review
    assert "Likely free care" not in review
    assert client.get(f"{caregiver}/form", follow_redirects=False).status_code == 303
    assert client.get(f"{caregiver}/packet.pdf").status_code == 404
    result = client.get(f"{senior}/result").text
    assert "does not have a checked policy for this hospital yet" in result
    assert "250%" not in result and "free care" not in result.lower()


def test_hold_and_release_on_the_command_line_with_dry_run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path / 'local.db'}"
    monkeypatch.setenv("WAIVE_DATABASE_URL", url)
    engine = make_engine(url)
    init_db(engine)
    seed(engine)

    def counts():
        with session_scope(engine) as session:
            return (
                session.scalar(select(func.count()).select_from(SheetRow)),
                session.scalar(select(func.count()).select_from(AtlasHoldRow)),
            )

    before = counts()
    hold_args = ["atlas", "hold", "--ccn", "220031", "--ccn", "229999", "--reason", REASON]
    dry = CliRunner().invoke(app, [*hold_args, "--by", "owner", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "220031 REAL GENERAL HOSPITAL: held; published version 1 taken down" in dry.output
    assert "Dry run: nothing was written." in dry.output and counts() == before

    unknown = CliRunner().invoke(app, [*hold_args, "--ccn", "000000"])
    assert unknown.exit_code == 1 and "000000" in unknown.output and counts() == before

    done = CliRunner().invoke(app, [*hold_args, "--by", "owner"])
    assert done.exit_code == 0 and "Done." in done.output
    assert counts() == (before[0] + 2, before[1] + 2)
    again = CliRunner().invoke(app, hold_args)
    assert again.output.count("already on hold since 20") == 2

    dry = CliRunner().invoke(app, ["atlas", "release", "--ccn", "220031", "--dry-run"])
    assert "released; version 3 published" in dry.output and "Dry run" in dry.output
    assert counts() == (before[0] + 2, before[1] + 2)
    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220031") is None
    done = CliRunner().invoke(app, ["atlas", "release", "--ccn", "220031"])
    assert done.exit_code == 0 and "version 3 published" in done.output
    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220031") is not None
        assert repo.published_sheet(session, "229999") is None  # still held
    engine.dispose()


def test_a_full_copy_refuses_a_target_with_hospitals_on_hold(tmp_path):
    source = make_engine(f"sqlite:///{tmp_path / 'local.db'}")
    target = make_engine(f"sqlite:///{tmp_path / 'live.db'}")
    for engine in (source, target):
        init_db(engine)
        seed(engine)
    hold_now(target, "220031")
    with pytest.raises(HospitalsOnHold, match="220031"):
        copy_database(source, target, replace=True)
    with session_scope(target) as session:
        assert repo.published_sheet(session, "220031") is None


def test_a_held_page_and_its_json_leave_out_the_ledger_and_the_old_limit_it_carries():
    # The ledger keeps the free-care limit it read from the published sheet (300% here) until
    # its metrics run again; under review for the pipeline's reasons it still shows, on hold not.
    client = seeded_with_ledger()
    assert "What to expect here" in client.get("/atlas/220031").text
    assert client.get("/atlas/220031.json").json()["ledger"]["gap"]["status"] == "known"
    hold_now(client.app.state.deps.engine, "220031")
    page = client.get("/atlas/220031").text
    assert NOTICE in page and "What to expect here" not in page
    assert not re.search(r"\d\s*%|percent", page) and "300" not in page
    data = client.get("/atlas/220031.json").json()
    assert data["status"] == "under_review" and data["ledger"] is None
    assert "300" not in client.get("/atlas/220031.json").text
