"""Corrections of a published sheet's quote and source, value unchanged, or of an empty field
(`waive atlas correct`;
docs/runbooks/atlas-quote-corrections-2026-11-27.md).

A check against a hospital's policy body can find the right number under a sentence that does not
support it: a Health Safety Net sentence, another table's heading, a translation. Nothing else in
the atlas rewrites a quote without a model: an audit finding (findings.py) only rejects one, a
refresh rebuilds the whole sheet, and publish_sheet writes no version for a quote-only change
(publish.diff_sheets compares values). A corrections file, shipped in the package
(atlas/data/corrections-<name>.json) so the file reviewed is the one the server runs, names per
hospital the field, its value as it stands, the quote it replaces (`was`) and the new quote, and
the policy body the new quote is from. With `was` null the correction fills a field that is empty
(Baystate's 151-300% band, docs/runbooks/atlas-baystate-tiers.md), under the same checks, and the
sheet must still validate as a whole:
- `stored_id`: a document the hospital already has, used as stored, so the next refresh finds it
  unchanged (a refresh reads a PDF on the hospital's own site through Tavily, and a downloaded
  copy would never hash the same: refresh.fetch_texts);
- `sha256`: a document the hospital does not have yet, downloaded the way the scout downloads one
  (scout.Downloader: the hospital's domain and the asset hosts) and kept only when its text, cut
  as the scout cuts it, hashes to the `sha256` of the copy the check verified.
A source's `effective_date` is recorded only when its `effective_quote` is in the text.

A run corrects every hospital it names or none (the caller's transaction rolls back on
CorrectionRefused). A hospital is refused when it is on hold, its newest sheet is not published,
the field no longer holds `value` under the `was` quote, the new quote is not in the source's
stored text word for word (verify.quote_found), `recheck --withdraw` would rewrite it
(verify.trim_quotes), or `waive atlas recheck` (pipeline.recheck_sheets, run before and after in
the same transaction) would reject the corrected field or find a new sheet-level problem. Other
fields the recheck newly rejects are printed, not refused: storing an English policy sets aside
the translations a sheet still quotes elsewhere, as the pipeline intends (TRANSLATION_REASON).
"""

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.orm import Session

from waive.atlas import repo
from waive.atlas.findings import FIELD_PATHS, quote_key
from waive.atlas.pipeline import Recheck, recheck_sheets
from waive.atlas.publish import diff_sheets
from waive.atlas.schema import Cited, ProcedureSheet, SheetStatus, SourceDoc, SourceKind
from waive.atlas.scout import MAX_CHARS, source_id_for
from waive.atlas.verify import quote_found, trim_quotes
from waive.db import HospitalRow, SourceDocRow

# The text of the document at a URL, downloaded for a hospital whose website is the given domain;
# None when it cannot be downloaded.
Fetch = Callable[[str, str | None], str | None]
POLICY_BODY = "policy body"  # the only kind of source a correction quotes (the scout's "fap")
REFUSED = "REFUSED"
ENTRY_KEYS = ("ccn", "hospital", "field", "value", "was", "quote", "source")
# Who stands behind a corrected version where new versions wait for a person's check.
CHECKED_BY = "a corrections file checked against the policy body"


class CorrectionRefused(ValueError):
    """At least one hospital cannot be corrected as the file says. `lines` is the whole report,
    the refusals included; the caller rolls back, so nothing is written."""

    def __init__(self, lines: list[str]) -> None:
        super().__init__("; ".join(line.strip() for line in lines if REFUSED in line))
        self.lines = lines


@dataclass(frozen=True)
class SourceSpec:
    key: str
    title: str
    url: str
    stored_id: str | None
    sha256: str | None
    effective_date: date | None
    effective_quote: str | None


