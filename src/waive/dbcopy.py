"""Copy the local database into another one, in practice the production PostgreSQL (spec §14):
the atlas, its sources, the de-identified learning tables and the spend history the budget
governor counts against (spec §15). Personal data never leaves this way (spec §11).

`copy_states` copies less: the atlas rows of the hospitals in chosen states, into a database that
keeps everything else it has. It never writes the nine states the live site scouts itself."""

import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime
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
    tuple_,
    update,
)
from sqlalchemy.engine import URL, Connection, Engine, make_url
from sqlalchemy.exc import ArgumentError

from waive.atlas.discover import CONFIRMED_CONFIDENCE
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
        "atlas_holds",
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


class HospitalsOnHold(RuntimeError):
    """The target holds hospitals (`waive atlas hold`); replacing its atlas would publish their
    sheets again, so they are released there first."""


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
    """`message` with `url`, its password and its user name, each as typed and as decoded,
    replaced by ***. For printing an error a driver raised: psycopg names the user in a failed
    login ('password authentication failed for user "copier"'). The user name goes only where
    it stands as a whole word, so a database or host name that contains it stays readable."""
    secrets, users = {url}, set()
    typed = re.search(r"//([^/@:]*)(?::([^@/]*))?@", url)
    if typed:
        users.add(typed.group(1))
        secrets.add(typed.group(2) or "")
    with suppress(ArgumentError):
        parsed = make_url(url)
        secrets.add(parsed.password or "")
        users.add(parsed.username or "")
    for secret in sorted(filter(None, secrets), key=len, reverse=True):
        message = message.replace(secret, "***")
    for user in sorted(filter(None, users), key=len, reverse=True):
        message = re.sub(rf"(?<![\w.+-]){re.escape(user)}(?![\w.+-])", "***", message)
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


def reset_sequences(
    connection: Connection, tables: Iterable[Table], *, forward_only: bool = False
) -> list[str]:
    """On PostgreSQL, move each integer primary key's sequence past the highest id in its table:
    rows inserted with their own ids leave the sequence behind, and the app's next insert would
    collide with one. Returns the statements run; none elsewhere, as SQLite takes the next id
    from the table itself.

    `forward_only`, for a database the app is writing to: the sequence is set only while it is
    behind the table (its last value below the highest id). One level with the table or past it
    is never touched, so a value another session has just taken from it, committed or not, is
    never handed out again."""
    if connection.dialect.name != "postgresql":
        return []
    quote = connection.dialect.identifier_preparer.quote
    statements = []
    for table in tables:
        keys = list(table.primary_key.columns)
        if len(keys) != 1 or not isinstance(keys[0].type, Integer):
            continue  # text and composite keys have no sequence
        name, column = table.name, keys[0].name  # our own metadata, not input
        sequence = f"pg_get_serial_sequence('{name}', '{column}')"
        highest = f"COALESCE((SELECT MAX({quote(column)}) FROM {quote(name)}), 0)"
        statement = f"SELECT setval({sequence}, {highest} + 1, false)"
        if forward_only:
            last = f"COALESCE(pg_sequence_last_value({sequence}::regclass), 0)"
            statement += f" WHERE {highest} > {last}"
        statements.append(statement)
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
        holds = by_name["atlas_holds"]
        if "atlas_holds" in present and (
            held := sorted(write.scalars(select(holds.c.ccn).where(holds.c.released_at.is_(None))))
        ):
            raise HospitalsOnHold(
                f"the target has {len(held)} hospital(s) on hold: {', '.join(held[:20])}; "
                "release them there first (waive atlas release)"
            )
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
# Diffed per hospital: rows only the source has are inserted, rows only the target has deleted,
# rows alike on both sides left where they are.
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
# Review items the live site files itself from what its readers do (learning/triage.py,
# learning/evidence.py, learning/scoreboard.py, cases/service.py): the target's are never
# deleted and the source's never copied. Every other kind is the atlas pipeline's.
LIVE_REVIEW_KINDS = frozenset(
    {"rescout_request", "accountability_flag", "priority_recheck", "scout_request"}
)
# The tables whose integer ids the target assigns; their sequences move before the inserts.
ASSIGNED_ID_TABLES = ("sheets", "review_items")
# Values per `IN (...)` list: SQLite's oldest limit is 999 parameters a statement.
IN_LIST = 500
# What a state copy does with its writes: none, made and rolled back, or committed.
DRY_RUN, REHEARSAL, COPY = "dry run", "rehearsal", "copy"
KEPT_CONFIRMED = "confirmed on the target"
KEPT_NO_VALUE = "the source has no value"
KEPT_LIVE = "the live site's own"
KEPT_DECISION = "the admin's website decision"


