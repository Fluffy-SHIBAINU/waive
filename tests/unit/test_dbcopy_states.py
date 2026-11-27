"""`copy_states` makes another database's atlas rows for the hospitals of chosen states equal this
one's, and never writes the nine states the live site scouts itself (CA, FL, IL, MA, NJ, NY, OH,
PA, TX), the live site's own review items, or a website the target confirmed. The source plays
this Mac's atlas, the target the live PostgreSQL. Every name, document and amount here is
fictional."""

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import create_engine, event, insert, inspect
from sqlalchemy.exc import OperationalError
from typer.testing import CliRunner

from waive import cli, dbcopy
from waive.atlas.eve_import import stored_ruling
from waive.atlas.states import US_STATES
from waive.cli import app
from waive.db import (
    AtlasHoldRow,
    ContributionRow,
    HospitalRow,
    ReportedEvidenceRow,
    ReviewItemRow,
    SheetRow,
    SourceDocRow,
    UsageEventRow,
    hospital_sources,
    make_engine,
    session_scope,
)
from waive.dbcopy import (
    COPIED_TABLES,
    EVE_STATES,
    EXCLUDED_TABLES,
    KEPT_DECISION,
    LIVE_REVIEW_KINDS,
    SCOUTED_STATES,
    STATE_LEFT_ALONE,
    STATE_TABLES,
    DocumentConflict,
    RowDiff,
    SchemaMismatch,
    SourceRefused,
    StateCopyReport,
    StateGuardError,
    StatesRefused,
    TargetChanged,
    TargetOnlyItem,
    TargetOnlyItems,
    TargetOnlySheet,
    TargetOnlySheets,
    WebsiteChange,
    copy_states,
    resolve_states,
)
from waive.ledger.tables import HospitalIdRow

from tests.unit.test_dbcopy import CASE_HASH, database, seed_personal

NINE = "CA, FL, IL, MA, NJ, NY, OH, PA, TX"
AK, AK_NEW, AK_CONFIRMED, AK_BLANK = "020001", "020002", "020003", "020004"
AK_TARGET_ONLY, WY, CA = "020099", "530001", "050001"
CLOUD_URL = "postgresql+psycopg://copier:S3cret-pw@db.example.net:5432/waive?sslmode=require"
MAC_DAY = datetime(2026, 10, 23, 19, 0, 0, tzinfo=UTC)
VM_DAY = datetime(2026, 10, 16, 19, 35, 0, tzinfo=UTC)
VM_STAMP = "2026-10-16T19:35:00+00:00"


def hospital(ccn, state, name, website=None, confidence=None, updated_at=VM_DAY):
    return HospitalRow(
        ccn=ccn,
        name=name,
        address="1 EXAMPLE WAY",
        city="EXAMPLE CITY",
        state=state,
        zip="00000",
        phone="555-555-0100",
        hospital_type="Acute Care Hospitals",
        ownership="Voluntary non-profit - Private",
        website_domain=website,
        domain_confidence=confidence,
        updated_at=updated_at,
    )


def document(doc_id, sha_letter, text):
    return SourceDocRow(
        id=doc_id,
        kind="hospital_web",
        url=f"https://example.org/{doc_id}.pdf",
        title="Financial assistance policy",
        fetched_on=date(2026, 10, 20),
        sha256=sha_letter * 64,
        text=text,
    )


def sheet(sheet_id, ccn, version, status, fpl, created_at):
    return SheetRow(
        id=sheet_id,
        ccn=ccn,
        version=version,
        status=status,
        body={"hospital": {"ccn": ccn}, "free_up_to_fpl": fpl},
        diff=None,
        created_at=created_at,
    )


def item(item_id, ccn, kind, created_at, status="open"):
    return ReviewItemRow(
        id=item_id,
        ccn=ccn,
        kind=kind,
        detail={"note": f"{kind} for {ccn}"},
        status=status,
        created_at=created_at,
    )


def link(engine, pairs):
    with session_scope(engine) as session:
        session.execute(
            insert(hospital_sources), [{"ccn": ccn, "source_id": doc} for ccn, doc in pairs]
        )


def seed_mac(engine):
    """This Mac: Eve sheets in AK and WY, and a stale copy of a CA hospital."""
    with session_scope(engine) as session:
        session.add_all(
            [
                hospital(
                    AK, "AK", "FICTIONAL ALASKA MEDICAL CENTER", "ak-example.org", 0.9, MAC_DAY
                ),
                hospital(AK_NEW, "AK", "FICTIONAL KODIAK HOSPITAL", "kodiak-example.org", 1.0),
                hospital(AK_CONFIRMED, "AK", "FICTIONAL JUNEAU HOSPITAL", "mac-guess.org", 0.6),
                hospital(AK_BLANK, "AK", "FICTIONAL SITKA HOSPITAL"),
                hospital(WY, "WY", "FICTIONAL WYOMING HOSPITAL", "wy-example.org", 0.8),
                hospital(CA, "CA", "FICTIONAL CALIFORNIA HOSPITAL", "ca-stale.org", 0.6),
                document("fap-ak", "a", "Free care up to 200% of the poverty level."),
                document("fap-shared", "s", "The shared system policy."),
                document("fap-wy", "w", "Free care up to 150% of the poverty level."),
                document("fap-ca", "c", "Free care up to 400% of the poverty level."),
            ]
        )
    link(
        engine,
        [
            (AK, "fap-ak"),
            (AK, "fap-shared"),
            (AK_NEW, "fap-ak"),
            (WY, "fap-wy"),
            (CA, "fap-ca"),
            (CA, "fap-shared"),
        ],
    )
    with session_scope(engine) as session:
        session.add_all(
            [
                sheet(1, AK, 1, "draft", 200, VM_DAY),
                sheet(2, AK, 2, "published", 250, MAC_DAY),
                sheet(3, AK_NEW, 1, "published", 300, MAC_DAY),
                sheet(4, WY, 1, "draft", 150, MAC_DAY),
                sheet(5, CA, 1, "published", 400, VM_DAY),
                item(1, AK, "place_unconfirmed", VM_DAY),
                item(2, AK, "domain", VM_DAY, status="resolved"),
                item(3, AK, "eve-import", MAC_DAY),
                item(4, AK, "priority_recheck", MAC_DAY),  # a local test of the learning loop
                item(5, AK_NEW, "eve-import", MAC_DAY),
                item(6, WY, "eve-skip", MAC_DAY),
                item(7, CA, "domain", VM_DAY),
                item(8, None, "scout_request", VM_DAY),
                ReportedEvidenceRow(
                    id=1,
                    ccn=AK,
                    field_path="apply.documents_required",
                    value="photo_id",
                    case_hash=CASE_HASH,
                    created_on=date(2026, 10, 3),
                ),
            ]
        )


