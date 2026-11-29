"""What scripts/publish_public.sh may publish from src/waive/atlas/data/ (CEO Lead, item 101,
2026-11-29): only the files on PUBLIC; every other file there must be on the script's
PRIVATE_PATHS. The rule (docs/PROGRESS.md, 2026-10-24): "all the data thats used in the database
should be private it should never be public". The export runs the tests on its rewritten copy, so
a file under src/waive/atlas/data/ that is in that copy's tip or in any of its commits, and is on
neither list, fails the export before the push. Here, in the private repository, it fails as soon
as such a file is committed.

The tests that read those files call `skip_without` and skip in the public copy. In the private
repository, a missing one fails here instead, so nothing skips there."""

import fnmatch
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "publish_public.sh"
ATLAS_DATA = "src/waive/atlas/data/"
# Exactly the atlas-data files the public repository already holds (its tip 2bf7fb9, read
# 2026-11-29): none.
PUBLIC: frozenset[str] = frozenset()


def private_paths() -> list[str]:
    """The PRIVATE_PATHS entries of scripts/publish_public.sh, one per line, quotes and comments
    dropped."""
    block = re.search(r"^PRIVATE_PATHS=\((.*?)^\)", SCRIPT.read_text(), re.S | re.M)
    assert block, f"no PRIVATE_PATHS=( ... ) in {SCRIPT}"
    entries = (line.split("#")[0].strip().strip("'\"") for line in block.group(1).splitlines())
    return [entry for entry in entries if entry]


def is_private(path: str, entries: list[str]) -> bool:
    """True if `git rm -r --cached -- <entry>` removes `path` for some entry: the entry names the
    file or a folder above it, or is a pathspec glob (where * also matches /)."""
    return any(
        path == entry
        or path.startswith(entry.rstrip("/") + "/")
        or fnmatch.fnmatchcase(path, entry)
        for entry in entries
    )


def git(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True
    ).stdout


def atlas_data_in_history() -> set[str]:
    """Every path under src/waive/atlas/data/ that any commit of HEAD touches, the tip's files
    among them (in a shallow clone, the one commit lists all of them)."""
    out = git("log", "--format=", "--name-only", "HEAD", "--", ATLAS_DATA)
    return {line for line in out.splitlines() if line}


def private_repository() -> bool:
    """Only the private repository tracks data/. The export removes it from every commit, so
    neither the export's copy nor the public repository (whose own CI runs these tests) has it."""
    return bool(git("ls-tree", "--name-only", "HEAD", "--", "data").strip())


def skip_without(*paths: Path) -> None:
    """Skip the calling test, or its whole module when called at import, if one of these shipped
    atlas files is absent: they are private, so the public copy has none of them."""
    missing = [f"{ATLAS_DATA}{path.name}" for path in paths if not path.exists()]
    if missing:
        pytest.skip(
            f"private atlas data, not in the public repository: {', '.join(missing)}",
            allow_module_level=True,
        )


@pytest.mark.parametrize(
    ("path", "private"),
    [
        ("data/atlas/ma.json", True),
        ("docs/reviews/second-read/README.md", True),
        ("docs/reports/atlas-ma-2026-10-01.md", True),
        ("docs/superpowers/plans/a/b.jsonl", True),
        ("src/waive/atlas/data/findings-ma-2026-11-27.json", True),
        ("src/waive/atlas/data/findings-ma-2026-12-01.json", False),
        ("src/waive/atlas/corrections.py", False),
        ("database.py", False),
        ("docs/reviewsx/a.md", False),
    ],
)
def test_the_matcher_reads_the_script_as_git_does(path, private):
    assert is_private(path, private_paths()) is private


def test_no_atlas_data_file_is_published_unless_it_is_on_the_public_list():
    entries = private_paths()
    published = sorted(
        path
        for path in atlas_data_in_history()
        if path not in PUBLIC and not is_private(path, entries)
    )
    assert published == [], (
        f"these would reach the public repository: {published}. Add each to PRIVATE_PATHS (and"
        f" LEAK) in {SCRIPT.relative_to(ROOT)}, or to PUBLIC here with the decision that allows it."
    )


def test_in_the_private_repository_every_private_atlas_file_is_there():
    if not private_repository():
        pytest.skip("public copy: the private atlas files are removed from it on purpose")
    entries = [entry for entry in private_paths() if entry.startswith(ATLAS_DATA)]
    assert entries, f"no {ATLAS_DATA} entry in PRIVATE_PATHS of {SCRIPT.relative_to(ROOT)}"
    missing = [entry for entry in entries if not list(ROOT.glob(entry))]
    assert missing == [], f"missing here, so the tests that read them would skip: {missing}"
