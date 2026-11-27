"""Upheld audit findings: field readings no safe rule catches, rejected one sheet at a time.

The audits found readings that no mechanical rule can catch without rejecting correct fields
elsewhere (the lesson of 7.17.10): a discount table the policy gives insured patients only, a
row paired one column off, a free-care limit taken from a clinic's own schedule. Each upheld
finding names one field of one hospital's sheet and the quote it was read from, by `quote_key`.
`verify.verify_sheet` rejects that field for as long as the sheet quotes the same words (a
rebuild that quotes something else is judged afresh), and holds the sheet when the finding says
so (`hold`). A finding never writes a value.

The private file data/atlas-audit/_findings.json (`Settings.audit_findings`) is the source of
truth; `load_findings` reads it. The server's container image carries no data/ folder, so
`record_findings` keeps each finding with its hospital as a resolved `audit_finding` review item,
as eve_import.record_owner_rulings keeps the owner's rulings, and `stored_findings` reads them
back wherever the pipeline verifies a stored hospital's sheet (`waive atlas record-findings`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from waive.atlas import repo
from waive.atlas.schema import SECTIONS, ProcedureSheet
from waive.atlas.verify import normalize

log = logging.getLogger(__name__)

# The review item that keeps an upheld finding with its hospital, and the fields it holds (the
# CCN is the item's).
AUDIT_FINDING = "audit_finding"
FINDING_FIELDS = ("field", "quote_sha256", "reason", "hold", "audit", "upheld_by")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TEXT_FIELDS = ("reason", "audit", "upheld_by")
# The field paths a sheet cites, as ProcedureSheet.field_paths names them.
FIELD_PATHS = frozenset(
    f"{section}.{name}"
    for section in SECTIONS
    for name in ProcedureSheet.model_fields[section].annotation.model_fields
)


def quote_key(quote: str) -> str:
    """What a finding names its quote by: the SHA-256 (hex) of the quote as the verifier compares
    it (verify.normalize), so typography, line breaks and case do not count as other words."""
    return hashlib.sha256(normalize(quote).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Finding:
    """An audit upheld that a field's reading of the quote `quote_sha256` names is wrong:
    `reason` in the finding's own words, whether it holds the sheet, which audit found it and
    who upheld it."""

    quote_sha256: str
    reason: str
    hold: bool
    audit: str
    upheld_by: str

    def matches(self, quote: str) -> bool:
        """Whether `quote` is the quote the finding was upheld on."""
        return self.quote_sha256 == quote_key(quote)


def _parsed(entry: Any) -> tuple[str, Finding] | str:
    """The field and the finding an entry of the file (or an item's detail) holds, or what is
    wrong with it."""
    if not isinstance(entry, Mapping):
        return "not an object"
    if missing := [key for key in FINDING_FIELDS if key not in entry]:
        return "missing " + ", ".join(missing)
    if entry["field"] not in FIELD_PATHS:
        return "no such field on a sheet"
    if not isinstance(entry["quote_sha256"], str) or not _SHA256.fullmatch(entry["quote_sha256"]):
        return "quote_sha256 is not a SHA-256 in lowercase hex"
    if not isinstance(entry["hold"], bool):
        return "hold is not true or false"
    if any(not isinstance(entry[key], str) or not entry[key].strip() for key in _TEXT_FIELDS):
        return "reason, audit and upheld_by must be words"
    finding = Finding(
        quote_sha256=entry["quote_sha256"],
        reason=entry["reason"],
        hold=entry["hold"],
        audit=entry["audit"],
        upheld_by=entry["upheld_by"],
    )
    return entry["field"], finding


def load_findings(path: Path) -> dict[str, dict[str, Finding]]:
    """The upheld findings in the file at `path`, by CCN, then field path: a JSON list of
    {ccn, field, quote_sha256, reason, hold, audit, upheld_by}. A missing file is no findings; a
    malformed entry is skipped with a logged warning, and a later entry for the same field wins.
    A file that cannot be read as such a list is an error, never "no findings": the readings it
    lists would publish again."""
    if not path.exists():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError(f"expected a JSON list of findings, not {type(rows).__name__}")
    found: dict[str, dict[str, Finding]] = {}
    for index, row in enumerate(rows, start=1):
        parsed = _parsed(row)
        ccn = row.get("ccn") if isinstance(row, Mapping) else None
        if isinstance(parsed, str) or not isinstance(ccn, str) or not ccn.strip():
            why = parsed if isinstance(parsed, str) else "ccn is not a string"
            log.warning("audit findings %s: entry %d skipped (%s)", path.name, index, why)
            continue
        field, finding = parsed
        found.setdefault(ccn, {})[field] = finding
    return found


def record_findings(session: Session, findings: Mapping[str, Mapping[str, Finding]]) -> int:
    """Keep the upheld findings (`load_findings`) with their hospitals as resolved `audit_finding`
    items, so every path that verifies a stored sheet finds them wherever it runs. A finding is a
    settled decision, not work for the admin queue, so its item is resolved and appears in no list
    of open items. A finding gets a new item unless it is already the hospital's newest finding
    on that field (`stored_findings`), whole: a rerun of the same file records nothing, a revised
    finding (another quote, or the same quote with another `hold` or reason) is recorded and wins
    as the newest, and an older file read again re-asserts its findings the same way. Hospitals
    with no sheet get theirs too. Returns how many items were recorded."""
    recorded = 0
    for ccn, by_field in findings.items():
        newest = stored_findings(session, ccn)
        for field, finding in by_field.items():
            if newest.get(field) == finding:
                continue
            item = repo.add_review_item(
                session, ccn, AUDIT_FINDING, {"field": field, **asdict(finding)}
            )
            repo.set_review_status(session, item.id, "resolved")
            newest[field] = finding
            recorded += 1
    return recorded


def findings_file(name: str) -> Path:
    """The findings file shipped with Waive under `name` (ma-2026-11-27), so the file reviewed is
    the one the server runs (the container image carries no data/ folder). Its entries also hold
    the quote itself and the hospital's name, for whoever reviews it; `load_findings` reads only
    the fields a finding has."""
    return Path(str(resources.files("waive.atlas") / "data" / f"findings-{name}.json"))


def finding_lines(session: Session, findings: Mapping[str, Mapping[str, Finding]]) -> list[str]:
    """What `record_findings` would do with each finding, one line each, before it runs: recorded,
    already recorded, or recorded over another finding on the same field, which then no longer
    rejects anything (the newest finding per field wins)."""
    lines = []
    for ccn, by_field in findings.items():
        hospital = repo.get_hospital(session, ccn)
        label = f"{ccn} {hospital.name}" if hospital else f"{ccn} (not in the registry)"
        newest = stored_findings(session, ccn)
        for field, finding in by_field.items():
            stored = newest.get(field)
            if stored == finding:
                what = "already recorded; unchanged"
            elif stored is None:
                what = "recorded"
            elif stored.quote_sha256 == finding.quote_sha256:
                what = "recorded; revises the finding stored on the same quote"
            else:
                what = (
                    f"recorded; replaces the finding stored on quote {stored.quote_sha256[:12]}, "
                    "which then rejects nothing"
                )
            effect = "holds the sheet" if finding.hold else "drops the field"
            lines.append(f"{label}: {field}: {what}; {effect} while it quotes these words")
    return lines


def stored_findings(session: Session, ccn: str) -> dict[str, Finding]:
    """The upheld findings on a hospital's sheet as `record_findings` stored them, by field path:
    the newest item for each field, whatever its status. An item that does not hold a finding
    (edited by hand) is passed over."""
    found: dict[str, Finding] = {}
    for item in repo.review_items_of_kind(session, ccn, AUDIT_FINDING):
        parsed = _parsed(item.detail)
        if isinstance(parsed, str):
            # The CCN, not the item's id: a long run of digits would be dropped as personal.
            log.warning("an audit_finding item of %s skipped (%s)", ccn, parsed)
            continue
        field, finding = parsed
        found[field] = finding
    return found