@dataclass(frozen=True)
class Correction:
    ccn: str
    hospital: str  # the registry's name, a check on the CCN
    field: str
    value: Any  # as the sheet's JSON holds it ("150")
    was: str | None  # None: the field is empty and the correction fills it
    quote: str
    source: SourceSpec
    # Why the entry waits (Mercy's, until its sheet is rebuilt): a run skips it unless its CCN is
    # named with --ccn, and then refuses it as any other while the sheet is held.
    prepared: str | None = None


def corrections_file(name: str) -> Path:
    """The corrections file shipped with Waive under `name` (ma-2026-11-27)."""
    return Path(str(resources.files("waive.atlas") / "data" / f"corrections-{name}.json"))


def _source_spec(key: str, entry: Any) -> SourceSpec:
    if not isinstance(entry, Mapping) or entry.get("type") != POLICY_BODY:
        raise ValueError(f"source {key}: type must be {POLICY_BODY!r}")
    if not all(isinstance(entry.get(name), str) and entry[name] for name in ("title", "url")):
        raise ValueError(f"source {key}: needs a title and a url")
    if ("stored_id" in entry) == ("sha256" in entry):
        raise ValueError(f"source {key}: give stored_id or sha256, not both or neither")
    effective = entry.get("effective_date")
    if effective is not None and not entry.get("effective_quote"):
        raise ValueError(
            f"source {key}: an effective_date needs the effective_quote it is read from"
        )
    return SourceSpec(
        key=key,
        title=entry["title"],
        url=entry["url"],
        stored_id=entry.get("stored_id"),
        sha256=entry.get("sha256"),
        effective_date=date.fromisoformat(effective) if effective else None,
        effective_quote=entry.get("effective_quote"),
    )


def load_corrections(path: Path) -> list[Correction]:
    """The corrections in the file at `path`. A malformed file raises ValueError (or KeyError),
    never a partial list."""
    data = json.loads(path.read_text(encoding="utf-8"))
    sources = {key: _source_spec(key, entry) for key, entry in data["sources"].items()}
    corrections: list[Correction] = []
    for index, entry in enumerate(data["corrections"], start=1):
        if missing := [key for key in ENTRY_KEYS if key not in entry]:
            raise ValueError(f"correction {index}: missing {', '.join(missing)}")
        if entry["field"] not in FIELD_PATHS:
            raise ValueError(f"correction {index}: no field {entry['field']} on a sheet")
        if entry["source"] not in sources:
            raise ValueError(f"correction {index}: no source {entry['source']}")
        values = {key: entry[key] for key in ENTRY_KEYS if key != "source"}
        prepared = entry.get("prepared")
        corrections.append(Correction(**values, source=sources[entry["source"]], prepared=prepared))
    pairs = [(c.ccn, c.field) for c in corrections]
    if len(set(pairs)) != len(pairs):
        raise ValueError("a hospital's field is corrected twice")
    return corrections


def _cited(sheet: ProcedureSheet, path: str) -> Cited[Any] | None:
    section, name = path.split(".")
    return getattr(getattr(sheet, section), name)


def _json_value(cited: Cited[Any]) -> Any:
    return cited.model_dump(mode="json")["value"]


def _as_cited(
    sheet: ProcedureSheet, correction: Correction, source_id: str, today: date
) -> Cited[Any]:
    """The correction's value, quote and source as the field's own type: the file's "150" and
    150 are the same value, and a malformed one raises ValidationError."""
    section, name = correction.field.split(".")
    annotation = type(getattr(sheet, section)).model_fields[name].annotation
    found = TypeAdapter(annotation).validate_python(
        {
            "value": correction.value,
            "quote": correction.quote,
            "source_id": source_id,
            "checked_on": today,
        }
    )
    assert isinstance(found, Cited)
    return found


@dataclass
class _Run:
    session: Session
    today: date
    fetch: Fetch
    downloaded: set[str] = field(default_factory=set)


