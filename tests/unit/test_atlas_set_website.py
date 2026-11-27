"""`waive atlas set-website`: a person sets a hospital's website to a page they checked (Mercy
Medical Center joined Baystate Health on 2026-11-01; its held page linked the former owner's
site). The registry keeps a domain only, so the page address lives in a resolved `website_set`
item with the website before, who and when; the held page's notice links it. Nothing else is
written (docs/runbooks/atlas-guard-2026-11-27.md)."""

import re
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from waive.atlas import repo
from waive.atlas.discover import WEBSITE_SET, set_website
from waive.atlas.holds import hold
from waive.cli import app
from waive.db import (
    AtlasHoldRow,
    HospitalRow,
    ReviewItemRow,
    SheetRow,
    init_db,
    make_engine,
    session_scope,
)

from tests.unit.test_web_app import make_client
from tests.unit.test_web_atlas import seed

NOW = datetime(2026, 11, 27, 16, tzinfo=UTC)
PAGE = "https://www.baystatehealth.org/mercy"
LINK = (
    "For current information, see the hospital's own website: "
    f'<a href="{PAGE}" rel="noopener noreferrer">www.baystatehealth.org/mercy</a>'
)


def held_client():
    """Real General (www.example.org, confirmed by discovery) published, then held."""
    client, engine = make_client()
    seed(engine)
    with session_scope(engine) as session:
        hold(session, ["220031"], "former owner's policy", "owner", NOW)
    return client, engine


def snapshot(engine):
    """Everything set-website must leave alone: sheet versions and holds."""
    with session_scope(engine) as session:
        sheets = [(r.ccn, r.version, r.status) for r in session.scalars(select(SheetRow))]
        holds = [
            (r.ccn, r.blocked_version, r.released_at) for r in session.scalars(select(AtlasHoldRow))
        ]
        return sheets, holds


def test_a_held_page_links_the_page_a_person_set_and_nothing_else_changes():
    client, engine = held_client()
    assert "www.example.org" in client.get("/atlas/220031").text
    with session_scope(engine) as session:
        before = repo.get_hospital(session, "220031")
        was = {"domain": before.website_domain, "confidence": before.domain_confidence}
    unchanged = snapshot(engine)

    with session_scope(engine) as session:
        line = set_website(session, "220031", PAGE, "A. Person", NOW)
    assert line == (
        f"220031 REAL GENERAL HOSPITAL: website {was['domain']} (confidence {was['confidence']}) "
        f"-> {PAGE} (domain baystatehealth.org, confidence 1.0); no sheet written"
    )

    page = client.get("/atlas/220031").text
    assert LINK in page and "example.org" not in page
    assert "We are rechecking this hospital's financial assistance policy" in page
    assert snapshot(engine) == unchanged  # no version written, the hold untouched
    with session_scope(engine) as session:
        row = repo.get_hospital(session, "220031")
        assert (row.website_domain, row.domain_confidence) == ("baystatehealth.org", 1.0)
        assert repo.published_sheet(session, "220031") is None
        [item] = repo.review_items_of_kind(session, "220031", WEBSITE_SET)
        assert item.status == "resolved"  # a record, not work for the admin queue
        assert item.detail == {
            "domain": "baystatehealth.org",
            "page": PAGE,
            "was": {**was, "page": None},
            "by": "A. Person",
            "at": NOW.isoformat(),
        }
        # Again: nothing more is written.
        assert set_website(session, "220031", PAGE, "A. Person", NOW).endswith("unchanged")
        assert len(repo.review_items_of_kind(session, "220031", WEBSITE_SET)) == 1


def test_the_page_link_needs_the_domain_it_was_set_for_and_a_sure_website():
    client, engine = held_client()
    with session_scope(engine) as session:
        set_website(session, "220031", PAGE, "A. Person", NOW)
        repo.get_hospital(session, "220031").domain_confidence = 0.5
    assert "own website" not in client.get("/atlas/220031").text
    with session_scope(engine) as session:
        row = repo.get_hospital(session, "220031")
        row.website_domain, row.domain_confidence = "other.org", 1.0
    page = client.get("/atlas/220031").text
    assert '<a href="https://www.other.org" rel="noopener noreferrer">www.other.org</a>' in page
    assert "baystatehealth" not in page


@pytest.mark.parametrize(
    ("url", "by", "error"),
    [
        ("http://www.baystatehealth.org/mercy", "A. Person", "not an https address"),
        ("https:///mercy", "A. Person", "not an https address"),
        ("javascript:alert(1)", "A. Person", "not an https address"),
        ("https://user:pw@www.baystatehealth.org/", "A. Person", "not an https address"),
        ("https://www.facebook.com/baystatemercy", "A. Person", "is a directory"),
        (PAGE, "  ", "--by"),
    ],
)
def test_a_bad_address_or_no_name_changes_nothing(url, by, error):
    _, engine = held_client()
    with pytest.raises(ValueError, match=error), session_scope(engine) as session:
        set_website(session, "220031", url, by, NOW)
    with session_scope(engine) as session:
        assert repo.get_hospital(session, "220031").website_domain == "example.org"
        assert repo.review_items_of_kind(session, "220031", WEBSITE_SET) == []


def test_an_unknown_hospital_changes_nothing():
    _, engine = held_client()
    with pytest.raises(ValueError, match="000000"), session_scope(engine) as session:
        set_website(session, "000000", PAGE, "A. Person", NOW)


def test_the_command_needs_a_name_and_a_dry_run_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path / 'local.db'}"
    monkeypatch.setenv("WAIVE_DATABASE_URL", url)
    engine = make_engine(url)
    init_db(engine)
    seed(engine)

    def counts():
        with session_scope(engine) as session:
            items = select(func.count()).select_from(ReviewItemRow)
            return session.scalar(items), session.get(HospitalRow, "220031").website_domain

    before = counts()
    command = ["atlas", "set-website", "--ccn", "220031", "--url", PAGE]
    missing = CliRunner().invoke(app, command)
    assert missing.exit_code == 2 and "--by" in re.sub(r"\x1b\[[0-9;]*m", "", missing.output)
    dry = CliRunner().invoke(app, [*command, "--by", "A. Person", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert f"-> {PAGE} (domain baystatehealth.org" in dry.output
    assert "Dry run: nothing was written." in dry.output and counts() == before
    bad = CliRunner().invoke(app, [*command[:-1], "http://x.org", "--by", "A. Person"])
    assert bad.exit_code == 1 and "not an https address" in bad.output and counts() == before
    done = CliRunner().invoke(app, [*command, "--by", "A. Person"])
    assert done.exit_code == 0 and "Done." in done.output
    assert counts() == (before[0] + 1, "baystatehealth.org")
    engine.dispose()