class StatesRefused(ValueError):
    """The states asked for cannot be copied: none, an unknown code, or a scouted state."""


class SourceRefused(ValueError):
    """The source is not a SQLite file. A state copy reads this machine's atlas, never another
    server: pointed at the live database as its source, it would copy that database backwards."""


class SchemaMismatch(RuntimeError):
    """The target lacks tables or columns the models define. A state copy never changes a
    schema: the image that has them is deployed there first."""


class DocumentConflict(RuntimeError):
    """A document the copy needs is held by the target under the same id with another hash, or
    by neither database."""


class TargetOnlyRows(RuntimeError):
    """The target holds rows of a chosen hospital that the source lacks: work done there, so
    replacing them has to be asked for."""


class TargetOnlySheets(TargetOnlyRows):
    """Sheet versions only the target holds (built there), and maybe review items too."""


class TargetOnlyItems(TargetOnlyRows):
    """Review items only the target holds: filed there by the admin console or a rebuild."""


class TargetChanged(RuntimeError):
    """A row the plan read was gone when the copy came to delete it: something else is writing
    the target. Nothing is committed."""


class StateGuardError(RuntimeError):
    """A write would reach a hospital outside the chosen states. Nothing is committed."""


@dataclass(frozen=True)
class RowDiff:
    """One hospital's rows in one table: alike on both sides and left alone, only in the source
    (inserted), only in the target (deleted), only in the target but kept (the live site's own
    items), and alike but written again (deleted and inserted) to keep the source's order."""

    identical: int = 0
    source_only: int = 0
    target_only: int = 0
    kept: int = 0
    rewritten: int = 0


@dataclass(frozen=True)
class WebsiteChange:
    """A hospital's website on the target (old) and in the source (new). `reason` says why the
    target's was kept; empty when the source's is written."""

    ccn: str
    old_domain: str | None
    old_confidence: float | None
    new_domain: str | None
    new_confidence: float | None
    reason: str = ""


@dataclass(frozen=True)
class TargetOnlyItem:
    """A review item only the target has: deleted by the copy, or kept, `kept` saying why (the
    live site's own, or the admin's website decision)."""

    ccn: str
    kind: str
    status: str
    created_at: str  # ISO 8601, UTC
    kept: str = ""


@dataclass(frozen=True)
class TargetOnlySheet:
    """A sheet version only the target has: none of the source's versions of that hospital is
    the same row."""

    ccn: str
    version: int
    status: str
    created_at: str  # ISO 8601, UTC


