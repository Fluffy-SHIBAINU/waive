"""Upheld audit findings (task 7.20.5): readings no safe rule catches, kept with their hospitals.

An audit upheld that one field of one sheet reads its policy wrong. `load_findings` reads the
private findings file (data/atlas-audit/_findings.json), `record_findings` keeps each finding with
its hospital as a resolved `audit_finding` review item, the way the owner's rulings are kept (the
server's image carries no data/ folder), and `stored_findings` reads them back for the verifier.
A finding names its quote by `quote_key`, so it stands for as long as the sheet quotes the same
words. Every test builds its own database in memory; the hospitals are made up."""

import hashlib
import json
import logging
from dataclasses import replace

import pytest

from waive.atlas import repo
from waive.atlas.findings import (
    AUDIT_FINDING,
    Finding,
    load_findings,
    quote_key,
    record_findings,
    stored_findings,
)
from waive.atlas.verify import normalize
from waive.db import init_db, make_engine, session_scope

TIERS = "eligibility.discount_tiers"
FREE = "eligibility.free_care_max_fpl"
QUOTE = "Patients with household income at or below 200% of the FPL receive free care."
OTHER_QUOTE = "Patients with household income at or below 250% of the FPL receive free care."
INSURED_ONLY = "the table is for insured patients only; uninsured patients get a 100% adjustment"
OFF_BY_ONE = "the discount row is paired one column off the FPL row"


def entry(**changes: object) -> dict[str, object]:
    """One entry of the findings file."""
    return {
        "ccn": "229999",
        "field": TIERS,
        "quote_sha256": quote_key(QUOTE),
        "reason": INSURED_ONLY,
        "hold": False,
        "audit": "task 7.17.10",
        "upheld_by": "six review rounds",
        **changes,
    }


def finding(quote: str = QUOTE, **changes: object) -> Finding:
    found = Finding(
        quote_sha256=quote_key(quote),
        reason=INSURED_ONLY,
        hold=False,
        audit="task 7.17.10",
        upheld_by="six review rounds",
    )
    return replace(found, **changes)


def write(tmp_path, entries: list[object]):
    path = tmp_path / "_findings.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def make_atlas():
    engine = make_engine("sqlite+pysqlite:///:memory:")
    init_db(engine)
    return engine


# --- the quote a finding stands on -----------------------------------------------------------


def test_the_quote_key_is_the_sha256_of_the_normalized_quote():
    assert quote_key(QUOTE) == hashlib.sha256(normalize(QUOTE).encode("utf-8")).hexdigest()
    # The verifier's own normalisation: typography, line breaks and case are not the words.
    retyped = "Patients with household income at or below 200% of the FPL\nreceive  “free care”."
    assert quote_key(retyped) == quote_key(
        'patients with household income at or below 200% of the fpl receive "free care".'
    )
    # Other words are another quote.
    assert quote_key(OTHER_QUOTE) != quote_key(QUOTE)
    assert finding().matches(QUOTE.upper()) and not finding().matches(OTHER_QUOTE)


# --- the findings file -------------------------------------------------------------------------


def test_a_missing_file_is_no_findings(tmp_path):
    assert load_findings(tmp_path / "nothing-here.json") == {}


def test_entries_are_read_by_ccn_then_field(tmp_path):
    path = write(
        tmp_path,
        [
            entry(),
            entry(field=FREE, quote_sha256=quote_key(OTHER_QUOTE)),
            entry(ccn="229998", reason=OFF_BY_ONE, hold=True, audit="publication audit 2"),
        ],
    )
    assert load_findings(path) == {
        "229999": {TIERS: finding(), FREE: finding(OTHER_QUOTE)},
        "229998": {TIERS: finding(reason=OFF_BY_ONE, hold=True, audit="publication audit 2")},
    }


def test_a_malformed_entry_is_skipped_with_a_warning(tmp_path, caplog):
    malformed = [
        "not an object",
        {key: value for key, value in entry().items() if key != "reason"},
        entry(hold="false"),  # a string, not a boolean
        entry(quote_sha256="abc123"),  # not a SHA-256
        entry(field="eligibility.free_care"),  # no such field on a sheet
        entry(ccn=229999),  # a number would lose a CCN's leading zeros
        entry(upheld_by=""),
    ]
    path = write(tmp_path, [*malformed, entry(ccn="220031")])
    with caplog.at_level(logging.WARNING, logger="waive.atlas.findings"):
        found = load_findings(path)
    assert found == {"220031": {TIERS: finding()}}
    warnings = [record for record in caplog.records if record.name == "waive.atlas.findings"]
    assert len(warnings) == len(malformed)
    assert all(record.levelno == logging.WARNING for record in warnings)


