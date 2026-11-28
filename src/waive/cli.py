"""Command-line entry point: `uv run waive ...`."""

import getpass
import json
import socket
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import typer
from rich.console import Console
from rich.table import Table
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from waive.ai.client import AIClient
from waive.atlas import repo
from waive.atlas.corrections import (
    CorrectionRefused,
    apply_corrections,
    corrections_file,
    load_corrections,
)
from waive.atlas.discover import set_website
from waive.atlas.eve_import import load_decisions, set_eve_websites
from waive.atlas.eve_refetch import (
    MISSING_SOURCES,
    REFETCHED_LIST,
    RefetchReport,
    load_missing,
    merge_refetched,
    plan_refetch,
    run_refetch,
)
from waive.atlas.findings import finding_lines, findings_file, load_findings, record_findings
from waive.atlas.holds import approve_sheet, hold, release
from waive.atlas.metrics import atlas_metrics, national_report, write_national_report
from waive.atlas.overlays import run_overlay
from waive.atlas.pipeline import (
    build_hospital,
    build_state,
    coverage_report,
    recheck_sheets,
    withdraw_rejected,
)
from waive.atlas.publish import export_state, export_tender
from waive.atlas.refresh import refresh_hospital
from waive.atlas.registry import seed_all_states, seed_state
from waive.atlas.schedule import (
    build_queue,
    credits_per_hospital,
    run_once,
    scheduler_states,
)
from waive.atlas.schema import ProcedureSheet
from waive.atlas.scout import Downloader
from waive.atlas.selfcheck import SCOPE as SELFCHECK_SCOPE
from waive.atlas.selfcheck import selfcheck
from waive.atlas.skiplist import EVE_SKIP, SKIP_LIST, file_skip_items, load_skip_list
from waive.atlas.tavily_gateway import make_tavily_gateway
from waive.atlas.website_confirm import (
    CONFIRMED_LIST,
    ConfirmReport,
    candidates,
    planned_credits,
    run_confirm,
)
from waive.auth import sessions
from waive.cases.evaluate import evaluate_corpus, write_report
from waive.cases.service import purge_cases, scrub_ssn
from waive.cases.synth import generate_corpus
from waive.cases.vault import cipher_from_settings, new_key
from waive.cloud.cli import cloud_app
from waive.config import Settings
from waive.db import init_db, make_engine, session_scope
from waive.dbcopy import (
    EVE_STATES,
    EXCLUDED_TABLES,
    SCOUTED_STATES,
    STATE_LEFT_ALONE,
    STATE_REPLACED,
    DocumentConflict,
    HospitalsOnHold,
    RowDiff,
    SchemaMismatch,
    StateCopyReport,
    StateGuardError,
    StatesRefused,
    TargetChanged,
    TargetNotEmpty,
    TargetOnlyRows,
    copy_database,
    copy_states,
    mask_url,
    redact,
    resolve_states,
    same_database,
)
from waive.demo import DEMO_DIR, forget_cases, reset_demo, seed_demo
from waive.doctor import run_checks
from waive.gallery import DEFAULT_PORT, GalleryError, run_gallery
from waive.governor import make_governor
from waive.learning.contributions import rebuild_from_sources
from waive.learning.evidence import audit_evidence, publish_reported
from waive.learning.scoreboard import queue_prechecks, scoreboard
from waive.ledger.cli import ledger_app

app = typer.Typer(no_args_is_help=True, help="Waive operations.")
console = Console()
# How much of a sheet's notes the withdraw table shows.
NOTES_CHARS = 160
# How many self-check failures are printed before the count.
SELFCHECK_SHOWN = 20


@app.callback()
def main() -> None:
    """Waive command-line tools."""


@app.command()
def doctor(
    live: bool = typer.Option(
        False, "--live", help="Also call Token Factory and Tavily (spends up to 1 Tavily credit)."
    ),
) -> None:
    """Check configuration and connectivity without printing secrets."""
    settings = Settings()
    governor = make_governor(settings)
    checks = run_checks(
        settings,
        live=live,
        ai_factory=lambda: AIClient(settings, governor),
        tavily_factory=lambda: make_tavily_gateway(settings, governor),
    )
    table = Table("Check", "Status", "Detail")
    for check in checks:
        table.add_row(check.name, check.status.upper(), check.detail)
    console.print(table)
    tavily_credits, _ = governor.summary()["tavily"]
    _, tf_usd = governor.summary()["token_factory"]
    console.print(f"Spend so far: {tavily_credits} Tavily credits, ${tf_usd:.4f} Token Factory")
    raise typer.Exit(code=1 if any(check.status == "fail" for check in checks) else 0)


@app.command()
def keygen() -> None:
    """Print fresh secrets for .env (never commit them)."""
    # Plain echo, not the Rich console: Rich wraps at 80 columns when stdout is not a terminal,
    # which split the 107-character WAIVE_TOKEN_SECRET line in `waive keygen >> .env`.
    typer.echo(f"WAIVE_VAULT_KEY={new_key()}")
    typer.echo(f"WAIVE_TOKEN_SECRET={new_key()}{new_key()}")


atlas_app = typer.Typer(no_args_is_help=True, help="Build and inspect the hospital atlas.")
app.add_typer(atlas_app, name="atlas")


def _engine(settings: Settings):
    engine = make_engine(settings.database_url)
    init_db(engine)
    return engine


@atlas_app.command("seed")
def atlas_seed(
    state: str | None = typer.Option(None, "--state", help="Two-letter state code"),
    all_states: bool = typer.Option(False, "--all-states", help="All 50 states and DC"),
) -> None:
    """Load nonprofit acute-care and critical-access hospitals from CMS into the registry.
    Free: the CMS datastore API needs no key."""
    settings = Settings()
    if not state and not all_states:
        raise typer.BadParameter("give --state XX or --all-states")
    with session_scope(_engine(settings)) as session, httpx.Client() as http:
        if state:
            report = seed_state(session, state, http)
            console.print(
                f"Fetched {report.fetched} {state.upper()} hospitals; kept {report.kept} "
                f"nonprofit acute-care/critical-access. Snapshot: {report.snapshot}"
            )
            return
        reports = seed_all_states(
            session,
            http,
            progress=lambda r: console.print(
                f"{r.state}: {r.kept}/{r.fetched} kept" + (f" — {r.error}" if r.error else "")
            ),
        )
    table = Table("State", "Fetched", "Kept", "Snapshot")
    for report in reports:
        table.add_row(
            report.state,
            str(report.fetched),
            str(report.kept),
            report.error or (report.snapshot.name if report.snapshot else ""),
        )
    table.add_row(
        "total", str(sum(r.fetched for r in reports)), str(sum(r.kept for r in reports)), ""
    )
    console.print(table)
    failed = [r.state for r in reports if r.error]
    if failed:
        console.print(f"Re-run with --state for: {', '.join(failed)}")


