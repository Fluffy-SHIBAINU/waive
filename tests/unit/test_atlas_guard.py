"""WAIVE_REVIEW_REQUIRED_STATES: in a state where a person compares every new sheet version with
the policy text, a version a machine path would publish is stored held with an open
`person_check` item, and only `waive atlas approve --ccn ... --by ...` publishes it
(docs/runbooks/atlas-guard-2026-11-27.md)."""

import ast
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

import waive
from waive.atlas import repo
from waive.atlas.holds import approve_sheet, hold, release
from waive.atlas.pipeline import build_hospital
from waive.atlas.publish import publish_sheet
from waive.atlas.samples import st_example_sheet
from waive.atlas.schema import SheetStatus
from waive.cli import app
from waive.db import SheetRow, init_db, make_engine, session_scope
from waive.learning.contributions import rebuild_from_sources
from waive.learning.evidence import DOCUMENTS_PATH, add_evidence, publish_reported

from tests.unit.test_atlas_corrections import Downloads, correct, corrections_json, seeded
from tests.unit.test_pipeline import (
    REAL_HOSPITAL,
    TODAY,
    FakeAI,
    FakeGateway,
    make_engine_with_hospital,
)
from tests.unit.test_web_app import make_client
from tests.unit.test_web_atlas import HOSPITAL, seed

NOW = datetime(2026, 11, 27, 15, tzinfo=UTC)
CHECKER = "A. Person"


@pytest.fixture
def gated(monkeypatch):
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "MA")


def reads(value):
    """A model that reads `value`% on every role: 300 is grounded in the policy's extra sentence."""
    ai = FakeAI()
    ai.free_limits = {"reason": value, "fast": value, "tiebreak": value}
    return ai


def checks(session, ccn="220031"):
    items = repo.review_items_of_kind(session, ccn, repo.PERSON_CHECK)
    return [(item.status, item.detail) for item in items]


def seeded_client():
    """Real General published at version 1 (and the demo hospital)."""
    client, engine = make_client()
    seed(engine)
    return client, engine


def test_a_build_waits_for_a_person_and_approve_publishes_it_recording_who_and_when(gated):
    engine = make_engine_with_hospital(REAL_HOSPITAL)
    with session_scope(engine) as session:
        result = build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)
        assert (result.outcome, result.version) == ("held", 1)
        assert any("person's check" in n and "waive atlas approve" in n for n in result.notes)
        sheet, row = repo.latest_sheet(session, "220031")
        assert (row.status, sheet.status) == ("held", SheetStatus.HELD)
        assert sheet.eligibility.free_care_max_fpl.value == 250  # kept for the person to compare
        assert repo.published_sheet(session, "220031") is None
        assert checks(session) == [("open", {"version": 1, "reason": repo.PERSON_CHECK_REASON})]

        line = approve_sheet(session, "220031", CHECKER, NOW, kind="person")
        assert line == (
            f"220031 REAL GENERAL HOSPITAL: version 1 checked by {CHECKER}; version 2 published; "
            "goes live: free care to 250%; before: no sheet"
        )
        _, row = repo.latest_sheet(session, "220031")
        assert (row.version, row.status) == (2, "published")
        assert repo.published_sheet(session, "220031") is not None
        [(status, detail)] = checks(session)
        assert status == "resolved"
        assert (detail["checked_by"], detail["checked_at"]) == (CHECKER, NOW.isoformat())
        assert detail["published_version"] == 2
        # Twice: nothing more happens.
        assert approve_sheet(session, "220031", CHECKER, NOW, kind="person").endswith("unchanged")
        assert repo.latest_sheet(session, "220031")[1].version == 2


def test_an_unchanged_rebuild_of_a_live_sheet_writes_nothing_and_leaves_it_live(monkeypatch):
    engine = make_engine_with_hospital(REAL_HOSPITAL)
    with session_scope(engine) as session:
        built = build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)
        assert built.outcome == "published"
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "MA")
    with session_scope(engine) as session:
        result = rebuild_from_sources(session, FakeAI(), "220031", TODAY)
        assert result.outcome == "published"
        assert repo.latest_sheet(session, "220031")[1].version == 1
        assert repo.published_sheet(session, "220031") is not None
        assert checks(session) == []


def test_a_rebuild_that_changes_a_live_sheet_takes_its_page_down_until_approved(monkeypatch):
    # The cost of the setting: the old version does not stay on the page beside a new one.
    engine = make_engine_with_hospital(REAL_HOSPITAL)
    with session_scope(engine) as session:
        build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "MA")
    with session_scope(engine) as session:
        result = rebuild_from_sources(session, reads("300"), "220031", TODAY)
        assert (result.outcome, result.version) == ("held", 2)
        assert repo.published_sheet(session, "220031") is None
        sheet, _ = repo.latest_sheet(session, "220031")
        assert sheet.eligibility.free_care_max_fpl.value == 300
        assert approve_sheet(session, "220031", CHECKER, NOW, kind="person").endswith(
            "goes live: free care to 300%; before: free care to 250%"
        )
        live, _ = repo.published_sheet(session, "220031")
        assert live.eligibility.free_care_max_fpl.value == 300