@dataclass(frozen=True)
class StateCopyReport:
    """What a state copy changed in the target, what a rehearsal changed and rolled back, or
    what a dry run would change. Every per-state count has every chosen state, zeros included."""

    states: tuple[str, ...]
    state_of: dict[str, str] = field(default_factory=dict)  # source CCN -> state
    diff: dict[str, dict[str, RowDiff]] = field(default_factory=dict)  # table -> CCN -> diff
    website_changes: tuple[WebsiteChange, ...] = ()
    websites_kept: tuple[WebsiteChange, ...] = ()
    hospitals_added: tuple[str, ...] = ()
    documents_added: int = 0
    documents_present: int = 0  # linked documents the target already held, same id and hash
    target_only_items: tuple[TargetOnlyItem, ...] = ()
    target_only_sheets: tuple[TargetOnlySheet, ...] = ()
    allow_target_only_sheets: bool = False
    allow_target_only_items: bool = False
    # Left alone, website and rows: the target's admin rejected the source's website there, or
    # confirmed another (websites_kept says which).
    hospitals_skipped: tuple[str, ...] = ()
    source_live_items: int = 0  # the source's own live-site review items, never copied
    newly_public: tuple[str, ...] = ()  # newest version published here, not on the target
    no_longer_public: tuple[str, ...] = ()  # newest version published on the target, not here
    target_only_hospitals: int = 0  # target hospitals in the states the source lacks
    target_extra_columns: tuple[str, ...] = ()  # in the target's schema, not in the models
    mode: str = COPY

    @property
    def refused_sheets(self) -> bool:
        """Whether a real run stops at the sheets only the target holds."""
        return bool(self.target_only_sheets) and not self.allow_target_only_sheets

    @property
    def deleted_items(self) -> tuple[TargetOnlyItem, ...]:
        return tuple(entry for entry in self.target_only_items if not entry.kept)

    @property
    def refused_items(self) -> bool:
        """Whether a real run stops at the review items only the target holds and would delete."""
        return bool(self.deleted_items) and not self.allow_target_only_items

    @property
    def refuses(self) -> bool:
        return self.refused_sheets or self.refused_items

    def _per_state(self, table: str, count: str) -> dict[str, int]:
        counts = dict.fromkeys(self.states, 0)
        for ccn, diff in self.diff.get(table, {}).items():
            counts[self.state_of[ccn]] += getattr(diff, count)
        return counts

    @property
    def inserted(self) -> dict[str, dict[str, int]]:
        return {name: self._per_state(name, "source_only") for name in STATE_REPLACED}

    @property
    def deleted(self) -> dict[str, dict[str, int]]:
        return {name: self._per_state(name, "target_only") for name in STATE_REPLACED}

    @property
    def identical(self) -> dict[str, dict[str, int]]:
        return {name: self._per_state(name, "identical") for name in STATE_REPLACED}

    @property
    def rewritten(self) -> dict[str, dict[str, int]]:
        return {name: self._per_state(name, "rewritten") for name in STATE_REPLACED}

    @property
    def hospitals_updated(self) -> dict[str, int]:
        counts = dict.fromkeys(self.states, 0)
        for change in self.website_changes:
            counts[self.state_of[change.ccn]] += 1
        return counts

    @property
    def hospitals_inserted(self) -> dict[str, int]:
        counts = dict.fromkeys(self.states, 0)
        for ccn in self.hospitals_added:
            counts[self.state_of[ccn]] += 1
        return counts

    @property
    def ccns(self) -> dict[str, tuple[str, ...]]:
        """The CCNs whose target rows change, by state; states without one are left out."""
        touched = {change.ccn for change in self.website_changes} | set(self.hospitals_added)
        for per_ccn in self.diff.values():
            touched.update(
                ccn
                for ccn, diff in per_ccn.items()
                if diff.source_only or diff.target_only or diff.rewritten
            )
        grouped: dict[str, list[str]] = {}
        for ccn in sorted(touched):
            grouped.setdefault(self.state_of[ccn], []).append(ccn)
        return {state: tuple(grouped[state]) for state in self.states if state in grouped}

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


def _by_key(table: Table) -> Callable[[Mapping[str, Any]], tuple[Any, ...]]:
    names = [column.name for column in table.primary_key.columns]
    return lambda row: tuple(row[name] for name in names)


def _rows_for(connection: Connection, table: Table, ccns: Sequence[str]) -> list[dict[str, Any]]:
    """`table`'s rows for these hospitals, in primary-key order."""
    found: list[dict[str, Any]] = []
    for chunk in _chunks(ccns):
        query = select(table).where(table.c.ccn.in_(chunk))
        found.extend(dict(row) for row in connection.execute(query).mappings())
    return sorted(found, key=_by_key(table))