@atlas_app.command("build")
def atlas_build(
    state: str = typer.Option(..., "--state"),
    limit: int | None = typer.Option(None, "--limit", help="Max hospitals this run"),
    ccn: str | None = typer.Option(None, "--ccn", help="Build one hospital"),
    dual: bool = typer.Option(
        True, "--dual/--no-dual", help="Cross-check critical fields with the fast model"
    ),
    rebuild: bool = typer.Option(
        False, "--rebuild", help="Also rebuild hospitals that already have a sheet"
    ),
    reuse_sources: bool = typer.Option(
        False, "--reuse-sources", help="Re-structure from stored documents; no Tavily spend"
    ),
) -> None:
    """Discover, scout, structure, verify and publish procedure sheets. Spends Tavily credits.
    Hospitals on the skip list (the ones the Eve agent could not build) are never built. What a
    model reads is held to the owner's rulings on the Eve sheets, so a free-care value the owner
    ruled out does not come back: the ruling in the file WAIVE_EVE_DECISIONS names, or for a
    hospital the file does not name, the one `import-eve --db` stored with it."""
    settings = Settings()
    skip = load_skip_list(settings.scout_skip_list)
    if ccn and ccn in skip:
        # Before any client is made, so the refusal costs nothing. It exits 0: a batch of
        # `--state XX --ccn NNNNNN --reuse-sources` commands passes over the hospitals that are
        # on this list and on the rebuild list.
        typer.echo(f"{ccn} is on the skip list ({EVE_SKIP}: {skip[ccn].reason}); not built")
        return
    decisions = load_decisions(settings.eve_decisions)
    governor = make_governor(settings)
    ai = AIClient(settings, governor)
    gateway = make_tavily_gateway(settings, governor)
    today = datetime.now(UTC).date()
    left_out = 0
    with session_scope(_engine(settings)) as session:
        if ccn:
            results = [
                build_hospital(
                    session,
                    gateway,
                    ai,
                    ccn,
                    today,
                    dual=dual,
                    reuse_sources=reuse_sources,
                    extract_depth=settings.scout_extract_depth,
                    decision=decisions.get(ccn),
                )
            ]
        else:
            left_out = sum(row.ccn in skip for row in repo.list_hospitals(session, state=state))
            results = build_state(
                session,
                gateway,
                ai,
                state,
                today,
                limit=limit,
                dual=dual,
                only_missing=not rebuild,
                reuse_sources=reuse_sources,
                extract_depth=settings.scout_extract_depth,
                skip=skip,
                decisions=decisions,
            )
    table = Table("CCN", "Hospital", "Outcome", "Version", "Notes")
    for result in results:
        table.add_row(
            result.ccn,
            result.name,
            result.outcome,
            str(result.version or ""),
            "; ".join(result.notes)[:120],
        )
    console.print(table)
    if left_out:
        console.print(f"Skip list: {left_out} hospitals in {state.upper()} left out")
    tavily_credits, _ = governor.summary()["tavily"]
    _, tf_usd = governor.summary()["token_factory"]
    console.print(f"Spend so far: {tavily_credits} Tavily credits, ${tf_usd:.4f} Token Factory")


@atlas_app.command("overlay")
def atlas_overlay(state: str = typer.Option(..., "--state")) -> None:
    """Add cited state programs (for example the Massachusetts Health Safety Net) to sheets."""
    settings = Settings()
    governor = make_governor(settings)
    gateway = make_tavily_gateway(settings, governor)
    with session_scope(_engine(settings)) as session:
        count = run_overlay(session, gateway, state, datetime.now(UTC).date())
    console.print(f"Updated {count} sheets with {state.upper()} state programs")
    tavily_credits, _ = governor.summary()["tavily"]
    console.print(f"Spend so far: {tavily_credits} Tavily credits")


@atlas_app.command("export")
def atlas_export(
    state: str = typer.Option(..., "--state"),
    out: Path | None = typer.Option(None, "--out"),  # noqa: B008
    tender: Path | None = typer.Option(  # noqa: B008
        None,
        "--tender",
        help="Also write the snapshot Tender imports: a CSV with one row per registry hospital",
    ),
) -> None:
    """Write the latest sheets for a state as open data (CC BY 4.0); with --tender, also the
    per-state snapshot Tender imports."""
    settings = Settings()
    path = out or Path("data/atlas") / f"{state.lower()}.json"
    with session_scope(_engine(settings)) as session:
        count = export_state(session, state, path)
        hospitals = None if tender is None else export_tender(session, state, tender)
    console.print(f"Exported {count} sheets to {path}")
    if tender is not None:
        console.print(f"Exported {hospitals} hospitals for Tender to {tender}")


@atlas_app.command("recheck")
def atlas_recheck(
    state: str | None = typer.Option(None, "--state", help="One state, or every state"),
    published_only: bool = typer.Option(
        True, "--published-only/--all", help="Only published sheets (the ones that matter)"
    ),
    withdraw: bool = typer.Option(
        False,
        "--withdraw",
        help="Publish a new version of each listed sheet without the rejected fields",
    ),
) -> None:
    """List latest sheets whose stored fields the current verification rules reject. No paid
    calls: run it after a verifier change, then rebuild the listed hospitals with
    `waive atlas build --state XX --ccn NNNNNN --reuse-sources` before exporting, or pass
    --withdraw to re-verify them in place (lists cut to what their quotes name, other rejected
    fields dropped, a new version each) without any model call."""
    settings = Settings()
    if withdraw:
        with session_scope(_engine(settings)) as session:
            results = withdraw_rejected(session, state, published_only=published_only)
        table = Table("CCN", "Hospital", "Outcome", "Version", "Notes")
        for result in results:
            table.add_row(
                result.ccn,
                result.name,
                result.outcome,
                str(result.version or ""),
                "; ".join(result.notes)[:NOTES_CHARS],
            )
        console.print(table)
        republished = [result for result in results if result.outcome != "skipped"]
        console.print(
            f"{len(republished)} sheets re-verified and republished without rejected fields"
        )
        if kept := len(results) - len(republished):
            console.print(
                f"{kept} kept as the owner ruled; the conflicting readings went to the owner "
                "(open owner_ruling_conflict items)"
            )
        return
    with session_scope(_engine(settings)) as session:
        found = recheck_sheets(session, state)
    if published_only:
        found = [entry for entry in found if entry.status.value == "published"]
    table = Table("CCN", "Hospital", "State", "Status", "Field", "Reason")
    for entry in found:
        for path, reason in entry.rejected:
            table.add_row(entry.ccn, entry.name, entry.state, entry.status.value, path, reason)
    console.print(table)
    sheets = "sheet" if len(found) == 1 else "sheets"
    console.print(f"{len(found)} {sheets} with fields the current rules reject")
    rebuild = [entry for entry in found if not entry.waits_on_website]
    if rebuild:
        console.print(
            "Rebuild: "
            + "; ".join(
                f"uv run waive atlas build --state {e.state} --ccn {e.ccn} --reuse-sources"
                for e in rebuild
            )
        )
    if waiting := len(found) - len(rebuild):
        one = waiting == 1
        console.print(
            f"{waiting} {'sheet waits' if one else 'sheets wait'} only on an unconfirmed website "
            "(a rebuild would be held again): `uv run waive atlas recheck --withdraw` holds "
            f"{'it' if one else 'them'}, then Confirm website or Wrong website in the admin "
            "console (/admin/review)"
        )


@atlas_app.command("selfcheck")
def atlas_selfcheck(
    state: str | None = typer.Option(None, "--state", help="One state, or every state"),
    directory: Path | None = typer.Option(  # noqa: B008
        None, "--dir", help="Read the state exports here (data/atlas) instead of the database"
    ),
) -> None:
    """Score every published sheet at household sizes 1 to 8, just below, at and just above each
    of its own income limits, and fail when the evaluator's answer is not the sheet's own (wrong
    band, or the wrong household size's poverty guideline). No paid calls, nothing written."""
    started = time.perf_counter()
    if directory is not None:
        files = [directory / f"{state.lower()}.json"] if state else sorted(directory.glob("*.json"))
        sheets = [
            ProcedureSheet.model_validate(sheet)
            for path in files
            if path.exists()
            for sheet in json.loads(path.read_text(encoding="utf-8"))["sheets"]
        ]
    else:
        with session_scope(_engine(Settings())) as session:
            sheets = [
                found[0]
                for hospital in repo.list_hospitals(session, state=state)
                if (found := repo.published_sheet(session, hospital.ccn)) is not None
            ]
    report = selfcheck(sheets)
    seconds = time.perf_counter() - started
    typer.echo(SELFCHECK_SCOPE)
    for failure in report.failures[:SELFCHECK_SHOWN]:
        typer.echo(
            f"FAIL {failure.ccn} household of {failure.size}: expected {failure.expected}, "
            f"got {failure.got}"
        )
    if len(report.failures) > SELFCHECK_SHOWN:
        typer.echo(f"... and {len(report.failures) - SELFCHECK_SHOWN} more")
    typer.echo(
        f"{report.sheets} published sheets, {report.cases} cases (household sizes 1 to 8), "
        f"{len(report.failures)} failed, {seconds:.1f} s"
    )
    if not report.ok:
        typer.echo("Self-check failed." if report.cases else "Self-check failed: nothing to check.")
        raise typer.Exit(1)