def _source_row(
    run: _Run, hospital: HospitalRow, spec: SourceSpec, problems: list[str]
) -> SourceDocRow | None:
    """The stored document the source names, linked to the hospital, downloaded and stored first
    when the file pins it by `sha256` and it is not stored yet; None, the reason in `problems`."""
    session = run.session
    if spec.stored_id is not None:
        row = session.get(SourceDocRow, spec.stored_id)
        if row is None or hospital not in row.hospitals or row.url != spec.url:
            problems.append(f"{spec.stored_id} is not this hospital's stored copy of {spec.url}")
            return None
        return row
    assert spec.sha256 is not None
    row = session.get(SourceDocRow, source_id_for("fap", spec.sha256))
    if row is not None:
        if row.sha256 != spec.sha256:
            problems.append(f"{row.id} is stored with another sha256")
            return None
        return repo.save_source(session, repo.source_doc(row), row.text, hospital.ccn)  # links it
    text = run.fetch(spec.url, hospital.website_domain)
    if text is None:
        problems.append(f"could not download {spec.url}")
        return None
    text = text[:MAX_CHARS]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if digest != spec.sha256:
        problems.append(
            f"{spec.url} changed since the check: its text hashes to {digest[:16]}, "
            f"not {spec.sha256[:16]}"
        )
        return None
    doc = SourceDoc(
        id=source_id_for("fap", digest),
        kind=SourceKind.HOSPITAL_WEB,
        url=spec.url,
        title=spec.title,
        fetched_on=run.today,
        sha256=digest,
    )
    run.downloaded.add(doc.id)
    return repo.save_source(session, doc, text, hospital.ccn)


def _source(
    run: _Run, hospital: HospitalRow, spec: SourceSpec, problems: list[str], notes: list[str]
) -> tuple[SourceDoc, str] | None:
    """The source's document and stored text, with its effective date recorded when the text
    states it; None, the reason in `problems`, when there is none to quote."""
    row = _source_row(run, hospital, spec, problems)
    if row is None:
        return None
    if spec.effective_date is not None and quote_found(spec.effective_quote or "", row.text):
        if row.effective_date not in (None, spec.effective_date):
            problems.append(f"{row.id} is stored as effective {row.effective_date}")
            return None
        row.effective_date = spec.effective_date
        run.session.flush()
    elif spec.effective_date is not None:
        notes.append(f'its text does not say "{spec.effective_quote}": effective date left empty')
    doc = repo.source_doc(row)
    how = "downloaded in this run" if doc.id in run.downloaded else "stored"
    effective = f"effective {doc.effective_date}" if doc.effective_date else "no effective date"
    notes.insert(0, f"source {doc.id}: {doc.title}, {effective}, fetched {doc.fetched_on} ({how})")
    return doc, row.text


def _with_field(
    sheet: ProcedureSheet, path: str, cited: Cited[Any], doc: SourceDoc
) -> ProcedureSheet:
    """`sheet` with `cited` at `path` and `doc` in its sources, in the place of its older copy."""
    section, name = path.split(".")
    sources = [doc if source.id == doc.id else source for source in sheet.sources]
    if doc not in sources:
        sources.append(doc)
    return sheet.model_copy(
        update={
            section: getattr(sheet, section).model_copy(update={name: cited}),
            "sources": sources,
        }
    )


