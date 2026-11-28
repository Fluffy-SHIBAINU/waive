"""How a second check is recorded (owner's decision, 2026-11-27): `waive atlas approve` says who or
what checked, a person by name or an AI reviewer with its model and written reading, never an AI
under a person's name; the record holds the kind, name, model, evidence and date, and the atlas
page and its JSON show it. Pipeline code can never approve."""

import pytest
from typer.testing import CliRunner

from waive.atlas import repo
from waive.atlas.holds import approve_sheet, check_problem
from waive.atlas.pipeline import build_hospital
from waive.cli import app
from waive.db import init_db, make_engine, session_scope

from tests.unit.test_atlas_guard import CHECKER, NOW, checks, gated  # noqa: F401
from tests.unit.test_pipeline import REAL_HOSPITAL, TODAY, FakeAI, FakeGateway
from tests.unit.test_web_app import make_client

MODEL = "claude-opus-5-5"
# Any file in the repository: the real readings live in docs/reviews/, which never leaves the
# private repository (scripts/publish_public.sh), so the tests use a file both repositories have.
EVIDENCE = "docs/runbooks/atlas-baystate-tiers.md"


@pytest.mark.parametrize(
    ("kind", "by", "model", "evidence", "refusal"),
    [
        ("robot", "x", None, None, "--checked-by-kind must be person or ai"),
        ("person", " ", None, None, "--by"),
        ("person", CHECKER, MODEL, None, "--model and --evidence are for --checked-by-kind ai"),
        ("ai", CHECKER, None, EVIDENCE, "looks like a person's name"),
        ("ai", "Jane Doe", None, None, "looks like a person's name"),
        ("ai", "second reader", None, EVIDENCE, "needs --model"),
        ("ai", "second reader", MODEL, None, "needs --evidence"),
        ("ai", "second reader", MODEL, " ", "needs --evidence"),
    ],
)
def test_a_check_that_would_not_say_honestly_who_checked_is_refused(
    kind, by, model, evidence, refusal
):
    assert refusal in (check_problem(kind, by, model, evidence) or "")


def test_an_honest_check_passes():
    assert check_problem("person", CHECKER, None, None) is None
    assert check_problem("ai", "second reader", MODEL, EVIDENCE) is None
    assert check_problem("ai", "A. Person", MODEL, EVIDENCE) is None  # named, with its model


def waiting(engine):
    with session_scope(engine) as session:
        repo.upsert_hospital(session, REAL_HOSPITAL)
        assert build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY).outcome == "held"


def test_an_ai_check_is_recorded_and_shown_as_an_ai_reviewers(gated):  # noqa: F811
    client, engine = make_client()
    waiting(engine)
    with session_scope(engine) as session:
        line = approve_sheet(
            session, "220031", "second reader", NOW, kind="ai", model=MODEL, evidence=EVIDENCE
        )
        assert f"checked by an AI reviewer, second reader ({MODEL})" in line
        [(status, detail)] = checks(session)
    assert status == "resolved"
    assert {k: detail[k] for k in ("checked_by", "checked_by_kind", "model", "evidence")} == {
        "checked_by": "second reader",
        "checked_by_kind": "ai",
        "model": MODEL,
        "evidence": EVIDENCE,
    }
    assert detail["checked_on"] == NOW.date().isoformat()
    page = client.get("/atlas/220031").text
    assert f"Second check by an AI reviewer ({MODEL}), 2026-11-27" in page
    assert "Second check by second reader" not in page
    data = client.get("/atlas/220031.json").json()
    assert data["second_check"] == {
        "kind": "ai",
        "by": "second reader",
        "model": MODEL,
        "evidence": EVIDENCE,
        "date": "2026-11-27",
        "version": 1,
        "published_version": 2,
    }


def test_a_persons_check_is_shown_by_name(gated):  # noqa: F811
    client, engine = make_client()
    waiting(engine)
    with session_scope(engine) as session:
        approve_sheet(session, "220031", CHECKER, NOW, kind="person")
    assert f"Second check by {CHECKER}, 2026-11-27" in client.get("/atlas/220031").text
    check = client.get("/atlas/220031.json").json()["second_check"]
    assert (check["kind"], check["by"], check["model"], check["evidence"]) == (
        "person",
        CHECKER,
        None,
        None,
    )


def test_a_sheet_never_approved_shows_no_second_check():
    client, engine = make_client()
    with session_scope(engine) as session:
        repo.upsert_hospital(session, REAL_HOSPITAL)
        build_hospital(session, FakeGateway(), FakeAI(), "220031", TODAY)  # published, ungated
    assert "Second check" not in client.get("/atlas/220031").text
    assert client.get("/atlas/220031.json").json()["second_check"] is None


def test_pipeline_code_is_refused_at_run_time(gated):  # noqa: F811
    client, engine = make_client()
    waiting(engine)
    pipeline = {"__name__": "waive.atlas.pipeline", "approve_sheet": approve_sheet}
    with session_scope(engine) as session, pytest.raises(ValueError, match="pipeline code"):
        exec(
            "approve_sheet(session, '220031', 'x', now, kind='person')",
            pipeline,
            {"session": session, "now": NOW},
        )
    with session_scope(engine) as session:
        assert repo.published_sheet(session, "220031") is None


def test_the_command_records_an_ai_reviewer_and_refuses_one_named_like_a_person(
    gated,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path / 'local.db'}"
    monkeypatch.setenv("WAIVE_DATABASE_URL", url)
    engine = make_engine(url)
    init_db(engine)
    waiting(engine)
    command = ["atlas", "approve", "--ccn", "220031", "--checked-by-kind", "ai"]
    named = CliRunner().invoke(app, [*command, "--by", "Jane Doe", "--evidence", EVIDENCE])
    assert named.exit_code == 1 and "looks like a person's name" in named.output
    done = CliRunner().invoke(
        app, [*command, "--by", "second reader", "--model", MODEL, "--evidence", EVIDENCE]
    )
    assert done.exit_code == 0 and "Done." in done.output, done.output
    with session_scope(engine) as session:
        assert repo.second_check(session, "220031")["model"] == MODEL
    engine.dispose()
