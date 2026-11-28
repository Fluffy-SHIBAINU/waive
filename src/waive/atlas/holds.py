"""Owner holds: take a hospital's published sheet off every public page until it is rechecked
(`waive atlas hold`, `waive atlas release`; docs/runbooks/atlas-hold.md).

A hold copies the newest sheet version into a new one with status held, so everything that reads
the newest version (the atlas page, its JSON, the list and its counts, /start, cases and the
packet, the exports) finds no published sheet. Nothing is deleted. While the hold lasts,
repo.add_sheet_version stores any published version held, whichever path writes it. Release is
the only way back: it publishes the version the hold blocked, when that is still the newest.

In a state whose new versions wait for a person's check (WAIVE_REVIEW_REQUIRED_STATES), release
ends the hold and publishes nothing: the version it would publish waits, like any machine-built
one, for `approve_sheet` (`waive atlas approve`), which records who compared it with the policy
text and when.
"""

import re
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from waive.atlas import repo
from waive.atlas.findings import stored_findings
from waive.atlas.publish import diff_sheets, publish_sheet
from waive.atlas.schema import ProcedureSheet, SheetStatus
from waive.db import AtlasHoldRow, HospitalRow


class UnknownHospitals(ValueError):
    """CCNs the registry does not know: nothing was held or released."""


def _known(session: Session, ccns: Sequence[str]) -> list[HospitalRow]:
    """The hospitals, locked until the transaction ends, or UnknownHospitals naming every CCN
    the registry lacks before anything is written."""
    rows = [(ccn, repo.lock_hospital(session, ccn)) for ccn in ccns]
    unknown = [ccn for ccn, row in rows if row is None]
    if unknown:
        raise UnknownHospitals(f"not in the registry: {', '.join(unknown)}; nothing was changed")
    return [row for _, row in rows if row is not None]


def hold(session: Session, ccns: Sequence[str], reason: str, by: str, now: datetime) -> list[str]:
    """Hold every hospital in `ccns`, in the caller's transaction: one unknown CCN raises before
    any write, so the call holds all of them or none. One line per hospital says what changed."""
    if not reason.strip():
        raise ValueError("a hold needs a reason")
    lines = []
    for hospital in _known(session, list(dict.fromkeys(ccns))):
        label = f"{hospital.ccn} {hospital.name}"
        current = repo.open_hold(session, hospital.ccn)
        if current is not None:
            lines.append(f"{label}: already on hold since {current.held_at:%Y-%m-%d}; unchanged")
            continue
        row = AtlasHoldRow(ccn=hospital.ccn, reason=reason, held_by=by, held_at=now)
        session.add(row)
        session.flush()
        latest = repo.latest_sheet(session, hospital.ccn)
        if latest is None:
            lines.append(f"{label}: held; it has no sheet yet")
            continue
        sheet = latest[0]
        if sheet.status is not SheetStatus.PUBLISHED:
            lines.append(f"{label}: held; version {sheet.version} was already {sheet.status.value}")
            continue
        written = publish_sheet(session, sheet.model_copy(update={"status": SheetStatus.HELD}))
        if written is None:  # cannot happen: the status changes, so the diff is never empty
            raise RuntimeError(f"{hospital.ccn}: the held version was not written")
        row.blocked_version = written.version
        lines.append(
            f"{label}: held; published version {sheet.version} taken down, "
            f"version {written.version} stored held"
        )
    return lines


def income_rule(sheet: ProcedureSheet | None) -> str:
    """The sheet's income rule in a few words, so whoever releases sees the figure that goes live
    beside the one the hold took down."""
    if sheet is None:
        return "no sheet"
    rules = sheet.eligibility
    parts = []
    if rules.free_care_max_fpl is not None:
        parts.append(f"free care to {rules.free_care_max_fpl.value}%")
    if rules.discount_tiers is not None and rules.discount_tiers.value:
        top = max(tier.max_fpl_inclusive for tier in rules.discount_tiers.value)
        limited = any(tier.limit for tier in rules.discount_tiers.value)
        parts.append(f"discounts to {top}%" + (" (some limited: see the sheet)" if limited else ""))
    if rules.assistance_ceiling_fpl is not None:
        parts.append(f"assistance to {rules.assistance_ceiling_fpl.value}%")
    return ", ".join(parts) or "no income rule"


