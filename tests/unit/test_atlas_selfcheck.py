"""`waive atlas selfcheck`: every published sheet scored at household sizes 1 to 8 around its own
income limits, against the HHS guideline for that size (atlas/selfcheck.py)."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from waive.atlas import repo
from waive.atlas.publish import publish_sheet
from waive.atlas.samples import st_example_sheet
from waive.atlas.schema import Cited, SheetStatus
from waive.atlas.selfcheck import SCOPE, guideline, selfcheck
from waive.cli import app
from waive.db import init_db, make_engine, session_scope
from waive.rules import fpl
from waive.rules.fpl import poverty_guideline

from tests.unit.test_tier_scope import limited_sheet
from tests.unit.test_web_senior import HOSPITAL

EXPORTS = Path("data/atlas")


def ceiling_only():
    sheet = st_example_sheet()
    ceiling = Cited[Decimal](
        value=Decimal(300),
        quote="up to 300% of the Federal Poverty Guidelines may qualify",
        source_id=sheet.sources[0].id,
        checked_on=sheet.eligibility.free_care_max_fpl.checked_on,
    )
    rules = sheet.eligibility.model_copy(
        update={
            "free_care_max_fpl": None,
            "discount_tiers": None,
            "assistance_ceiling_fpl": ceiling,
        }
    )
    return sheet.model_copy(update={"eligibility": rules})


SHEETS = [st_example_sheet(), limited_sheet(), ceiling_only()]


def test_the_written_out_table_equals_the_guideline_for_one_to_eight():
    for state in ("MA", "AK", "HI"):
        assert [guideline(n, state) for n in range(1, 9)] == [
            poverty_guideline(n, state) for n in range(1, 9)
        ]


def test_synthetic_sheets_pass_and_every_edge_is_scored():
    report = selfcheck(SHEETS)
    assert report.ok and report.sheets == 3
    # St. Example: 250 and 400, three incomes each; the limited copy the same; the ceiling 300.
    assert report.cases == 8 * (6 + 6 + 3)


def test_a_household_of_five_to_eight_scored_against_the_four_person_guideline_fails(monkeypatch):
    real = fpl.fpl_percent
    monkeypatch.setattr(
        "waive.rules.eligibility.fpl_percent",
        lambda income, size, state, year=2026: real(income, min(size, 4), state, year),
    )
    report = selfcheck(SHEETS)
    assert not report.ok
    assert {failure.size for failure in report.failures} == {5, 6, 7, 8}
    assert len(report.failures) == report.cases // 2  # every case for those four sizes


def test_nothing_to_check_is_a_failure_and_held_sheets_are_skipped():
    held = st_example_sheet().model_copy(update={"status": SheetStatus.HELD})
    report = selfcheck([held])
    assert (report.sheets, report.cases, report.ok) == (0, 0, False)


def test_every_published_sheet_in_the_state_exports_passes():
    if not sorted(EXPORTS.glob("*.json")):
        pytest.skip("data/atlas is private and not in this checkout")
    report = selfcheck(sheet for path in sorted(EXPORTS.glob("*.json")) for sheet in _sheets(path))
    assert report.ok and report.failures == []  # ok also fails a run that checked nothing


def _sheets(path):
    from waive.atlas.schema import ProcedureSheet

    return [
        ProcedureSheet.model_validate(raw)
        for raw in json.loads(path.read_text(encoding="utf-8"))["sheets"]
    ]


def test_the_command_reads_the_database_or_the_exports(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'local.db'}"
    monkeypatch.chdir(tmp_path)  # no .env
    monkeypatch.setenv("WAIVE_DATABASE_URL", url)
    engine = make_engine(url)
    init_db(engine)
    with session_scope(engine) as session:
        repo.upsert_hospital(session, {**HOSPITAL, "hospital_type": "Acute Care Hospitals"})
        publish_sheet(session, st_example_sheet())
    invoke = CliRunner().invoke

    ran = invoke(app, ["atlas", "selfcheck", "--state", "MA"])
    assert ran.exit_code == 0, ran.output
    assert SCOPE in ran.output
    assert "1 published sheets, 48 cases (household sizes 1 to 8), 0 failed" in ran.output

    exports = tmp_path / "atlas"
    exports.mkdir()
    sheet = st_example_sheet().model_dump(mode="json")
    (exports / "ma.json").write_text(json.dumps({"sheets": [sheet]}), encoding="utf-8")
    assert invoke(app, ["atlas", "selfcheck", "--dir", str(exports)]).exit_code == 0

    empty = invoke(app, ["atlas", "selfcheck", "--dir", str(tmp_path / "none")])
    assert empty.exit_code == 1 and "nothing to check" in empty.output
    engine.dispose()