def _source_rows(connection: Connection, table: Table, ccns: Sequence[str]) -> list[dict[str, Any]]:
    """The source's rows: the target assigns new ids in the source's primary-key order."""
    return _rows_for(connection, table, ccns)


def _hashes(connection: Connection, ids: Sequence[str]) -> dict[str, str]:
    docs = Base.metadata.tables["source_docs"]
    found: dict[str, str] = {}
    for chunk in _chunks(ids):
        query = select(docs.c.id, docs.c.sha256).where(docs.c.id.in_(chunk))
        found.update(dict(connection.execute(query).all()))
    return found


def _stamp(value: Any) -> str:
    """A value as the row comparison and the report write it: timestamps in UTC."""
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return moment.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _contents(table: Table) -> Callable[[Mapping[str, Any]], str]:
    """A row's content, whatever its database: its own integer id left out, text as PostgreSQL
    keeps it, timestamps in UTC, JSON with its keys sorted. Two rows alike are the same row."""
    texts, stamps = _portable_columns(table)
    assigned = _assigned_key(table)

    def content(row: Mapping[str, Any]) -> str:
        values = _portable(row, texts, stamps)
        values.pop(assigned, None)
        return json.dumps(values, sort_keys=True, default=_stamp)

    return content


@dataclass
class _TableDiff:
    """One table's diff over the chosen hospitals, with the rows it writes."""

    per_ccn: dict[str, RowDiff]
    inserts: list[dict[str, Any]]  # source rows, in source primary-key order, rewrites included
    deletes: list[dict[str, Any]]  # target rows only it has, as the plan read them
    kept: list[dict[str, Any]]  # target rows only it has and keeps (the live site's items)
    rewrites: list[dict[str, Any]] = field(default_factory=list)  # target rows written again


def _diff_rows(
    table: Table,
    source: list[dict[str, Any]],
    target: list[dict[str, Any]],
    kept: list[dict[str, Any]] | None = None,
    keep_order: bool = False,
    keep_if: Callable[[Mapping[str, Any]], bool] | None = None,
) -> _TableDiff:
    """Match the target's rows to the source's by content, repeats counted (both lists in
    primary-key order). With `keep_order`, a hospital's rows the target has alike stay only while
    they run in the source's order ahead of everything new: from the first row that differs on,
    the source's rows are all inserted, alike ones written again, so the ids the target assigns
    keep the source's order. Readers take the newest item of a kind by id (`stored_ruling`,
    `stored_findings`): an older ruling inserted after a newer one kept would win."""
    content = _contents(table)
    key = _by_key(table)
    waiting: dict[str, list[dict[str, Any]]] = {}
    for row in target:
        waiting.setdefault(content(row), []).append(row)
    pairs = []
    for row in source:
        alike = waiting.get(content(row))
        pairs.append((row, alike.pop(0) if alike else None))
    deletes = sorted((row for rows in waiting.values() for row in rows), key=key)
    kept = list(kept or [])
    if keep_if is not None:  # target-only rows that stay all the same
        kept += [row for row in deletes if keep_if(row)]
        deletes = [row for row in deletes if not keep_if(row)]
    identical: Counter[str] = Counter()
    rewritten: Counter[str] = Counter()
    inserts, rewrites = [], []
    last: dict[str, tuple[Any, ...]] = {}  # per hospital, the key of the last row left alone
    broken: set[str] = set()  # hospitals whose rows are written from here on
    for row, twin in pairs:
        ccn = row["ccn"]
        in_order = ccn not in broken and (ccn not in last or key(twin or row) > last[ccn])
        if twin is not None and (not keep_order or in_order):
            identical[ccn] += 1
            last[ccn] = key(twin)
            continue
        inserts.append(row)
        broken.add(ccn)
        if twin is not None:
            rewritten[ccn] += 1
            rewrites.append(twin)
    added = Counter(row["ccn"] for row in inserts)
    gone = Counter(row["ccn"] for row in deletes)
    held = Counter(row["ccn"] for row in kept)
    per_ccn = {
        ccn: RowDiff(
            identical[ccn], added[ccn] - rewritten[ccn], gone[ccn], held[ccn], rewritten[ccn]
        )
        for ccn in sorted(set(identical) | set(added) | set(gone) | set(held))
    }
    return _TableDiff(per_ccn, inserts, deletes, kept, rewrites)


