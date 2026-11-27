# Runbook: take three Massachusetts sheets down ("hold")

Approved by the owner on 2026-11-27. Do the steps in this order. Each command is meant to be
approved on its own line. Nothing here was run by the author; it waits for the deploy.

| CCN | Hospital | Shown now | Why it comes down |
| --- | --- | --- | --- |
| 220074 | Southcoast Hospitals Group | free care to 150% | the policy says 200% |
| 220066 | Mercy Medical Center, Springfield | the old owner's 200% | joined Baystate Health on 2026-11-01 |
| 221302 | Fairview Hospital | free care to 400% | the policy has no free-care limit of its own |

While a hospital is held, its atlas page says "We are rechecking this hospital's financial
assistance policy, so no figures are shown right now." and links the hospital's own website. Its
JSON says `"status": "under_review"` with no figures. It leaves the published counts, `/start`
says the policy is still being checked, and cases for it wait ("under review") with no answer
and no packet. Nothing is deleted: every sheet version stays in the database. A scheduled refresh,
a rebuild, an import or `publish-reported` can still write a new version, but it is stored held.
Only `waive atlas release` publishes again.

## 1. Deploy the image

Build and switch the image for the commit named in the pull request report, the same way as the
2026-11-22 deploy (docs/PROGRESS.md, "Round 3 live-site fixes deployed"): build `waive:<commit>`
on the VM, change only the `WAIVE_IMAGE` line of `/opt/waive/.env`, then:

```sh
cd /opt/waive && docker compose up -d app
```

The app creates the new `atlas_holds` table when it starts. Rollback: set `WAIVE_IMAGE` back to
`waive:2823233` and run the same command. The old image runs with the table in place; only its
`waive db copy` would stop at the table it does not know.

## 2. Hold the three hospitals (one command)

First the dry run. It writes nothing and prints one line per hospital:

```sh
cd /opt/waive && docker compose exec app waive atlas hold --ccn 220074 --ccn 220066 --ccn 221302 --reason "Wrong income limit found on the 2026-11-27 check; hold until rechecked" --by "Shawn" --dry-run
```

Expect three lines of the form `220074 SOUTHCOAST HOSPITALS GROUP: held; published version N
taken down, version N+1 stored held`, then `Dry run: nothing was written.` Stop if a line says
`not in the registry`, `already on hold`, `has no sheet` or `was already held`, and report it.

Then the real run, the same command without `--dry-run`:

```sh
cd /opt/waive && docker compose exec app waive atlas hold --ccn 220074 --ccn 220066 --ccn 221302 --reason "Wrong income limit found on the 2026-11-27 check; hold until rechecked" --by "Shawn"
```

Expect the same three lines and `Done.` The three are held together or not at all: if any CCN is
unknown, nothing is written. The reason and `--by` are kept in the `atlas_holds` table only; they
are never shown on a page or in the JSON.

## 3. Check

The atlas pages and their JSON are open to everyone, so these need no sign-in.

Each page shows the recheck notice (expect `1` for each):

```sh
for c in 220074 220066 221302; do curl -s https://waive.kindred-ai.dev/atlas/$c | grep -c "We are rechecking this hospital"; done
```

No page shows a percentage (expect no output):

```sh
for c in 220074 220066 221302; do curl -s https://waive.kindred-ai.dev/atlas/$c | grep -Eo '[0-9]+ ?%'; done
```

Each JSON is under review with no figures (expect `"status":"under_review"` and `"ledger":null`,
and no `eligibility`):

```sh
for c in 220074 220066 221302; do curl -s https://waive.kindred-ai.dev/atlas/$c.json; echo; done
```

By eye, open the three pages on a phone:

- https://waive.kindred-ai.dev/atlas/220074
- https://waive.kindred-ai.dev/atlas/220066
- https://waive.kindred-ai.dev/atlas/221302

Each shows "For current information, see the hospital's own website:" and a link. Check that the
link is the hospital's own current site. For 220066 this matters most: after the move to Baystate
Health the registry may still hold the old owner's website. If a link is wrong, report it; do not
release. (A page shows no link when the registry has no website it is sure of.)

The photo step's new sentence is in the deployed image (expect `1`):

```sh
cd /opt/waive && docker compose exec app python -c "import pathlib, waive; print((pathlib.Path(waive.__file__).parent / 'web/templates/senior_start.html').read_text().count('Your photo is sent to an AI reading service'))"
```

To see it by eye, start a case at https://waive.kindred-ai.dev/ (the photo step shows "Your photo
is sent to an AI reading service so the bill can be read. ..."), then delete the case with its
Delete button.

## 4. Release one hospital, later

Release only after that hospital's sheet has been corrected. A sheet built while the hold lasts
(a rebuild or a refresh) is stored held; release publishes it. If nothing new was built, release
publishes the old sheet again, wrong figure included. The dry run prints the income rule that
would go live next to the one the hold took down:

```sh
cd /opt/waive && docker compose exec app waive atlas release --ccn 220074 --by "Shawn" --dry-run
```

For example: `220074 SOUTHCOAST HOSPITALS GROUP: released; version 7 published: the sheet built
while on hold (version 6); goes live: free care to 200%; before the hold: free care to 150%`.

- Judge by the figure after `goes live:`, not by the words before it. A sheet "built while on
  hold" may differ only in other fields and still carry the wrong limit.
- If `goes live:` shows the figure the policy states (200% for 220074; for 220066 the Baystate
  policy's figure; for 221302 no free-care limit of its own), run the same command without
  `--dry-run`.
- If it shows the old figure (150% for 220074, 200% for 220066, 400% for 221302), do not
  release yet.
- `released; nothing published: version N is held by the pipeline, an admin decides`: release
  ends the hold, and the sheet stays held until an admin publishes it.

```sh
cd /opt/waive && docker compose exec app waive atlas release --ccn 220074 --by "Shawn"
```

Then check that `https://waive.kindred-ai.dev/atlas/220074` shows the corrected figure.

## Not covered by the hold

- The JSON export committed in this repository, `data/atlas/ma.json` (generated 2026-10-22),
  still lists 220074 at 150% and 221302 at 400%. It changes only when someone exports from the
  live database again (`waive atlas export --state MA`) and commits the file.
- A Tender snapshot imported before the hold keeps the old figures until a new
  `waive atlas export --tender` is posted. The new snapshot lists the three as `held` with
  empty policy columns, so Tender clears them.
- The signed-in ledger pages (`/ledger`) can still show the old sheet's free-care limit in "Free
  care, promised vs spent" until the ledger metrics are computed again (`waive ledger
  behaviour`). The atlas page and its JSON leave the ledger out while a hospital is held.
