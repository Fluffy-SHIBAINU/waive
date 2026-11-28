# Runbook: Mercy's website, the rejected readings, and a person's check before a Massachusetts sheet publishes

The owner approved these changes on 2026-11-27. Do the steps in order. Each command is meant to be
approved on its own line. The author did not run anything here against the server. It waits for
the deploy.

State before (2026-11-27). The image is `waive:22e23f2`. Eight Massachusetts hospitals are on
hold: 220074 Southcoast, 220066 Mercy, 221302 Fairview, the Baystate four (220077, 220016,
220065, 220030) and 220008 Sturdy. `WAIVE_SCHEDULER_STATES` has no MA. Ten sheets had their
free-care quote corrected by `waive atlas correct ma-2026-11-27`.

Nothing here releases a held sheet or publishes one. No table or column is added. The new
records are review items: `person_check`, `website_set` and `audit_finding`.

## 1. Deploy the image

Build and switch the image for the commit named in the pull request report, the same way as on
2026-11-27 (docs/PROGRESS.md, "Massachusetts quote corrections deployed"). Build `waive:<commit>`
on the VM from `git archive`, with the Dockerfile's two `--mount=type=cache` flags removed.
Change only the `WAIVE_IMAGE` line of `/opt/waive/.env`, then:

```sh
cd /opt/waive && docker compose up -d app
```

Rollback: set `WAIVE_IMAGE` back to `waive:22e23f2`, remove the line that step 2 adds
(`sed -i '/^WAIVE_REVIEW_REQUIRED_STATES=/d' /opt/waive/.env`), and run the same command. The old
image ignores that setting, so a changed rebuild there publishes again. The old image has no
`waive atlas approve`, so a version stored held for a person's check stays held there.

The image carries the reviewed findings file. Check its fingerprint and stop if it differs. Expect
`69b8c60cccacf176dc0bd534a2965c0fb1be23a1e86506981767ead8d33138e7`:

```sh
cd /opt/waive && docker compose exec app python -c "import hashlib; from waive.atlas.findings import findings_file; print(hashlib.sha256(findings_file('ma-2026-11-27').read_bytes()).hexdigest())"
```

## 2. A person's check before a Massachusetts sheet publishes

This adds one line to `/opt/waive/.env`. That file holds secrets, so do not print or copy it.
Read only this key. First check that the key is not already set (expect `0`):

```sh
grep -c '^WAIVE_REVIEW_REQUIRED_STATES=' /opt/waive/.env
```

Add the line, then restart the app (the image is unchanged from step 1). The leading newline
keeps the line off the file's last line when that one has no newline at its end:

```sh
printf '\nWAIVE_REVIEW_REQUIRED_STATES=MA\n' >> /opt/waive/.env
```

```sh
cd /opt/waive && docker compose up -d app
```

Check it. Expect `WAIVE_REVIEW_REQUIRED_STATES=MA` from the first command, then `True False`:

```sh
grep '^WAIVE_REVIEW_REQUIRED_STATES=' /opt/waive/.env
```

```sh
cd /opt/waive && docker compose exec app python -c "from waive.atlas import repo; print(repo.review_required('MA'), repo.review_required('NY'))"
```

`/stats` still says 1,449 published, 18 of them in Massachusetts. The setting unpublishes nothing
by itself.

What the setting does from now on:

- A new Massachusetts version that a machine path would publish is stored held. It gets an open
  `person_check` item that says "a person must compare this version with the hospital's policy
  text before it is published". The build's notes say the same.
- An unchanged rebuild of a live sheet writes nothing, so the sheet stays live.
- **The cost:** a rebuild that changes anything on one of the 18 live sheets takes its page to
  "under review" until a person approves the new version. The old version does not stay on the
  page meanwhile. A state-wide command can take many pages down in one run:
  `waive atlas overlay --state MA`, `waive atlas recheck --withdraw` and `waive learn
  publish-reported --state MA`. Overlay and publish-reported print only how many sheets they
  updated, without saying that the versions were stored held. Check `/stats` after them.
- A version the pipeline holds for a reason of its own (a disagreement, an upheld finding, an
  unconfirmed website) gets no `person_check` item, and approve never publishes it.
- The fictional demo hospital (229999) is exempt, so the phone demo still works.

To publish a waiting version, a person compares it with the policy text first. The admin
console's sheet page, `/admin/sheets/<CCN>`, shows the versions and their quotes. Then:

```sh
cd /opt/waive && docker compose exec app waive atlas approve --ccn <CCN> --checked-by-kind person --by "<your name>" --dry-run
```

```sh
cd /opt/waive && docker compose exec app waive atlas approve --ccn <CCN> --checked-by-kind person --by "<your name>"
```

