"""Pin each upheld audit finding to the quote it was upheld on.

The findings file (data/atlas-audit/_findings.json, private like the rest of data/) lists the
upheld findings, one per hospital and field: {ccn, field, quote_sha256, reason, hold, audit,
upheld_by}. An auditor adds an entry without `quote_sha256`; this script fills it in from the
quote the hospital's latest stored sheet version cites for that field (findings.quote_key), so no
hash is ever typed by hand. An entry whose field the latest version does not carry cannot be
pinned and is dropped from the file. An entry that already has its hash is never re-pointed: the
finding was upheld on those words, and a rebuild that quotes other words is judged afresh; the
script only says whether the latest version still quotes them. The atlas is opened read-only
(SQLite `mode=ro`, as audit_rules_check.copy_atlas opens it, so versions still in its
write-ahead log are read too). No model call, no network.

    uv run python scripts/write_audit_findings.py --db var/waive.db
    uv run waive atlas record-findings            # then store them with their hospitals
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from waive.atlas.findings import FINDING_FIELDS, load_findings, quote_key
from waive.atlas.schema import ProcedureSheet

DEFAULT_DB = Path("var/waive.db")
DEFAULT_FILE = Path("data/atlas-audit/_findings.json")
KEYS = ("ccn", *FINDING_FIELDS)


def latest_sheets(db: Path, ccns: set[str]) -> dict[str, ProcedureSheet]:
    """The latest stored version of each hospital's sheet, read from a read-only connection to
    the atlas: a writer may be at work on it, and its newest versions may still be in the WAL."""
    reader = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        sheets: dict[str, ProcedureSheet] = {}
        for ccn in sorted(ccns):
            row = reader.execute(
                "SELECT body FROM sheets WHERE ccn = ? ORDER BY version DESC LIMIT 1", (ccn,)
            ).fetchone()
            if row is not None:
                body = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                sheets[ccn] = ProcedureSheet.model_validate(body)
        return sheets
    finally:
        reader.close()


def latest_quote(sheet: ProcedureSheet | None, field: str) -> str | None:
    cited = dict(sheet.field_paths()).get(field) if sheet else None
    return cited.quote if cited and cited.quote else None


def pin(entries: list[dict[str, Any]], sheets: dict[str, ProcedureSheet]) -> tuple[list, list]:
    """The entries with each missing hash filled in (those that cannot be pinned left out), and a
    line for each entry saying what happened to it."""
    kept, lines = [], []
    for entry in entries:
        ccn, field = entry["ccn"], entry["field"]
        sheet = sheets.get(ccn)
        where = f"{sheet.hospital.state if sheet else '??'} {ccn} {field}"
        quote = latest_quote(sheet, field)
        if entry.get("quote_sha256"):
            same = quote is not None and quote_key(quote) == entry["quote_sha256"]
            lines.append(
                f"{where}: kept; the latest version {'still quotes' if same else 'no longer quotes'} its words"
            )
            kept.append(entry)
        elif quote is None:
            version = f"version {sheet.version}" if sheet else "no sheet"
            lines.append(f"{where}: dropped; the latest stored sheet ({version}) does not carry it")
        else:
            lines.append(f"{where}: pinned to version {sheet.version}'s quote")
            kept.append({**entry, "quote_sha256": quote_key(quote)})
    return [{key: entry[key] for key in KEYS} for entry in kept], lines


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="the atlas (read-only)")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE, help="the findings file")
    args = parser.parse_args(argv)
    if not args.db.is_file():
        print(f"no atlas at {args.db}", file=sys.stderr)
        return 2
    entries = json.loads(args.file.read_text(encoding="utf-8"))
    needed = set(KEYS) - {"quote_sha256"}
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict) and needed <= entry.keys() for entry in entries
    ):
        print(
            f"{args.file}: expected a list of findings, each with {sorted(needed)}", file=sys.stderr
        )
        return 2
    sheets = latest_sheets(args.db, {str(entry["ccn"]) for entry in entries})
    pinned, lines = pin(entries, sheets)
    text = json.dumps(pinned, indent=2) + "\n"
    args.file.write_text(text, encoding="utf-8")
    # What the pipeline will read: every entry written must load as a finding.
    loaded = sum(len(by_field) for by_field in load_findings(args.file).values())
    print("\n".join(lines))
    print(f"{len(pinned)} findings in {args.file} ({loaded} load as findings)")
    return 0 if loaded == len(pinned) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