def _website(
    source: Mapping[str, Any], target: Mapping[str, Any], rejected: Collection[str] = ()
) -> tuple[WebsiteChange | None, bool]:
    """The website change the source would make on the target, `reason` set when the target's is
    kept, and whether the hospital is skipped altogether. Kept: a domain an admin confirmed there
    (confidence 1.0) is never changed or lowered; a domain an admin rejected there (`rejected`,
    from its `domain` items, as `discover.rejected_domains` reads them) is never written back; a
    value the target has is never blanked. Skipped, rows and all: the source's domain was
    rejected there, or another domain confirmed there, so its sheets and links were scouted from
    a site the admin ruled against. (None, False) when both sides agree."""
    old = tuple(target[name] for name in HOSPITAL_ATLAS_FIELDS)
    new = tuple(source[name] for name in HOSPITAL_ATLAS_FIELDS)
    domain = source["website_domain"]
    if domain and domain in rejected:
        return WebsiteChange(source["ccn"], *old, *new, f"the admin rejected {domain}"), True
    if old == new:
        return None, False
    change = WebsiteChange(source["ccn"], *old, *new)
    if target["domain_confidence"] == CONFIRMED_CONFIDENCE:
        return replace(change, reason=KEPT_CONFIRMED), domain != target["website_domain"]
    if any(value is None and had is not None for had, value in zip(old, new, strict=True)):
        return replace(change, reason=KEPT_NO_VALUE), False
    return change, False


def _website_decision(row: Mapping[str, Any]) -> bool:
    """A review item recording the admin's ruling on the website (`confirm_domain`'s
    `website_confirmed`, `set_website`'s `website_set`, `clear_wrong_domain`'s `domain` item
    naming what it cleared): the website a copy keeps rests on it, and discovery reads the
    rejections, so it is never deleted."""
    detail = row["detail"] if isinstance(row["detail"], Mapping) else {}
    return row["kind"] in ("website_confirmed", "website_set") or (
        row["kind"] == "domain" and bool(detail.get("cleared"))
    )


def _public(sheets: list[dict[str, Any]]) -> set[str]:
    """The hospitals whose newest sheet version is published (repo.published_sheet)."""
    newest: dict[str, dict[str, Any]] = {}
    for row in sheets:
        if row["ccn"] not in newest or row["version"] > newest[row["ccn"]]["version"]:
            newest[row["ccn"]] = row
    return {ccn for ccn, row in newest.items() if row["status"] == "published"}


def _schema(write: Connection) -> tuple[str, ...]:
    """The target's columns the models lack. Refuses a target that lacks a table or a column
    the copy writes: it never adds one (`init_db` is the deployed image's job)."""
    inspector = inspect(write)
    present = set(inspector.get_table_names())
    missing: list[str] = []
    extra: list[str] = []
    for name in STATE_TABLES:
        if name not in present:
            missing.append(name)
            continue
        model = Base.metadata.tables[name]
        have = {column["name"] for column in inspector.get_columns(name)}
        missing.extend(
            f"{name}.{column.name}" for column in model.columns if column.name not in have
        )
        extra.extend(f"{name}.{column}" for column in sorted(have - set(model.columns.keys())))
    if missing:
        raise SchemaMismatch(f"the target lacks {', '.join(missing)}: deploy the image first")
    return tuple(extra)