def test_approve_never_publishes_a_version_the_pipeline_held_for_its_own_reason(gated):
    engine = make_engine_with_hospital(REAL_HOSPITAL)
    with session_scope(engine) as session:
        build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)
        assert repo.awaiting_check(session, "220031") is not None
        # The models now disagree: the pipeline holds the sheet for a reason of its own.
        disputed = FakeAI(free_limit_for_fast="300", free_limit_for_tiebreak="999")
        result = rebuild_from_sources(session, disputed, "220031", TODAY)
        assert result.outcome == "held"
        assert not any("person's check" in note for note in result.notes)
        assert repo.awaiting_check(session, "220031") is None
        assert [status for status, _ in checks(session)] == ["dismissed"]
        assert approve_sheet(session, "220031", CHECKER, NOW, kind="person").endswith(
            "no version waits for a person's check; unchanged"
        )
        assert repo.published_sheet(session, "220031") is None


def test_a_held_sheet_the_pipeline_would_now_publish_unchanged_waits_for_a_person(gated):
    engine = make_engine_with_hospital(REAL_HOSPITAL)
    with session_scope(engine) as session:
        build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)
        sheet, row = repo.latest_sheet(session, "220031")
        # The pipeline holds the same sheet for a reason of its own: nothing waits for a person.
        assert publish_sheet(session, sheet.model_copy(update={"status": SheetStatus.HELD})) is None
        assert repo.awaiting_check(session, "220031") is None
        # Then it would publish it unchanged: only a person's check keeps it back now.
        published = sheet.model_copy(update={"status": SheetStatus.PUBLISHED})
        assert publish_sheet(session, published) is None
        item = repo.awaiting_check(session, "220031")
        assert item is not None and item.detail["version"] == row.version
        assert session.scalar(select(func.count()).select_from(SheetRow)) == 1


def test_a_writer_that_carries_the_status_forward_keeps_a_waiting_version_waiting(gated):
    # publish_reported (like the overlay and recheck --withdraw) carries the newest version
    # forward with its status (repo.intended_sheet): one that waits for a person reads as
    # published, so the next version waits too instead of turning into one the pipeline held.
    engine = make_engine_with_hospital(REAL_HOSPITAL)
    with session_scope(engine) as session:
        build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)
        for index in range(5):
            add_evidence(
                session, "220031", DOCUMENTS_PATH, "proof_of_residency", f"c{index}", TODAY
            )
        written = publish_reported(session, "220031", TODAY)
        assert written is not None and (written.version, written.status) == (2, "held")
        item = repo.awaiting_check(session, "220031")
        assert item is not None and item.detail["version"] == 2
        approve_sheet(session, "220031", CHECKER, NOW, kind="person")
        sheet, _ = repo.published_sheet(session, "220031")
        assert sheet.apply.documents_reported is not None


def test_release_in_a_review_required_state_ends_the_hold_and_publishes_nothing(monkeypatch):
    _, engine = seeded_client()
    with session_scope(engine) as session:
        hold(session, ["220031"], "rechecking", "owner", NOW)
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "MA")
    with session_scope(engine) as session:
        line = release(session, "220031", "owner", NOW)
        assert line == (
            "220031 REAL GENERAL HOSPITAL: released; nothing published: MA sheets wait for a "
            "person's check; after comparing version 2 with the policy text: "
            "waive atlas approve --ccn 220031 --checked-by-kind person|ai --by <name>"
        )
        assert repo.open_hold(session, "220031") is None
        assert repo.published_sheet(session, "220031") is None
        assert repo.latest_sheet(session, "220031")[1].version == 2  # no extra version
        assert approve_sheet(session, "220031", CHECKER, NOW, kind="person").startswith(
            f"220031 REAL GENERAL HOSPITAL: version 2 checked by {CHECKER}; version 3 published"
        )


def test_approve_refuses_a_hospital_on_hold(gated):
    _, engine = seeded_client()
    with session_scope(engine) as session:
        hold(session, ["220031"], "rechecking", "owner", NOW)
    with pytest.raises(ValueError, match="on hold"), session_scope(engine) as session:
        approve_sheet(session, "220031", CHECKER, NOW, kind="person")