@atlas_app.command("record-findings")
def atlas_record_findings(
    file: Path | None = typer.Option(  # noqa: B008
        None,
        "--file",
        help="Upheld audit findings JSON (default WAIVE_AUDIT_FINDINGS, "
        "data/atlas-audit/_findings.json)",
    ),
    shipped: str | None = typer.Option(
        None, "--shipped", help="A findings file shipped with Waive instead: ma-2026-11-27"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print what would be recorded; write nothing"
    ),
) -> None:
    """Keep the upheld audit findings with their hospitals: a resolved audit_finding item for
    each finding that is not already its hospital's newest on that field, so a rerun records
    nothing and a revised finding is recorded and wins. Every later
    verification of those sheets reads them (a build, `waive atlas recheck` and `--withdraw`, the
    admin's Confirm website), and rejects a field for as long as it quotes the words its finding
    was upheld on. Prints a line per finding first. Run `waive atlas recheck --withdraw` next to
    take the fields off the sheets now. No paid calls."""
    settings = Settings()
    if file is not None and shipped is not None:
        raise typer.BadParameter("give --file or --shipped, not both")
    path = findings_file(shipped) if shipped else file or settings.audit_findings
    if not path.exists():
        typer.echo(f"no audit findings file at {path}; nothing recorded")
        raise typer.Exit(code=1)
    try:
        findings = load_findings(path)
    except (OSError, ValueError) as error:
        # A damaged file must not quietly mean "no findings", nor end in a traceback.
        typer.echo(f"cannot read the audit findings file {path}: {' '.join(str(error).split())}")
        raise typer.Exit(code=1) from None
    with session_scope(_engine(settings)) as session:
        for line in finding_lines(session, findings):
            typer.echo(line)
        recorded = record_findings(session, findings)
        if dry_run:
            session.rollback()
    if dry_run:
        typer.echo(f"would record {recorded} audit findings from {path}")
        typer.echo("Dry run: nothing was written.")
    else:
        typer.echo(f"recorded {recorded} audit findings from {path}")


@atlas_app.command("import-eve")
def atlas_import_eve(
    draft_dir: Path = typer.Option(  # noqa: B008
        ..., "--dir", help="Folder of <STATE>/<CCN>.json drafts from the Eve waive-agent"
    ),
    out: Path = typer.Option(  # noqa: B008
        Path("data/atlas-eve"), "--out", help="Where the per-state draft exports go"
    ),
    seed_dir: Path = typer.Option(Path("data/seed"), "--seed-dir"),  # noqa: B008
    db: bool = typer.Option(
        False, "--db/--no-db", help="Also store each sheet as a version 1 draft in the database"
    ),
    state: str | None = typer.Option(None, "--state", help="Only this state"),
    sources_dir: Path | None = typer.Option(  # noqa: B008
        None, "--sources-dir", help="Folder of <source id>.txt documents to store with the sheets"
    ),
    decisions: Path | None = typer.Option(  # noqa: B008
        None,
        "--decisions",
        help="Owner decisions JSON from the review page (default data/atlas-eve/_decisions.json)",
    ),
    skip_path: Path = typer.Option(  # noqa: B008
        SKIP_LIST,
        "--skip",
        help="Skip list JSON of the hospitals Eve could not build; with --db each gets an "
        "eve-skip review item",
    ),
) -> None:
    """Convert Eve waive-agent drafts into draft procedure sheets: validates against the schema,
    writes data/atlas-eve/<state>.json with review notes, and optionally stores them as drafts
    (with --db also an eve-skip review item for each hospital on the skip list, and a resolved
    owner_ruling item for each owner decision, which every later rebuild of that hospital reads)."""
    from waive.atlas import eve_import

    today = datetime.now(UTC).date()
    drafts = eve_import.read_drafts(draft_dir, (state.upper(),) if state else None)
    decisions_path = decisions or Path("data/atlas-eve/_decisions.json")
    decided = eve_import.load_decisions(decisions_path)
    seeds: dict[str, dict[str, dict[str, Any]]] = {}
    results = []
    for draft in drafts:
        st = str((draft.get("hospital") or {}).get("state", "")).upper()
        if st not in seeds:
            seeds[st] = eve_import.load_seed(seed_dir, st)
        ccn = str((draft.get("hospital") or {}).get("ccn", ""))
        results.append(eve_import.convert_draft(draft, seeds[st].get(ccn), today, decided.get(ccn)))
    counts = eve_import.write_exports(results, out, today)
    report = eve_import.write_report(results, out, today)
    converted = sum(counts.values())
    typer.echo(
        f"converted {converted} of {len(results)} drafts into {len(counts)} state files under {out}; "
        f"{len(decided)} owner decisions applied; report {report}"
    )
    if db:
        settings = Settings()
        skip = load_skip_list(skip_path)
        with session_scope(_engine(settings)) as session:
            stored = eve_import.import_to_db(session, results, seeds, sources_dir)
            filed = file_skip_items(session, skip)
            ruled = eve_import.record_owner_rulings(session, decided)
            session.commit()
        typer.echo(f"stored {stored} draft sheets (version 1, status draft) with review items")
        typer.echo(
            f"filed {filed} {EVE_SKIP} review items for the {len(skip)} hospitals on the skip list"
        )
        typer.echo(f"recorded {ruled} owner rulings from {decisions_path}")


@atlas_app.command("eve-websites")
def atlas_eve_websites(
    state: str | None = typer.Option(None, "--state", help="Only this state"),
) -> None:
    """Set each Eve hospital's website from the domain its draft names, scored by discovery's own
    rule on the documents already stored: 0.9 when a stored page on that site names the hospital
    and its place, 0.6 otherwise (a rebuild then holds the sheet until an admin confirms the
    site). A hospital that already has a website is left alone. No search, no paid calls."""
    with session_scope(_engine(Settings())) as session:
        found = set_eve_websites(session, state)
    typer.echo(
        f"websites set for {found.sure + found.unsure} Eve hospitals: {found.sure} sure (0.9), "
        f"{found.unsure} unconfirmed (0.6); {found.already_set} already had one, "
        f"{found.no_domain} without one in the draft, {found.refused} refused "
        "(directory or file host)"
    )


@atlas_app.command("eve-refetch")
def atlas_eve_refetch(
    file: Path = typer.Option(  # noqa: B008
        MISSING_SOURCES,
        "--file",
        help="The Eve sheets' missing sources: a JSON list of {ccn, state, name, missing_urls}",
    ),
    dry_run: bool = typer.Option(
        True, "--dry-run/--run", help="Print the plan and spend nothing (default), or fetch"
    ),
    out: Path = typer.Option(  # noqa: B008
        REFETCHED_LIST,
        "--out",
        help="With --run: the hospitals that gained a source are added to this list, one "
        "'ST CCN' per line, for the rebuilds",
    ),
) -> None:
    """Fetch the source documents of the Eve sheets that could not be downloaded, once, through
    Tavily Extract at the advanced depth (two credits per five URLs, booked by the governor), and
    store each as a new source for the hospitals that cite it, so `waive atlas build
    --reuse-sources` can rebuild them from stored documents. A hospital on the skip list is never
    refetched, and a URL a hospital already has the text of is not fetched for it. The default is
    a dry run that prints the plan; --run spends credits and adds the hospitals that gained a
    source to the --out list (it never removes one, so a rerun after a stop keeps the first
    run's hospitals). A run that ends on an error from Tavily still stores and lists what it
    gained before it, then exits with status 1."""
    settings = Settings()
    skip = load_skip_list(settings.scout_skip_list)
    today = datetime.now(UTC).date()
    report = RefetchReport()
    with session_scope(_engine(settings)) as session:
        plan = plan_refetch(session, load_missing(file), skip)
        typer.echo(
            f"refetch plan: {len(plan.urls)} unique URLs for {len(plan.ccns)} hospitals "
            f"({plan.pairs} listed pairs, {plan.already_have_text} already have text, "
            f"{plan.skipped_ccns} on the skip list); about {plan.estimated_credits} Tavily "
            "credits at advanced depth"
        )
        if dry_run:
            return
        governor = make_governor(settings)
        if plan.urls:
            gateway = make_tavily_gateway(settings, governor)
            report = run_refetch(session, gateway, plan, today, governor=governor)
    typer.echo(
        f"refetched {report.kept} of {len(plan.urls)} URLs; stored {report.stored} sources for "
        f"{len(report.gained)} hospitals; {report.credits_spent} Tavily credits spent"
    )
    for reason, urls in report.reasons.items():
        typer.echo(f"not stored ({len(urls)}): {reason}")
        for url in urls:
            typer.echo(f"  {url}")
    if report.stopped:
        typer.echo(
            f"stopped: {report.stopped.rstrip('.')}. "
            "The sources stored so far are kept; run again for the rest."
        )
    if report.failed:
        typer.echo(f"failed: {report.failed}. The sources stored before it are kept.")
    listed = merge_refetched(out, report.gained)
    typer.echo(
        f"{len(report.gained)} hospitals gained a source; {len(listed)} listed in {out} "
        "for the rebuilds"
    )
    if report.failed:
        raise typer.Exit(code=1)