def _correct_field(
    run: _Run,
    hospital: HospitalRow,
    sheet: ProcedureSheet,
    correction: Correction,
    out: list[str],
    diff: dict[str, Any],
) -> ProcedureSheet:
    """`sheet` with the correction made, one line each for before, after and the source in `out`
    (a refusal is a line containing REFUSED) and what changed in `diff`."""
    fill = correction.was is None
    shown = json.dumps(correction.value, ensure_ascii=False)
    out.append(
        f"  {correction.field}: {shown} (fills an empty field)"
        if fill
        else f"  {correction.field}: {correction.value} (value unchanged)"
    )
    cited = _cited(sheet, correction.field)
    problems: list[str] = []
    notes: list[str] = []
    source = None
    try:
        wanted = _as_cited(sheet, correction, "check", run.today).value
    except ValidationError as error:
        problems.append(f"the file's value is not a valid {correction.field}: {error}")
    else:
        # A fill finds the field empty, or (a rerun) holding this value under this quote.
        quotes = {quote_key(correction.was or correction.quote), quote_key(correction.quote)}
        if cited is None and not fill:
            problems.append("the field holds nothing")
        elif cited is not None and cited.value != wanted:
            held = _json_value(cited)
            problems.append(
                f"the field is no longer empty: it holds {held}"
                if fill
                else f"the field holds {held}"
            )
        elif cited is not None and quote_key(cited.quote or "") not in quotes:
            problems.append(f'its quote is no longer the one the check found: "{cited.quote}"')
        else:
            source = _source(run, hospital, correction.source, problems, notes)
    if source is not None and not quote_found(correction.quote, source[1]):
        problems.append(f"the new quote is not in {source[0].id} word for word")
    if problems or source is None or (cited is None and not fill):
        out.extend(f"    {REFUSED}: {problem}" for problem in problems)
        return sheet
    doc, text = source
    if cited is None:
        new = _as_cited(sheet, correction, doc.id, run.today)
    else:
        new = cited.model_copy(
            update={"quote": correction.quote, "source_id": doc.id, "checked_on": run.today}
        )
        if (cited.quote, cited.source_id) == (new.quote, new.source_id):
            new = cited  # a rerun: already corrected
    if cited is None:
        out.append("    before: empty")
    else:
        out.append(f'    before: "{cited.quote}" [{cited.source_id}]')
    out.append(f'    after:  "{new.quote}" [{doc.id}]')
    out.extend(f"    {note}" for note in notes)
    updated = _with_field(sheet, correction.field, new, doc)
    try:
        # model_copy skips the validators: a filled table must still be ascending and apart.
        ProcedureSheet.model_validate(updated.model_dump(mode="json"))
    except ValidationError as error:
        out.append(f"    {REFUSED}: the sheet would not be valid: {error}")
        return sheet
    grounded = _cited(trim_quotes(updated, {doc.id: text}), correction.field)
    if grounded is None or grounded.quote != correction.quote:
        out.append(f"    {REFUSED}: `recheck --withdraw` would rewrite the new quote")
        return sheet
    diff.update(diff_sheets(sheet, updated))  # the value, when the correction fills the field
    for key in ("quote", "source_id"):
        if getattr(cited, key, None) != getattr(new, key):  # cited is None for a fill
            diff[f"{correction.field}.{key}"] = {
                "old": getattr(cited, key, None),
                "new": getattr(new, key),
            }
    old_doc = next((source for source in sheet.sources if source.id == doc.id), None)
    if old_doc is not None and old_doc.effective_date != doc.effective_date:
        diff[f"sources.{doc.id}.effective_date"] = {
            "old": None if old_doc.effective_date is None else old_doc.effective_date.isoformat(),
            "new": None if doc.effective_date is None else doc.effective_date.isoformat(),
        }
    return updated


def _correct_hospital(
    run: _Run, hospital: HospitalRow, corrections: list[Correction], lines: list[str]
) -> tuple[ProcedureSheet, dict[str, Any]] | None:
    """The hospital's next sheet version and its diff, after its lines in `lines`; None when it
    is refused or nothing changes."""
    label = f"{hospital.ccn} {hospital.name}"
    found = repo.latest_sheet(run.session, hospital.ccn)
    # A version waiting for a second check (WAIVE_REVIEW_REQUIRED_STATES) may be corrected: the
    # corrected version waits in its place, so the second check covers what goes live.
    waiting = repo.awaiting_check(run.session, hospital.ccn) is not None
    if repo.open_hold(run.session, hospital.ccn) is not None:
        refusal = "on hold; corrections wait for `waive atlas release`"
    elif found is None or (found[0].status is not SheetStatus.PUBLISHED and not waiting):
        refusal = "its newest sheet is not published"
    elif mismatch := [c.hospital for c in corrections if c.hospital != hospital.name]:
        refusal = f"the file names it {mismatch[0]}"
    else:
        refusal = None
    if refusal is not None or found is None:
        lines.append(f"{label}: {REFUSED}: {refusal}")
        return None
    sheet = updated = found[0]
    diff: dict[str, Any] = {}
    out: list[str] = []
    for correction in corrections:
        updated = _correct_field(run, hospital, updated, correction, out, diff)
    changed = updated != sheet
    state = "waiting for a second check" if waiting else "published"
    after = f" -> version {sheet.version + 1} {state}" if changed else ", unchanged"
    lines.append(f"{label}: version {sheet.version} {state}{after}")
    lines.extend(out)
    if not changed or any(REFUSED in line for line in out):
        return None
    # Written as published: a waiting copy's correction is then gated again (no check passed).
    return updated.model_copy(
        update={"version": sheet.version + 1, "status": SheetStatus.PUBLISHED}
    ), diff


