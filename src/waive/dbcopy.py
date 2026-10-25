"""Copy the local database into another one, in practice the production PostgreSQL (spec §14):
the atlas, its sources, the de-identified learning tables and the spend history the budget
governor counts against (spec §15). Personal data never leaves this way (spec §11).

`copy_states` copies less: the atlas rows of the hospitals in chosen states, into a database that
keeps everything else it has. It never writes the nine states the live site scouts itself."""

import json
import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, fields
from datetime import UTC
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import (
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    bindparam,
    delete,
    func,
    insert,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.engine import URL, Connection, Engine, make_url
from sqlalchemy.exc import ArgumentError

from waive.atlas.states import US_STATES
from waive.db import Base, UsageEventRow, init_db
from waive.governor import UsageEvent

# Copied with their own primary keys. `contributions` and `reported_evidence` qualify: neither has
# a foreign key to `cases`; they count cases through a one-way 16-character hash and otherwise
# hold enum values and dates, plus, for a contribution, the text of a public document, kept only
# once it passed the personal-information check (rejected text is never stored). They are the
# de-identified rows one-tap delete leaves on purpose (spec §10, §11); `waive learn audit`
# checks them.
COPIED_TABLES = frozenset(
    {
        "hospitals",
        "source_docs",
        "hospital_sources",
        "sheets",
        "review_items",
        "contributions",
        "reported_evidence",
        # Phase 10: the hospital ledger, derived from public federal files; public like the atlas.
        "hospital_ids",
        "ledger_cost_reports",
        "ledger_schedule_h",
        "ledger_exposure",
        "ledger_metrics",
    }
)
# Personal data: never read from the source, never touched in the target.
EXCLUDED_TABLES = frozenset({"cases", "accounts", "sessions", "account_cases"})
# The spend ledger, carried over by `_new_events`: added to the target's own, never replacing it.
LEDGER_TABLE = UsageEventRow.__tablename__
EVENT_FIELDS = tuple(item.name for item in fields(UsageEvent))  # as governor.Ledger writes them
# Rows per read and per insert: source_docs hold whole documents, tens of megabytes in all.
BATCH_SIZE = 200
SOURCE_DATABASE = "the source database"
DEFAULT_PORTS = {"postgresql": 5432}


class UnclassifiedTable(RuntimeError):
    """A table is in neither COPIED_TABLES nor EXCLUDED_TABLES. Whether it may leave this
    database is a decision, never a default."""


class TargetNotEmpty(RuntimeError):
    """The target already has an atlas; replacing it has to be asked for."""


@dataclass(frozen=True)
class CopyReport:
    """What a copy moved, or in a dry run what it would move."""

    rows: dict[str, int]  # per copied table, parents first
    usage_events: int = 0  # spend events added to the target's ledger
    usage_already: int = 0  # spend events the target already had (an earlier copy), not re-added
    usage_source: str = ""  # SOURCE_DATABASE or the ledger file; empty when there were none
    deleted: dict[str, int] = field(default_factory=dict)  # with replace, children first
    dry_run: bool = False


def tables_to_copy(metadata: MetaData) -> list[Table]:
    """The copied tables in foreign-key order, parents first. A table in neither list stops the
    copy, so a new table is copied or kept back on purpose."""
    classified = COPIED_TABLES | EXCLUDED_TABLES | {LEDGER_TABLE}
    unknown = sorted(table.name for table in metadata.sorted_tables if table.name not in classified)
    if unknown:
        raise UnclassifiedTable(
            f"{', '.join(unknown)}: add to COPIED_TABLES or EXCLUDED_TABLES in waive/dbcopy.py"
        )
    return [table for table in metadata.sorted_tables if table.name in COPIED_TABLES]


def mask_url(url: str) -> str:
    """Driver, host, port and database of `url`, for printing: never the user, the password or
    the query string, which can carry a password too."""
    parsed = make_url(url)
    shown = URL.create(
        parsed.drivername, host=parsed.host, port=parsed.port, database=parsed.database
    )
    return shown.render_as_string(hide_password=False)


def redact(message: str, url: str) -> str:
    """`message` with `url` and its password, as typed and as decoded, replaced by ***. For
    printing an error a driver raised."""
    secrets = {url}
    typed = re.search(r"//[^/@:]*:([^@/]*)@", url)
    if typed:
        secrets.add(typed.group(1))
    with suppress(ArgumentError):
        secrets.add(make_url(url).password or "")
    for secret in sorted(filter(None, secrets), key=len, reverse=True):
        message = message.replace(secret, "***")
    return message


def same_database(first: str, second: str) -> bool:
    """Whether two URLs name one database, whatever their user, password, driver or query, so a
    copy is never pointed back at its own source."""
    a, b = make_url(first), make_url(second)
    backend = a.get_backend_name()
    if backend != b.get_backend_name():
        return False
    if backend == "sqlite":  # an in-memory database is never another URL's
        files = [
            Path(url.database).expanduser().resolve()
            for url in (a, b)
            if url.database not in (None, "", ":memory:")
        ]
        return len(files) == 2 and files[0] == files[1]
    port = DEFAULT_PORTS.get(backend)
    return ((a.host or "").lower(), a.port or port, a.database) == (
        (b.host or "").lower(),
        b.port or port,
        b.database,
    )


def read_ledger(path: Path) -> list[dict[str, str]]:
    """The spend events in a JSON-lines ledger (governor.Ledger), oldest first, each value the
    exact string the file holds: amounts stay decimal strings, timestamps stay as written."""
    events: list[dict[str, str]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            event = {name: str(row[name]) for name in EVENT_FIELDS}
            for amount in ("units", "usd"):  # the governor sums these as Decimal
                Decimal(event[amount])
        except (ValueError, KeyError, TypeError, InvalidOperation) as error:
            raise ValueError(f"{path} line {number} is not a spend event") from error
        events.append(event)
    return events


def reset_sequences(connection: Connection, tables: Iterable[Table]) -> list[str]:
    """On PostgreSQL, move each integer primary key's sequence past the highest id in its table:
    rows inserted with their own ids leave the sequence behind, and the app's next insert would
    collide with one. Returns the statements run; none elsewhere, as SQLite takes the next id
    from the table itself."""
    if connection.dialect.name != "postgresql":
        return []
    quote = connection.dialect.identifier_preparer.quote
    statements = []
    for table in tables:
        keys = list(table.primary_key.columns)
        if len(keys) != 1 or not isinstance(keys[0].type, Integer):
            continue  # text and composite keys have no sequence
        name, column = table.name, keys[0].name  # our own metadata, not input
        statements.append(
            f"SELECT setval(pg_get_serial_sequence('{name}', '{column}'), "
            f"COALESCE((SELECT MAX({quote(column)}) FROM {quote(name)}), 0) + 1, false)"
        )
    for statement in statements:
        connection.execute(text(statement))
    return statements


def _count(connection: Connection, table: Table) -> int:
    return int(connection.scalar(select(func.count()).select_from(table)) or 0)


def _ledger_events(connection: Connection) -> list[dict[str, str]]:
    ledger = UsageEventRow.__table__
    query = select(*(ledger.c[name] for name in EVENT_FIELDS)).order_by(ledger.c.id)
    return [dict(row) for row in connection.execute(query).mappings()]


def _new_events(
    events: list[dict[str, str]], existing: list[dict[str, str]]
) -> list[dict[str, str]]:
    """`events` less the ones the target already has, repeats counted: two calls in the same
    second for the same purpose are two events, and an earlier copy's events are not added again
    (while the target's own spending, which `events` never holds, stays as it is)."""

    def key(event: Mapping[str, str]) -> tuple[str, ...]:
        return tuple(event[name] for name in EVENT_FIELDS)

    have = Counter(key(event) for event in existing)
    new = []
    for event in events:
        if have[key(event)]:
            have[key(event)] -= 1
        else:
            new.append(event)
    return new


def _portable(row: Mapping[str, Any], texts: list[str], stamps: list[str]) -> dict[str, Any]:
    """`row` as PostgreSQL takes it. Text loses NUL characters, which PostgreSQL refuses and a few
    fetched documents carry for no meaning. Naive timestamps, as SQLite hands back values written
    in UTC, are marked UTC so the target's time zone setting cannot shift them."""
    values = dict(row)
    for name in texts:
        if values[name] is not None and "\x00" in values[name]:
            values[name] = values[name].replace("\x00", "")
    for name in stamps:
        if values[name] is not None and values[name].tzinfo is None:
            values[name] = values[name].replace(tzinfo=UTC)
    return values


def _portable_columns(table: Table) -> tuple[list[str], list[str]]:
    """The text columns and the zoned timestamp columns of `table`, for `_portable`."""
    texts = [column.name for column in table.columns if isinstance(column.type, String)]
    stamps = [
        column.name
        for column in table.columns
        if isinstance(column.type, DateTime) and column.type.timezone
    ]
    return texts, stamps


def _copy_rows(read: Connection, write: Connection, table: Table, batch_size: int) -> int:
    """Stream `table` from `read` into `write`, `batch_size` rows at a time, primary keys kept."""
    texts, stamps = _portable_columns(table)
    query = select(table).order_by(*table.primary_key.columns)
    result = read.execute(query.execution_options(yield_per=batch_size))
    copied = 0
    for batch in result.mappings().partitions():
        write.execute(insert(table), [_portable(row, texts, stamps) for row in batch])
        copied += len(batch)
    return copied


def copy_database(
    source: Engine,
    target: Engine,
    *,
    ledger_path: Path | None = None,
    replace: bool = False,
    dry_run: bool = False,
    batch_size: int = BATCH_SIZE,
) -> CopyReport:
    """Copy COPIED_TABLES from `source` (current schema) into `target` with their primary keys,
    then the spend history: the source's `usage_events` rows when it has any, otherwise the
    JSON-lines ledger at `ledger_path`. Events the target already has are not added twice and its
    own are never removed, so the governor's caps there count everything spent.

    The target's schema is created or upgraded first. A target that already has hospitals is
    refused unless `replace`, which empties the copied tables, children first, in the copy's own
    transaction: a failed copy leaves the target's rows as they were. A dry run reads both
    databases, refuses the same way, and writes nothing, not even the schema."""
    tables = tables_to_copy(Base.metadata)
    by_name = {table.name: table for table in tables}
    ledger = UsageEventRow.__table__
    if not dry_run:
        init_db(target)
    with source.connect() as read, target.connect() as write:
        present = set(inspect(write).get_table_names())
        hospitals = _count(write, by_name["hospitals"]) if "hospitals" in present else 0
        if hospitals and not replace:
            raise TargetNotEmpty(f"the target already has {hospitals} hospital(s)")
        events, origin = _ledger_events(read), SOURCE_DATABASE
        if not events and ledger_path is not None and ledger_path.exists():
            events, origin = read_ledger(ledger_path), str(ledger_path)
        new = _new_events(events, _ledger_events(write) if LEDGER_TABLE in present else [])
        if dry_run:
            deleted = {
                table.name: _count(write, table)
                for table in reversed(tables)
                if replace and table.name in present
            }
            copied = {table.name: _count(read, table) for table in tables}
        else:
            deleted = {}
            if replace:
                for table in reversed(tables):
                    deleted[table.name] = write.execute(delete(table)).rowcount
            copied = {table.name: _copy_rows(read, write, table, batch_size) for table in tables}
            if new:
                write.execute(insert(ledger), new)
            reset_sequences(write, [*tables, ledger])
            write.commit()
    return CopyReport(
        rows=copied,
        usage_events=len(new),
        usage_already=len(events) - len(new),
        usage_source=origin if events else "",
        deleted=deleted,
        dry_run=dry_run,
    )


# --- State copy -------------------------------------------------------------------------------

# The nine states the live site scouts itself (docs/PROGRESS.md U7.1). From 2026-10-16 the live
# PostgreSQL is their atlas master (task 6.12), so a copy from anywhere else never writes them.
SCOUTED_STATES = frozenset({"CA", "NY", "TX", "FL", "PA", "IL", "OH", "MA", "NJ"})
# The other 41 states and DC, whose sheets the Eve waive-agent drafted on this Mac (task 7.12).
EVE_STATES = tuple(sorted(set(US_STATES) - SCOUTED_STATES))
# Replaced per hospital: the target's rows for a chosen hospital go, the source's arrive.
STATE_REPLACED = ("hospital_sources", "sheets", "review_items")
# What `copy_states` writes, parents first. Hospitals are updated or added and never deleted;
# documents are added and never replaced or deleted.
STATE_TABLES = ("hospitals", "source_docs", *STATE_REPLACED)
# Copied by `copy_database`, left alone by `copy_states`. The learning tables hold what the
# target's own readers reported (this Mac's atlas has no Eve-state rows in them), so replacing
# them per hospital could only delete the target's; the hospital ledger is built from federal
# files wherever it runs. A table added to COPIED_TABLES lands here until someone decides.
STATE_LEFT_ALONE = COPIED_TABLES - set(STATE_TABLES)
# The hospital fields the atlas writes: discovery and build, the website check, the admin's
# confirm and reject, import-eve's websites. The rest is the CMS registry, which each database
# seeds for itself.
HOSPITAL_ATLAS_FIELDS = ("website_domain", "domain_confidence")
# Values per `IN (...)` list: SQLite's oldest limit is 999 parameters a statement.
IN_LIST = 500


class StatesRefused(ValueError):
    """The states asked for cannot be copied: none, an unknown code, or a scouted state."""


class DocumentConflict(RuntimeError):
    """A document the copy needs is held by the target under the same id with another hash, or
    by neither database."""


class StateGuardError(RuntimeError):
    """A write would reach a hospital outside the chosen states. Nothing is committed."""


@dataclass(frozen=True)
class StateCopyReport:
    """What a state copy changed in the target, or in a dry run what it would change. Every
    per-state count has every chosen state, zeros included."""

    states: tuple[str, ...]
    deleted: dict[str, dict[str, int]]  # STATE_REPLACED table -> state -> target rows removed
    inserted: dict[str, dict[str, int]]  # STATE_REPLACED table -> state -> source rows added
    hospitals_updated: dict[str, int]  # state -> target hospitals whose atlas fields changed
    hospitals_inserted: dict[str, int]  # state -> hospitals the target lacked
    documents_added: int
    documents_present: int  # linked documents the target already held, same id and hash
    ccns: dict[str, tuple[str, ...]]  # state -> CCNs whose target rows changed; changed states only
    review_kinds_deleted: dict[str, int] = field(default_factory=dict)  # kind -> target items
    target_only: int = 0  # target hospitals in the chosen states the source lacks: left as is
    dry_run: bool = False

    @property
    def touched(self) -> int:
        return sum(len(ccns) for ccns in self.ccns.values())


def resolve_states(codes: Iterable[str]) -> tuple[str, ...]:
    """The state codes as `copy_states` takes them, upper-case, sorted and once each. Refuses
    none, unknown codes and any of the nine scouted states."""
    chosen = sorted({code.strip().upper() for code in codes if code.strip()})
    if not chosen:
        raise StatesRefused("no states given")
    scouted = [code for code in chosen if code in SCOUTED_STATES]
    if scouted:
        raise StatesRefused(
            f"{', '.join(scouted)}: the live database is the master for the nine scouted states "
            f"({', '.join(sorted(SCOUTED_STATES))}), so they are never copied into it"
        )
    unknown = [code for code in chosen if code not in US_STATES]
    if unknown:
        raise StatesRefused(f"unknown state code(s): {', '.join(unknown)}")
    return tuple(chosen)


def _chunks(values: Sequence[Any], size: int = IN_LIST) -> Iterator[Sequence[Any]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _assigned_key(table: Table) -> str | None:
    """The integer primary key the target assigns, never copied: a source id could be one of the
    target's own. None for text and composite keys."""
    keys = list(table.primary_key.columns)
    if len(keys) == 1 and isinstance(keys[0].type, Integer):
        return keys[0].name
    return None


def _source_rows(connection: Connection, table: Table, ccns: Sequence[str]) -> list[dict[str, Any]]:
    """The source's rows of `table` for these hospitals, in primary-key order: the target assigns
    new ids in the source's order."""
    found: list[dict[str, Any]] = []
    for chunk in _chunks(ccns):
        query = select(table).where(table.c.ccn.in_(chunk))
        found.extend(dict(row) for row in connection.execute(query).mappings())
    keys = [column.name for column in table.primary_key.columns]
    return sorted(found, key=lambda row: tuple(row[key] for key in keys))


def _counted(
    connection: Connection, table: Table, column: str, ccns: Sequence[str]
) -> dict[Any, int]:
    """Rows of `table` for these hospitals, counted by `column`."""
    counts: Counter[Any] = Counter()
    for chunk in _chunks(ccns):
        query = (
            select(table.c[column], func.count())
            .where(table.c.ccn.in_(chunk))
            .group_by(table.c[column])
        )
        counts.update(dict(connection.execute(query).all()))
    return dict(counts)


def _hashes(connection: Connection, ids: Sequence[str]) -> dict[str, str]:
    docs = Base.metadata.tables["source_docs"]
    found: dict[str, str] = {}
    for chunk in _chunks(ids):
        query = select(docs.c.id, docs.c.sha256).where(docs.c.id.in_(chunk))
        found.update(dict(connection.execute(query).all()))
    return found


@dataclass
class _StatePlan:
    """What a state copy reads before it writes anything."""

    states: tuple[str, ...]
    state_of: dict[str, str]  # source CCN -> state
    hospital_inserts: list[dict[str, Any]]
    hospital_updates: list[dict[str, Any]]
    documents_to_add: list[str]
    documents_present: int
    rows: dict[str, list[dict[str, Any]]]  # STATE_REPLACED table -> source rows
    target_counts: dict[str, dict[str, int]]  # STATE_REPLACED table -> CCN -> target rows
    review_kinds: dict[str, int]
    target_only: int

    def by_state(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {state: [] for state in self.states}
        for ccn in sorted(self.state_of):
            grouped[self.state_of[ccn]].append(ccn)
        return grouped


def _plan_states(
    read: Connection, write: Connection, states: tuple[str, ...], present: set[str]
) -> _StatePlan:
    """Read both databases and decide every write, refusing before any is made. A table the
    target lacks (a dry run against an empty database) counts as empty."""
    tables = Base.metadata.tables
    hospitals = tables["hospitals"]
    ordered = select(hospitals).where(hospitals.c.state.in_(states)).order_by(hospitals.c.ccn)
    source_hospitals = [dict(row) for row in read.execute(ordered).mappings()]
    state_of = {row["ccn"]: row["state"] for row in source_hospitals}
    ccns = sorted(state_of)

    def target(name: str) -> bool:
        return name in present

    current: dict[str, dict[str, Any]] = {}
    target_only = 0
    if target("hospitals"):
        for chunk in _chunks(ccns):
            query = select(hospitals).where(hospitals.c.ccn.in_(chunk))
            current.update({row["ccn"]: dict(row) for row in write.execute(query).mappings()})
        in_states = select(hospitals.c.ccn).where(hospitals.c.state.in_(states))
        target_only = len(set(write.scalars(in_states)) - set(state_of))
    elsewhere = sorted(
        f"{ccn} ({row['state']} there, {state_of[ccn]} here)"
        for ccn, row in current.items()
        if row["state"] not in states
    )
    if elsewhere:
        raise StateGuardError(
            f"the target places {len(elsewhere)} of these hospitals outside the chosen states: "
            f"{', '.join(elsewhere[:20])}"
        )
    inserts = [row for row in source_hospitals if row["ccn"] not in current]
    updates = [
        {"ccn": row["ccn"], "updated_at": row["updated_at"]}
        | {name: row[name] for name in HOSPITAL_ATLAS_FIELDS}
        for row in source_hospitals
        if row["ccn"] in current
        and any(row[name] != current[row["ccn"]][name] for name in HOSPITAL_ATLAS_FIELDS)
    ]

    rows = {name: _source_rows(read, tables[name], ccns) for name in STATE_REPLACED}
    target_counts = {
        name: _counted(write, tables[name], "ccn", ccns) if target(name) else {}
        for name in STATE_REPLACED
    }
    review_kinds = (
        _counted(write, tables["review_items"], "kind", ccns) if target("review_items") else {}
    )

    linked = sorted({row["source_id"] for row in rows["hospital_sources"]})
    held = _hashes(read, linked)
    there = _hashes(write, linked) if target("source_docs") else {}
    clashes = sorted(doc for doc in held.keys() & there.keys() if held[doc] != there[doc])
    if clashes:
        raise DocumentConflict(
            f"the target holds {len(clashes)} document(s) under the same id with another "
            f"sha256: {', '.join(clashes[:20])}"
        )
    missing = sorted(set(linked) - held.keys() - there.keys())
    if missing:
        raise DocumentConflict(
            f"{len(missing)} linked document(s) are in neither database: {', '.join(missing[:20])}"
        )
    return _StatePlan(
        states=states,
        state_of=state_of,
        hospital_inserts=inserts,
        hospital_updates=updates,
        documents_to_add=sorted(held.keys() - there.keys()),
        documents_present=len(there),
        rows=rows,
        target_counts=target_counts,
        review_kinds=review_kinds,
        target_only=target_only,
    )


def _guard_states(write: Connection, written: set[str], states: tuple[str, ...]) -> None:
    """Before commit: every CCN a row was written for is a target hospital in a chosen state."""
    hospitals = Base.metadata.tables["hospitals"]
    found: dict[str, str] = {}
    for chunk in _chunks(sorted(written)):
        query = select(hospitals.c.ccn, hospitals.c.state).where(hospitals.c.ccn.in_(chunk))
        found.update(dict(write.execute(query).all()))
    outside = sorted(ccn for ccn in written if found.get(ccn) not in states)
    if outside:
        raise StateGuardError(
            f"refused before commit: rows for {len(outside)} hospital(s) outside "
            f"{', '.join(states)}: {', '.join(outside[:20])}; nothing was written"
        )


def _apply_states(
    read: Connection, write: Connection, plan: _StatePlan, batch_size: int
) -> dict[str, dict[str, int]]:
    """Make the plan's writes on `write`, uncommitted, and return the rows deleted per table and
    state. Ends with `_guard_states` over every CCN it wrote a row for."""
    tables = Base.metadata.tables
    hospitals, docs = tables["hospitals"], tables["source_docs"]
    written: set[str] = set()

    texts, stamps = _portable_columns(hospitals)
    for batch in _chunks(plan.hospital_inserts, batch_size):
        write.execute(insert(hospitals), [_portable(row, texts, stamps) for row in batch])
        written.update(row["ccn"] for row in batch)
    if plan.hospital_updates:
        changed = [*HOSPITAL_ATLAS_FIELDS, "updated_at"]
        statement = (
            update(hospitals)
            .where(hospitals.c.ccn == bindparam("b_ccn"))
            .values({name: bindparam(f"b_{name}") for name in changed})
        )
        values = [
            {
                f"b_{name}": value
                for name, value in _portable(row, ["website_domain"], ["updated_at"]).items()
            }
            for row in plan.hospital_updates
        ]
        write.execute(statement, values)
        written.update(row["ccn"] for row in plan.hospital_updates)

    texts, stamps = _portable_columns(docs)
    for chunk in _chunks(plan.documents_to_add, batch_size):
        query = select(docs).where(docs.c.id.in_(chunk)).order_by(docs.c.id)
        batch = [_portable(row, texts, stamps) for row in read.execute(query).mappings()]
        write.execute(insert(docs), batch)

    by_state = plan.by_state()
    deleted: dict[str, dict[str, int]] = {}
    for name in STATE_REPLACED:
        table = tables[name]
        deleted[name] = dict.fromkeys(plan.states, 0)
        for state, ccns in by_state.items():
            for chunk in _chunks(ccns):
                gone = write.execute(delete(table).where(table.c.ccn.in_(chunk))).rowcount
                deleted[name][state] += gone
            written.update(ccns)
    for name in STATE_REPLACED:
        table = tables[name]
        texts, stamps = _portable_columns(table)
        assigned = _assigned_key(table)
        for batch in _chunks(plan.rows[name], batch_size):
            payload = [_portable(row, texts, stamps) for row in batch]
            for row in payload:
                row.pop(assigned, None)
            write.execute(insert(table), payload)
            written.update(row["ccn"] for row in payload)
    _guard_states(write, written, plan.states)
    return deleted


def _state_report(
    plan: _StatePlan, deleted: dict[str, dict[str, int]], dry_run: bool
) -> StateCopyReport:
    def per_state(per_ccn: Mapping[str, int]) -> dict[str, int]:
        counts = dict.fromkeys(plan.states, 0)
        for ccn, rows in per_ccn.items():
            counts[plan.state_of[ccn]] += rows
        return counts

    inserted = {
        name: per_state(Counter(row["ccn"] for row in plan.rows[name])) for name in STATE_REPLACED
    }
    updated = [row["ccn"] for row in plan.hospital_updates]
    added = [row["ccn"] for row in plan.hospital_inserts]
    touched = set(updated) | set(added)
    for name in STATE_REPLACED:
        touched.update(ccn for ccn, rows in plan.target_counts[name].items() if rows)
        touched.update(row["ccn"] for row in plan.rows[name])
    ccns = {
        state: tuple(ccn for ccn in members if ccn in touched)
        for state, members in plan.by_state().items()
        if any(ccn in touched for ccn in members)
    }
    return StateCopyReport(
        states=plan.states,
        deleted=deleted,
        inserted=inserted,
        hospitals_updated=per_state(Counter(updated)),
        hospitals_inserted=per_state(Counter(added)),
        documents_added=len(plan.documents_to_add),
        documents_present=plan.documents_present,
        ccns=ccns,
        review_kinds_deleted=dict(sorted(plan.review_kinds.items())),
        target_only=plan.target_only,
        dry_run=dry_run,
    )


def copy_states(
    source: Engine,
    target: Engine,
    states: Collection[str],
    *,
    dry_run: bool = False,
    batch_size: int = BATCH_SIZE,
) -> StateCopyReport:
    """Make the target's atlas rows for every source hospital in `states` equal the source's.
    Its `hospitals` row takes the source's HOSPITAL_ATLAS_FIELDS (and `updated_at`), or the whole
    source row when the target lacks the hospital; hospitals are never deleted. Its
    STATE_REPLACED rows are deleted and the source's inserted, with ids the target assigns. The
    documents those links need are added when the target lacks them; one it holds under the same
    id with another hash stops the copy. STATE_LEFT_ALONE, EXCLUDED_TABLES and `usage_events` are
    never read or written, and nor is any hospital outside `states`.

    Refuses no states, unknown codes and the nine scouted states (`resolve_states`). Everything
    is one transaction on the target, checked by `_guard_states` before it commits: all or
    nothing. The target's schema is created or upgraded first, as `copy_database` does. A dry
    run reads both databases, refuses the same way and writes nothing, not even the schema."""
    chosen = resolve_states(states)
    tables_to_copy(Base.metadata)  # a table nobody classified stops this copy too
    if not dry_run:
        init_db(target)
    with source.connect() as read, target.connect() as write:
        present = set(inspect(write).get_table_names())
        plan = _plan_states(read, write, chosen, present)
        if dry_run:
            deleted = {
                name: {
                    state: sum(plan.target_counts[name].get(ccn, 0) for ccn in ccns)
                    for state, ccns in plan.by_state().items()
                }
                for name in STATE_REPLACED
            }
            write.rollback()
        else:
            deleted = _apply_states(read, write, plan, batch_size)
            write.commit()
    return _state_report(plan, deleted, dry_run)