@atlas_app.command("confirm-websites")
def atlas_confirm_websites(
    state: str | None = typer.Option(None, "--state", help="Only this state"),
    limit: int | None = typer.Option(None, "--limit", help="Search at most this many hospitals"),
    dry_run: bool = typer.Option(
        True, "--dry-run/--run", help="Print the plan and spend nothing (default), or search"
    ),
    out: Path = typer.Option(  # noqa: B008
        CONFIRMED_LIST,
        "--out",
        help="With --run: the hospitals confirmed are added to this list, one 'ST CCN' per "
        "line, for the rebuilds",
    ),
) -> None:
    """Confirm the websites of held sheets with Waive's own discovery search. A hospital whose
    newest sheet is held, carries an income rule and waits only on a website matched with low
    confidence gets one Tavily search (one credit, booked by the governor) by the rule discovery
    uses to find a website. When that search is sure (0.9) of the website already stored, its
    confidence becomes 0.9 and the hospital joins the --out list for the rebuilds. A sure answer
    naming another website changes nothing; it is filed as an open website_searched item for an
    admin. Confidence 1.0 stays the admin's: a hospital is read again before its search and
    skipped, unsearched, if it stopped waiting since the plan (an admin confirmed it meanwhile),
    and locked and checked again before the write. A hospital on the skip list is never searched.
    The default is a dry run that prints the plan; --run spends credits, commits after each
    search, adds each confirmed hospital to the --out list right after its commit (so an
    interrupt loses none) and stops cleanly when the budget does. A run that ends on another
    error still keeps and lists what it confirmed before it, then exits with status 1."""
    settings = Settings()
    skip = load_skip_list(settings.scout_skip_list)
    report = ConfirmReport()
    with session_scope(_engine(settings)) as session:
        rows = candidates(session, states=(state.upper(),) if state else None, skip=skip)[:limit]
        typer.echo(
            f"website search plan: {len(rows)} held sheets on unconfirmed websites; "
            f"about {planned_credits(len(rows))} Tavily credits (one search each)"
        )
        if dry_run:
            return
        report = ConfirmReport(total=len(rows))
        governor = make_governor(settings)
        if rows:
            gateway = make_tavily_gateway(settings, governor)
            report = run_confirm(session, gateway, rows, governor=governor, out=out)
    changed = ""
    if report.count("skipped"):
        changed += f"; {report.count('skipped')} skipped (changed since the plan, not searched)"
    if report.count("changed"):
        changed += f"; {report.count('changed')} changed during the search (nothing written)"
    typer.echo(
        f"searched {report.searched} of {report.total} held sheets: "
        f"{report.count('confirmed')} confirmed, {report.count('other_site')} other site, "
        f"{report.count('unconfirmed')} unconfirmed{changed}; "
        f"{report.credits_spent} Tavily credits spent"
    )
    for found in report.other_sites:
        typer.echo(
            f"other site: {found.state} {found.ccn}: stored {found.stored_domain}, "
            f"the search found {found.found_domain}"
        )
    if report.stopped:
        typer.echo(f"stopped: {report.stopped.rstrip('.')}. The results so far are kept.")
    if report.failed:
        typer.echo(f"failed: {report.failed}. The results so far are kept.")
    try:
        listed = merge_refetched(out, report.confirmed)
    except OSError as error:
        typer.echo(f"could not write {out}: {error}")
        raise typer.Exit(code=1) from None
    typer.echo(
        f"{len(report.confirmed)} hospitals confirmed; {len(listed)} listed in {out} "
        "for the rebuilds"
    )
    if report.failed:
        raise typer.Exit(code=1)


@atlas_app.command("report")
def atlas_report(
    state: str | None = typer.Option(None, "--state"),
    national: bool = typer.Option(False, "--national", help="All states; keeps the run log"),
    out: Path | None = typer.Option(None, "--out"),  # noqa: B008
) -> None:
    """Write a markdown coverage report (one state, or national with a preserved run log).
    No paid calls: counts come from the local database and the usage ledger."""
    if not state and not national:
        raise typer.BadParameter("give --state XX or --national")
    settings = Settings()
    if national:
        governor = make_governor(settings)
        path = out or Path("docs/reports/atlas-national.md")
        with session_scope(_engine(settings)) as session:
            metrics = atlas_metrics(
                session, datetime.now(UTC).date(), governor, settings.scout_daily_credits
            )
        write_national_report(path, national_report(metrics))
        console.print(f"Wrote {path}")
        return
    path = out or Path("docs/reports") / f"atlas-{state.lower()}.md"
    with session_scope(_engine(settings)) as session:
        text = coverage_report(session, state)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    console.print(f"Wrote {path}")


@atlas_app.command("schedule")
def atlas_schedule(
    dry_run: bool = typer.Option(
        True, "--dry-run/--run", help="List the queue (default) or scout its top within the budget"
    ),
    limit: int = typer.Option(1, "--limit", help="Hospitals to scout with --run"),
    state: str | None = typer.Option(
        None, "--state", help="One state; default WAIVE_SCHEDULER_STATES"
    ),
    top: int = typer.Option(20, "--top", help="Queue rows to print"),
) -> None:
    """Show the scouting priority queue and today's Tavily budget; --run spends credits."""
    settings = Settings()
    governor = make_governor(settings)
    skip = load_skip_list(settings.scout_skip_list)
    today = datetime.now(UTC).date()
    states = (state.upper(),) if state else scheduler_states(settings)
    with session_scope(_engine(settings)) as session:
        queue = build_queue(session, today, states, skip=skip)
        table = Table("Priority", "CCN", "Hospital", "St", "Stale", "Demand", "Accuracy", "Why")
        for entry in queue.entries[:top]:
            table.add_row(
                f"{entry.priority:.1f}",
                entry.ccn,
                entry.name,
                entry.state,
                str(entry.staleness_days),
                str(entry.demand),
                "" if entry.accuracy is None else f"{entry.accuracy:.0%}",
                "; ".join(entry.reasons)[:80],
            )
        console.print(table)
        used = governor.tavily_used_today(today)
        per_hospital = credits_per_hospital(settings.scout_extract_depth)
        console.print(
            f"Queue: {len(queue.entries)} hospitals in {', '.join(states) or 'all states'} "
            f"({queue.without_sheet} without a sheet); skipped {len(queue.skipped)} "
            f"({queue.skip_listed} on the skip list); "
            f"unmatched bill requests {len(queue.unmatched_requests)}"
        )
        console.print(
            f"Daily budget: {used} of {settings.scout_daily_credits} credits used today "
            f"(UTC); about {per_hospital} per hospital "
            f"({settings.scout_extract_depth} extraction); "
            f"estimate for every hospital without a sheet: "
            f"{per_hospital * queue.without_sheet} credits"
        )
        if dry_run:
            return
        ai = AIClient(settings, governor)
        gateway = make_tavily_gateway(settings, governor)
        report = run_once(
            session,
            gateway,
            ai,
            governor,
            today,
            daily_cap=settings.scout_daily_credits,
            states=states,
            limit=limit,
            extract_depth=settings.scout_extract_depth,
            skip=skip,
        )
    for result in report.results:
        console.print(f"{result.ccn} {result.name}: {result.outcome}; " + "; ".join(result.notes))
    console.print(
        f"Stopped: {report.stopped}; credits today {report.used_before} → {report.used_after}"
    )