@dataclass
class _StatePlan:
    """Everything a state copy reads before it writes anything, and the writes it decided."""

    states: tuple[str, ...]
    state_of: dict[str, str]  # source CCN -> state
    hospital_inserts: list[dict[str, Any]]
    hospital_updates: list[dict[str, Any]]
    documents_to_add: list[str]
    tables: dict[str, _TableDiff]
    report: StateCopyReport


def _plan_states(
    read: Connection,
    write: Connection,
    states: tuple[str, ...],
    allow_target_only_sheets: bool,
    allow_target_only_items: bool,
) -> _StatePlan:
    """Read both databases and decide every write, refusing before any is made."""
    extra = _schema(write)
    tables = Base.metadata.tables
    hospitals = tables["hospitals"]
    ordered = select(hospitals).where(hospitals.c.state.in_(states)).order_by(hospitals.c.ccn)
    source_hospitals = [dict(row) for row in read.execute(ordered).mappings()]
    state_of = {row["ccn"]: row["state"] for row in source_hospitals}
    ccns = sorted(state_of)

    current = {row["ccn"]: row for row in _rows_for(write, hospitals, ccns)}
    in_states = select(hospitals.c.ccn).where(hospitals.c.state.in_(states))
    target_only_hospitals = len(set(write.scalars(in_states)) - set(state_of))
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
    read_source = {name: _source_rows(read, tables[name], ccns) for name in STATE_REPLACED}
    read_target = {name: _rows_for(write, tables[name], ccns) for name in STATE_REPLACED}
    rejected: dict[str, set[str]] = {}
    for row in read_target["review_items"]:
        detail = row["detail"] if isinstance(row["detail"], Mapping) else {}
        if row["kind"] == "domain" and detail.get("cleared"):
            rejected.setdefault(row["ccn"], set()).add(detail["cleared"])
    websites, skipped = [], set()
    for row in source_hospitals:
        if row["ccn"] not in current:
            continue
        found, skip = _website(row, current[row["ccn"]], rejected.get(row["ccn"], set()))
        if found is not None:
            websites.append(found)
        if skip:
            skipped.add(row["ccn"])
    # A hospital on hold there (`waive atlas hold`) keeps its rows: a copy would publish it again.
    holds = tables["atlas_holds"]
    for chunk in _chunks(ccns):
        open_holds = holds.c.released_at.is_(None) & holds.c.ccn.in_(chunk)
        skipped.update(write.scalars(select(holds.c.ccn).where(open_holds)))
    changes = tuple(
        change for change in websites if not change.reason and change.ccn not in skipped
    )
    by_ccn = {row["ccn"]: row for row in source_hospitals}
    updates = [
        {"ccn": change.ccn, "updated_at": by_ccn[change.ccn]["updated_at"]}
        | {name: by_ccn[change.ccn][name] for name in HOSPITAL_ATLAS_FIELDS}
        for change in changes
    ]
    for rows in (*read_source.values(), *read_target.values()):
        rows[:] = [row for row in rows if row["ccn"] not in skipped]

    diffs: dict[str, _TableDiff] = {}
    source_live = 0
    for name in STATE_REPLACED:
        source, target = read_source[name], read_target[name]
        kept: list[dict[str, Any]] = []
        if name == "review_items":
            source_live = sum(row["kind"] in LIVE_REVIEW_KINDS for row in source)
            source = [row for row in source if row["kind"] not in LIVE_REVIEW_KINDS]
            kept = [row for row in target if row["kind"] in LIVE_REVIEW_KINDS]
            target = [row for row in target if row["kind"] not in LIVE_REVIEW_KINDS]
            diffs[name] = _diff_rows(tables[name], source, target, kept, True, _website_decision)
        else:
            diffs[name] = _diff_rows(tables[name], source, target)
    target_only_sheets = tuple(
        TargetOnlySheet(row["ccn"], row["version"], row["status"], _stamp(row["created_at"]))
        for row in sorted(diffs["sheets"].deletes, key=lambda row: (row["ccn"], row["version"]))
    )
    items = [(row, "") for row in diffs["review_items"].deletes]
    items += [
        (row, KEPT_LIVE if row["kind"] in LIVE_REVIEW_KINDS else KEPT_DECISION)
        for row in diffs["review_items"].kept
    ]
    target_only_items = tuple(
        TargetOnlyItem(row["ccn"], row["kind"], row["status"], _stamp(row["created_at"]), why)
        for row, why in sorted(items, key=lambda pair: (pair[0]["ccn"], pair[0]["id"]))
    )
    # Copied, a chosen hospital's sheets are the source's: target-only ones go or stop the copy.
    public_now = _public(read_target["sheets"])
    public_after = _public(read_source["sheets"])

    linked = sorted({row["source_id"] for row in read_source["hospital_sources"]})
    held = _hashes(read, linked)
    there = _hashes(write, linked)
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
    to_add = sorted(held.keys() - there.keys())
    report = StateCopyReport(
        states=states,
        state_of=state_of,
        diff={name: diff.per_ccn for name, diff in diffs.items()},
        website_changes=changes,
        websites_kept=tuple(change for change in websites if change.reason),
        hospitals_added=tuple(row["ccn"] for row in inserts),
        documents_added=len(to_add),
        documents_present=len(there),
        target_only_items=target_only_items,
        target_only_sheets=target_only_sheets,
        allow_target_only_sheets=allow_target_only_sheets,
        allow_target_only_items=allow_target_only_items,
        hospitals_skipped=tuple(sorted(skipped)),
        source_live_items=source_live,
        newly_public=tuple(sorted(ccn for ccn in public_after - public_now if ccn in state_of)),
        no_longer_public=tuple(sorted(ccn for ccn in public_now - public_after if ccn in state_of)),
        target_only_hospitals=target_only_hospitals,
        target_extra_columns=extra,
    )
    return _StatePlan(states, state_of, inserts, updates, to_add, diffs, report)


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


