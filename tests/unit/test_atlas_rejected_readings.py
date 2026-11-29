"""The old wrong free-care readings of thirteen Massachusetts sheets, kept as upheld audit findings
(atlas/data/findings-ma-2026-11-27.json, `waive atlas record-findings --shipped ma-2026-11-27`):
the ten whose quote `waive atlas correct ma-2026-11-27` replaced, and the three held on
2026-11-27. A rebuild that reads one of them again drops the field and holds the sheet; it does
not fail, and nothing of it is published (docs/runbooks/atlas-guard-2026-11-27.md)."""

import json

import pytest
from typer.testing import CliRunner

from waive.atlas import repo
from waive.atlas.corrections import corrections_file
from waive.atlas.findings import (
    AUDIT_FINDING,
    Finding,
    findings_file,
    load_findings,
    quote_key,
    record_findings,
)
from waive.atlas.holds import approve_sheet, hold, release
from waive.atlas.pipeline import build_hospital
from waive.atlas.tavily_gateway import ExtractedPage
from waive.atlas.verify import AUDIT_FINDING_HOLD_REASON
from waive.cli import app
from waive.db import init_db, make_engine, session_scope
from waive.learning.contributions import rebuild_from_sources

from tests.unit.test_atlas_guard import NOW
from tests.unit.test_pipeline import (
    POLICY_TEXT,
    REAL_HOSPITAL,
    TODAY,
    FakeAI,
    FakeGateway,
    make_engine_with_hospital,
)
from tests.unit.test_publish_public import skip_without

NAME = "ma-2026-11-27"
skip_without(findings_file(NAME), corrections_file(NAME))
FREE = "eligibility.free_care_max_fpl"
CORRECTED = {"220077", "220016", "220065", "220030", "220071", "220119", "220075", "220101"}
CORRECTED |= {"220035", "220083"}
TAKEN_DOWN = {"220074", "220066", "221302"}
# The three held sheets' free-care quotes (the published versions the holds of 2026-11-27 took
# down, as the check of that day saved them: 220074 v8, 220066 v7, 221302 v4).
HELD_QUOTES = {
    "220074": (
        "150",
        "If your household income is 150% of the federal poverty guidelines or below, you may be "
        "eligible for free care for eligible services provided from Southcoast Health.",
    ),
    "220066": (
        "200",
        "A 100 percent discount for medically necessary services is available to patients who "
        "earn 200 percent or less of the Federal Poverty Level Guidelines.",
    ),
    "221302": (
        "400",
        "This supplemental financial assistance is available to patients who are uninsured with "
        "household income less than or equal to 400% of the FPG.",
    ),
}
ENTRIES = json.loads(findings_file(NAME).read_text(encoding="utf-8"))


def test_the_shipped_file_holds_the_thirteen_old_quotes_and_nothing_else():
    ccns = [entry["ccn"] for entry in ENTRIES]
    assert len(ccns) == 13 and set(ccns) == CORRECTED | TAKEN_DOWN
    corrections = json.loads(corrections_file(NAME).read_text(encoding="utf-8"))["corrections"]
    was = {correction["ccn"]: correction for correction in corrections}
    for entry in ENTRIES:
        assert entry["field"] == FREE and entry["hold"] is True
        assert entry["quote_sha256"] == quote_key(entry["quote"])
        assert entry["audit"] == "atlas check 2026-11-27" and entry["upheld_by"]
        if entry["ccn"] in CORRECTED:
            old = was[entry["ccn"]]
            assert (entry["hospital"], entry["value"], entry["quote"]) == (
                old["hospital"],
                old["value"],
                old["was"],
            )
        else:
            assert (entry["value"], entry["quote"]) == HELD_QUOTES[entry["ccn"]]
    found = load_findings(findings_file(NAME))  # every entry is a finding; none is skipped
    assert {ccn: set(fields) for ccn, fields in found.items()} == {
        ccn: {FREE} for ccn in CORRECTED | TAKEN_DOWN
    }


class PolicyWith(FakeGateway):
    """The sample policy with the old quote in it, so the quote verifies as found."""

    def __init__(self, quote: str) -> None:
        self.text = POLICY_TEXT + quote + "\n"

    def extract(self, urls, **kwargs):
        return [ExtractedPage(url, self.text) for url in urls]


def reading(entry) -> FakeAI:
    """A model that reads the old value from the old quote again, on every role."""
    ai = FakeAI()
    ai.free_limits = {role: (entry["value"], entry["quote"]) for role in ai.free_limits}
    return ai


def built(entry):
    """The hospital published from its stored policy (version 1), as before the readings."""
    engine = make_engine_with_hospital(
        {**REAL_HOSPITAL, "ccn": entry["ccn"], "name": entry["hospital"]}
    )
    with session_scope(engine) as session:
        first = build_hospital(session, PolicyWith(entry["quote"]), FakeAI(), entry["ccn"], TODAY)
        assert first.outcome == "published"
    return engine


