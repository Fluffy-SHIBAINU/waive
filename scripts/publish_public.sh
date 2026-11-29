#!/usr/bin/env bash
# Publish main to the public repository without the private atlas data.
#
# The atlas data (everything under data/, the atlas files shipped under src/waive/atlas/data/,
# the atlas, Eve, audit, website-check and wording reports, and any JSON, JSONL or CSV dump under
# docs/superpowers/plans) and the reviews under docs/reviews/ (the AI second reads and the
# builder's reading) live only in the private repository (origin, Fluffy-SHIBAINU/waive-data).
# This script clones main into a folder under var/, removes those paths from every commit,
# checks that none is left anywhere in the history, refuses if a local user path is in any file
# of the rewritten tip (outside USER_PATH_ALLOWED), runs the tests on the result, and pushes it
# to the public repository. Among the tests, tests/unit/test_publish_public.py fails the export
# if any file under src/waive/atlas/data/ that is neither listed below nor on its PUBLIC list
# would be published.
# The rewrite is deterministic, so a later run gives the same commits for the same history and
# the push fast-forwards. The user-path check reads the tip only: older commits keep what they
# held.
#
#   scripts/publish_public.sh            # push to https://github.com/Fluffy-SHIBAINU/waive
#   scripts/publish_public.sh --dry-run  # everything but the push
set -euo pipefail

PUBLIC_URL="${PUBLIC_URL:-https://github.com/Fluffy-SHIBAINU/waive.git}"
PRIVATE_PATHS=(
  data
  docs/reviews
  'docs/reports/atlas-*'
  'docs/reports/eve-atlas-*'
  'docs/reports/free-care-wording-*'
  'docs/reports/publication-audit*'
  'docs/reports/website-check-*'
  'docs/superpowers/plans/*.json'
  'docs/superpowers/plans/*.jsonl'
  'docs/superpowers/plans/*.csv'
  # Atlas data the server reads from the package (CEO Lead, item 101, 2026-11-29).
  src/waive/atlas/data/corrections-ma-2026-11-27.json
  src/waive/atlas/data/corrections-ma-baystate-tiers.json
  src/waive/atlas/data/findings-ma-2026-11-27.json
)
LEAK='^(data/|docs/reviews/|docs/reports/(atlas-|eve-atlas-|free-care-wording-|publication-audit|website-check-)|docs/superpowers/plans/.*\.(json|jsonl|csv)$|src/waive/atlas/data/(corrections-ma-2026-11-27|corrections-ma-baystate-tiers|findings-ma-2026-11-27)\.json$)'

# A local user's home folder, which names the user (macOS). Only the lines below may hold it, each
# as "path|text on the line", with why.
USER_PATH='/Users/'
USER_PATH_ALLOWED=(
  # This script's own pattern, the line above. (The entries name it as ${USER_PATH}, so this
  # list holds no copy of it.)
  "scripts/publish_public.sh|USER_PATH='${USER_PATH}'"
  # The export checklist names the pattern to redact, with a placeholder, not a user's name.
  "docs/PROGRESS.md|such as \`${USER_PATH}<name>/waive-atlas/sources\`"
  # (The one made-up path in the tests, tests/unit/test_baystate_wording.py, was changed to one
  # outside any home folder, so it needs no entry.)
)

ROOT="$(git rev-parse --show-toplevel)"
# A fixed folder under var/ (not committed): the log filter redacts tracebacks whose file paths
# carry long digit runs, as macOS temporary folders do, which would fail a log test.
WORK="$ROOT/var/publish-public"
rm -rf "$WORK"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT
git clone --quiet --no-local --single-branch --branch main "$ROOT" "$WORK/waive"
cd "$WORK/waive"

quoted=""
for path in "${PRIVATE_PATHS[@]}"; do quoted+=" '$path'"; done
FILTER_BRANCH_SQUELCH_WARNING=1 git filter-branch --prune-empty \
  --index-filter "git rm -r -q --cached --ignore-unmatch --$quoted" -- main >/dev/null

if git log --name-only --format= main | grep -E "$LEAK" | sort -u | head -5 | grep .; then
  echo "refusing to push: private paths are still in the history (listed above)" >&2
  exit 1
fi
echo "history clean: $(git rev-list --count main) commits, no private path in any of them"

found=()
while IFS= read -r hit; do
  rest="${hit#main:}"
  file="${rest%%:*}"
  rest="${rest#*:}"
  line="${rest%%:*}"
  text="${rest#*:}"
  allowed=0
  for entry in ${USER_PATH_ALLOWED[@]+"${USER_PATH_ALLOWED[@]}"}; do
    if [[ "$file" == "${entry%%|*}" && "$text" == *"${entry#*|}"* ]]; then allowed=1; fi
  done
  if (( ! allowed )); then found+=("$file:$line"); fi
done < <(git grep -nI -F -e "$USER_PATH" main -- . || true)
if (( ${#found[@]} )); then
  printf '%s\n' "${found[@]}" >&2
  echo "refusing to push: a local user path is in the files above (file:line); redact it, or add the line to USER_PATH_ALLOWED with why" >&2
  exit 1
fi
echo "tip clean: no local user path outside USER_PATH_ALLOWED"

uv run --frozen pytest -q -p no:cacheprovider -o addopts="" -rf | grep -E "^FAILED| passed| failed"

if [[ "${1:-}" == "--dry-run" ]]; then
  echo "dry run: not pushed"
  exit 0
fi
git push "$PUBLIC_URL" main:main
