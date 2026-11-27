# Runbook: Baystate's 151–300% discount band, on full charges only

Prepared 2026-11-27 for the owner. Nothing here was run against the server. Each command is meant
to be approved on its own line.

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

## The hold comes first (owner decision)

The four sheets are on hold. `waive atlas correct` refuses a held hospital and writes nothing
(dry run against a held copy: `REFUSED: on hold; corrections wait for waive atlas release`).
`waive atlas release` publishes the version the hold blocked, which has no band. So applying this
file means one of the following:

1. **Release, then correct at once.** Each sheet is live without the band for the minutes between
   the two commands. Before the hold, the live sheets showed the same thing.
2. **A change that lets `correct` write to a held sheet.** It would write a held version and leave
   the release to publish it. This is not built; it needs the owner's ruling.

## 1. Deploy the image

Deploy the image as in `docs/runbooks/atlas-quote-corrections-2026-11-27.md`, step 1. No table or
column is added.

**Rollback warning:** an older image reads these bands but ignores `applies_to`. It would then
tell an insured person "You likely get 59% off this bill". Before rolling back past this image
after step 4, hold the four hospitals again.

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

## 3. Release (option 1 above), then dry run

```sh
cd /opt/waive && docker compose exec app waive atlas release --ccn 220077
cd /opt/waive && docker compose exec app waive atlas release --ccn 220016
cd /opt/waive && docker compose exec app waive atlas release --ccn 220065
cd /opt/waive && docker compose exec app waive atlas release --ccn 220030
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers --dry-run
```

The dry run makes no download, because PR #18 stored the policy. Each version number is the one
live after the release, plus one. If the hold and the release are the only changes since PR #18,
the releases publish v8, v8, v6 and v9, and the dry run goes to v9, v9, v7 and v10. On a local
held copy, that release-then-dry-run sequence refused nothing. Against a local copy of the four
sheets as published before the hold (v6, v6, v4 and v7) it printed:

```text
220077 BAYSTATE MEDICAL CENTER: version 6 published -> version 7 published
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 59, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220016 BAYSTATE FRANKLIN MEDICAL CENTER: version 6 published -> version 7 published
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 64, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Franklin Medical Center 64%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220065 BAYSTATE NOBLE HOSPITAL: version 4 published -> version 5 published
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 64, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Noble Hospital Corp. 64%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220030 BAYSTATE WING HOSPITAL: version 7 published -> version 8 published
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 60, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Wing Hospital Corp. 60%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
Dry run: nothing was written.
```

Stop if any line says `REFUSED`, or if a `note:` line names `eligibility.discount_tiers`.

## 4. Apply, then check

```sh
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers --dry-run
cd /opt/waive && docker compose exec app waive atlas selfcheck --state MA
```

Expect `Done.`. The rerun then prints `unchanged` for all four, and the self-check prints
`0 failed`. Then check `/atlas/220077.json`: its band carries `"applies_to": "gross_charges"` and
the `limit` sentence. The page shows the band, then "This discount applies to the hospital's full
charges".

## After a rebuild, including the scheduler's

The structurer does not yet read `applies_to`. A rebuild of one of these four sheets writes the
band without it, or drops the band.

**The VM's scheduler will rebuild them on its own.** Each Baystate hospital still has the
replaced policy `fap-ed6455ab243320ff` linked at the same canto.com address. The first scheduled
refresh (`atlas/refresh.py`) downloads that address, finds a different hash, stores the new copy
and re-structures the sheet with the model.

- **While the sheet is held,** that version is stored held.
- **After this file is applied and the sheet released,** it would publish. A 59% band without its
  limit would then tell an insured person "You likely get 59% off this bill".

**Before applying,** the owner decides how to keep the scheduler off these four. Options:

- take MA out of `WAIVE_SCHEDULER_STATES`;
- turn the scheduler off;
- wait until the structurer reads `applies_to` (PROGRESS 7.21).

After any rebuild, dry-run this file again. `the field is no longer empty` means the rebuild wrote
its own band: hold the sheet and ask.

## Where the self-check sits in a release

`waive atlas selfcheck` reads the published sheets in the database. It makes no paid call and
writes nothing.

- **In CI:** `tests/unit/test_atlas_selfcheck.py` runs on every test run. It covers synthetic
  sheets, the 4-person mutation and, where `data/atlas` exists, every exported sheet.
- **In a release:** run it after the image switch, before anything is announced. Run it again
  after any command that publishes sheets (`correct`, `release`, `recheck --withdraw`, a
  rebuild), and before `waive atlas export`.
- **If it fails:** a non-zero exit stops the release. Roll the image back, or hold the hospitals
  it names.