The command prints the version checked, the version published and the income rule that goes
live beside the one before. `--by` is required and has no default. Approve refuses, and writes
nothing, when the version still quotes words an upheld audit finding names (step 4), whoever
checked it. The `person_check` item
records `checked_by`, `checked_at` and `published_version`. Only a person runs approve. Never run
it from an agent's session or a script: no pipeline code calls it, and a test keeps it that way.
"Resolve" on that item in the console's review queue publishes nothing; approve then answers "no
version waits". A rebuild from stored documents files the item again.

The person-run commands under this setting:

- **`waive atlas hold`** writes held versions only and works as before.
- **`waive atlas release`** in Massachusetts ends the hold and publishes nothing. It prints
  `released; nothing published: MA sheets wait for a person's check; after comparing version N
  with the policy text: waive atlas approve --ccn <CCN> --checked-by-kind person|ai --by <name>`. Release is not a check of
  the sheet: its `--by` defaults to `user@host`, and the held copies of 220074, 220066 and 221302
  still quote the rejected words. After step 4, approve refuses those copies. Without the
  setting, release publishes such a copy as it always has: release does not read the findings.
  The owner asked that no held sheet be released.
- **`waive atlas correct`** keeps working. A person checked each new quote against the policy
  body, in the file the pull request reviewed, and the value stays. Its versions are published as
  before. A file that fills an empty field (`ma-baystate-tiers`) publishes a new value on that same
  check, with no person's name recorded (`docs/runbooks/atlas-baystate-tiers.md`).

## 3. Mercy's website

The registry stores a hospital's website as a domain only (`hospitals.website_domain`). The held
page's notice links `https://www.<domain>`. `waive atlas set-website` sets the domain to the
page's (`baystatehealth.org`) with confidence 1.0, the confirmed level. It keeps the full page
address in a resolved `website_set` review item, with the domain, confidence and page before,
who set it and when. The notice links that page while the registry's domain is still its
domain. The command writes no sheet version and touches no hold, rebuild or release.

Dry run:

```sh
cd /opt/waive && docker compose exec app waive atlas set-website --ccn 220066 --url https://www.baystatehealth.org/mercy --by "<your name>" --dry-run
```

Expect one line, then `Dry run: nothing was written.`. The domain before may read
`www.trinityhealthofne.org`. The confidence is the live value.

```text
220066 MERCY MEDICAL CTR: website trinityhealthofne.org (confidence <c>) -> https://www.baystatehealth.org/mercy (domain baystatehealth.org, confidence 1.0); no sheet written
```

Run it:

```sh
cd /opt/waive && docker compose exec app waive atlas set-website --ccn 220066 --url https://www.baystatehealth.org/mercy --by "<your name>"
```

Check that `/atlas/220066` still shows the recheck notice and no percentage, and that the notice
now reads "For current information, see the hospital's own website:
www.baystatehealth.org/mercy". `/atlas/220066.json` is still `under_review`.

**For later rebuilds:** Mercy now shares the website `baystatehealth.org` with the Baystate four.
Sibling lending (`_share_sibling_sources`) is the only code that reads siblings on one website,
and only a sibling with a published sheet lends:

- A rebuild of Mercy that finds no income rule in its own stored documents may borrow a
  Baystate sibling's policy, once one of them is published again. Baystate's current policy names
  Baystate Mercy Hospital.
- Once Mercy is published, it can lend in the same way to a Baystate hospital that has no income
  rule of its own.
- The four are on hold now, so nobody lends today.

Not checked: whether Mercy's stored Trinity Health documents, now off its website, are set aside
as another owner's on a rebuild (the foreign-owner rule also reads the hospital's name and town).
Under step 2 every such rebuild waits for a person's check either way.

## 4. The rejected readings

`waive atlas record-findings --shipped ma-2026-11-27` reads the file shipped in the image,
`src/waive/atlas/data/findings-ma-2026-11-27.json`. For thirteen hospitals it names the old quote
that does not support `eligibility.free_care_max_fpl`, each with `hold: true`:

- Ten are the corrected sheets, with the `was` quotes from the corrections file. The four
  Baystate hospitals had a Health Safety Net sentence. The five Mass General Brigham hospitals
  had the heading of another table. BID Needham had the Chinese translation.
- Three are the hospitals taken down on 2026-11-27. Their quotes come from the published versions
  the holds took down: 220074 v8, 220066 v7 and 221302 v4.
  - Southcoast 220074: 150% from a summary poster, while the policy body says 200%.
  - Mercy 220066: the former owner's policy.
  - Fairview 221302: a partial-discount sentence read as free care.

It writes one resolved `audit_finding` item per finding. It never writes a sheet, and no paid
call is made.

