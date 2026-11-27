"""`waive db scrub-ssn`: the one-time pass that drops values shaped like a Social Security number
from cases saved before the rule existed, and its `--verify` check."""

import base64
import json
from datetime import date
from decimal import Decimal

from typer.testing import CliRunner

from waive.atlas import repo
from waive.atlas.publish import publish_sheet
from waive.atlas.samples import st_example_sheet
from waive.cases.packet import build_packet, packet_data
from waive.cases.service import (
    CaseContext,
    get_row,
    load_sealed,
    save_sealed,
    set_household,
    set_income,
    start_case,
    type_bill,
    view,
)
from waive.cases.vault import FieldCipher, TokenSigner, new_key
from waive.cli import app
from waive.db import CaseRow, init_db, make_engine, session_scope
from waive.learning.outcomes import Decision, OutcomeExtract, load_outcome, record_check_in
from waive.learning.triage import record_outcome

from tests.unit.test_web_senior import HOSPITAL

# A case saved before the rule: the values went into the blob as typed or read.
OLD = {
    "bill": {
        "hospital_name": "St. Example",
        "account_reference": "123-45-6789",
        "amount_due": "1850.00",
    },
    "household": {"size": 2, "annual_income": "123456789", "programs": ["123 45 6789", "SNAP"]},
    "reads": {"bill": ["2026-09-03"]},
    "candidates": [{"ccn": "229999", "name": "ST. EXAMPLE", "score": 92.5}],
}
CLEAN = {
    "bill": {"hospital_name": "St. Example", "account_reference": "A-1001"},
    "household": {"size": 1},
}


def setup(monkeypatch, tmp_path):
    key = new_key()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WAIVE_DATABASE_URL", f"sqlite:///{tmp_path / 'waive.db'}")
    monkeypatch.setenv("WAIVE_VAULT_KEY", key)
    engine = make_engine(f"sqlite:///{tmp_path / 'waive.db'}")
    init_db(engine)
    cipher = FieldCipher(base64.b64decode(key))
    with session_scope(engine) as session:
        for case_id, sealed in (("old", OLD), ("clean", CLEAN), ("empty", None)):
            session.add(
                CaseRow(
                    id=case_id,
                    state="MA",
                    status="confirmed",
                    token_generation=1,
                    sealed=cipher.encrypt(sealed) if sealed else None,
                )
            )
    return engine, cipher


def blobs(engine) -> dict:
    with session_scope(engine) as session:
        return {row.id: row.sealed for row in session.query(CaseRow)}


def run(*flags):
    return CliRunner().invoke(app, ["db", "scrub-ssn", *flags])


def test_scrub_drops_ssn_shaped_values_and_re_saves_only_the_cases_it_changed(
    monkeypatch, tmp_path
):
    engine, cipher = setup(monkeypatch, tmp_path)
    before = blobs(engine)

    dry = run("--dry-run")
    assert dry.exit_code == 0, dry.output
    assert "Read 3 case(s). Would drop 3 value(s) shaped like an SSN from 1 case(s)." in dry.output
    assert blobs(engine) == before  # a dry run writes nothing

    scrubbed = run()
    assert scrubbed.exit_code == 0, scrubbed.output
    assert (
        "Read 3 case(s). Dropped 3 value(s) shaped like an SSN from 1 case(s)." in scrubbed.output
    )
    after = blobs(engine)
    assert after["clean"] == before["clean"] and after["empty"] is None  # not re-saved
    old = cipher.decrypt(after["old"])
    assert old["bill"] == {
        "hospital_name": "St. Example",
        "account_reference": None,
        "amount_due": "1850.00",
    }
    assert old["household"] == {"size": 2, "annual_income": None, "programs": ["SNAP"]}
    # Everything else in the blob is kept as it was.
    assert old["reads"] == OLD["reads"] and old["candidates"] == OLD["candidates"]
    assert "6789" not in json.dumps(old)
    # Counts only: no value is ever printed.
    for output in (dry.output, scrubbed.output):
        assert "6789" not in output and "St. Example" not in output

    again = run()
    assert "Dropped 0 value(s)" in again.output and blobs(engine)["old"] == after["old"]


def test_verify_fails_while_an_ssn_shaped_value_remains_and_passes_after_the_scrub(
    monkeypatch, tmp_path
):
    engine, _ = setup(monkeypatch, tmp_path)
    before = blobs(engine)
    left = run("--verify")
    assert left.exit_code == 1
    assert "Read 3 case(s): 3 value(s) shaped like an SSN left in 1 case(s)." in left.output
    assert "6789" not in left.output and blobs(engine) == before  # verify writes nothing
    run()
    clean = run("--verify")
    assert clean.exit_code == 0, clean.output
    assert "Read 3 case(s): 0 value(s) shaped like an SSN left in 0 case(s)." in clean.output


def test_a_blob_that_cannot_be_opened_stops_the_scrub_before_anything_is_written(
    monkeypatch, tmp_path
):
    engine, _ = setup(monkeypatch, tmp_path)
    with session_scope(engine) as session:
        # Read after "old" (ids in order): "old" is scrubbed in the session, then rolled back.
        session.add(CaseRow(id="zzz", state="MA", status="new", token_generation=1, sealed="bad"))
    before = blobs(engine)
    for env in ({}, {"WAIVE_VAULT_KEY": new_key()}):  # a corrupt blob; the wrong key
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        result = run()
        assert result.exit_code == 2, result.output
        assert "could not be opened" in result.output and "Nothing was written" in result.output
        # One line, no traceback with case data in it.
        assert "Traceback" not in result.output and "St. Example" not in result.output
        assert blobs(engine) == before


def test_a_case_built_by_the_app_still_opens_after_the_scrub(monkeypatch, tmp_path):
    engine, cipher = setup(monkeypatch, tmp_path)
    with session_scope(engine) as session:
        repo.upsert_hospital(session, HOSPITAL)
        publish_sheet(session, st_example_sheet())
        ctx = CaseContext(session, None, cipher, TokenSigner("x" * 40), date(2026, 10, 1))
        case_id = start_case(ctx, "MA").case_id
        type_bill(ctx, case_id, "229999", {"statement_date": "2026-09-03", "amount_due": "1850"})
        set_household(ctx, case_id, 1, None, ())
        set_income(ctx, case_id, Decimal("22800"))
        record_check_in(ctx, case_id, 14, "no_answer")
        record_outcome(
            ctx, case_id, OutcomeExtract(decision=Decision.APPROVED, discount_percent=100)
        )
        # Saved before the rule: an account number the reader copied from the bill.
        row = get_row(ctx, case_id)
        sealed = load_sealed(ctx, row)
        sealed["bill"]["account_reference"] = "123456789"
        save_sealed(ctx, row, sealed)
    result = run()
    assert "Dropped 4 value(s) shaped like an SSN from 2 case(s)." in result.output
    with session_scope(engine) as session:
        ctx = CaseContext(session, None, cipher, TokenSigner("x" * 40), date(2026, 10, 1))
        shown = view(ctx, case_id)
        assert shown.bill.account_reference is None and shown.bill.amount_due == Decimal("1850")
        assert shown.tier is not None and shown.household_size == 1
        assert load_outcome(ctx, case_id).decision is Decision.APPROVED
        assert "14" in load_sealed(ctx, get_row(ctx, case_id))["check_ins"]
        build_packet(packet_data(shown, repo.published_sheet(session, "229999")[0], ctx.today))