def _last_published(session: Session, ccn: str) -> ProcedureSheet | None:
    for row in repo.sheet_versions(session, ccn):
        if row.status == SheetStatus.PUBLISHED.value:
            return ProcedureSheet.model_validate(row.body)
    return None


def release(session: Session, ccn: str, by: str, now: datetime) -> str:
    """End the hospital's hold. The version it blocked is published again when it is still the
    newest; a newer one the pipeline held for a reason of its own stays held."""
    [hospital] = _known(session, [ccn])
    label = f"{hospital.ccn} {hospital.name}"
    row = repo.open_hold(session, ccn)
    if row is None:
        return f"{label}: not on hold; unchanged"
    row.released_at, row.released_by = now, by
    blocked = row.blocked_version
    session.flush()
    latest = repo.latest_sheet(session, ccn)
    if latest is None:
        return f"{label}: released; it has no sheet, nothing published"
    sheet = latest[0]

    def waits() -> str | None:
        """In a review-required state release is not a person's check of the sheet (repo.py)."""
        if (waiting := repo.awaiting_check(session, ccn)) is None:
            return None
        return (
            f"{label}: released; nothing published: {hospital.state} sheets wait for a person's "
            f"check; after comparing version {waiting.detail['version']} with the policy text: "
            f"waive atlas approve --ccn {ccn} --checked-by-kind person|ai --by <name>"
        )

    if blocked != sheet.version:
        return waits() or (
            f"{label}: released; nothing published: version {sheet.version} is "
            f"{sheet.status.value} by the pipeline, an admin decides"
        )
    before = _last_published(session, ccn)
    restored = sheet.model_copy(update={"status": SheetStatus.PUBLISHED})
    written = publish_sheet(session, restored)
    if line := waits():
        return line
    version = written.version if written is not None else sheet.version
    if before is not None and not diff_sheets(before, restored):
        origin = f"the sheet published before the hold (version {before.version})"
    else:
        origin = f"the sheet built while on hold (version {sheet.version})"
    return (
        f"{label}: released; version {version} published: {origin}; "
        f"goes live: {income_rule(restored)}; before the hold: {income_rule(before)}"
    )


# Who may do the second check: a person, or an AI reviewer recorded as that, never as a person.
CHECK_KINDS = ("person", "ai")
# "A. Person", "Jane Doe", "Mary-Ann O'Neil": two or more capitalised words of letters only.
_PERSON_NAME = re.compile(r"[A-Z][a-z'\u2019-]*\.?(?:\s+[A-Z][a-z'\u2019-]*\.?)+")


# An AI reviewer's written reading lives in the repository (docs/reviews/second-read/): given as a
# path in the checkout, or as a URL to the repository.
REPO_ROOT = Path(__file__).resolve().parents[3]
REPO_URL = "https://github.com/Fluffy-SHIBAINU/waive-data/"


def evidence_problem(evidence: str) -> str | None:
    """Why `--evidence` is not a file in the repository or a URL to it, or None."""
    given = evidence.strip()
    if given.startswith(REPO_URL):
        return None
    inside = "://" not in given and not given.startswith(("/", "~", "\\"))
    if not inside or ".." in Path(given).parts:
        return f"--evidence must be a path inside the repository or a URL under {REPO_URL}"
    if not (REPO_ROOT / given).is_file():
        return f"--evidence {given} is not a file in the repository"
    return None


