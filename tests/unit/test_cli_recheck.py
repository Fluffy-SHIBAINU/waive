"""`waive atlas recheck` on the command line: what to do about each sheet it lists."""

import pytest
from typer.testing import CliRunner

from waive.atlas import repo
from waive.atlas.pipeline import build_hospital
from waive.cli import app
from waive.db import init_db, make_engine, session_scope

from tests.unit.test_audit_rules_check import SiteGateway
from tests.unit.test_pipeline import (
    FREE_CARE_QUOTE,
    REAL_HOSPITAL,
    TODAY,
    FakeAI,
    FakeGateway,
    cited_from,
    owner_ruling,
    store_with,
)


@pytest.fixture
def atlas(monkeypatch, tmp_path):
    """A local database with Real General's sheet published from a site discovery was sure of;
    no .env."""
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path / 'local.db'}"
    monkeypatch.setenv("WAIVE_DATABASE_URL", url)
    engine = make_engine(url)
    init_db(engine)
    with session_scope(engine) as session:
        repo.upsert_hospital(session, REAL_HOSPITAL)
        result = build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)
        assert result.outcome == "published"
    yield engine
    engine.dispose()


def recheck() -> str:
    result = CliRunner().invoke(app, ["atlas", "recheck"])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())  # Rich wraps long lines at 80 columns


def test_a_sheet_waiting_only_on_its_website_gets_withdraw_and_confirm_not_a_rebuild(atlas):
    # A rebuild would be held again for the same website and spend tokens for nothing.
    with session_scope(atlas) as session:
        repo.get_hospital(session, "220031").domain_confidence = 0.6
    text = recheck()
    assert "1 sheet with fields the current rules reject" in text
    assert "Rebuild:" not in text
    assert (
        "1 sheet waits only on an unconfirmed website (a rebuild would be held again): "
        "`uv run waive atlas recheck --withdraw` holds it, then Confirm website or Wrong "
        "website in the admin console (/admin/review)"
    ) in text


def test_a_sheet_with_a_rejected_field_keeps_its_rebuild_command(atlas):
    with session_scope(atlas) as session:
        sheet, _ = repo.latest_sheet(session, "220031")
        phone = sheet.contacts.phone.model_copy(update={"quote": "Call us any day: 617-555-0100"})
        stale = sheet.model_copy(
            update={"contacts": sheet.contacts.model_copy(update={"phone": phone}), "version": 2}
        )
        repo.add_sheet_version(session, stale, {"contacts.phone": {"old": None}})
    text = recheck()
    assert "Rebuild: uv run waive atlas build --state MA --ccn 220031 --reuse-sources" in text
    assert "unconfirmed website" not in text


def test_a_sheet_level_problem_on_an_unconfirmed_website_gets_the_website_advice(atlas):
    # A rebuild would be held again for the website; withdraw holds the gap with it, and Confirm
    # website re-checks it in place.
    from waive.atlas.schema import DiscountTier

    with session_scope(atlas) as session:
        repo.get_hospital(session, "220031").domain_confidence = 0.6
        sheet, _ = repo.latest_sheet(session, "220031")
        tier = DiscountTier(min_fpl_exclusive=300, max_fpl_inclusive=400, discount_percent=60)
        # Two spans of the stored policy: the 60% band, read from 300% (the 250-300% band lost).
        quote = (
            "Patients with household income above 250% and at or below 400% of the Federal "
            "Poverty Guidelines receive a 60% discount. || Patients with household income at or "
            "below 300% of the Federal Poverty Guidelines"
        )
        tiers = sheet.eligibility.free_care_max_fpl.model_copy(
            update={"value": [tier], "quote": quote}
        )
        stale = sheet.model_copy(
            update={
                "eligibility": sheet.eligibility.model_copy(update={"discount_tiers": tiers}),
                "version": 2,
            }
        )
        repo.add_sheet_version(session, stale, {"eligibility.discount_tiers": {"old": None}})
    text = recheck()
    assert "1 sheet with fields the current rules reject" in text  # the gap, listed
    assert "Rebuild:" not in text
    assert (
        "1 sheet waits only on an unconfirmed website (a rebuild would be held again): "
        "`uv run waive atlas recheck --withdraw` holds it, then Confirm website or Wrong "
        "website in the admin console (/admin/review)"
    ) in text


