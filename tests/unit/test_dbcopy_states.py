"""`copy_states` makes another database's atlas rows for the hospitals of chosen states equal this
one's, and never writes the nine states the live site scouts itself (CA, FL, IL, MA, NJ, NY, OH,
PA, TX). The source plays this Mac's atlas, the target the live PostgreSQL. Every name, document
and amount here is fictional."""

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import event, insert, inspect
from sqlalchemy.exc import OperationalError
from typer.testing import CliRunner

from waive import cli, dbcopy
from waive.atlas.states import US_STATES
from waive.cli import app
from waive.db import (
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
    SCOUTED_STATES,
    STATE_LEFT_ALONE,
    STATE_TABLES,
    DocumentConflict,
    StateCopyReport,
    StateGuardError,
    StatesRefused,
    copy_states,
    resolve_states,
)
from waive.ledger.tables import HospitalIdRow

from tests.unit.test_dbcopy import CASE_HASH, database, seed_personal

NINE = "CA, FL, IL, MA, NJ, NY, OH, PA, TX"
AK, AK_NEW, AK_TARGET_ONLY, WY, CA = "020001", "020002", "020099", "530001", "050001"
CLOUD_URL = "postgresql+psycopg://copier:S3cret-pw@db.example.net:5432/waive?sslmode=require"
MAC_DAY = datetime(2026, 10, 23, 19, 0, 0, tzinfo=UTC)
VM_DAY = datetime(2026, 10, 16, 19, 35, 0, tzinfo=UTC)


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
                sheet(1, AK, 1, "draft", 200, MAC_DAY),
                sheet(2, AK, 2, "published", 250, MAC_DAY),
                sheet(3, AK_NEW, 1, "draft", 300, MAC_DAY),
                sheet(4, WY, 1, "draft", 150, MAC_DAY),
                sheet(5, CA, 1, "published", 400, VM_DAY),
                item(1, AK, "eve-import", MAC_DAY),
                item(2, AK_NEW, "eve-import", MAC_DAY),
                item(3, WY, "eve-skip", MAC_DAY),
                item(4, CA, "domain", VM_DAY),
                item(5, None, "scout_request", VM_DAY),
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
    """The live database: the master for CA, an older AK, and what its own users left."""
    with session_scope(engine) as session:
        session.add_all(
            [
                hospital(AK, "AK", "FICTIONAL ALASKA MEDICAL CTR (CMS SPELLING)"),
                hospital(AK_TARGET_ONLY, "AK", "FICTIONAL NOME HOSPITAL"),
                hospital(WY, "WY", "FICTIONAL WYOMING HOSPITAL", "wy-example.org", 0.8),
                hospital(CA, "CA", "FICTIONAL CALIFORNIA HOSPITAL", "ca-vm.org", 1.0),
                document("fap-shared", "s", "The shared system policy, as the VM stored it."),
                document("fap-ca", "c", "Free care up to 400% of the poverty level."),
                document("fap-old", "o", "An old Alaska document."),
            ]
        )
    link(engine, [(AK, "fap-old"), (AK_TARGET_ONLY, "fap-old"), (CA, "fap-ca"), (CA, "fap-shared")])
    with session_scope(engine) as session:
        session.add_all(
            [
                sheet(1, CA, 1, "published", 400, VM_DAY),
                sheet(2, CA, 2, "held", 400, VM_DAY),
                sheet(3, CA, 3, "published", 300, VM_DAY),
                sheet(4, AK, 1, "held", 100, VM_DAY),
                sheet(5, AK_TARGET_ONLY, 1, "held", 100, VM_DAY),
                item(1, CA, "domain_unconfirmed", VM_DAY),
                item(2, AK, "domain", VM_DAY),
                item(3, None, "scout_request", VM_DAY),
                item(4, AK_TARGET_ONLY, "domain", VM_DAY),
                item(5, AK, "rescout_request", VM_DAY),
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


def without_id(engine, name, ccn):
    """A hospital's rows in `name` as values, its own integer ids left out."""
    with closing(sqlite3.connect(engine.url.database)) as connection:
        cursor = connection.execute(f'SELECT * FROM "{name}" WHERE ccn = ?', (ccn,))
        columns = [column[0] for column in cursor.description]
        return sorted(
            tuple(value for column, value in zip(columns, row, strict=True) if column != "id")
            for row in cursor.fetchall()
        )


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


# --- what it writes ----------------------------------------------------------------------------


def test_a_scouted_states_rows_stay_byte_for_byte_as_they_were(mac, vm):
    before = rows_of(vm, [CA])
    assert before["sheets"] and before["review_items"] and before["source_docs"]
    copy_states(mac, vm, EVE_STATES)
    assert rows_of(vm, [CA]) == before


def test_an_eve_states_sheets_review_items_and_links_are_replaced(mac, vm):
    target_only = rows_of(vm, [AK_TARGET_ONLY])
    wyoming = rows_of(vm, [WY])
    report = copy_states(mac, vm, ["AK"])

    for ccn in (AK, AK_NEW):
        for name in ("sheets", "review_items", "hospital_sources"):
            assert without_id(vm, name, ccn) == without_id(mac, name, ccn), (name, ccn)
    statuses = raw(vm, "SELECT version, status FROM sheets WHERE ccn = ? ORDER BY version", (AK,))
    assert statuses == [(1, "draft"), (2, "published")]  # the VM's held v1 is gone
    kinds = raw(vm, "SELECT kind FROM review_items WHERE ccn = ?", (AK,))
    assert kinds == [("eve-import",)]
    assert rows_of(vm, [AK_TARGET_ONLY]) == target_only  # in AK but not on the Mac: left alone
    assert rows_of(vm, [WY]) == wyoming  # not chosen

    assert report.deleted == {
        "hospital_sources": {"AK": 1},
        "sheets": {"AK": 1},
        "review_items": {"AK": 2},
    }
    assert report.inserted == {
        "hospital_sources": {"AK": 3},
        "sheets": {"AK": 3},
        "review_items": {"AK": 2},
    }
    assert report.review_kinds_deleted == {"domain": 1, "rescout_request": 1}
    assert report.ccns == {"AK": (AK, AK_NEW)}
    assert report.target_only == 1 and report.states == ("AK",) and not report.dry_run


def test_hospitals_take_the_atlas_fields_and_missing_ones_are_added(mac, vm):
    report = copy_states(mac, vm, ["AK", "WY"])
    with session_scope(vm) as session:
        alaska = session.get(HospitalRow, AK)
        assert (alaska.website_domain, alaska.domain_confidence) == ("ak-example.org", 0.9)
        assert alaska.updated_at.replace(tzinfo=UTC) == MAC_DAY
        assert alaska.name == "FICTIONAL ALASKA MEDICAL CTR (CMS SPELLING)"  # the registry's own
        assert session.get(HospitalRow, AK_TARGET_ONLY) is not None  # hospitals are never deleted
    assert raw(vm, "SELECT * FROM hospitals WHERE ccn = ?", (AK_NEW,)) == raw(
        mac, "SELECT * FROM hospitals WHERE ccn = ?", (AK_NEW,)
    )
    assert report.hospitals_updated == {"AK": 1, "WY": 0}  # Wyoming's website was the same
    assert report.hospitals_inserted == {"AK": 1, "WY": 0}
    assert report.ccns == {"AK": (AK, AK_NEW), "WY": (WY,)}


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
    with pytest.raises(DocumentConflict, match="fap-ak"):
        copy_states(mac, vm, ["AK"])
    with pytest.raises(DocumentConflict, match="fap-ak"):
        copy_states(mac, vm, ["AK"], dry_run=True)
    assert snapshot(vm) == before


def test_a_dry_run_counts_what_would_change_and_writes_nothing(mac, vm, tmp_path):
    before = snapshot(vm)
    dry = copy_states(mac, vm, EVE_STATES, dry_run=True)
    assert snapshot(vm) == before
    assert dry.dry_run
    real = copy_states(mac, vm, EVE_STATES)
    assert StateCopyReport(**{**vars(dry), "dry_run": False}) == real
    assert real.deleted["sheets"]["AK"] == 1 and real.inserted["sheets"]["WY"] == 1
    assert real.deleted["sheets"]["CO"] == 0  # every chosen state is counted, if only as 0

    fresh = make_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    empty = copy_states(mac, fresh, ["AK"], dry_run=True)
    assert inspect(fresh).get_table_names() == []  # not even the schema
    assert empty.hospitals_inserted == {"AK": 2} and empty.documents_added == 2
    fresh.dispose()


def test_the_target_gives_new_ids_and_its_own_rows_keep_theirs(mac, vm):
    ca_before = raw(vm, "SELECT * FROM sheets WHERE ccn = ? ORDER BY id", (CA,))
    assert [row[0] for row in ca_before] == [1, 2, 3]  # the Mac's AK sheets are ids 1, 2 and 3 too
    copy_states(mac, vm, ["AK"])
    assert raw(vm, "SELECT * FROM sheets WHERE ccn = ? ORDER BY id", (CA,)) == ca_before
    alaska = [row[0] for row in raw(vm, "SELECT id FROM sheets WHERE ccn IN (?, ?)", (AK, AK_NEW))]
    assert len(alaska) == 3 and not set(alaska) & {1, 2, 3}
    ids = [row[0] for row in raw(vm, "SELECT id FROM sheets")]
    assert len(ids) == len(set(ids))
    pairs = raw(vm, "SELECT ccn, version FROM sheets")
    assert len(pairs) == len(set(pairs))
    items = [row[0] for row in raw(vm, "SELECT id FROM review_items")]
    assert len(items) == len(set(items))
    assert raw(vm, "SELECT id, kind FROM review_items WHERE ccn = ?", (CA,)) == [
        (1, "domain_unconfirmed")
    ]


def test_learning_ledger_spend_and_personal_tables_are_untouched(mac, vm):
    kept = sorted(STATE_LEFT_ALONE | EXCLUDED_TABLES | {"usage_events"})
    before = {name: snapshot(vm)[name] for name in kept}
    assert before["contributions"] and before["reported_evidence"] and before["hospital_ids"]
    assert before["cases"] and before["usage_events"]
    copy_states(mac, vm, EVE_STATES)
    assert {name: snapshot(vm)[name] for name in kept} == before  # the Mac's AK evidence stays home


# --- what stops it -----------------------------------------------------------------------------


def test_a_hospital_the_target_places_in_another_state_is_refused(mac, vm):
    with session_scope(mac) as session:
        session.add(hospital("020003", "AK", "FICTIONAL MOVED HOSPITAL"))
    with session_scope(vm) as session:
        session.add(hospital("020003", "CA", "FICTIONAL MOVED HOSPITAL"))
    before = snapshot(vm)
    with pytest.raises(StateGuardError, match="020003"):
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
    with pytest.raises(StateGuardError, match=CA):
        copy_states(mac, vm, ["AK"])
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


def test_the_command_dry_run_prints_the_counts_and_writes_nothing(local, vm):
    before = snapshot(vm)
    result = CliRunner().invoke(
        app, ["db", "copy-states", "--eve-states", "--dry-run", "--to", local]
    )
    assert result.exit_code == 0, result.output
    assert snapshot(vm) == before
    out = result.output
    assert "States (42): AK, AL, AR, AZ, CO" in out
    assert "hospitals: 1 updated, 1 inserted" in out
    assert "source_docs: 2 added, 1 already present" in out
    assert "hospital_sources: 1 deleted, 4 inserted" in out
    assert "sheets: 1 deleted, 4 inserted" in out
    assert "review_items: 2 deleted, 3 inserted" in out
    assert "review_items deleted by kind: domain 1, rescout_request 1" in out
    assert f"AK CCNs: {AK}, {AK_NEW}" in out and f"WY CCNs: {WY}" in out
    assert "1 target hospital(s) in these states that the source lacks" in out
    assert NINE in out and "contributions" in out
    assert "Dry run: nothing was written." in out
    assert out.strip().splitlines()[-1] == (
        "Would copy 3 hospital(s) in 2 of 42 state(s): sheets -1 +4, review_items -2 +3, "
        "hospital_sources -1 +4, 2 document(s) added, 1 hospital(s) updated, 1 inserted."
    )


def test_the_command_copies_the_states_given(local, mac, vm, monkeypatch):
    monkeypatch.setenv("WAIVE_COPY_TO_URL", local)
    result = CliRunner().invoke(app, ["db", "copy-states", "--states", "ak, wy"])
    assert result.exit_code == 0, result.output
    assert "States (2): AK, WY" in result.output and "Done." in result.output
    assert result.output.strip().splitlines()[-1].startswith("Copied 3 hospital(s) in 2 of 2")
    assert without_id(vm, "sheets", AK) == without_id(mac, "sheets", AK)


def test_the_command_refuses_a_scouted_state_and_names_the_nine(local, vm):
    before = snapshot(vm)
    result = CliRunner().invoke(app, ["db", "copy-states", "--states", "AK,CA", "--to", local])
    assert result.exit_code == 2
    assert "CA" in result.output and NINE in result.output
    assert snapshot(vm) == before


@pytest.mark.parametrize(
    "options", [[], ["--states", "AK", "--eve-states"]], ids=["neither", "both"]
)
def test_the_command_wants_one_way_to_name_the_states(local, options):
    result = CliRunner().invoke(app, ["db", "copy-states", "--to", local, *options])
    assert result.exit_code == 2
    assert "--states" in result.output and "--eve-states" in result.output


def test_the_command_refuses_the_local_database_and_a_missing_target(local, tmp_path):
    result = CliRunner().invoke(
        app, ["db", "copy-states", "--eve-states", "--to", "sqlite:///mac.db"]
    )
    assert result.exit_code == 2 and "same database" in result.output
    result = CliRunner().invoke(app, ["db", "copy-states", "--eve-states"])
    assert result.exit_code == 2
    assert "WAIVE_COPY_TO_URL" in result.output and "--to" in result.output


def test_the_command_prints_the_target_without_user_or_password(local, monkeypatch):
    seen = {}

    def copy(source, target, states, **options):  # no connection to the fictional server
        seen.update(states=states, **options)
        return dbcopy.StateCopyReport(
            states=tuple(states),
            deleted={name: dict.fromkeys(states, 0) for name in dbcopy.STATE_REPLACED},
            inserted={name: dict.fromkeys(states, 0) for name in dbcopy.STATE_REPLACED},
            hospitals_updated=dict.fromkeys(states, 0),
            hospitals_inserted=dict.fromkeys(states, 0),
            documents_added=0,
            documents_present=0,
            ccns={},
        )

    monkeypatch.setattr(cli, "copy_states", copy)
    monkeypatch.setenv("WAIVE_COPY_TO_URL", CLOUD_URL)
    result = CliRunner().invoke(app, ["db", "copy-states", "--states", "WY", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "postgresql+psycopg://db.example.net:5432/waive" in result.output
    assert "S3cret-pw" not in result.output and "copier" not in result.output
    assert seen == {"states": ("WY",), "dry_run": True}


def test_a_failed_copy_prints_the_driver_message_without_the_password(local, monkeypatch):
    def copy(source, target, states, **options):
        raise OperationalError("SELECT 1", {}, Exception(f"could not reach {CLOUD_URL}"))

    monkeypatch.setattr(cli, "copy_states", copy)
    monkeypatch.setenv("WAIVE_COPY_TO_URL", CLOUD_URL)
    result = CliRunner().invoke(app, ["db", "copy-states", "--states", "WY"])
    assert result.exit_code == 1
    assert "no rows were written" in result.output and "could not reach" in result.output
    assert "S3cret-pw" not in result.output and "copier" not in result.output


def test_a_conflict_is_printed_and_nothing_is_written(local, vm):
    with session_scope(vm) as session:
        session.add(document("fap-ak", "z", "Another document under the same id."))
    before = snapshot(vm)
    result = CliRunner().invoke(app, ["db", "copy-states", "--states", "AK", "--to", local])
    assert result.exit_code == 1
    assert "fap-ak" in result.output and "nothing was written" in result.output
    assert snapshot(vm) == before