def test_a_damaged_file_is_an_error_not_no_findings(tmp_path):
    # As with the owner's rulings: a file that cannot be read must not quietly mean "none".
    path = tmp_path / "_findings.json"
    path.write_text('[{"ccn": "229999"', encoding="utf-8")
    with pytest.raises(ValueError):
        load_findings(path)
    path.write_text(json.dumps(entry()), encoding="utf-8")  # one entry, not a list of them
    with pytest.raises(ValueError):
        load_findings(path)


# --- the findings kept with the hospitals ----------------------------------------------------


def test_findings_are_recorded_as_resolved_items_and_a_rerun_records_none():
    findings = {
        "229999": {TIERS: finding(), FREE: finding(OTHER_QUOTE, hold=True)},
        "220031": {TIERS: finding()},
    }
    with session_scope(make_atlas()) as session:
        # Neither hospital has a sheet or a registry row: its findings are recorded all the same.
        assert record_findings(session, findings) == 3
        items = repo.review_items_of_kind(session, "229999", AUDIT_FINDING)
        assert [item.status for item in items] == ["resolved", "resolved"]
        assert items[0].detail == {
            "field": TIERS,
            "quote_sha256": quote_key(QUOTE),
            "reason": INSURED_ONLY,
            "hold": False,
            "audit": "task 7.17.10",
            "upheld_by": "six review rounds",
        }
        # A settled finding is not work for the admin queue.
        assert repo.open_review_items(session) == []
        # Rerunning records nothing: each (CCN, field, quote) already has its item.
        assert record_findings(session, findings) == 0
        assert len(repo.review_items_of_kind(session, "229999", AUDIT_FINDING)) == 2
        assert stored_findings(session, "229999") == findings["229999"]
        assert stored_findings(session, "220031") == findings["220031"]


def test_a_finding_on_another_quote_is_a_new_item_and_the_newest_per_field_wins():
    older = finding()
    newer = finding(OTHER_QUOTE, reason=OFF_BY_ONE, hold=True)
    with session_scope(make_atlas()) as session:
        assert stored_findings(session, "229999") == {}
        assert record_findings(session, {"229999": {TIERS: older}}) == 1
        assert stored_findings(session, "229999") == {TIERS: older}
        # The sheet was rebuilt on other words, and an audit upheld a finding on those too.
        assert record_findings(session, {"229999": {TIERS: newer, FREE: older}}) == 2
        assert stored_findings(session, "229999") == {TIERS: newer, FREE: older}
        # Reading the older file again re-asserts it: it differs from the newest, so it is newest.
        assert record_findings(session, {"229999": {TIERS: older}}) == 1
        assert stored_findings(session, "229999") == {TIERS: older, FREE: older}
        assert record_findings(session, {"229999": {TIERS: older}}) == 0
        assert len(repo.review_items_of_kind(session, "229999", AUDIT_FINDING)) == 4


def test_a_finding_that_now_holds_on_the_same_quote_is_recorded_and_wins():
    with session_scope(make_atlas()) as session:
        assert record_findings(session, {"229999": {TIERS: finding()}}) == 1
        # The audit revised its finding on the same words: it now holds the sheet.
        assert record_findings(session, {"229999": {TIERS: finding(hold=True)}}) == 1
        assert stored_findings(session, "229999") == {TIERS: finding(hold=True)}
        assert record_findings(session, {"229999": {TIERS: finding(hold=True)}}) == 0
        items = repo.review_items_of_kind(session, "229999", AUDIT_FINDING)
        assert [item.detail["hold"] for item in items] == [False, True]


def test_a_finding_reworded_on_the_same_quote_is_recorded_and_wins():
    with session_scope(make_atlas()) as session:
        assert record_findings(session, {"229999": {TIERS: finding()}}) == 1
        assert record_findings(session, {"229999": {TIERS: finding(reason=OFF_BY_ONE)}}) == 1
        assert stored_findings(session, "229999")[TIERS].reason == OFF_BY_ONE
        assert record_findings(session, {"229999": {TIERS: finding(reason=OFF_BY_ONE)}}) == 0
        assert len(repo.review_items_of_kind(session, "229999", AUDIT_FINDING)) == 2


def test_a_stored_finding_is_its_hospitals_whatever_the_status_of_its_item():
    with session_scope(make_atlas()) as session:
        record_findings(session, {"229999": {TIERS: finding()}})
        [item] = repo.review_items_of_kind(session, "229999", AUDIT_FINDING)
        for status in ("resolved", "open", "dismissed"):
            repo.set_review_status(session, item.id, status)
            assert stored_findings(session, "229999") == {TIERS: finding()}
        # Another hospital has none, and an item of another kind is no finding.
        repo.add_review_item(session, "220031", "owner_ruling", {"field": TIERS})
        assert stored_findings(session, "220031") == {}
        # An item edited by hand into something that is not a finding is passed over.
        repo.add_review_item(session, "229999", AUDIT_FINDING, {"field": FREE, "hold": "yes"})
        assert stored_findings(session, "229999") == {TIERS: finding()}