def test_withdraw_counts_the_sheets_it_republished_and_the_ones_kept_as_the_owner_ruled(atlas):
    # Real General's ceiling is its free-care line, ruled a discount limit by the owner: nothing
    # is withdrawn, the conflict goes to the owner, and the sheet is not counted as republished.
    # Second General keeps an asset test its quote does not support: it is republished without
    # it.
    from decimal import Decimal

    from waive.atlas.eve_import import record_owner_rulings

    with session_scope(atlas) as session:
        sheet, _ = repo.latest_sheet(session, "220031")
        ceiling = cited_from(sheet, Decimal(250), FREE_CARE_QUOTE)
        store_with(session, "220031", assistance_ceiling_fpl=ceiling)
        record_owner_rulings(session, {"220031": owner_ruling("discount", "250", ccn="220031")})
        repo.upsert_hospital(session, {**REAL_HOSPITAL, "ccn": "220032"})
        result = build_hospital(session, SiteGateway("second.org"), FakeAI(), "220032", TODAY)
        assert result.outcome == "published"
        sheet, _ = repo.latest_sheet(session, "220032")
        store_with(session, "220032", asset_test=cited_from(sheet, False, FREE_CARE_QUOTE))
    result = CliRunner().invoke(app, ["atlas", "recheck", "--withdraw"])
    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    assert "1 sheets re-verified and republished without rejected fields" in text
    assert (
        "1 kept as the owner ruled; the conflicting readings went to the owner (open "
        "owner_ruling_conflict items)"
    ) in text


# --- upheld audit findings (task 7.20.5) ------------------------------------------------------


def test_record_findings_stores_the_file_once_and_a_withdraw_drops_the_field(atlas, tmp_path):
    import json

    from waive.atlas.findings import AUDIT_FINDING, quote_key

    with session_scope(atlas) as session:
        sheet, _ = repo.latest_sheet(session, "220031")
        quote = sheet.contacts.phone.quote
    entries = [
        {
            "ccn": "220031",
            "field": "contacts.phone",
            "quote_sha256": quote_key(quote),
            "reason": "the number is another hospital's billing office",
            "hold": False,
            "audit": "an audit of this test",
            "upheld_by": "this test",
        }
    ]
    path = tmp_path / "findings.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    assert f"recorded 1 audit findings from {path}" in run(
        "atlas", "record-findings", "--file", str(path)
    )
    assert f"recorded 0 audit findings from {path}" in run(
        "atlas", "record-findings", "--file", str(path)
    )
    with session_scope(atlas) as session:
        [item] = repo.review_items_of_kind(session, "220031", AUDIT_FINDING)
        assert item.status == "resolved"
    text = run("atlas", "recheck", "--withdraw")
    assert "1 sheets re-verified and republished without rejected fields" in text
    with session_scope(atlas) as session:
        latest, _ = repo.latest_sheet(session, "220031")
        assert latest.status.value == "published"
        assert latest.contacts.phone is None


def test_record_findings_reads_the_settings_file_and_refuses_a_missing_one(
    atlas, tmp_path, monkeypatch
):
    path = tmp_path / "elsewhere.json"
    path.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("WAIVE_AUDIT_FINDINGS", str(path))
    assert f"recorded 0 audit findings from {path}" in run("atlas", "record-findings")
    missing = tmp_path / "not-there.json"
    result = CliRunner().invoke(app, ["atlas", "record-findings", "--file", str(missing)])
    assert result.exit_code == 1
    assert f"no audit findings file at {missing}" in " ".join(result.output.split())


def test_a_damaged_findings_file_is_a_one_line_error(atlas, tmp_path):
    damaged = tmp_path / "damaged.json"
    damaged.write_text('[{"ccn": "220031"', encoding="utf-8")
    result = CliRunner().invoke(app, ["atlas", "record-findings", "--file", str(damaged)])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)  # no traceback
    [line] = result.output.strip().splitlines()
    assert line.startswith(f"cannot read the audit findings file {damaged}: ")
    with session_scope(atlas) as session:
        assert repo.review_items_of_kind(session, "220031", "audit_finding") == []


def test_the_findings_path_is_a_setting(monkeypatch, tmp_path):
    from pathlib import Path

    from waive.config import Settings

    monkeypatch.delenv("WAIVE_AUDIT_FINDINGS", raising=False)
    assert Settings(_env_file=None).audit_findings == Path("data/atlas-audit/_findings.json")
    monkeypatch.setenv("WAIVE_AUDIT_FINDINGS", str(tmp_path / "elsewhere.json"))
    assert Settings(_env_file=None).audit_findings == tmp_path / "elsewhere.json"


def run(*args: str) -> str:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())  # Rich wraps long lines at 80 columns