def _delete_planned(write: Connection, table: Table, rows: list[dict[str, Any]]) -> None:
    """Delete exactly the rows the plan read, by primary key: a row another session added since
    stays. One already gone means something else writes the target, and stops the copy."""
    keys = list(table.primary_key.columns)
    gone = 0
    for batch in _chunks(rows):
        if len(keys) == 1:
            where = keys[0].in_([row[keys[0].name] for row in batch])
        else:
            where = tuple_(*keys).in_([tuple(row[key.name] for key in keys) for row in batch])
        gone += write.execute(delete(table).where(where)).rowcount
    if gone != len(rows):
        raise TargetChanged(
            f"{table.name}: {len(rows) - gone} of the {len(rows)} row(s) the copy was to delete "
            "were already gone; something else is writing the target"
        )


def _apply_states(read: Connection, write: Connection, plan: _StatePlan, batch_size: int) -> None:
    """Make the plan's writes on `write`, uncommitted. Ends with `_guard_states` over every CCN
    it wrote a row for."""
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

    for name in STATE_REPLACED:
        doomed = [*plan.tables[name].deletes, *plan.tables[name].rewrites]
        _delete_planned(write, tables[name], doomed)
        written.update(row["ccn"] for row in doomed)
    # Ids the target assigns come from its sequences: one left behind the table would collide.
    reset_sequences(write, [tables[name] for name in ASSIGNED_ID_TABLES], forward_only=True)
    for name in STATE_REPLACED:
        table = tables[name]
        texts, stamps = _portable_columns(table)
        assigned = _assigned_key(table)
        for batch in _chunks(plan.tables[name].inserts, batch_size):
            payload = [_portable(row, texts, stamps) for row in batch]
            for row in payload:
                row.pop(assigned, None)
            write.execute(insert(table), payload)
            written.update(row["ccn"] for row in payload)
    _guard_states(write, written, plan.states)