@atlas_app.command("refresh")
def atlas_refresh(
    state: str | None = typer.Option(None, "--state"),
    ccn: str | None = typer.Option(None, "--ccn"),
    limit: int | None = typer.Option(None, "--limit"),
) -> None:
    """Re-fetch stored documents and re-structure only the hospitals whose documents changed.
    Spends about one Tavily credit per five web documents; asset-host PDFs are free."""
    settings = Settings()
    governor = make_governor(settings)
    ai = AIClient(settings, governor)
    gateway = make_tavily_gateway(settings, governor)
    today = datetime.now(UTC).date()
    if not ccn and not state:
        raise typer.BadParameter("give --ccn or --state")
    with (
        session_scope(_engine(settings)) as session,
        httpx.Client(follow_redirects=True, timeout=30.0) as http,
    ):
        ccns = [ccn] if ccn else [row.ccn for row in repo.list_hospitals(session, state=state)]
        results = []
        for one in ccns[:limit]:
            results.append(
                refresh_hospital(
                    session,
                    gateway,
                    ai,
                    one,
                    today,
                    http,
                    extract_depth=settings.scout_extract_depth,
                )
            )
            session.commit()
    table = Table("CCN", "Hospital", "Outcome", "Checked", "Changed", "Unreachable", "Version")
    for result in results:
        table.add_row(
            result.ccn,
            result.name,
            result.outcome,
            str(result.checked),
            str(len(result.changed)),
            str(len(result.unreachable)),
            str(result.build.version if result.build and result.build.version else ""),
        )
    console.print(table)
    tavily_credits, _ = governor.summary()["tavily"]
    _, tf_usd = governor.summary()["token_factory"]
    console.print(f"Spend so far: {tavily_credits} Tavily credits, ${tf_usd:.4f} Token Factory")


def _operator() -> str:
    """Who ran a hold or release when --by is not given: the system user and host."""
    try:
        user = getpass.getuser()
    except (KeyError, OSError):  # a container user with no passwd entry
        user = "unknown"
    return f"{user}@{socket.gethostname()}"


# A list option's default is a module-level singleton (ruff B008): "--ccn", repeatable.
HOLD_CCNS = typer.Option(..., "--ccn", help="Hospital CCN; repeat for several")


@atlas_app.command("hold")
def atlas_hold(
    ccns: list[str] = HOLD_CCNS,
    reason: str = typer.Option(..., "--reason", help="Why; stored with the hold, never shown"),
    by: str | None = typer.Option(None, "--by", help="Who holds it (default: user@host)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print what would change; write nothing"),
) -> None:
    """Take hospitals' published sheets off every public page ("under review", no figures) until
    `waive atlas release`. One transaction: an unknown CCN changes nothing."""
    with session_scope(_engine(Settings())) as session:
        try:
            lines = hold(session, ccns, reason, by or _operator(), datetime.now(UTC))
        except ValueError as error:
            typer.echo(str(error))
            raise typer.Exit(1) from error
        for line in lines:
            typer.echo(line)
        if dry_run:
            session.rollback()
    typer.echo("Dry run: nothing was written." if dry_run else "Done.")


@atlas_app.command("release")
def atlas_release(
    ccn: str = typer.Option(..., "--ccn", help="Hospital CCN"),
    by: str | None = typer.Option(None, "--by", help="Who releases it (default: user@host)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print what would change; write nothing"),
) -> None:
    """End a hospital's hold. The sheet the hold took down (or one built while it lasted) is
    published again; a sheet the pipeline holds for its own reasons stays held."""
    with session_scope(_engine(Settings())) as session:
        try:
            line = release(session, ccn, by or _operator(), datetime.now(UTC))
        except ValueError as error:
            typer.echo(str(error))
            raise typer.Exit(1) from error
        typer.echo(line)
        if dry_run:
            session.rollback()
    typer.echo("Dry run: nothing was written." if dry_run else "Done.")