def seed_vm(engine):
    """The live database: the master for CA, the 2026-10-16 copy of AK, and its own users'."""
    with session_scope(engine) as session:
        session.add_all(
            [
                hospital(AK, "AK", "FICTIONAL ALASKA MEDICAL CTR (CMS SPELLING)"),
                hospital(AK_TARGET_ONLY, "AK", "FICTIONAL NOME HOSPITAL"),
                hospital(AK_CONFIRMED, "AK", "FICTIONAL JUNEAU HOSPITAL", "confirmed.org", 1.0),
                hospital(AK_BLANK, "AK", "FICTIONAL SITKA HOSPITAL", "vm-found.org", 0.8),
                hospital(WY, "WY", "FICTIONAL WYOMING HOSPITAL", "wy-example.org", 0.8),
                hospital(CA, "CA", "FICTIONAL CALIFORNIA HOSPITAL", "ca-vm.org", 1.0),
                document("fap-shared", "s", "The shared system policy, as the VM stored it."),
                document("fap-ca", "c", "Free care up to 400% of the poverty level."),
                document("fap-old", "o", "An old Alaska document."),
            ]
        )
    link(
        engine,
        [
            (AK, "fap-old"),
            (AK, "fap-shared"),
            (AK_TARGET_ONLY, "fap-old"),
            (CA, "fap-ca"),
            (CA, "fap-shared"),
        ],
    )
    with session_scope(engine) as session:
        session.add_all(
            [
                sheet(1, CA, 1, "published", 400, VM_DAY),
                sheet(2, CA, 2, "held", 400, VM_DAY),
                sheet(3, CA, 3, "published", 300, VM_DAY),
                sheet(4, AK, 1, "draft", 200, VM_DAY),  # the same as the Mac's version 1
                sheet(5, AK_TARGET_ONLY, 1, "held", 100, VM_DAY),
                item(1, CA, "domain_unconfirmed", VM_DAY),
                item(2, AK, "place_unconfirmed", VM_DAY),  # the same as the Mac's
                item(3, None, "scout_request", VM_DAY),
                item(4, AK_TARGET_ONLY, "domain", VM_DAY),
                item(5, AK, "rescout_request", VM_DAY),  # a reader's outcome on the live site
                item(6, AK, "domain", VM_DAY, status="resolved"),  # the same as the Mac's
                ContributionRow(
                    id=1,
                    ccn=AK,
                    case_hash=CASE_HASH,
                    photo_class="fap",
                    sha256="d" * 64,
                    text="Patients with income up to 200% of the poverty level receive free care.",
                    reject_reasons=[],
                    status="open",
                    created_on=date(2026, 10, 20),
                ),
                ReportedEvidenceRow(
                    id=1,
                    ccn=AK,
                    field_path="accountability.slip",
                    value="denied_despite_policy",
                    case_hash=CASE_HASH,
                    created_on=date(2026, 10, 21),
                ),
                HospitalIdRow(ccn=AK, ein="000000001", match_method="cbi"),
                HospitalIdRow(ccn=CA, ein="000000002", match_method="cbi"),
                UsageEventRow(
                    provider="tavily", units="1", usd="0", purpose="search", ts="2026-10-20"
                ),
            ]
        )
    seed_personal(engine, "case-on-the-vm")