Dry run:

```sh
cd /opt/waive && docker compose exec app waive atlas record-findings --shipped ma-2026-11-27 --dry-run
```

Expect these thirteen lines, then `would record 13 audit findings from …/findings-ma-2026-11-27.json`
and `Dry run: nothing was written.`:

```text
220077 BAYSTATE MEDICAL CENTER: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220016 BAYSTATE FRANKLIN MEDICAL CENTER: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220065 BAYSTATE NOBLE HOSPITAL: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220030 BAYSTATE WING HOSPITAL: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220071 MASSACHUSETTS GENERAL HOSPITAL: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220119 BRIGHAM AND WOMEN FAULKNER HOSPITAL: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220075 MASSACHUSETTS EYE AND EAR INFIRMARY -: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220101 NEWTON-WELLESLEY HOSPITAL: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220035 NORTH SHORE MEDICAL CENTER -: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220083 BETH ISRAEL DEACONESS HOSPITAL - NEEDHAM: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220074 SOUTHCOAST HOSPITALS GROUP: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
220066 MERCY MEDICAL CTR: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
221302 FAIRVIEW HOSPITAL: eligibility.free_care_max_fpl: recorded; holds the sheet while it quotes these words
```

Stop and report if any line says `replaces the finding stored on quote …` or `(not in the
registry)`. A hospital keeps one finding per field and the newest wins, so a replaced finding
stops rejecting its quote. The private findings file of the earlier audits has none of these
thirteen hospitals, but this repository cannot see the live items.

Run it. Expect `recorded 13 audit findings from …`. A rerun records 0.

```sh
cd /opt/waive && docker compose exec app waive atlas record-findings --shipped ma-2026-11-27
```

Do not run `waive atlas recheck --withdraw` after it, although the command's help suggests it.
No live sheet quotes these words now: the ten quote the corrected sentences and the three are
held. There is nothing to withdraw.

**What a rebuild then does with an old reading:** the free-care field is dropped and the sheet
is held. The rebuild does not fail. The notes and the `verification` item say "an audit upheld
that this reading is wrong; a person must fix it", with the finding's own reason. That is the
pipeline's own hold, so approve cannot publish it.

**The limit:** a finding matches its quote exactly, after the verifier's normalisation (case,
typography, line breaks). A rebuild that reads the same number from a longer or shorter piece of
the same sentence is judged afresh. Noble's `was` quote, for example, runs on past Baystate's.
In Massachusetts, step 2 then holds the new reading for a person's check.

## 5. Live checks

- `/stats`: 1,449 published, 18 of them in Massachusetts. None of the steps changes these.
- The eight held pages still show the recheck notice and no percentage. Of them, 220066 links to
  www.baystatehealth.org/mercy.
- `/healthz` ok.

## The ways a Massachusetts sheet can be published

With MA out of `WAIVE_SCHEDULER_STATES`, the scheduler's ticks skip Massachusetts. These are the
remaining writers. The list comes from every caller of `publish_sheet` and `add_sheet_version`.

Machine paths. Under step 2, a version they would publish waits for `waive atlas approve`:

1. `waive atlas build --state MA` (with `--ccn`, `--rebuild` or `--reuse-sources`).
2. `waive atlas schedule --run --state MA`. A manual run still takes a state.
3. `waive atlas refresh`, which rebuilds when a document changed.
4. `waive atlas recheck --withdraw`, which republishes without the rejected fields.
5. `waive atlas overlay --state MA`, which adds the state programmes.
6. `waive atlas import-eve --db`, which imports only where a hospital has no sheet. MA is not an
   Eve state.
7. `waive learn rebuild --ccn …`.
8. `waive learn publish-reported --state MA`.
9. The admin console's **Rebuild** button (`/admin/rebuild/<CCN>`).
10. The admin console's **Confirm website**, which re-verifies the held sheet and publishes it.

These write no published version:

- `waive atlas confirm-websites --run` only raises a website's confidence and lists the
  hospitals for the rebuilds.
- The console's **Wrong website** stores the sheet held.
- **Approve contribution** only stores a source.
- The **review queue's Resolve** only changes the item's status.
- `waive demo seed` and `waive demo reset` touch the demo hospital only, which is exempt.

Person-run commands:

11. `waive atlas release`. Under step 2 it publishes nothing.
12. `waive atlas correct`, which publishes as before.
13. `waive atlas approve`, which is new.

Writers that bypass `add_sheet_version`, so the setting cannot cover them:

14. `waive db copy-states` refuses MA, which is one of the nine scouted states.
15. `waive db copy --replace` replaces the whole atlas. It is refused while any hold is open, and
    eight are open. It is not gated by the setting, so do not use it on the live database.