def check_problem(kind: str, by: str, model: str | None, evidence: str | None) -> str | None:
    """Why a second check cannot be recorded as given, or None: the record must say honestly
    who or what checked (person or ai), and an AI reviewer's model and written reading."""
    if kind not in CHECK_KINDS:
        return "--checked-by-kind must be person or ai"
    if not by.strip():
        return "approve needs the name of who checked the sheet (--by)"
    if kind == "person":
        if model or evidence:
            return "--model and --evidence are for --checked-by-kind ai"
        return None
    if not (model or "").strip():
        if _PERSON_NAME.fullmatch(by.strip()):
            return (
                f"--checked-by-kind ai with --by {by.strip()!r}, which looks like a person's "
                "name, and no --model: an AI check names its model; a person's check is "
                "--checked-by-kind person"
            )
        return "an AI check needs --model: the model id of the reviewer"
    if not (evidence or "").strip():
        return "an AI check needs --evidence: the path or URL of its written reading"
    return evidence_problem(evidence or "")


def approve_sheet(
    session: Session,
    ccn: str,
    by: str,
    now: datetime,
    *,
    kind: str,
    model: str | None = None,
    evidence: str | None = None,
) -> str:
    """Publish the version a person or an AI reviewer compared with the hospital's policy text,
    in a state where new versions wait for that (WAIVE_REVIEW_REQUIRED_STATES,
    repo.needs_person_check). Only the version its open `person_check` item names is published,
    and only while it is the newest: a version the pipeline held for a reason of its own is never
    published here. The item records who or what checked it (`kind` person or ai, `by`, an AI's
    `model` and `evidence`) and the date. Nothing in the pipeline may call this: `waive atlas
    approve` does, and a caller inside the waive package other than the command is refused."""
    caller = sys._getframe(1).f_globals.get("__name__", "")
    if caller.startswith("waive.") and caller != "waive.cli":
        raise ValueError(f"approve is never run by pipeline code ({caller})")
    if problem := check_problem(kind, by, model, evidence):
        raise ValueError(problem)
    [hospital] = _known(session, [ccn])
    label = f"{hospital.ccn} {hospital.name}"
    if (current := repo.open_hold(session, ccn)) is not None:
        raise ValueError(
            f"{label}: on hold since {current.held_at:%Y-%m-%d}; `waive atlas release` first"
        )
    item = repo.awaiting_check(session, ccn)
    latest = repo.latest_sheet(session, ccn)
    if item is None or latest is None:
        return f"{label}: no version waits for a person's check; unchanged"
    sheet = latest[0]
    # A person's check is of the text, not of the audits: a version that still quotes the words
    # an audit upheld as wrong (findings.py) is never published here. Released after a hold, the
    # held copy of 220074, 220066 or 221302 would be one.
    upheld = stored_findings(session, ccn)
    rejected = [
        path
        for path, cited in sheet.field_paths()
        if (finding := upheld.get(path)) is not None and finding.matches(cited.quote or "")
    ]
    if rejected:
        raise ValueError(
            f"{label}: version {sheet.version} quotes words an audit upheld as wrong "
            f"({', '.join(rejected)}); rebuild or correct it first; nothing published"
        )
    before = _last_published(session, ccn)
    item.detail = {
        **item.detail,
        "checked_by": by.strip(),
        "checked_by_kind": kind,
        "model": model.strip() if model else None,
        "evidence": evidence.strip() if evidence else None,
        "checked_on": now.date().isoformat(),
        "checked_at": now.isoformat(),
    }
    item.status = "resolved"
    session.flush()
    restored = sheet.model_copy(update={"status": SheetStatus.PUBLISHED})
    written = publish_sheet(session, restored, checked_by=by.strip())
    if written is None:  # cannot happen: the status changes, so the diff is never empty
        raise RuntimeError(f"{ccn}: the approved version was not written")
    item.detail = {**item.detail, "published_version": written.version}
    who = by.strip() if kind == "person" else f"an AI reviewer, {by.strip()} ({model})"
    return (
        f"{label}: version {sheet.version} checked by {who}; version {written.version} "
        f"published; goes live: {income_rule(restored)}; before: {income_rule(before)}"
    )
