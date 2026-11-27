# Runbook: Baystate's 151–300% discount band, on full charges only

Prepared 2026-11-27 for the owner; updated the same day for `waive:fd05a19` (PR #22). Nothing
here was run against the server. Each command is meant to be approved on its own line.

Baystate Health's policy (Exhibit 1, "Effective Date 1/1/2026") gives incomes of 151–300% of the
poverty level a discount on gross charges, and 0% on co-payments, deductibles and co-insurance.
Since this pull request a discount band can say that (`applies_to: gross_charges`). Every reader
then says, in plain words: "This discount applies to the hospital's full charges. It does not
reduce an insured patient's co-payments, deductibles or co-insurance."

| CCN | Hospital | Band | Quote | Source |
| --- | --- | --- | --- | --- |
| 220077 | Baystate Medical Center | above 150% up to 300%: 59%, full charges only | `151%-300% Baystate Medical Center 59%**` | BH Hospitals Financial Assistance Policy (stored as `fap-bab34c10da4de8cf` by PR #18) |
| 220016 | Baystate Franklin Medical Center | the same, 64% | `151%-300% Baystate Medical Center 59%** \|\| Baystate Franklin Medical Center 64%**` | the same |
| 220065 | Baystate Noble Hospital | the same, 64% | `151%-300% Baystate Medical Center 59%** \|\| Baystate Noble Hospital Corp. 64%**` | the same |
| 220030 | Baystate Wing Hospital | the same, 60% | `151%-300% Baystate Medical Center 59%** \|\| Baystate Wing Hospital Corp. 60%**` | the same |

The band is printed once, on Baystate Medical Center's row, so the other three quote that row and
their own. The top of the band, 300%, is the sheet's top limit: above it the evaluator answers
"this policy helps up to 300%". No assistance ceiling is added: the evaluator reads one only on a
sheet with no free-care band and no table.

Not in this file: **Baystate Mercy (220066)**. Its sheet must be rebuilt from Baystate's
documents first.

## Where things stand (2026-11-27, image `waive:fd05a19`)

- **The four sheets are on hold.** The holds of 2026-11-27 took down published versions 6, 6, 4
  and 7. The held copies are versions 7, 7, 5 and 8, and they carry PR #18's corrected free-care
  quote (`0%-150% 100% 100%`).
- **`WAIVE_REVIEW_REQUIRED_STATES=MA`.** A new Massachusetts version published by a machine path
  is stored held until a person runs `waive atlas approve` (`docs/runbooks/atlas-guard-2026-11-27.md`).
  `waive atlas release` in Massachusetts ends a hold and publishes nothing.
- **Massachusetts is out of `WAIVE_SCHEDULER_STATES`.** No scheduled refresh rebuilds these
  sheets.
- **The thirteen old readings are recorded as upheld findings** (`record-findings --shipped
  ma-2026-11-27`). Among them is the old Health Safety Net free-care quote of these four. Approve
  refuses a version that still quotes one.

## The order: release, approve, correct

The order is fixed by three rules:

- `correct` writes only on top of a **published** newest version. It refuses a hospital on hold
  ("on hold") and one whose newest version waits for a person ("its newest sheet is not
  published").
- `release` in Massachusetts publishes nothing. It leaves the held copy waiting for a person's
  check.
- `approve` publishes the waiting copy. It refuses if the copy is still on hold, or if it quotes a
  rejected reading.

So, for each of the four:

1. **`release`:** ends the hold. The held copy (version 7, 7, 5 or 8) now waits for a person.
2. **`approve --by <second reader>`:** the second reader compares the waiting copy with the policy
   text, then publishes it (versions 8, 8, 6 and 9). It refuses nothing here, because the copies
   carry PR #18's quote. If it refuses, stop: the copy is not the state PR #18 left.
3. **`correct ma-baystate-tiers`:** adds the band on top of the published version (versions 9, 9,
   7 and 10). It writes them published, since `correct` passes its own check: the corrections file
   reviewed against the policy body.

Correct cannot run first: it refuses at both earlier steps. Between steps 2 and 3, each sheet is
live without the band, which is the state before the hold, and the page shows free care to 150%.

- **Before approving,** the second reader also checks the band that follows. The server's dry run
  of this file refuses until approve has run ("its newest sheet is not published"). So the reader
  checks the expected output printed in step 5, and the file's four quotes against Exhibit 1. Then
  run approve and correct back to back.
- **What the second reader's name covers:** it is recorded on the approve only. The band itself
  goes live through `correct`, on the corrections file's check
  (`a corrections file checked against the policy body`), with no approve of its own and no
  person's name. This is the owner's to accept.
- **Not built:** a way to correct the waiting copy so approve publishes it with the band, with no
  gap. It needs the owner's ruling.

The steps below were not run against the server. Tests run them on a local copy
(`tests/unit/test_atlas_baystate_guard.py`). The version numbers assume nothing else wrote a
version for these hospitals since the holds.

## 1. Deploy the image

Deploy an image built from main after this pull request is merged, as in
`docs/runbooks/atlas-guard-2026-11-27.md`. No table or column is added. Check that
`WAIVE_REVIEW_REQUIRED_STATES=MA` is still in `/opt/waive/.env`.

**Rollback warning:** an older image (`waive:fd05a19` or before) reads these bands but ignores
`applies_to`. It would then tell an insured person "You likely get 59% off this bill". Before
rolling back past this image after step 5, hold the four hospitals again.

The file's fingerprint (expect
`e194170e579dfcc4d271f3f803d91b2de2e450f6e9b860ccd7f77c043cf94f52`; stop if it differs):

```sh
cd /opt/waive && docker compose exec app python -c "import hashlib; from waive.atlas.corrections import corrections_file; print(hashlib.sha256(corrections_file('ma-baystate-tiers').read_bytes()).hexdigest())"
```

## 2. Self-check before

```sh
cd /opt/waive && docker compose exec app waive atlas selfcheck --state MA
```

Expect `0 failed` and exit 0. No paid calls, nothing written.

## 3. Release

One line each:

```sh
cd /opt/waive && docker compose exec app waive atlas release --ccn 220077
cd /opt/waive && docker compose exec app waive atlas release --ccn 220016
cd /opt/waive && docker compose exec app waive atlas release --ccn 220065
cd /opt/waive && docker compose exec app waive atlas release --ccn 220030
```

Expect, for 220077 (the others alike, with versions 7, 5 and 8):

```text
220077 BAYSTATE MEDICAL CENTER: released; nothing published: MA sheets wait for a person's check; after comparing version 7 with the policy text: waive atlas approve --ccn 220077 --by <name>
```

The pages keep the recheck notice.

## 4. The second reader checks, then approves

The second reader opens `/admin/sheets/<CCN>` and compares the waiting version with the policy
text: free care to 150% under `0%-150% 100% 100%`, BH Hospitals Financial Assistance Policy,
Exhibit 1. They also check the expected output of step 5 and the four quotes in the table above
against Exhibit 1; the server's dry run of step 5 refuses until this step is done. Then, one
hospital at a time:

```sh
cd /opt/waive && docker compose exec app waive atlas approve --ccn 220077 --by "<second reader>" --dry-run
cd /opt/waive && docker compose exec app waive atlas approve --ccn 220077 --by "<second reader>"
```

- **Expected:** "version 7 checked by <second reader>; version 8 published; goes live: free care to
  150%". For 220016, 220065 and 220030 the versions are 7 → 8, 5 → 6 and 8 → 9.
- **Stop** if approve says the version "quotes words an audit upheld as wrong".

## 5. Correct: dry run, then apply

```sh
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers --dry-run
```

The dry run makes no download, because PR #18 stored the policy. Expect these lines, then
`Dry run: nothing was written.` On a local copy of the four sheets as published before the hold
(v6, v6, v4 and v7), the same lines printed one version lower.

```text
220077 BAYSTATE MEDICAL CENTER: version 8 published -> version 9 published
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 59, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220016 BAYSTATE FRANKLIN MEDICAL CENTER: version 8 published -> version 9 published
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 64, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Franklin Medical Center 64%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220065 BAYSTATE NOBLE HOSPITAL: version 6 published -> version 7 published
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 64, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Noble Hospital Corp. 64%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220030 BAYSTATE WING HOSPITAL: version 9 published -> version 10 published
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 60, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Wing Hospital Corp. 60%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
Dry run: nothing was written.
```

Stop if any line says `REFUSED`, or if a `note:` line names `eligibility.discount_tiers`. If only
some hospitals are approved so far, pass `--ccn` for those; the rest refuse with "its newest sheet
is not published".

Then apply, rerun, and check:

```sh
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers --dry-run
cd /opt/waive && docker compose exec app waive atlas selfcheck --state MA
```

- **Expected:** `Done.`; the rerun prints `unchanged` for all four; the self-check prints
  `0 failed`. The new versions are published directly. No `person_check` waits on them, because
  the corrections file is the check.
- **Then look at `/atlas/220077.json`:** its band carries `"applies_to": "gross_charges"` and the
  `limit` sentence. The page shows the band, then "This discount applies to the hospital's full
  charges".

## After a rebuild

The structurer does not yet read `applies_to`, so a rebuild writes the band without it, or drops
it.

- **The scheduler:** Massachusetts is out of it now. If it comes back, each Baystate hospital's
  replaced policy `fap-ed6455ab243320ff` shares the canto.com address with the new copy, so the
  first refresh would see a changed hash and rebuild with the model.
- **What protects the page:** with `WAIVE_REVIEW_REQUIRED_STATES=MA`, any rebuild (scheduler,
  console, `rebuild`) is stored held with a `person_check` item. The page goes to the recheck
  notice instead of publishing an unlimited band (tested).
- **The second reader must not approve** a rebuilt version whose 151–300% band lacks the
  full-charges limit. Ask instead: `correct` refuses a newest version that waits for a person.

## Where the self-check sits in a release

`waive atlas selfcheck` reads the published sheets in the database. It makes no paid call and
writes nothing.

- **In CI:** `tests/unit/test_atlas_selfcheck.py` runs on every test run. It covers synthetic
  sheets, the 4-person mutation and, where `data/atlas` exists, every exported sheet.
- **In a release:** run it after the image switch, before anything is announced. Run it again
  after any command that publishes sheets (`correct`, `approve`, `release` outside
  Massachusetts, `recheck --withdraw`, a rebuild), and before `waive atlas export`.
- **If it fails:** a non-zero exit stops the release. Roll the image back, or hold the hospitals
  it names.