@atlas_app.command("set-website")
def atlas_set_website(
    ccn: str = typer.Option(..., "--ccn", help="Hospital CCN"),
    url: str = typer.Option(..., "--url", help="The hospital's own page, https://..."),
    by: str = typer.Option(..., "--by", help="Your name: the person who checked the page"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print what would change; write nothing"),
) -> None:
    """Set a hospital's website to a page a person checked: the registry's domain becomes the
    page's, confirmed (1.0), and the held page's notice links the page itself. Records the
    website before, who set it and when. Writes no sheet: nothing is published, rebuilt or
    released, so it is safe for a hospital on hold. No paid calls."""
    with session_scope(_engine(Settings())) as session:
        try:
            line = set_website(session, ccn, url, by, datetime.now(UTC))
        except ValueError as error:
            typer.echo(str(error))
            raise typer.Exit(1) from error
        typer.echo(line)
        if dry_run:
            session.rollback()
    typer.echo("Dry run: nothing was written." if dry_run else "Done.")


@atlas_app.command("approve")
def atlas_approve(
    ccn: str = typer.Option(..., "--ccn", help="Hospital CCN"),
    checked_by_kind: str = typer.Option(
        ..., "--checked-by-kind", help="Who did the second check: person or ai"
    ),
    by: str = typer.Option(
        ..., "--by", help="The person's name, or for --checked-by-kind ai the reviewer's label"
    ),
    model: str | None = typer.Option(None, "--model", help="For ai: the reviewer's model id"),
    evidence: str | None = typer.Option(
        None, "--evidence", help="For ai: path or URL of the reviewer's written reading"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print what would change; write nothing"),
) -> None:
    """Publish the version that waits for a second check (WAIVE_REVIEW_REQUIRED_STATES), after a
    person or an AI reviewer compared it with the hospital's policy text. Records who or what
    checked it (an AI with its model and written reading, never under a person's name) and the
    date; a version the pipeline held for a reason of its own is never published here."""
    with session_scope(_engine(Settings())) as session:
        try:
            line = approve_sheet(
                session,
                ccn,
                by,
                datetime.now(UTC),
                kind=checked_by_kind.strip().lower(),
                model=model,
                evidence=evidence,
            )
        except ValueError as error:
            typer.echo(str(error))
            raise typer.Exit(1) from error
        typer.echo(line)
        if dry_run:
            session.rollback()
    typer.echo("Dry run: nothing was written." if dry_run else "Done.")


CORRECT_CCNS = typer.Option(None, "--ccn", help="Only this hospital; repeat for several")


@atlas_app.command("correct")
def atlas_correct(
    name: str = typer.Argument(..., help="Corrections file shipped with Waive: ma-2026-11-27"),
    ccns: list[str] | None = CORRECT_CCNS,
    dry_run: bool = typer.Option(False, "--dry-run", help="Print before and after; write nothing"),
) -> None:
    """Replace the quote and source under a published sheet's value, the value unchanged, or fill
    an empty field, as a corrections file says (atlas/corrections.py). Each new quote must be in the stored source
    word for word and pass `waive atlas recheck`; one transaction: a refused hospital changes
    nothing. Downloads a policy the hospital does not have yet (free); no Tavily, no model."""
    try:
        corrections = load_corrections(corrections_file(name))
    except (OSError, ValueError, KeyError) as error:
        typer.echo(f"cannot read the corrections file {name}: {error}")
        raise typer.Exit(1) from None
    with httpx.Client(timeout=30.0) as http, session_scope(_engine(Settings())) as session:

        def fetch(url: str, domain: str | None) -> str | None:
            return Downloader(http, domain).text(url)

        try:
            lines = apply_corrections(session, corrections, datetime.now(UTC).date(), fetch, ccns)
        except CorrectionRefused as refused:
            for line in refused.lines:
                typer.echo(line)
            typer.echo("Refused: nothing was written.")
            raise typer.Exit(1) from None
        for line in lines:
            typer.echo(line)
        if dry_run:
            session.rollback()
    typer.echo("Dry run: nothing was written." if dry_run else "Done.")


corpus_app = typer.Typer(no_args_is_help=True, help="Synthetic test data.")
app.add_typer(corpus_app, name="corpus")


@corpus_app.command("generate")
def corpus_generate(
    count: int = typer.Option(30, "--count"),
    out: Path = typer.Option(Path("var/corpus"), "--out"),  # noqa: B008
    seed: int = typer.Option(7, "--seed"),
) -> None:
    """Write fictional bill images with ground truth JSON (no real data)."""
    paths = generate_corpus(out, count, seed)
    console.print(f"Wrote {len(paths)} bills to {out}")


eval_app = typer.Typer(no_args_is_help=True, help="Accuracy reports.")
app.add_typer(eval_app, name="eval")


@eval_app.command("bills")
def eval_bills(
    corpus: Path = typer.Option(Path("var/corpus"), "--corpus"),  # noqa: B008
    limit: int | None = typer.Option(None, "--limit"),
    out: Path = typer.Option(Path("docs/reports/bill-eval.md"), "--out"),  # noqa: B008
) -> None:
    """Run the vision model over the synthetic corpus and write per-field accuracy. Spends tokens."""
    settings = Settings()
    governor = make_governor(settings)
    ai = AIClient(settings, governor)
    scores = evaluate_corpus(ai, corpus, limit)
    write_report(scores, out)
    console.print(
        f"Wrote {out}: " + ", ".join(f"{k}={v:.0%}" for k, v in scores.items() if k != "n")
    )
    _, tf_usd = governor.summary()["token_factory"]
    console.print(f"Token Factory spend so far: ${tf_usd:.4f}")


@app.command()
def serve(
    host: str = typer.Option("0.0.0.0", "--host"), port: int = typer.Option(8000, "--port")
) -> None:
    """Run the web app (phones on the same Wi-Fi can open http://<this-computer-ip>:8000)."""
    import uvicorn

    # access_log=False: request paths carry capability links (/s/<token>, /c/<token>), so the
    # access log would keep live credentials in the terminal; the container does the same.
    uvicorn.run("waive.web.app:create_app", host=host, port=port, factory=True, access_log=False)


db_app = typer.Typer(no_args_is_help=True, help="Database schema maintenance.")
app.add_typer(db_app, name="db")
TARGET_HELP = (
    "Target database URL, e.g. postgresql+psycopg://USER:PASSWORD@HOST:5432/waive. "
    "Prefer WAIVE_COPY_TO_URL: a password typed here stays in the shell history."
)


def _copy_target(settings: Settings, to: str | None) -> None:
    """Print where a copy goes from and to, the target without its user or password. Exits 2
    without a target, with one that is not a database URL, or with the local database itself."""
    if not to:
        typer.echo(
            "No target database: set WAIVE_COPY_TO_URL (keeps the password out of the command "
            "line) or pass --to URL."
        )
        raise typer.Exit(code=2)
    try:
        shown = mask_url(to)
    except ArgumentError:
        typer.echo(
            "The target is not a database URL, e.g. postgresql+psycopg://USER:PASSWORD@HOST/DB"
        )
        raise typer.Exit(code=2) from None
    if same_database(settings.database_url, to):
        typer.echo(f"The target is the same database as the local one ({shown}).")
        raise typer.Exit(code=2)
    typer.echo(f"From {mask_url(settings.database_url)}")
    typer.echo(f"To   {shown}")


@db_app.command("purge")
def db_purge() -> None:
    """Delete cases nobody can reach any more: created over a day ago without a photo, or older
    than the caregiver link's life. Their scout requests go too, and so do sign-in sessions that
    ran out. Free."""
    settings = Settings()
    with session_scope(_engine(settings)) as session:
        counts = purge_cases(session, datetime.now(UTC).date())
        signed_out = sessions.purge_expired(session)
    console.print(
        f"Deleted {counts['abandoned']} abandoned and {counts['expired']} expired case(s)."
    )
    console.print(f"Deleted {signed_out} expired sign-in session(s).")


@db_app.command("scrub-ssn")
def db_scrub_ssn(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Count what would be dropped; write nothing"
    ),
    verify: bool = typer.Option(
        False, "--verify", help="Write nothing; exit 1 if any value shaped like an SSN remains"
    ),
) -> None:
    """Drop every value shaped like a Social Security number (123-45-6789, 123 45 6789, nine
    digits in a row) from every saved case, by the rule new cases are saved under, and re-save
    only the cases that changed. Prints counts, never the values. Runbook:
    docs/runbooks/ssn-scrub.md. Free."""
    settings = Settings()
    try:
        with session_scope(_engine(settings)) as session:
            counts = scrub_ssn(
                session, cipher_from_settings(settings), write=not (dry_run or verify)
            )
    except ValueError:
        # One line, no traceback: a traceback's frames would hold decrypted case data.
        console.print("A case could not be opened (wrong WAIVE_VAULT_KEY?). Nothing was written.")
        raise typer.Exit(code=2) from None
    read, changed, dropped = counts["read"], counts["changed"], counts["dropped"]
    if verify:
        console.print(
            f"Read {read} case(s): {dropped} value(s) shaped like an SSN left in {changed} case(s)."
        )
        if dropped:
            raise typer.Exit(code=1)
        return
    verb = "Would drop" if dry_run else "Dropped"
    console.print(
        f"Read {read} case(s). {verb} {dropped} value(s) shaped like an SSN from {changed} case(s)."
    )


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Create missing tables and add columns the models define but the database lacks."""
    settings = Settings()
    added = init_db(make_engine(settings.database_url))
    for name in added:
        console.print(f"Added column {name}")
    console.print(f"Added {len(added)} column(s)." if added else "Schema is up to date.")


@db_app.command("copy")
def db_copy(
    to: str | None = typer.Option(None, "--to", envvar="WAIVE_COPY_TO_URL", help=TARGET_HELP),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print what would be copied; write nothing"
    ),
    replace: bool = typer.Option(
        False,
        "--replace",
        help="Empty the target's copied tables first, rows it collected itself included. Its "
        "cases, accounts, sessions and spend history are never touched.",
    ),
) -> None:
    """Copy the atlas, its sources, the de-identified learning tables and the spend history into
    another database (the production PostgreSQL). Cases, accounts and sign-in sessions are
    personal data and never leave. Free. Run it while no scouting batch writes locally."""
    # Plain echo, not the Rich console: URLs and driver messages print as they are, never read as
    # markup or wrapped mid-word.
    settings = Settings()
    _copy_target(settings, to)
    ledger = settings.ledger_path if settings.ledger_backend == "file" else None
    try:
        report = copy_database(
            _engine(settings), make_engine(to), ledger_path=ledger, replace=replace, dry_run=dry_run
        )
    except TargetNotEmpty as error:
        typer.echo(f"Not copied: {error}. Run again with --replace to empty its copied tables.")
        raise typer.Exit(code=1) from None
    except HospitalsOnHold as error:
        typer.echo(f"Not copied: {error}.")
        raise typer.Exit(code=1) from None
    except SQLAlchemyError as error:
        typer.echo(f"Copy failed and no rows were written: {redact(str(error), to)}")
        raise typer.Exit(code=1) from None
    for name, rows in report.rows.items():
        replacing = f" (replacing {report.deleted[name]})" if name in report.deleted else ""
        typer.echo(f"{name}: {rows} row(s){replacing}")
    if report.usage_source:
        typer.echo(
            f"usage_events: {report.usage_events} spend event(s) from {report.usage_source}, "
            f"{report.usage_already} already in the target"
        )
    else:
        typer.echo("usage_events: no spend history found (no usage_events rows, no ledger file)")
    typer.echo(f"Not copied (personal data): {', '.join(sorted(EXCLUDED_TABLES))}")
    typer.echo("Dry run: nothing was written." if report.dry_run else "Done.")


@db_app.command("copy-states")
def db_copy_states(
    states: str | None = typer.Option(
        None, "--states", help="State codes, comma-separated, e.g. AK,AL,WY"
    ),
    eve_states: bool = typer.Option(
        False,
        "--eve-states",
        help=f"Every state code but the nine scouted ones ({', '.join(sorted(SCOUTED_STATES))})",
    ),
    to: str | None = typer.Option(None, "--to", envvar="WAIVE_COPY_TO_URL", help=TARGET_HELP),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the diff and what would change; write nothing"
    ),
    rehearse: bool = typer.Option(
        False,
        "--rehearse",
        help="Make every write in one transaction on the target, then roll it back. On "
        "PostgreSQL the sequences keep the ids it took (no transaction undoes them).",
    ),
    allow_target_only_sheets: bool = typer.Option(
        False,
        "--allow-target-only-sheets",
        help="Replace sheet versions only the target holds (built there) with the local ones; "
        "without it such a copy is refused",
    ),
    allow_target_only_items: bool = typer.Option(
        False,
        "--allow-target-only-items",
        help="Delete review items only the target holds (filed there by its admin console or a "
        "rebuild); without it such a copy is refused. The live site's own items and the "
        "admin's website decisions are kept either way.",
    ),
    yes: bool = typer.Option(
        False, "--yes", help="Write for real: needed unless --dry-run or --rehearse"
    ),
) -> None:
    """Make the target's atlas rows for the hospitals of the chosen states equal the local ones,
    writing only the differences: sheets, review items and document links diffed row by row,
    websites updated, missing hospitals and documents added. One transaction. Never the nine
    scouted states, whose master is the live database; never the live site's own review items,
    a website it confirmed, its schema, or anything else it holds (its other states, learning
    tables, hospital ledger, spend history and personal data). Free. The local database must be
    this machine's SQLite atlas."""
    # Plain echo, not the Rich console: URLs and driver messages print as they are, never read as
    # markup or wrapped mid-word.
    settings = Settings()
    if (states is not None) == eve_states:
        typer.echo("Name the states with --states AK,AL,... or --eve-states (one of the two).")
        raise typer.Exit(code=2)
    try:
        chosen = resolve_states(EVE_STATES if eve_states else (states or "").split(","))
    except StatesRefused as error:
        typer.echo(f"Not copied: {error}.")
        raise typer.Exit(code=2) from None
    if dry_run and rehearse:
        typer.echo("Pass --dry-run or --rehearse, not both.")
        raise typer.Exit(code=2)
    if not (dry_run or rehearse or yes):
        typer.echo(
            "A real run writes the target: run it with --dry-run and --rehearse first, then "
            "again with --yes."
        )
        raise typer.Exit(code=2)
    if make_url(settings.database_url).get_backend_name() != "sqlite":
        typer.echo(
            f"The local database is {mask_url(settings.database_url)}: copy-states reads this "
            "machine's SQLite atlas only."
        )
        raise typer.Exit(code=2)
    _copy_target(settings, to)
    typer.echo(f"States ({len(chosen)}): {', '.join(chosen)}")
    try:
        report = copy_states(
            _engine(settings),
            make_engine(to),
            chosen,
            dry_run=dry_run,
            rehearse=rehearse,
            allow_target_only_sheets=allow_target_only_sheets,
            allow_target_only_items=allow_target_only_items,
        )
    except (
        StateGuardError,
        DocumentConflict,
        TargetOnlyRows,
        TargetChanged,
        SchemaMismatch,
    ) as error:
        typer.echo(f"Not copied, nothing was written: {error}.")
        raise typer.Exit(code=1) from None
    except SQLAlchemyError as error:
        typer.echo(f"Copy failed and no rows were written: {redact(str(error), to)}")
        raise typer.Exit(code=1) from None
    _print_state_copy(report)


def _site(domain: str | None, confidence: float | None) -> str:
    return f"{domain or 'none'} ({'none' if confidence is None else confidence})"


def _print_state_copy(report: StateCopyReport) -> None:
    def total(counts: dict[str, int]) -> int:
        return sum(counts.values())

    def change(name: str, state: str | None = None) -> str:
        if state is None:
            return f"+{total(report.inserted[name])} -{total(report.deleted[name])}"
        return f"+{report.inserted[name][state]} -{report.deleted[name][state]}"

    updated, kept = len(report.website_changes), len(report.websites_kept)
    added = len(report.hospitals_added)
    typer.echo(
        f"hospitals: {updated} website(s) updated, {kept} kept, {added} hospital(s) inserted "
        "with the source's whole row; the target keeps its own registry fields"
    )
    for site in report.website_changes:
        old, new = (
            _site(site.old_domain, site.old_confidence),
            _site(site.new_domain, site.new_confidence),
        )
        typer.echo(f"  website {site.ccn}: {old} -> {new}")
    for site in report.websites_kept:
        old, new = (
            _site(site.old_domain, site.old_confidence),
            _site(site.new_domain, site.new_confidence),
        )
        typer.echo(f"  kept {site.ccn}: {old}, the source has {new}: {site.reason}")
    typer.echo(
        f"source_docs: {report.documents_added} added, {report.documents_present} already present"
    )
    for name in STATE_REPLACED:
        line = (
            f"{name}: {total(report.identical[name])} identical, "
            f"{total(report.inserted[name])} inserted, {total(report.deleted[name])} deleted"
        )
        again = total(report.rewritten[name])
        if again:
            line += f", {again} rewritten in the source's order"
        if name == "review_items":
            held = sum(diff.kept for diff in report.diff.get(name, {}).values())
            line += (
                f", {held} kept (the live site's own or the admin's website decisions); "
                f"{report.source_live_items} of the source's live-site item(s) not copied"
            )
        typer.echo(line)

    typer.echo(f"Target-only review items ({len(report.target_only_items)}):")
    for entry in report.target_only_items:
        fate = f"kept, {entry.kept}" if entry.kept else "deleted"
        typer.echo(f"  {entry.ccn} {entry.kind} {entry.status} {entry.created_at}: {fate}")
    if report.refused_items:
        typer.echo("  A real run refuses these; --allow-target-only-items deletes them.")
    sheets = report.target_only_sheets
    typer.echo(f"Target-only sheets ({len(sheets)})" + (":" if sheets else ""))
    for sheet in sheets:
        typer.echo(f"  {sheet.ccn} v{sheet.version} {sheet.status} {sheet.created_at}")
    if report.refused_sheets:
        typer.echo("  A real run refuses these; --allow-target-only-sheets replaces them.")
    if report.hospitals_skipped:
        reasons = {site.ccn: site.reason for site in report.websites_kept}
        named = ", ".join(
            f"{ccn} ({reasons.get(ccn, 'on hold there')})" for ccn in report.hospitals_skipped
        )
        typer.echo(
            f"Skipped hospitals ({len(report.hospitals_skipped)}): {named}; none of their rows "
            "are written"
        )
    for label, ccns in (
        ("Newly public sheets", report.newly_public),
        ("No longer public", report.no_longer_public),
    ):
        typer.echo(f"{label} ({len(ccns)})" + (f": {', '.join(ccns)}" if ccns else ""))

    touched = report.ccns
    if touched:
        typer.echo("Per hospital (=identical +inserted -deleted):")
    for state, ccns in touched.items():
        for ccn in ccns:
            parts = []
            for name in STATE_REPLACED:
                diff = report.diff.get(name, {}).get(ccn, RowDiff())
                part = f"{name} ={diff.identical} +{diff.source_only} -{diff.target_only}"
                notes = [f"rewritten {diff.rewritten}"] if diff.rewritten else []
                notes += [f"kept {diff.kept}"] if diff.kept else []
                parts.append(part + (f" ({', '.join(notes)})" if notes else ""))
            typer.echo(f"  {ccn} {state}: {'; '.join(parts)}")
    for state, ccns in touched.items():
        changes = "; ".join(f"{name} {change(name, state)}" for name in STATE_REPLACED)
        typer.echo(
            f"{state}: {len(ccns)} hospital(s); {report.hospitals_updated[state]} website(s) "
            f"updated, {report.hospitals_inserted[state]} hospital(s) inserted; {changes}"
        )
    unchanged = [state for state in report.states if state not in touched]
    if unchanged:
        typer.echo(f"No change ({len(unchanged)}): {', '.join(unchanged)}")
    typer.echo(
        f"Left as they are: {report.target_only_hospitals} target hospital(s) in these states "
        "that the source lacks, and their rows"
    )
    if report.target_extra_columns:
        typer.echo(
            "Target columns this code does not know (inserted rows leave them to their "
            f"defaults): {', '.join(report.target_extra_columns)}"
        )
    typer.echo(
        f"Not touched: the nine scouted states ({', '.join(sorted(SCOUTED_STATES))}); "
        f"{', '.join(sorted(STATE_LEFT_ALONE | {'usage_events'}))}; personal data "
        f"({', '.join(sorted(EXCLUDED_TABLES))})"
    )
    verb = {"dry run": "Would copy", "rehearsal": "Rehearsed"}.get(report.mode, "Copied")
    typer.echo(
        {
            "dry run": "Dry run: nothing was written.",
            "rehearsal": "Rehearsal: every write was made and rolled back; PostgreSQL sequences "
            "keep the ids it took.",
        }.get(report.mode, "Done.")
    )
    summary = (
        f"{verb} {report.touched} hospital(s) in {len(touched)} of {len(report.states)} "
        "state(s): "
        + ", ".join(
            f"{name} {change(name)}" for name in ("sheets", "review_items", "hospital_sources")
        )
        + f", {report.documents_added} document(s) added, {updated} website(s) updated "
        f"({kept} kept), {added} hospital(s) inserted, {len(report.newly_public)} sheet(s) "
        "newly public."
    )
    refusals = []
    if report.refused_sheets:
        refusals.append(
            f"{len(sheets)} sheet version(s) only the target holds "
            "(--allow-target-only-sheets replaces them)"
        )
    if report.refused_items:
        refusals.append(
            f"{len(report.deleted_items)} review item(s) only the target holds "
            "(--allow-target-only-items deletes them)"
        )
    if refusals:
        summary += f" A real run refuses: {'; '.join(refusals)}."
    typer.echo(summary)


demo_app = typer.Typer(no_args_is_help=True, help="Demo data.")
app.add_typer(demo_app, name="demo")


@demo_app.command("seed")
def demo_seed() -> None:
    """Add the fictional St. Example hospital and its policy."""
    settings = Settings()
    with session_scope(_engine(settings)) as session:
        seed_demo(session)
    console.print("Demo hospital seeded.")


@demo_app.command("reset")
def demo_reset(
    out: Path = typer.Option(DEMO_DIR, "--out", help="Where the demo bill and letter go"),  # noqa: B008
    keep_files: bool = typer.Option(False, "--keep-files", help="Do not rewrite the demo images"),
) -> None:
    """Put the local database and the demo images back to the demo script's starting point.
    Deletes every case; real hospitals' sheets are untouched. No paid calls."""
    settings = Settings()
    with session_scope(_engine(settings)) as session:
        report = reset_demo(session, out, write_files=not keep_files)
    console.print(
        f"Deleted {report.cases_deleted} case(s); for the demo hospital: "
        f"{report.review_items_deleted} review item(s), {report.contributions_deleted} "
        f"contribution(s), {report.evidence_deleted} evidence row(s), "
        f"{report.sources_unlinked} source link(s), {report.documents_deleted} demo-only "
        f"document(s), {report.sheet_versions_deleted} sheet version(s). St. Example is back at "
        f"version {report.sheet_version}."
    )
    for path in report.files:
        console.print(f"Wrote {path}")


@demo_app.command("gallery")
def demo_gallery(
    out: Path = typer.Option(  # noqa: B008
        Path("docs/devpost/gallery"),
        "--out",
        help="Output folder, relative to the current directory (run from the repository root)",
    ),
    chrome: str | None = typer.Option(None, "--chrome", help="Chrome or Chromium binary"),
    live: bool = typer.Option(False, "--live", help="Use the real vision model (about $0.01)"),
    port: int = typer.Option(DEFAULT_PORT, "--port"),
    atlas_ccn: str = typer.Option("220031", "--atlas-ccn", help="Published sheet to photograph"),
    diagrams: bool = typer.Option(True, "--diagrams/--no-diagrams", help="Export README diagrams"),
) -> None:
    """Photograph the demo flow and the atlas pages with headless Chrome, and export the README
    diagrams, for the Devpost gallery. Spends nothing unless --live. Run it from the repository
    root. Creates one demo case in the local database and deletes it once the pictures are taken
    (they show its link); run `waive demo reset` afterwards."""
    settings = Settings()
    try:
        written, skipped = run_gallery(
            settings,
            out,
            chrome=chrome,
            live=live,
            port=port,
            atlas_ccn=atlas_ccn,
            diagrams=diagrams,
        )
    except GalleryError as error:
        console.print(str(error))
        raise typer.Exit(code=1) from error
    for path in written:
        console.print(f"Wrote {path}")
    for name, why in skipped.items():
        console.print(f"Skipped {name}: {why}")


@demo_app.command("forget-cases")
def demo_forget_cases() -> None:
    """Delete every case (all personal data) from the local database."""
    settings = Settings()
    with session_scope(_engine(settings)) as session:
        count = forget_cases(session)
    console.print(f"Deleted {count} cases.")


learn_app = typer.Typer(no_args_is_help=True, help="Learning loop operations.")
app.add_typer(learn_app, name="learn")
app.add_typer(cloud_app, name="cloud")


@learn_app.command("rebuild")
def learn_rebuild(ccn: str = typer.Option(..., "--ccn", help="Hospital to re-structure")) -> None:
    """Re-structure one sheet from stored documents (approved patient photos included). No Tavily."""
    settings = Settings()
    governor = make_governor(settings)
    ai = AIClient(settings, governor)
    with session_scope(_engine(settings)) as session:
        result = rebuild_from_sources(session, ai, ccn, datetime.now(UTC).date())
    console.print(
        f"{result.name}: {result.outcome}, version {result.version}; " + "; ".join(result.notes)
    )
    _, tf_usd = governor.summary()["token_factory"]
    console.print(f"Token Factory spend so far: ${tf_usd:.4f}")


@learn_app.command("publish-reported")
def learn_publish_reported(state: str = typer.Option(..., "--state")) -> None:
    """Publish patient-reported fields that reached the 5-case threshold. No paid calls."""
    settings = Settings()
    today = datetime.now(UTC).date()
    with session_scope(_engine(settings)) as session:
        bumped = [
            row.ccn
            for row in repo.list_hospitals(session, state=state)
            if publish_reported(session, row.ccn, today) is not None
        ]
    console.print(f"New versions for {len(bumped)} hospital(s): {', '.join(bumped) or 'none'}")


@learn_app.command("audit")
def learn_audit() -> None:
    """Check the learning tables for anything that is not an enum, a date, a count or a hash."""
    settings = Settings()
    with session_scope(_engine(settings)) as session:
        problems = audit_evidence(session)
    for problem in problems:
        console.print(problem)
    console.print("Evidence tables are clean." if not problems else f"{len(problems)} problem(s).")
    raise typer.Exit(code=1 if problems else 0)


@learn_app.command("scoreboard")
def learn_scoreboard(
    state: str | None = typer.Option(None, "--state"),
    queue: bool = typer.Option(False, "--queue", help="Open priority re-checks for low accuracy"),
) -> None:
    """Per-hospital prediction accuracy from recorded outcomes. No paid calls."""
    settings = Settings()
    with session_scope(_engine(settings)) as session:
        scores = scoreboard(session, state)
        queued = queue_prechecks(session) if queue else []
    table = Table("CCN", "Hospital", "Outcomes", "Matched", "Accuracy", "Sheet", "Flag", "Re-check")
    for score in scores:
        table.add_row(
            score.ccn,
            score.name,
            str(score.outcomes),
            str(score.matched),
            f"{score.accuracy:.0%}",
            str(score.sheet_version or ""),
            score.flag_level,
            "yes" if score.needs_recheck else "",
        )
    console.print(table)
    if queue:
        console.print(f"Queued priority re-checks: {', '.join(queued) or 'none'}")


# Phase 10: the hospital ledger (free federal data per hospital; src/waive/ledger/cli.py).
app.add_typer(ledger_app, name="ledger")