def _rejected(found: Mapping[str, Recheck], ccn: str) -> list[tuple[str, str]]:
    entry = found.get(ccn)
    return [] if entry is None else list(entry.rejected)


def apply_corrections(
    session: Session,
    corrections: Sequence[Correction],
    today: date,
    fetch: Fetch,
    ccns: Sequence[str] | None = None,
) -> list[str]:
    """Correct the hospitals in `corrections` (those in `ccns`, when given) in the caller's
    transaction, and say what changed, hospital by hospital. Raises CorrectionRefused with the
    whole report when any hospital is refused; the caller's transaction must then roll back."""
    lines: list[str] = []
    if ccns and (unknown := sorted(set(ccns) - {c.ccn for c in corrections})):
        lines.append(f"{REFUSED}: not in the corrections file: {', '.join(unknown)}")
    by_ccn: dict[str, list[Correction]] = {}
    skipped: dict[str, Correction] = {}
    for correction in corrections:
        if correction.prepared and not (ccns and correction.ccn in ccns):
            skipped.setdefault(correction.ccn, correction)
        elif not ccns or correction.ccn in ccns:
            by_ccn.setdefault(correction.ccn, []).append(correction)
    for ccn, correction in skipped.items() if not ccns else ():
        lines.append(f"{ccn} {correction.hospital}: skipped: {correction.prepared}")
    hospitals = {ccn: repo.lock_hospital(session, ccn) for ccn in by_ccn}
    states = sorted({row.state for row in hospitals.values() if row is not None})
    before = {entry.ccn: entry for state in states for entry in recheck_sheets(session, state)}
    run = _Run(session, today, fetch)
    written: dict[str, set[str]] = {}
    for ccn, group in by_ccn.items():
        hospital = hospitals[ccn]
        if hospital is None:
            lines.append(f"{ccn}: {REFUSED}: not in the registry")
            continue
        waiting = repo.awaiting_check(session, ccn) is not None
        corrected = _correct_hospital(run, hospital, group, lines)
        if corrected is not None:
            # A person checked the new quote against the policy body (the file under review), so
            # no person's check waits for it (repo.needs_person_check). A filled field's new value
            # goes live on that check alone, with no name recorded (atlas-baystate-tiers.md). A
            # correction of a version waiting for a second check waits for it in turn.
            repo.add_sheet_version(session, *corrected, checked_by=None if waiting else CHECKED_BY)
            written[ccn] = {correction.field for correction in group}
    after = {entry.ccn: entry for state in states for entry in recheck_sheets(session, state)}
    for ccn, fields in written.items():
        old = _rejected(before, ccn)
        for path, reason in _rejected(after, ccn):
            if path in fields or (path == "sheet" and (path, reason) not in old):
                lines.append(
                    f"{ccn}: {REFUSED}: `waive atlas recheck` would reject {path}: {reason}"
                )
            elif (path, reason) not in old:
                lines.append(
                    f"{ccn}: note: the next `waive atlas recheck` rejects {path}: {reason}"
                )
    if any(REFUSED in line for line in lines):
        raise CorrectionRefused(lines)
    return lines