def _refusal(report: StateCopyReport) -> TargetOnlyRows:
    """The error a real run or a rehearsal stops with, naming every row only the target holds
    that the copy would replace without being asked."""
    parts = []
    if report.refused_sheets:
        sheets = ", ".join(f"{sheet.ccn} v{sheet.version}" for sheet in report.target_only_sheets)
        parts.append(
            f"{len(report.target_only_sheets)} sheet version(s) the source lacks: {sheets} "
            "(allow_target_only_sheets, --allow-target-only-sheets, replaces them)"
        )
    if report.refused_items:
        items = ", ".join(f"{entry.ccn} {entry.kind}" for entry in report.deleted_items)
        parts.append(
            f"{len(report.deleted_items)} review item(s) the source lacks: {items} "
            "(allow_target_only_items, --allow-target-only-items, deletes them)"
        )
    kind = TargetOnlySheets if report.refused_sheets else TargetOnlyItems
    return kind(f"the target holds {'; and '.join(parts)}")


def copy_states(
    source: Engine,
    target: Engine,
    states: Collection[str],
    *,
    dry_run: bool = False,
    rehearse: bool = False,
    allow_target_only_sheets: bool = False,
    allow_target_only_items: bool = False,
    batch_size: int = BATCH_SIZE,
) -> StateCopyReport:
    """Make the target's atlas rows for every source hospital in `states` equal the source's,
    writing only the differences: STATE_REPLACED rows only the source has are inserted with ids
    the target assigns, rows only the target has are deleted by the keys the plan read, and rows
    alike on both sides stay. The live site's own review items (LIVE_REVIEW_KINDS) are never
    deleted or copied. A hospital takes the source's website fields and `updated_at`, unless the
    target confirmed its website (1.0) or the source would blank a value; a hospital the target
    lacks is inserted whole; none is deleted. The documents the links need are added; one the
    target holds under the same id with another hash stops the copy. STATE_LEFT_ALONE,
    EXCLUDED_TABLES, `usage_events` and every hospital outside `states` are never read or
    written.

    Refuses no states, unknown codes and the nine scouted states (`resolve_states`), a source
    that is not SQLite, a target that lacks a table or column (`_schema`: the schema is never
    changed), sheet versions only the target holds unless `allow_target_only_sheets`, and review
    items only the target holds unless `allow_target_only_items` (the live site's own and the
    admin's website decisions are kept either way). A hospital whose website the target's admin
    rejected or confirmed as another is left alone, website and rows. The
    source is read from one snapshot (and a PostgreSQL target at REPEATABLE READ), the plan
    made before any write, and the writes are one transaction on the target, checked by
    `_guard_states` before it commits: all or nothing.

    A dry run reads both databases, refuses the same way (target-only sheets are listed, not
    refused) and writes nothing. A rehearsal makes every write and rolls them back; PostgreSQL
    sequences, which no transaction undoes, keep the values it took."""
    if dry_run and rehearse:
        raise ValueError("a dry run or a rehearsal, not both")
    chosen = resolve_states(states)
    if source.dialect.name != "sqlite":
        raise SourceRefused(
            f"the source is {source.dialect.name}: a state copy reads this machine's SQLite "
            "atlas, never another server"
        )
    tables_to_copy(Base.metadata)  # a table nobody classified stops this copy too
    mode = DRY_RUN if dry_run else REHEARSAL if rehearse else COPY
    with source.connect() as read, target.connect() as write:
        read.exec_driver_sql("BEGIN")  # one snapshot of the source for the plan and the writes
        if write.dialect.name == "postgresql":
            # One snapshot of the target too: a row another session changes after the plan read
            # it makes the copy fail and roll back rather than write over that change.
            write.execution_options(isolation_level="REPEATABLE READ")
        plan = _plan_states(read, write, chosen, allow_target_only_sheets, allow_target_only_items)
        report = replace(plan.report, mode=mode)
        if report.refuses and not dry_run:
            raise _refusal(report)
        if dry_run:
            write.rollback()
            return report
        _apply_states(read, write, plan, batch_size)
        if rehearse:
            write.rollback()
        else:
            write.commit()
    return report