@pytest.fixture
def mac(tmp_path):
    engine = database(tmp_path, "mac.db")
    seed_mac(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def vm(tmp_path):
    engine = database(tmp_path, "vm.db")
    seed_vm(engine)
    yield engine
    engine.dispose()


def raw(engine, sql, params=()):
    """Rows exactly as SQLite stores them, read past SQLAlchemy."""
    with closing(sqlite3.connect(engine.url.database)) as connection:
        return connection.execute(sql, params).fetchall()


def write_raw(engine, sql, params=()):
    """A write by another process: its own connection, committed at once."""
    with closing(sqlite3.connect(engine.url.database)) as connection:
        connection.execute(sql, params)
        connection.commit()


def snapshot(engine):
    """Every table, every row, rowids included."""
    names = raw(engine, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    return {name: raw(engine, f'SELECT rowid, * FROM "{name}" ORDER BY rowid') for (name,) in names}


def ccn_tables(engine):
    names = [name for name in snapshot(engine) if name not in {"source_docs", "usage_events"}]
    return [
        name for name in names if "ccn" in {c["name"] for c in inspect(engine).get_columns(name)}
    ]


def rows_of(engine, ccns):
    """The rows of these hospitals in every table that has a `ccn`, and the documents they link."""
    marks = ", ".join("?" for _ in ccns)
    found = {
        name: raw(
            engine, f'SELECT rowid, * FROM "{name}" WHERE ccn IN ({marks}) ORDER BY rowid', ccns
        )
        for name in ccn_tables(engine)
    }
    found["source_docs"] = raw(
        engine,
        "SELECT rowid, * FROM source_docs WHERE id IN (SELECT source_id FROM hospital_sources "
        f"WHERE ccn IN ({marks})) ORDER BY rowid",
        ccns,
    )
    return found


def without_id(engine, name, ccn, skip_kinds=()):
    """A hospital's rows in `name` as values, its own integer ids left out."""
    with closing(sqlite3.connect(engine.url.database)) as connection:
        cursor = connection.execute(f'SELECT * FROM "{name}" WHERE ccn = ?', (ccn,))
        columns = [column[0] for column in cursor.description]
        found = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    return sorted(
        tuple(value for column, value in row.items() if column != "id")
        for row in found
        if row.get("kind") not in skip_kinds
    )


def website(engine, ccn):
    query = "SELECT website_domain, domain_confidence FROM hospitals WHERE ccn = ?"
    [found] = raw(engine, query, (ccn,))
    return found


# --- which states and which tables ---------------------------------------------------------------


def test_the_scouted_states_and_the_eve_states_split_the_country():
    assert SCOUTED_STATES == {"CA", "NY", "TX", "FL", "PA", "IL", "OH", "MA", "NJ"}
    assert len(EVE_STATES) == 42 and list(EVE_STATES) == sorted(EVE_STATES)
    assert not SCOUTED_STATES & set(EVE_STATES)
    assert SCOUTED_STATES | set(EVE_STATES) == set(US_STATES)


def test_the_tables_it_writes_and_the_ones_it_leaves_alone():
    assert STATE_TABLES == (
        "hospitals",
        "source_docs",
        "hospital_sources",
        "sheets",
        "review_items",
    )
    # A table added to COPIED_TABLES lands here until someone decides how a state copy treats it.
    assert STATE_LEFT_ALONE == {
        "atlas_holds",  # a hospital on hold there is skipped instead
        "contributions",
        "reported_evidence",
        "hospital_ids",
        "ledger_cost_reports",
        "ledger_schedule_h",
        "ledger_exposure",
        "ledger_metrics",
    }
    assert set(STATE_TABLES) | STATE_LEFT_ALONE == COPIED_TABLES
    assert not set(STATE_TABLES) & EXCLUDED_TABLES


def test_the_live_sites_own_review_kinds_are_the_ones_its_readers_file():
    # learning/triage.py, learning/evidence.py, learning/scoreboard.py, cases/service.py
    assert LIVE_REVIEW_KINDS == {
        "rescout_request",
        "accountability_flag",
        "priority_recheck",
        "scout_request",
    }


@pytest.mark.parametrize("scouted", sorted(SCOUTED_STATES))
def test_each_scouted_state_is_refused_and_the_nine_are_named(mac, vm, scouted):
    before = snapshot(vm)
    with pytest.raises(StatesRefused, match=NINE) as refused:
        copy_states(mac, vm, ["AK", scouted.lower()])
    assert scouted in str(refused.value)
    with pytest.raises(StatesRefused, match=NINE):
        copy_states(mac, vm, [scouted], dry_run=True)
    assert snapshot(vm) == before


@pytest.mark.parametrize("codes", [[], [""], [" ", "\t"]])
def test_no_states_is_refused(mac, vm, codes):
    before = snapshot(vm)
    with pytest.raises(StatesRefused, match="no states"):
        copy_states(mac, vm, codes)
    assert snapshot(vm) == before


@pytest.mark.parametrize(
    ("codes", "named"), [(["ZZ"], "ZZ"), (["AK", "PR"], "PR"), (["Alaska"], "ALASKA")]
)
def test_unknown_state_codes_are_refused(mac, vm, codes, named):
    before = snapshot(vm)
    with pytest.raises(StatesRefused, match=f"unknown state code.*{named}"):
        copy_states(mac, vm, codes)
    assert snapshot(vm) == before


def test_state_codes_are_read_in_any_case_and_once():
    assert resolve_states([" wy", "ak", "AK", ""]) == ("AK", "WY")


def test_a_source_that_is_not_sqlite_is_refused_before_anything_connects(vm):
    elsewhere = create_engine("postgresql+psycopg://copier:pw@db.invalid:5432/waive")
    before = snapshot(vm)
    for options in ({}, {"dry_run": True}, {"rehearse": True}):
        with pytest.raises(SourceRefused, match="SQLite"):
            copy_states(elsewhere, vm, ["AK"], **options)
    assert snapshot(vm) == before


def test_a_dry_run_and_a_rehearsal_are_one_or_the_other(mac, vm):
    with pytest.raises(ValueError, match="dry run or a rehearsal"):
        copy_states(mac, vm, ["AK"], dry_run=True, rehearse=True)


# --- the target's schema -----------------------------------------------------------------------


def test_a_target_missing_a_table_or_column_is_refused_and_not_upgraded(mac, vm):
    write_raw(vm, "ALTER TABLE hospitals DROP COLUMN system")
    write_raw(vm, "DROP TABLE review_items")
    before = snapshot(vm)
    for options in ({}, {"dry_run": True}, {"rehearse": True}):
        with pytest.raises(SchemaMismatch, match="deploy the image first") as refused:
            copy_states(mac, vm, ["AK"], **options)
        assert "hospitals.system" in str(refused.value) and "review_items" in str(refused.value)
    assert snapshot(vm) == before  # no table created, no column added


def test_an_empty_target_is_refused_too(mac, tmp_path):
    fresh = make_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    with pytest.raises(SchemaMismatch, match="deploy the image first"):
        copy_states(mac, fresh, ["AK"], dry_run=True)
    assert inspect(fresh).get_table_names() == []
    fresh.dispose()


def test_columns_the_target_has_and_this_code_does_not_are_reported(mac, vm):
    write_raw(vm, "ALTER TABLE sheets ADD COLUMN reviewer TEXT")
    report = copy_states(mac, vm, ["AK"])
    assert report.target_extra_columns == ("sheets.reviewer",)


# --- what it writes ----------------------------------------------------------------------------


def test_a_scouted_states_rows_stay_byte_for_byte_as_they_were(mac, vm):
    before = rows_of(vm, [CA])
    assert before["sheets"] and before["review_items"] and before["source_docs"]
    copy_states(mac, vm, EVE_STATES)
    assert rows_of(vm, [CA]) == before


def test_rows_are_diffed_and_only_the_differences_written(mac, vm):
    target_only = rows_of(vm, [AK_TARGET_ONLY])
    wyoming = rows_of(vm, [WY])
    kept_sheet = raw(vm, "SELECT rowid, * FROM sheets WHERE ccn = ? AND version = 1", (AK,))
    kept_item = raw(vm, "SELECT rowid, * FROM review_items WHERE kind = 'place_unconfirmed'")
    report = copy_states(mac, vm, ["AK"])

    live = tuple(LIVE_REVIEW_KINDS)
    for ccn in (AK, AK_NEW):
        for name in ("sheets", "hospital_sources"):
            assert without_id(vm, name, ccn) == without_id(mac, name, ccn), (name, ccn)
        assert without_id(vm, "review_items", ccn, live) == without_id(
            mac, "review_items", ccn, live
        )
    # Identical rows are left where they are, ids and all.
    assert raw(vm, "SELECT rowid, * FROM sheets WHERE ccn = ? AND version = 1", (AK,)) == kept_sheet
    assert (
        raw(vm, "SELECT rowid, * FROM review_items WHERE kind = 'place_unconfirmed'") == kept_item
    )
    statuses = raw(vm, "SELECT kind, status FROM review_items WHERE ccn = ? ORDER BY kind", (AK,))
    assert statuses == [
        ("domain", "resolved"),
        ("eve-import", "open"),
        ("place_unconfirmed", "open"),
        ("rescout_request", "open"),  # the live site's own, kept
    ]  # and the Mac's priority_recheck stays home
    assert rows_of(vm, [AK_TARGET_ONLY]) == target_only  # in AK but not on the Mac: left alone
    assert rows_of(vm, [WY]) == wyoming  # not chosen

    assert report.diff == {
        "hospital_sources": {AK: RowDiff(1, 1, 1), AK_NEW: RowDiff(0, 1, 0)},
        "sheets": {AK: RowDiff(1, 1, 0), AK_NEW: RowDiff(0, 1, 0)},
        "review_items": {AK: RowDiff(2, 1, 0, kept=1), AK_NEW: RowDiff(0, 1, 0)},
    }
    assert report.inserted == {
        "hospital_sources": {"AK": 2},
        "sheets": {"AK": 2},
        "review_items": {"AK": 2},
    }
    assert report.deleted == {
        "hospital_sources": {"AK": 1},
        "sheets": {"AK": 0},
        "review_items": {"AK": 0},
    }
    assert report.source_live_items == 1
    assert report.target_only_items == (
        TargetOnlyItem(AK, "rescout_request", "open", VM_STAMP, kept="the live site's own"),
    )
    assert report.ccns == {"AK": (AK, AK_NEW)}
    assert report.target_only_hospitals == 1 and report.states == ("AK",)
    assert report.mode == "copy"


def test_review_items_keep_the_sources_order_so_the_newest_ruling_still_wins(mac, vm):
    def ruling(item_id, which, created_at, status="open"):
        return ReviewItemRow(
            id=item_id,
            ccn=AK,
            kind="owner_ruling",
            detail={"ruling": which},
            status=status,
            created_at=created_at,
        )

    with session_scope(mac) as session:
        session.add_all([ruling(9, "old", VM_DAY), ruling(10, "new", MAC_DAY)])
    with session_scope(vm) as session:  # the old one resolved there, the new one the same
        session.add_all([ruling(7, "old", VM_DAY, "resolved"), ruling(8, "new", MAC_DAY)])
    report = copy_states(mac, vm, ["AK"], allow_target_only_items=True)
    with session_scope(vm) as session:
        assert stored_ruling(session, AK) == {"ruling": "new"}  # the newest by id, as in the source
    rulings = "SELECT detail, status FROM review_items WHERE kind = 'owner_ruling' ORDER BY id"
    assert raw(vm, rulings) == raw(mac, rulings)
    # The new ruling was alike on both sides, but follows an item that changed: it is written
    # again after it, in the source's order.
    assert report.diff["review_items"][AK] == RowDiff(2, 2, 1, kept=1, rewritten=1)


def test_a_second_copy_changes_nothing(mac, vm):
    copy_states(mac, vm, EVE_STATES)
    after = snapshot(vm)
    again = copy_states(mac, vm, EVE_STATES)
    assert snapshot(vm) == after
    assert again.ccns == {} and again.touched == 0
    for per_ccn in again.diff.values():
        assert all(diff.source_only == diff.target_only == 0 for diff in per_ccn.values())


def test_live_site_items_are_never_deleted_or_copied(mac, vm):
    report = copy_states(mac, vm, EVE_STATES)
    live = "SELECT ccn, kind FROM review_items WHERE kind IN ('rescout_request', "
    live += "'priority_recheck', 'scout_request') ORDER BY ccn, kind"
    assert raw(vm, live) == [(None, "scout_request"), (AK, "rescout_request")]
    assert report.source_live_items == 1  # the Mac's priority_recheck for AK


def test_websites_change_but_never_lose_a_confirmed_or_known_value(mac, vm):
    report = copy_states(mac, vm, ["AK", "WY"])
    assert website(vm, AK) == ("ak-example.org", 0.9)
    assert website(vm, AK_CONFIRMED) == ("confirmed.org", 1.0)  # an admin confirmed it there
    assert website(vm, AK_BLANK) == ("vm-found.org", 0.8)  # the Mac has none: never NULL over it
    assert report.website_changes == (WebsiteChange(AK, None, None, "ak-example.org", 0.9),)
    assert report.websites_kept == (
        WebsiteChange(
            AK_CONFIRMED, "confirmed.org", 1.0, "mac-guess.org", 0.6, "confirmed on the target"
        ),
        WebsiteChange(AK_BLANK, "vm-found.org", 0.8, None, None, "the source has no value"),
    )
    with session_scope(vm) as session:
        alaska = session.get(HospitalRow, AK)
        assert alaska.updated_at.replace(tzinfo=UTC) == MAC_DAY
        assert alaska.name == "FICTIONAL ALASKA MEDICAL CTR (CMS SPELLING)"  # the registry's own
        assert session.get(HospitalRow, AK_TARGET_ONLY) is not None  # hospitals are never deleted
    assert raw(vm, "SELECT * FROM hospitals WHERE ccn = ?", (AK_NEW,)) == raw(
        mac, "SELECT * FROM hospitals WHERE ccn = ?", (AK_NEW,)
    )
    assert report.hospitals_added == (AK_NEW,)
    assert report.hospitals_updated == {"AK": 1, "WY": 0}  # Wyoming's website was the same
    assert report.hospitals_inserted == {"AK": 1, "WY": 0}
    assert report.ccns == {"AK": (AK, AK_NEW), "WY": (WY,)}  # kept websites touch nothing
    assert report.hospitals_skipped == (AK_CONFIRMED,)  # another domain confirmed there


def test_a_confirmed_website_is_never_lowered_even_on_the_same_domain(mac, vm):
    confirm = "UPDATE hospitals SET website_domain = 'ak-example.org', domain_confidence = 1.0 "
    write_raw(vm, confirm + "WHERE ccn = ?", (AK,))
    report = copy_states(mac, vm, ["AK"])
    assert website(vm, AK) == ("ak-example.org", 1.0)
    kept = WebsiteChange(
        AK, "ak-example.org", 1.0, "ak-example.org", 0.9, "confirmed on the target"
    )
    assert kept in report.websites_kept and not report.website_changes


def test_documents_are_added_once_and_ones_the_target_has_are_kept(mac, vm):
    report = copy_states(mac, vm, ["AK", "WY"])
    assert (report.documents_added, report.documents_present) == (2, 1)
    for doc in ("fap-ak", "fap-wy"):  # fap-ak is linked twice and arrives once
        assert raw(vm, "SELECT * FROM source_docs WHERE id = ?", (doc,)) == raw(
            mac, "SELECT * FROM source_docs WHERE id = ?", (doc,)
        )
    [(text,)] = raw(vm, "SELECT text FROM source_docs WHERE id = 'fap-shared'")
    assert text == "The shared system policy, as the VM stored it."
    assert raw(vm, "SELECT id FROM source_docs WHERE id = 'fap-old'") == [("fap-old",)]


def test_a_document_the_target_holds_with_another_hash_stops_the_copy(mac, vm):
    with session_scope(vm) as session:
        session.add(document("fap-ak", "z", "Another document under the same id."))
    before = snapshot(vm)
    for options in ({}, {"dry_run": True}, {"rehearse": True}):
        with pytest.raises(DocumentConflict, match="fap-ak"):
            copy_states(mac, vm, ["AK"], **options)
    assert snapshot(vm) == before


def decision(item_id, ccn, kind, detail, status="open"):
    return ReviewItemRow(
        id=item_id, ccn=ccn, kind=kind, detail=detail, status=status, created_at=VM_DAY
    )


def test_review_items_only_the_target_holds_stop_the_copy_unless_allowed(mac, vm):
    with session_scope(vm) as session:
        session.add_all(
            [
                item(9, AK, "recheck", VM_DAY),  # a rebuild in the VM's console
                # The admin's website decisions: kept even when deleting is allowed.
                decision(10, AK, "website_confirmed", {"domain": "x", "previous_confidence": 0.6}),
                decision(11, AK, "domain", {"found": None, "cleared": "old-site.org"}),
            ]
        )
    before = snapshot(vm)
    for options in ({}, {"rehearse": True}):
        with pytest.raises(TargetOnlyItems, match=f"{AK} recheck"):
            copy_states(mac, vm, ["AK"], **options)
    dry = copy_states(mac, vm, ["AK"], dry_run=True)  # lists them, refuses nothing
    assert snapshot(vm) == before
    assert dry.refuses and not dry.target_only_sheets
    assert dry.target_only_items == (
        TargetOnlyItem(AK, "rescout_request", "open", VM_STAMP, kept="the live site's own"),
        TargetOnlyItem(AK, "recheck", "open", VM_STAMP),
        TargetOnlyItem(AK, "website_confirmed", "open", VM_STAMP, kept=KEPT_DECISION),
        TargetOnlyItem(AK, "domain", "open", VM_STAMP, kept=KEPT_DECISION),
    )

    report = copy_states(mac, vm, ["AK"], allow_target_only_items=True)
    assert not report.refuses
    kinds = raw(vm, "SELECT id, kind FROM review_items WHERE ccn = ? AND id > 8 ORDER BY id", (AK,))
    assert kinds[:2] == [(10, "website_confirmed"), (11, "domain")]  # the recheck went
    assert "recheck" not in {kind for _, kind in kinds}
    assert report.diff["review_items"][AK] == RowDiff(2, 1, 1, kept=3)


def test_a_website_the_admin_rejected_there_is_kept_and_its_hospital_left_alone(mac, vm):
    rejected = "020007"
    with session_scope(mac) as session:  # the Mac still has the site the admin rejected
        session.add(hospital(rejected, "AK", "FICTIONAL BETHEL HOSPITAL", "wrong-site.org", 0.9))
        session.flush()
        session.add_all(
            [
                sheet(9, rejected, 1, "published", 300, MAC_DAY),
                item(9, rejected, "eve-import", MAC_DAY),
            ]
        )
    link(mac, [(rejected, "fap-ak")])
    with session_scope(vm) as session:  # reject_domain: blanked, held, a `domain` item filed
        session.add(hospital(rejected, "AK", "FICTIONAL BETHEL HOSPITAL"))
        session.flush()
        cleared = {"found": None, "cleared": "wrong-site.org", "reason": "not its site"}
        session.add_all(
            [sheet(9, rejected, 1, "held", 300, VM_DAY), decision(9, rejected, "domain", cleared)]
        )
    before = rows_of(vm, [rejected])
    report = copy_states(mac, vm, ["AK"])  # refuses nothing: the hospital is not written at all
    assert rows_of(vm, [rejected]) == before
    assert website(vm, rejected) == (None, None)
    assert (
        WebsiteChange(
            rejected, None, None, "wrong-site.org", 0.9, "the admin rejected wrong-site.org"
        )
        in report.websites_kept
    )
    assert report.hospitals_skipped == (AK_CONFIRMED, rejected)
    assert all(rejected not in per_ccn for per_ccn in report.diff.values())
    assert rejected not in report.newly_public


def test_a_hospital_whose_admin_confirmed_another_website_there_is_left_alone(mac, vm):
    with session_scope(mac) as session:  # built here from mac-guess.org
        session.add(sheet(9, AK_CONFIRMED, 1, "published", 300, MAC_DAY))
    with session_scope(vm) as session:  # built there from confirmed.org
        session.add(sheet(9, AK_CONFIRMED, 1, "published", 200, VM_DAY))
    before = rows_of(vm, [AK_CONFIRMED])
    report = copy_states(mac, vm, ["AK"])  # its VM-only sheet refuses nothing: it is skipped
    assert rows_of(vm, [AK_CONFIRMED]) == before
    assert AK_CONFIRMED in report.hospitals_skipped and not report.target_only_sheets


def test_sheets_only_the_target_holds_stop_the_copy_unless_allowed(mac, vm):
    with session_scope(vm) as session:
        session.add_all(
            [
                sheet(6, AK, 2, "published", 999, VM_DAY),  # built on the VM, not the Mac's v2
                sheet(7, AK, 3, "held", 999, VM_DAY),  # newer than anything on the Mac
            ]
        )
    expected = (
        TargetOnlySheet(AK, 2, "published", VM_STAMP),
        TargetOnlySheet(AK, 3, "held", VM_STAMP),
    )
    before = snapshot(vm)
    for options in ({}, {"rehearse": True}):
        with pytest.raises(TargetOnlySheets, match=f"{AK} v2, {AK} v3"):
            copy_states(mac, vm, ["AK"], **options)
    dry = copy_states(mac, vm, ["AK"], dry_run=True)  # lists them, refuses nothing
    assert dry.target_only_sheets == expected and dry.refuses
    assert snapshot(vm) == before

    report = copy_states(mac, vm, ["AK"], allow_target_only_sheets=True)
    assert report.target_only_sheets == expected and not report.refuses
    assert without_id(vm, "sheets", AK) == without_id(mac, "sheets", AK)
    assert report.diff["sheets"][AK] == RowDiff(1, 1, 2)


def test_the_public_sheets_that_change_are_counted(mac, vm):
    with session_scope(vm) as session:
        session.add(sheet(6, WY, 1, "published", 150, VM_DAY))  # public on the VM, a draft here
    report = copy_states(mac, vm, ["AK", "WY"], dry_run=True, allow_target_only_sheets=True)
    assert report.newly_public == (AK, AK_NEW)  # the Mac's newest AK and Kodiak are published
    assert report.no_longer_public == (WY,)


def test_a_dry_run_counts_what_would_change_and_writes_nothing(mac, vm):
    before = snapshot(vm)
    dry = copy_states(mac, vm, EVE_STATES, dry_run=True)
    assert snapshot(vm) == before
    assert dry.mode == "dry run"
    real = copy_states(mac, vm, EVE_STATES)
    assert StateCopyReport(**{**vars(dry), "mode": "copy"}) == real
    assert real.inserted["sheets"]["WY"] == 1 and real.deleted["sheets"]["CO"] == 0


def test_a_rehearsal_writes_everything_then_rolls_it_back(mac, vm):
    before = snapshot(vm)
    rehearsal = copy_states(mac, vm, EVE_STATES, rehearse=True)
    assert snapshot(vm) == before
    assert rehearsal.mode == "rehearsal"
    real = copy_states(mac, vm, EVE_STATES)
    assert StateCopyReport(**{**vars(rehearsal), "mode": "copy"}) == real


def test_the_target_gives_new_ids_after_moving_its_sequences(mac, vm, monkeypatch):
    inserted, moved = [], []

    @event.listens_for(vm, "before_execute")
    def watch(connection, clause, multiparams, params, execution_options):
        if getattr(clause, "is_insert", False):
            inserted.append(clause.table.name)

    def sequences(connection, tables, forward_only=False):
        moved.append(([table.name for table in tables], forward_only, list(inserted)))
        return []

    monkeypatch.setattr(dbcopy, "reset_sequences", sequences)
    ca_before = raw(vm, "SELECT * FROM sheets WHERE ccn = ? ORDER BY id", (CA,))
    assert [row[0] for row in ca_before] == [1, 2, 3]  # the Mac's AK sheets are ids 1, 2 and 3 too
    copy_states(mac, vm, ["AK"])
    [(tables, forward_only, before_it)] = moved
    assert tables == ["sheets", "review_items"] and forward_only
    assert not {"sheets", "review_items"} & set(before_it)  # moved before their inserts
    assert raw(vm, "SELECT * FROM sheets WHERE ccn = ? ORDER BY id", (CA,)) == ca_before
    alaska = raw(vm, "SELECT id FROM sheets WHERE ccn IN (?, ?) ORDER BY id", (AK, AK_NEW))
    assert [row[0] for row in alaska][0] == 4 and not {row[0] for row in alaska} & {1, 2, 3}
    for name in ("sheets", "review_items"):
        ids = [row[0] for row in raw(vm, f"SELECT id FROM {name}")]
        assert len(ids) == len(set(ids)), name
    pairs = raw(vm, "SELECT ccn, version FROM sheets")
    assert len(pairs) == len(set(pairs))


def test_learning_ledger_spend_and_personal_tables_are_untouched(mac, vm):
    kept = sorted(STATE_LEFT_ALONE | EXCLUDED_TABLES | {"usage_events"})
    before = {name: snapshot(vm)[name] for name in kept}
    assert before["contributions"] and before["reported_evidence"] and before["hospital_ids"]
    assert before["cases"] and before["usage_events"]
    copy_states(mac, vm, EVE_STATES)
    assert {name: snapshot(vm)[name] for name in kept} == before  # the Mac's AK evidence stays home


# --- what it reads and when --------------------------------------------------------------------


def test_the_source_is_read_from_one_snapshot(mac, vm, monkeypatch):
    apply = dbcopy._apply_states

    def meanwhile(read, write, plan, batch_size):  # a scouting batch writes here mid-copy
        write_raw(mac, "UPDATE source_docs SET text = 'Changed mid-copy.' WHERE id = 'fap-ak'")
        return apply(read, write, plan, batch_size)

    monkeypatch.setattr(dbcopy, "_apply_states", meanwhile)
    copy_states(mac, vm, ["AK"])
    [(text,)] = raw(vm, "SELECT text FROM source_docs WHERE id = 'fap-ak'")
    assert text == "Free care up to 200% of the poverty level."


def test_only_the_rows_the_plan_read_are_deleted(mac, vm, monkeypatch):
    apply = dbcopy._apply_states

    def meanwhile(read, write, plan, batch_size):  # the live app files an item mid-copy
        write_raw(
            vm,
            "INSERT INTO review_items (ccn, kind, detail, status, created_at) "
            "VALUES (?, 'domain', '{}', 'open', '2026-10-25 00:00:00.000000')",
            (AK,),
        )
        return apply(read, write, plan, batch_size)

    monkeypatch.setattr(dbcopy, "_apply_states", meanwhile)
    copy_states(mac, vm, ["AK"])
    query = "SELECT count(*) FROM review_items WHERE ccn = ? AND detail = '{}'"
    assert raw(vm, query, (AK,)) == [(1,)]


def test_a_target_row_gone_before_its_delete_stops_the_copy(mac, vm, monkeypatch):
    apply = dbcopy._apply_states

    def meanwhile(read, write, plan, batch_size):
        write_raw(vm, "DELETE FROM hospital_sources WHERE ccn = ? AND source_id = 'fap-old'", (AK,))
        return apply(read, write, plan, batch_size)

    monkeypatch.setattr(dbcopy, "_apply_states", meanwhile)
    with pytest.raises(TargetChanged, match="hospital_sources"):
        copy_states(mac, vm, ["AK"])
    # Only the other process's delete happened: the copy wrote nothing.
    assert raw(vm, "SELECT count(*) FROM sheets WHERE ccn = ?", (AK,)) == [(1,)]
    assert website(vm, AK) == (None, None)


# --- what stops it -----------------------------------------------------------------------------


def test_a_hospital_the_target_places_in_another_state_is_refused(mac, vm):
    with session_scope(mac) as session:
        session.add(hospital("020005", "AK", "FICTIONAL MOVED HOSPITAL"))
    with session_scope(vm) as session:
        session.add(hospital("020005", "CA", "FICTIONAL MOVED HOSPITAL"))
    before = snapshot(vm)
    with pytest.raises(StateGuardError, match="020005"):
        copy_states(mac, vm, ["AK"])
    assert snapshot(vm) == before


def test_the_check_before_commit_stops_a_row_of_another_state(mac, vm, monkeypatch):
    read = dbcopy._source_rows

    def leaky(connection, table, ccns):  # a bug that lets a California sheet through
        rows = read(connection, table, ccns)
        if table.name == "sheets":
            rows.append({**rows[0], "id": 99, "ccn": CA, "version": 9})
        return rows

    monkeypatch.setattr(dbcopy, "_source_rows", leaky)
    before = snapshot(vm)
    for options in ({}, {"rehearse": True}):
        with pytest.raises(StateGuardError, match=CA):
            copy_states(mac, vm, ["AK"], **options)
    assert snapshot(vm) == before


def test_a_failure_part_way_leaves_the_target_as_it_was(mac, vm):
    @event.listens_for(vm, "before_execute")
    def fail(connection, clause, multiparams, params, execution_options):
        if getattr(clause, "is_insert", False) and clause.table.name == "review_items":
            raise RuntimeError("the disk is full")

    before = snapshot(vm)
    with pytest.raises(RuntimeError, match="disk is full"):
        copy_states(mac, vm, ["AK", "WY"])
    assert snapshot(vm) == before


# --- the command line --------------------------------------------------------------------------


@pytest.fixture
def local(monkeypatch, tmp_path, mac, vm):
    """This Mac's database as the local one, the VM's as the target; no .env."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WAIVE_DATABASE_URL", str(mac.url))
    monkeypatch.delenv("WAIVE_COPY_TO_URL", raising=False)
    return str(vm.url)


def run(*options):
    return CliRunner().invoke(app, ["db", "copy-states", *options])


def test_the_command_dry_run_prints_the_diff_and_writes_nothing(local, vm):
    before = snapshot(vm)
    result = run("--eve-states", "--dry-run", "--to", local)
    assert result.exit_code == 0, result.output
    assert snapshot(vm) == before
    out = result.output
    for line in (
        "States (42): AK, AL, AR, AZ, CO",
        "hospitals: 1 website(s) updated, 2 kept, 1 hospital(s) inserted with the source's "
        "whole row; the target keeps its own registry fields",
        f"  website {AK}: none (none) -> ak-example.org (0.9)",
        f"  kept {AK_CONFIRMED}: confirmed.org (1.0), the source has mac-guess.org (0.6): "
        "confirmed on the target",
        f"  kept {AK_BLANK}: vm-found.org (0.8), the source has none (none): "
        "the source has no value",
        "source_docs: 2 added, 1 already present",
        "hospital_sources: 1 identical, 3 inserted, 1 deleted",
        "sheets: 1 identical, 3 inserted, 0 deleted",
        "review_items: 2 identical, 3 inserted, 0 deleted, 1 kept (the live site's own or "
        "the admin's website decisions); 1 of the source's live-site item(s) not copied",
        "Target-only review items (1):",
        f"  {AK} rescout_request open {VM_STAMP}: kept, the live site's own",
        f"Skipped hospitals (1): {AK_CONFIRMED} (confirmed on the target); none of their rows "
        "are written",
        "Target-only sheets (0)",
        f"Newly public sheets (2): {AK}, {AK_NEW}",
        "No longer public (0)",
        f"  {AK} AK: hospital_sources =1 +1 -1; sheets =1 +1 -0; review_items =2 +1 -0 (kept 1)",
        f"  {WY} WY: hospital_sources =0 +1 -0; sheets =0 +1 -0; review_items =0 +1 -0",
        "AK: 2 hospital(s); 1 website(s) updated, 1 hospital(s) inserted; "
        "hospital_sources +2 -1; sheets +2 -0; review_items +2 -0",
        "1 target hospital(s) in these states that the source lacks",
        "Dry run: nothing was written.",
    ):
        assert line in out, line
    assert NINE in out and "contributions" in out
    assert out.strip().splitlines()[-1] == (
        "Would copy 3 hospital(s) in 2 of 42 state(s): sheets +3 -0, review_items +3 -0, "
        "hospital_sources +3 -1, 2 document(s) added, 1 website(s) updated (2 kept), "
        "1 hospital(s) inserted, 2 sheet(s) newly public."
    )


def test_the_command_rehearses_and_rolls_back(local, vm):
    before = snapshot(vm)
    result = run("--eve-states", "--rehearse", "--to", local)
    assert result.exit_code == 0, result.output
    assert snapshot(vm) == before
    assert "Rehearsal: every write was made and rolled back" in result.output
    assert "PostgreSQL sequences" in result.output
    assert result.output.strip().splitlines()[-1].startswith("Rehearsed 3 hospital(s)")


def test_a_real_run_needs_yes(local, mac, vm, monkeypatch):
    monkeypatch.setenv("WAIVE_COPY_TO_URL", local)
    before = snapshot(vm)
    result = run("--states", "ak, wy")
    assert result.exit_code == 2 and "--yes" in result.output
    assert snapshot(vm) == before
    result = run("--states", "ak, wy", "--yes")
    assert result.exit_code == 0, result.output
    assert "States (2): AK, WY" in result.output and "Done." in result.output
    assert result.output.strip().splitlines()[-1].startswith("Copied 3 hospital(s) in 2 of 2")
    assert without_id(vm, "sheets", AK) == without_id(mac, "sheets", AK)


def test_the_command_refuses_target_only_sheets_unless_allowed(local, vm):
    with session_scope(vm) as session:
        session.add(sheet(6, AK, 3, "held", 999, VM_DAY))
    before = snapshot(vm)
    dry = run("--states", "AK", "--dry-run", "--to", local)
    assert dry.exit_code == 0, dry.output
    assert "Target-only sheets (1):" in dry.output
    assert f"  {AK} v3 held {VM_STAMP}" in dry.output
    assert (
        dry.output.strip()
        .splitlines()[-1]
        .endswith(
            "A real run refuses: 1 sheet version(s) only the target holds "
            "(--allow-target-only-sheets replaces them)."
        )
    )
    result = run("--states", "AK", "--yes", "--to", local)
    assert result.exit_code == 1 and f"{AK} v3" in result.output
    assert "nothing was written" in result.output
    assert snapshot(vm) == before
    result = run("--states", "AK", "--yes", "--allow-target-only-sheets", "--to", local)
    assert result.exit_code == 0, result.output


def test_the_command_refuses_target_only_items_unless_allowed(local, vm):
    with session_scope(vm) as session:
        session.add(item(9, AK, "recheck", VM_DAY))
    before = snapshot(vm)
    dry = run("--states", "AK", "--dry-run", "--to", local)
    assert dry.exit_code == 0, dry.output
    assert f"  {AK} recheck open {VM_STAMP}: deleted" in dry.output
    assert "  A real run refuses these; --allow-target-only-items deletes them." in dry.output
    last = dry.output.strip().splitlines()[-1]
    assert last.endswith(
        "A real run refuses: 1 review item(s) only the target holds "
        "(--allow-target-only-items deletes them)."
    )
    result = run("--states", "AK", "--yes", "--to", local)
    assert result.exit_code == 1 and f"{AK} recheck" in result.output
    assert "nothing was written" in result.output
    assert snapshot(vm) == before
    result = run("--states", "AK", "--yes", "--allow-target-only-items", "--to", local)
    assert result.exit_code == 0, result.output
    assert raw(vm, "SELECT count(*) FROM review_items WHERE kind = 'recheck'") == [(0,)]


def test_the_command_refuses_a_scouted_state_and_names_the_nine(local, vm):
    before = snapshot(vm)
    result = run("--states", "AK,CA", "--to", local)
    assert result.exit_code == 2
    assert "CA" in result.output and NINE in result.output
    assert snapshot(vm) == before


@pytest.mark.parametrize(
    "options", [[], ["--states", "AK", "--eve-states"]], ids=["neither", "both"]
)
def test_the_command_wants_one_way_to_name_the_states(local, options):
    result = run("--to", local, "--dry-run", *options)
    assert result.exit_code == 2
    assert "--states" in result.output and "--eve-states" in result.output


def test_the_command_takes_a_dry_run_or_a_rehearsal_not_both(local):
    result = run("--eve-states", "--dry-run", "--rehearse", "--to", local)
    assert result.exit_code == 2
    assert "--dry-run" in result.output and "--rehearse" in result.output


def test_the_command_refuses_a_local_database_that_is_not_sqlite(local, monkeypatch):
    monkeypatch.setenv("WAIVE_DATABASE_URL", "postgresql+psycopg://copier:pw@db.invalid/waive")
    result = run("--eve-states", "--dry-run", "--to", local)
    assert result.exit_code == 2 and "SQLite" in result.output
    assert "copier" not in result.output and ":pw@" not in result.output


def test_the_command_refuses_the_local_database_and_a_missing_target(local, tmp_path):
    result = run("--eve-states", "--dry-run", "--to", "sqlite:///mac.db")
    assert result.exit_code == 2 and "same database" in result.output
    result = run("--eve-states", "--dry-run")
    assert result.exit_code == 2
    assert "WAIVE_COPY_TO_URL" in result.output and "--to" in result.output


def test_the_command_prints_the_target_without_user_or_password(local, monkeypatch):
    seen = {}

    def copy(source, target, states, **options):  # no connection to the fictional server
        seen.update(states=states, **options)
        return StateCopyReport(states=tuple(states), mode="dry run")

    monkeypatch.setattr(cli, "copy_states", copy)
    monkeypatch.setenv("WAIVE_COPY_TO_URL", CLOUD_URL)
    result = run("--states", "WY", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "postgresql+psycopg://db.example.net:5432/waive" in result.output
    assert "S3cret-pw" not in result.output and "copier" not in result.output
    assert seen == {
        "states": ("WY",),
        "dry_run": True,
        "rehearse": False,
        "allow_target_only_sheets": False,
        "allow_target_only_items": False,
    }


def test_a_failed_copy_prints_the_driver_message_without_user_or_password(local, monkeypatch):
    def copy(source, target, states, **options):
        cause = Exception(
            f'could not reach {CLOUD_URL}; FATAL: password authentication failed for user "copier"'
        )
        raise OperationalError("SELECT 1", {}, cause)

    monkeypatch.setattr(cli, "copy_states", copy)
    monkeypatch.setenv("WAIVE_COPY_TO_URL", CLOUD_URL)
    result = run("--states", "WY", "--yes")
    assert result.exit_code == 1
    assert "no rows were written" in result.output and "could not reach" in result.output
    assert "S3cret-pw" not in result.output and "copier" not in result.output


def test_a_conflict_is_printed_and_nothing_is_written(local, vm):
    with session_scope(vm) as session:
        session.add(document("fap-ak", "z", "Another document under the same id."))
    before = snapshot(vm)
    result = run("--states", "AK", "--yes", "--to", local)
    assert result.exit_code == 1
    assert "fap-ak" in result.output and "nothing was written" in result.output
    assert snapshot(vm) == before


def test_a_hospital_on_hold_there_is_skipped(mac, vm):
    # `waive atlas hold` on the target: a copy would put the source's published sheet back.
    with session_scope(vm) as session:
        session.add(AtlasHoldRow(ccn=AK, reason="rechecking", held_by="owner", held_at=VM_DAY))
    before = rows_of(vm, [AK])
    report = copy_states(mac, vm, ["AK"])
    assert AK in report.hospitals_skipped and rows_of(vm, [AK]) == before
    assert AK not in report.newly_public
    assert without_id(vm, "sheets", AK_NEW) == without_id(mac, "sheets", AK_NEW)  # the rest go