def test_correct_keeps_a_corrected_sheet_published(tmp_path, monkeypatch):
    # A person checked the new quote against the policy body and the value stays: `waive atlas
    # correct` passes that check down, so a rerun keeps the ten live pages up.
    engine = seeded(make_engine("sqlite+pysqlite:///:memory:"))
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "MA")
    correct(engine, corrections_json(tmp_path), Downloads())
    with session_scope(engine) as session:
        _, row = repo.latest_sheet(session, "220031")
        assert (row.version, row.status) == (2, "published")
        assert checks(session) == []


def test_the_demo_hospital_is_exempt(gated):
    engine = make_engine_with_hospital(HOSPITAL)
    with session_scope(engine) as session:
        assert publish_sheet(session, st_example_sheet()).status == "published"


def test_another_state_is_not_gated(monkeypatch):
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "NY, ri")
    engine = make_engine_with_hospital(REAL_HOSPITAL)
    with session_scope(engine) as session:
        built = build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)
        assert built.outcome == "published"
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", " ma ")
    assert repo.review_required("MA") and not repo.review_required("RI")


def test_approve_needs_a_name_and_the_command_requires_by(gated, monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="--by"), session_scope(make_engine_with_hospital()) as s:
        approve_sheet(s, "229999", "  ", NOW, kind="person")
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path / 'local.db'}"
    monkeypatch.setenv("WAIVE_DATABASE_URL", url)
    engine = make_engine(url)
    init_db(engine)
    with session_scope(engine) as session:
        repo.upsert_hospital(session, REAL_HOSPITAL)
        build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)

    def plain(result) -> str:
        return re.sub(r"\x1b\[[0-9;]*m", "", result.output)

    command = ["atlas", "approve", "--ccn", "220031"]
    missing = CliRunner().invoke(app, [*command, "--by", CHECKER])
    assert missing.exit_code == 2 and "--checked-by-kind" in plain(missing)  # no default kind
    command += ["--checked-by-kind", "person"]
    missing = CliRunner().invoke(app, command)
    assert missing.exit_code == 2 and "--by" in plain(missing)  # no default name
    blank = CliRunner().invoke(app, [*command, "--by", " "])
    assert blank.exit_code == 1 and "--by" in blank.output
    dry = CliRunner().invoke(app, [*command, "--by", CHECKER, "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "version 2 published" in dry.output and "Dry run: nothing was written." in dry.output
    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220031") is None
    done = CliRunner().invoke(app, [*command, "--by", CHECKER])
    assert done.exit_code == 0 and "Done." in done.output
    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220031") is not None
    engine.dispose()


# --- nothing but a person clears a version -------------------------------------------------------
SRC = Path(waive.__file__).parent
# The only code that may say a person stands behind a version: approve_sheet (its caller names the
# person), the corrections a person checked, and publish_sheet, which passes it down.
MAY_PASS_A_CHECK = {
    ("atlas/holds.py", "approve_sheet"),
    ("atlas/corrections.py", "apply_corrections"),
    ("atlas/publish.py", "publish_sheet"),
}


def _calls(path: Path):
    """(enclosing function, call) for every call made inside a function of the module."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(function):
                if isinstance(node, ast.Call):
                    yield function.name, node


def _name(call: ast.Call) -> str:
    target = call.func
    return target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")


def test_only_person_run_code_passes_a_check_and_nothing_in_the_pipeline_calls_approve():
    passing, approving = set(), set()
    for path in SRC.rglob("*.py"):
        module = path.relative_to(SRC).as_posix()
        for function, call in _calls(path):
            if any(keyword.arg == "checked_by" for keyword in call.keywords):
                passing.add((module, function))
            if _name(call) == "approve_sheet":
                approving.add((module, function))
    assert passing <= MAY_PASS_A_CHECK
    assert ("atlas/holds.py", "approve_sheet") in passing
    assert approving == {("cli.py", "atlas_approve")}


def test_an_owner_hold_on_a_waiting_version_keeps_it_waiting_unless_the_pipeline_holds_it(gated):
    engine = make_engine_with_hospital(REAL_HOSPITAL)
    with session_scope(engine) as session:
        build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)  # v1 waits
        hold(session, ["220031"], "rechecking", "owner", NOW)  # nothing to take down
        assert release(session, "220031", "owner", NOW).endswith(
            "after comparing version 1 with the policy text: "
            "waive atlas approve --ccn 220031 --checked-by-kind person|ai --by <name>"
        )
        # Held again, and meanwhile the pipeline holds the same sheet for its own reason.
        hold(session, ["220031"], "rechecking", "owner", NOW)
        sheet, _ = repo.latest_sheet(session, "220031")
        assert publish_sheet(session, sheet) is None  # held, unchanged
        assert release(session, "220031", "owner", NOW).endswith(
            "version 1 is held by the pipeline, an admin decides"
        )
        assert approve_sheet(session, "220031", CHECKER, NOW, kind="person").endswith("unchanged")
        assert repo.published_sheet(session, "220031") is None