@pytest.mark.parametrize("entry", ENTRIES, ids=[entry["ccn"] for entry in ENTRIES])
def test_a_rebuild_that_reads_a_rejected_quote_again_drops_the_field_and_holds_the_sheet(entry):
    ccn = entry["ccn"]
    # Without the finding no rule catches the reading: the rebuild publishes it.
    engine = built(entry)
    with session_scope(engine) as session:
        result = rebuild_from_sources(session, reading(entry), ccn, TODAY)
        assert (result.outcome, result.version) == ("published", 2)
        free = repo.published_sheet(session, ccn)[0].eligibility.free_care_max_fpl
        assert (str(free.value), free.quote) == (entry["value"], entry["quote"])

    # With it, the field is dropped and the sheet held: the rebuild does not fail.
    engine = built(entry)
    with session_scope(engine) as session:
        assert record_findings(session, load_findings(findings_file(NAME))) == 13
        result = rebuild_from_sources(session, reading(entry), ccn, TODAY)
        assert (result.outcome, result.version) == ("held", 2)
        assert f"{FREE}: {AUDIT_FINDING_HOLD_REASON}" in result.notes
        sheet, row = repo.latest_sheet(session, ccn)
        assert row.status == "held" and sheet.eligibility.free_care_max_fpl is None
        assert repo.published_sheet(session, ccn) is None
        [verification] = [
            item.detail
            for item in repo.open_review_items(session, ccn)
            if item.kind == "verification"
        ][-1:]
        assert [FREE, AUDIT_FINDING_HOLD_REASON] in verification["rejected"]
        assert verification["audit_findings"][FREE]["reason"] == entry["reason"]


def test_approve_cannot_publish_a_sheet_a_finding_holds(monkeypatch):
    # In a review-required state the held rebuild is the pipeline's own hold: no person's check
    # waits for it, so approve publishes nothing.
    [southcoast] = [entry for entry in ENTRIES if entry["ccn"] == "220074"]
    engine = built(southcoast)
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "MA")
    with session_scope(engine) as session:
        record_findings(session, load_findings(findings_file(NAME)))
        result = rebuild_from_sources(session, reading(southcoast), "220074", TODAY)
        assert result.outcome == "held"
        assert repo.awaiting_check(session, "220074") is None
        assert approve_sheet(session, "220074", "A. Person", NOW, kind="person").endswith(
            "unchanged"
        )
        assert repo.published_sheet(session, "220074") is None


def test_the_command_records_the_shipped_file_once_with_a_dry_run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path / 'local.db'}"
    monkeypatch.setenv("WAIVE_DATABASE_URL", url)
    engine = make_engine(url)
    init_db(engine)
    with session_scope(engine) as session:
        for entry in ENTRIES:
            repo.upsert_hospital(
                session, {**REAL_HOSPITAL, "ccn": entry["ccn"], "name": entry["hospital"]}
            )
        # Another finding already stored on Fairview's field: the new one replaces it.
        earlier = Finding(quote_key("another sentence"), "an earlier audit", False, "audit 1", "x")
        record_findings(session, {"221302": {FREE: earlier}})

    def items():
        with session_scope(engine) as session:
            return sum(
                len(repo.review_items_of_kind(session, entry["ccn"], AUDIT_FINDING))
                for entry in ENTRIES
            )

    command = ["atlas", "record-findings", "--shipped", NAME]
    dry = CliRunner().invoke(app, [*command, "--dry-run"])
    assert dry.exit_code == 0, dry.output
    lines = dry.output.splitlines()
    assert (
        f"220077 BAYSTATE MEDICAL CENTER: {FREE}: recorded; holds the sheet while it quotes "
        "these words"
    ) in lines
    assert sum(line.endswith("holds the sheet while it quotes these words") for line in lines) == 13
    assert f"replaces the finding stored on quote {earlier.quote_sha256[:12]}" in dry.output
    assert "would record 13 audit findings from" in dry.output
    assert lines[-1] == "Dry run: nothing was written." and items() == 1

    done = CliRunner().invoke(app, command)
    assert done.exit_code == 0 and "recorded 13 audit findings from" in done.output
    assert items() == 14
    again = CliRunner().invoke(app, command)
    assert again.output.count("already recorded; unchanged") == 13
    assert "recorded 0 audit findings from" in again.output and items() == 14
    both = CliRunner().invoke(app, [*command, "--file", "x.json"])
    assert both.exit_code == 2
    engine.dispose()


def test_the_runbook_names_the_fingerprint_of_the_shipped_file():
    import hashlib
    from pathlib import Path

    runbook = Path(__file__).parents[2] / "docs" / "runbooks" / "atlas-guard-2026-11-27.md"
    fingerprint = hashlib.sha256(findings_file(NAME).read_bytes()).hexdigest()
    assert f"`{fingerprint}`" in runbook.read_text(encoding="utf-8")


@pytest.mark.parametrize("ccn", sorted(TAKEN_DOWN))
def test_approve_refuses_a_released_copy_that_still_quotes_a_rejected_reading(ccn, monkeypatch):
    # The live state of the three: published with the old reading, then held (the copy quotes
    # the same words). Released in a review-required state, the copy waits for a person; approve
    # still refuses it, whatever the person checked.
    [entry] = [entry for entry in ENTRIES if entry["ccn"] == ccn]
    engine = built(entry)
    with session_scope(engine) as session:
        assert rebuild_from_sources(session, reading(entry), ccn, TODAY).outcome == "published"
        hold(session, [ccn], "rechecking", "owner", NOW)
        record_findings(session, load_findings(findings_file(NAME)))
    monkeypatch.setenv("WAIVE_REVIEW_REQUIRED_STATES", "MA")
    with session_scope(engine) as session:
        assert "wait for a person's check" in release(session, ccn, "owner", NOW)
    with pytest.raises(ValueError, match=f"audit upheld as wrong \\({FREE}\\)"):
        with session_scope(engine) as session:
            approve_sheet(session, ccn, "A. Person", NOW, kind="person")
    with session_scope(engine) as session:
        assert repo.published_sheet(session, ccn) is None
        assert repo.awaiting_check(session, ccn) is not None  # untouched: nothing was written
