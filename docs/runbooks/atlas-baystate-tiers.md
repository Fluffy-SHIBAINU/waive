# Runbook: Baystate's 151–300% discount band, on full charges only, and its program's conditions

Prepared 2026-11-27 for the owner; updated the same day for `waive:fd05a19` (PR #22), and again
for the two conditions of Baystate's own program (the owner's decision of 2026-11-27). Nothing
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

The same file gives each of the four hospitals three conditions of Baystate's own program (the
Hospital Supplemental Financial Assistance Program, which the free care to 150% and the band
belong to). The third, page 9's exclusion, is prepared on a draft branch for the owner, who has
not decided it. Each is a field of its own, filled from empty, quoted from the same stored
policy:

| Field | Value | What every reader says | Quote (policy page) |
| --- | --- | --- | --- |
| `eligibility.residency_counties` | Franklin, Hampden, Hampshire, Worcester | "This hospital's own program is for residents of Franklin, Hampden, Hampshire or Worcester County." | "The Hospital Supplemental Financial Assistance Program is available to certain patients who reside in the BH Hospitals primary service area which includes Franklin, Hampden, Hampshire and Worcester counties." (page 9) |
| `programs.state_first` | true | "People apply through the state first: MassHealth or the Health Safety Net. That application also counts as the application to the hospital's own program. No separate hospital application is needed." | "Because patient eligibility … patients must first apply under those programs before" (page 11) `\|\|` "seeking assistance under the Hospital Supplemental Financial Assistance Program. Patients will not be required to submit a separate application … Rather, a patient’s application for a State Program or the Health Safety Net will serve as the patient’s application for assistance under the Hospital Supplemental Financial Assistance Program." (page 12) |
| `eligibility.other_coverage_excluded` | true | "People who can get employer or state coverage cannot use this hospital's own program. Employer coverage includes coverage through a family member's employer." | "Patients eligible for health coverage through their (or a family member’s) employer or State Programs will not be eligible for the Hospital Supplemental Financial Assistance Program." (page 9) |

- **Two spans, not one.** The page 11 sentence runs onto page 12. In the stored text the printed
  page number `-12-` sits between "before" and "seeking", so the sentence as one span is not found.
  Its two halves are, word for word (`verify.quote_found` absorbs the broken spacing "u nde r",
  "b e fo re"). The quote joins them with ` || `, as the band quotes do.
- **Where they show:** the result card, the check page, the packet letter (each with the policy's
  words) and the atlas page; the JSON adds a `condition` sentence beside each of the three values,
  at serve time, never stored. Until the county is answered the headline says "Possible free care"
  and "Possible 59% discount", and the card says the hospital "may give you free care"; with a
  listed county, free care reads "Likely" (the band keeps "Possible" for its full-charges limit).
- **The county question (draft branch).** Where a sheet lists counties, the household step asks
  "Which county do you live in?" (the counties, "Another county or another state", "I'm not
  sure"); the answer is kept in the case's encrypted data only. A listed county lets the income
  answer stand ("Likely free care", or "Possible 59% discount" for the band's limit), with the
  other two conditions beside it. "I'm not sure" gives no answer either way ("We can't tell
  yet"). Another county or state gives no answer from this program, and points to MassHealth,
  the Health Safety Net and the billing office's payment plans. A case from before the question
  still says every condition, with "Possible".
- **The job-coverage question (owner's decision of 2026-11-27).** Where a sheet has page 9's
  exclusion, the household step also asks "Can you get health insurance through a job, yours or a
  family member's?" (Yes, No, "I'm not sure"), kept the same way. Yes gives no answer from this
  program: the exclusion in the policy's words, and MassHealth, the Health Safety Net and a
  payment plan. "I'm not sure" is "We can't tell yet", with the exclusion beside it. No lets the
  income answer stand. A "no" on either condition wins over "not sure", and "not sure" over a
  positive answer. The state-program half of the exclusion is never asked; it stays beside every
  answer as a condition, in the policy's words.
- **The letter.** On these sheets the card ends "You apply through the state. That application
  also counts as your application to this hospital. Waive can write a letter asking the hospital
  to help you apply.", with the page 12 line under it; the packet letter goes to Financial
  Counseling and asks a financial counselor to help the patient apply for MassHealth or the
  Health Safety Net.
- **Pages 9 and 11 against pages 7 and 10, not reconciled.** Two independent AI second reads
  (`docs/reviews/second-read/`) found the policy unsettled on whether being found eligible for a
  State Program or the Health Safety Net ends this help. Every answer shows the page 9 exclusion
  in the policy's own words, then "The policy also lists cases where it may still help. These
  include people who qualify for a State Program or the Health Safety Net. The hospital decides.",
  with the page 7 and page 10 (a) to (d) lines. No sentence states either reading as fact.
- **The other conditions (owner's decision of 2026-11-27).** The file also gives each hospital:
  final approval by the hospital (page 10); the cases above (pages 7, 10); not combined with the
  prompt-payment discount (page 9); one year, all balances including collection accounts (page
  15); doctors' bills (page 4); covered providers (page 7); the patient's duties (pages 11, 13,
  14, 15); cost-sharing tied to State Programs and the Health Safety Net (page 9, clause (2));
  the routes above the table (pages 9, 10); and the counseling office (page 4). Each entry
  carries its `"pages"`. `docs/reviews/baystate-builder-reading-2026-11-27.md` lists them with
  their quotes.
- **Why not the existing fields.** `eligibility.residency` holds state codes, the evaluator turns
  away any other state on it, and the recheck rejects a quote that names counties. The
  `programs.state_programs` field holds the mass.gov Health Safety Net overlay: `correct` cannot
  change a value, and `waive atlas overlay` rewrites it.

Not in this file: **Baystate Mercy (220066)**. Its sheet must be rebuilt from Baystate's
documents first.

## Where things stand (2026-11-27, image `waive:6176452`)

- **The four sheets are on hold.** The holds of 2026-11-27 took down published versions 6, 6, 4
  and 7. The held copies are versions 7, 7, 5 and 8, and they carry PR #18's corrected free-care
  quote (`0%-150% 100% 100%`).
- **`WAIVE_REVIEW_REQUIRED_STATES=MA`.** A new Massachusetts version published by a machine path
  is stored held until `waive atlas approve` records a second check, a person's or an AI
  reviewer's (`docs/runbooks/atlas-guard-2026-11-27.md`).
  `waive atlas release` in Massachusetts ends a hold and publishes nothing.
- **Massachusetts is out of `WAIVE_SCHEDULER_STATES`.** No scheduled refresh rebuilds these
  sheets.
- **The thirteen old readings are recorded as upheld findings** (`record-findings --shipped
  ma-2026-11-27`). Among them is the old Health Safety Net free-care quote of these four. Approve
  refuses a version that still quotes one.

## The order: release, correct, approve

The order is fixed by these rules:

- `release` in Massachusetts publishes nothing. It leaves the held copy waiting for a second
  check.
- `correct` refuses a hospital on hold. Since this pull request it corrects a copy that waits for
  a second check: the corrected version waits in its place, still unpublished.
- `approve` publishes the version that waits. It refuses if the copy is still on hold, or if it
  quotes a rejected reading. It records who or what checked it, bound to that exact version.
- **The second-check label is bound to the version it covered.** The atlas page shows "Second
  check by an AI reviewer (<model id>), <date>" only while the published version is the one that
  approve published. Any later write that changes the sheet (`correct`, a rebuild, an import)
  makes a new version, and the label goes from the page and the JSON until a new approve. Every
  check stays in the history (the `person_check` review items).

So, for each of the four:

1. **`release`:** ends the hold. The held copy (version 7, 7, 5 or 8) waits for a second check.
   Nothing is published.
2. **`correct ma-baystate-tiers`:** fills the band and the conditions on the waiting copy
   (versions 8, 8, 6 and 9), which still wait. Nothing is published.
3. **`approve --checked-by-kind ai`:** the AI reviewer (the owner's decision of 2026-11-27) has
   compared that exact version with the policy text and written its reading; approve publishes
   it (versions 9, 9, 7 and 10) with the label.

There is no gap: nothing goes live until the version with the band and every condition does, and
the second check covers exactly that version.

What a patient sees at each step:

| After | Atlas page and JSON | A case at the hospital |
| --- | --- | --- |
| now (on hold) | the recheck notice, no figures | no answer: "under review" |
| 1. `release` | the same: nothing is published | the same |
| 2. `correct` | the same: the corrected copy waits | the same |
| 3. `approve` | the band with its full-charges limit and every condition with its quote; "Second check by an AI reviewer (<model id>), <date>" | the county and job-coverage questions first. To 150%: "…'s table shows 100% help with charges at this income, for people who qualify", with "Final approval is made by the hospital." and the page 10 line. 151–300%: "…'s table shows a 59% discount at this income" (64, 64, 60), full charges only. Above 300%: "The hospital's table has no row above 300%", with the hardship and prompt-payment routes. Never "not eligible" or "Likely" |

- **What the AI reviewer checks:** the waiting version (step 2's output, below), the four band
  quotes against Exhibit 1 (page 20), and every condition quote against the page the corrections
  file names for it (`"pages"` on each entry).
- **What the record holds:** kind `ai`, the reviewer's label, the model, the written reading and
  the date, on the `person_check` item (no new column; its `detail` holds them). An AI check is
  never recorded under a person's name: approve refuses `--checked-by-kind ai` without `--model`
  (saying so when `--by` looks like a person's name) or without `--evidence`, refuses evidence
  that is not a file in the repository or a URL to it, and refuses any caller in the pipeline's
  code.
- **Mercy (220066)** has a prepared set of entries in the same file. `correct` skips it ("skipped:
  Prepared only …") unless named with `--ccn 220066`, and refuses it while held.

The steps below were not run against the server. A local copy ran them in this order (the four
public sheets, PR #18's corrections, the findings and the holds; then release, correct and an AI
approve); the version numbers assume nothing else wrote a version for these hospitals since the
holds.

## 1. Deploy the image

Deploy an image built from main after this pull request is merged, as in
`docs/runbooks/atlas-guard-2026-11-27.md`. No table or column is added. Check that
`WAIVE_REVIEW_REQUIRED_STATES=MA` is still in `/opt/waive/.env`.

**Rollback warning:** an older image (`waive:6176452` or before) does not know
`residency_counties`, `state_first`, the coverage exclusion, the approval step or the other
conditions. It drops them when it reads a sheet: every page loses them, says "Likely free care"
again, and any version it writes is saved without them. An
image before `waive:6176452` also ignores `applies_to` and would tell an insured person "You
likely get 59% off this bill". Before rolling back past this image after step 5, hold the four
hospitals again.

The file's fingerprint (expect
`204be64715d856173f022ce970471b9c5107bbd17052b986d497ac95ce96c388`; stop if it differs):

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
220077 BAYSTATE MEDICAL CENTER: released; nothing published: MA sheets wait for a person's check; after comparing version 7 with the policy text: waive atlas approve --ccn 220077 --checked-by-kind person|ai --by <name>
```

The pages keep the recheck notice.

## 4. Correct the waiting copies: dry run, then apply

```sh
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers --dry-run
```

The dry run makes no download, because PR #18 stored the policy. Expect these lines, then
`Dry run: nothing was written.` They are the lines the local copy printed after release, with the
same version numbers as the server's.

```text
220066 MERCY MEDICAL CTR: skipped: Prepared only: not to be applied until Mercy's sheet is rebuilt from Baystate's documents. Mercy is a BH Hospital by the page 3 definition, with a 61% band in Exhibit 1. `correct` skips it unless named with --ccn 220066, and refuses it while held.
220077 BAYSTATE MEDICAL CENTER: version 7 waiting for a second check -> version 8 waiting for a second check
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 59, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.residency_counties: ["Franklin", "Hampden", "Hampshire", "Worcester"] (fills an empty field)
    before: empty
    after:  "The Hospital Supplemental Financial Assistance Program is available to certain patients who reside in the BH Hospitals primary service area which includes Franklin, Hampden, Hampshire and Worcester counties." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  programs.state_first: true (fills an empty field)
    before: empty
    after:  "Because patient eligibility under the Hospital Supplemental Financial Assistance Program is contingent upon the patient not being eligible under a State Program or the Health Safety Net, patients must first apply under those programs before || seeking assistance under the Hospital Supplemental Financial Assistance Program. Patients will not be required to submit a separate application to participate in the Hospital Supplemental Financial Assistance Program. Rather, a patient’s application for a State Program or the Health Safety Net will serve as the patient’s application for assistance under the Hospital Supplemental Financial Assistance Program." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.other_coverage_excluded: true (fills an empty field)
    before: empty
    after:  "Patients eligible for health coverage through their (or a family member’s) employer or State Programs will not be eligible for the Hospital Supplemental Financial Assistance Program." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.approval_required: true (fills an empty field)
    before: empty
    after:  "Financial assistance up to 100% will be considered based on the patient’s medical and financial circumstances and must be approved by the BH Senior Vice President of Finance or his or her designee." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.state_qualified_cases: true (fills an empty field)
    before: empty
    after:  "Patients may be eligible for assistance through the Hospital Supplemental Financial Assistance Program only to the extent that the patients or the specific services received are not eligible for assistance under the State Programs or the Health Safety Net, as described further below. || (a) Patients who qualify for State Programs or Health Safety Net but have received Medically Necessary Services prior to effective coverage date or have received Medically Necessary Services ineligible for coverage; or (b) Patients who qualify for Health Safety Net -Partial coverage but seek assistance with a partial deductible; or (c) Patients who qualify for Health Safety Net coverage but have received Medically Necessary Services ineligible for State Programs, Health Safety Net, other governmental programs or private insurance; or (d) Patients who are enrolled in State Programs in which BH Hospitals are not enrolled as a provider and therefore cannot obtain payment; or" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.prompt_pay_not_combined: true (fills an empty field)
    before: empty
    after:  "Financial assistance from the Hospital Supplemental Financial Assistance Program may not be combined with the BH Hospitals Prompt Payment Discounts." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.one_year_all_balances: true (fills an empty field)
    before: empty
    after:  "If a patient is determined to be eligible for financial assistance under the Hospital Supplemental Financial Assistance Program, the determination will apply to all outstanding balances due to BH Hospitals (including accounts referred to collection agencies) for Emergency Services, Urgent Care Services and other Medically Necessary Services covered by the financial assistance. || The determination that a patient is eligible for financial assistance under the Hospital Supplemental Financial Assistance Program will be effective for one year from the date of determination, unless over the course of that year the patient’s family income or insurance status changes to such an extent that the patient becomes ineligible." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.physician_bills: true (fills an empty field)
    before: empty
    after:  "Patients are advised that physician services (whether provided in a hospital setting and whether provided by a BH affiliate) are generally not subject to the Health Safety Net or the Hospital Supplemental Financial Assistance Program discussed in this policy." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.covered_services_only: true (fills an empty field)
    before: empty
    after:  "The list of providers who provide Medically Necessary Services at the BH Hospitals that are covered by the BH Hospitals FAP (including the Hospital Supplemental Financial Assistance Program) and those who are not so covered is maintained in a separate document." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.patient_duties: true (fills an empty field)
    before: empty
    after:  "patients must actively work with the BH Hospitals to verify the patient’s documented financial status and other information that could be used in determining eligibility. || it is the patient’s obligation to provide BH Hospitals with accurate and timely information and documentation || It is still the patient’s responsibility to inform BH Hospitals of all coverage decisions made by the state to ensure accurate and timely adjudication of BH Hospitals bills. || Patients are expected to update their financial information in the event of a change." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.cost_sharing_scope: true (fills an empty field)
    before: empty
    after:  "(2) co- payments, deductibles or coinsurance with State Programs or the Health Safety Net on Emergency Services, Urgent Care Services and other Medically Necessary Services for patients whose income is below 150% of Federal Poverty Income Guidelines (FPIG)" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.above_table_routes: true (fills an empty field)
    before: empty
    after:  "(g) Patients who meet Health Safety Net income criteria for Medical Hardship and have balances (after free care) of $10,000 or more. || Patients who are ineligible for financial assistance from the Hospital Supplemental Financial Assistance Program may be eligible for BH Hospitals Prompt Payment Discounts (as described in the BH Hospital Billing and Collection Policy)." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  apply.counseling_office: true (fills an empty field)
    before: empty
    after:  "Information regarding this policy and assistance with the application process for the Financial Assistance Programs may be obtained from the Financial Counseling Department of each BH Hospital" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220016 BAYSTATE FRANKLIN MEDICAL CENTER: version 7 waiting for a second check -> version 8 waiting for a second check
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 64, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Franklin Medical Center 64%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.residency_counties: ["Franklin", "Hampden", "Hampshire", "Worcester"] (fills an empty field)
    before: empty
    after:  "The Hospital Supplemental Financial Assistance Program is available to certain patients who reside in the BH Hospitals primary service area which includes Franklin, Hampden, Hampshire and Worcester counties." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  programs.state_first: true (fills an empty field)
    before: empty
    after:  "Because patient eligibility under the Hospital Supplemental Financial Assistance Program is contingent upon the patient not being eligible under a State Program or the Health Safety Net, patients must first apply under those programs before || seeking assistance under the Hospital Supplemental Financial Assistance Program. Patients will not be required to submit a separate application to participate in the Hospital Supplemental Financial Assistance Program. Rather, a patient’s application for a State Program or the Health Safety Net will serve as the patient’s application for assistance under the Hospital Supplemental Financial Assistance Program." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.other_coverage_excluded: true (fills an empty field)
    before: empty
    after:  "Patients eligible for health coverage through their (or a family member’s) employer or State Programs will not be eligible for the Hospital Supplemental Financial Assistance Program." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.approval_required: true (fills an empty field)
    before: empty
    after:  "Financial assistance up to 100% will be considered based on the patient’s medical and financial circumstances and must be approved by the BH Senior Vice President of Finance or his or her designee." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.state_qualified_cases: true (fills an empty field)
    before: empty
    after:  "Patients may be eligible for assistance through the Hospital Supplemental Financial Assistance Program only to the extent that the patients or the specific services received are not eligible for assistance under the State Programs or the Health Safety Net, as described further below. || (a) Patients who qualify for State Programs or Health Safety Net but have received Medically Necessary Services prior to effective coverage date or have received Medically Necessary Services ineligible for coverage; or (b) Patients who qualify for Health Safety Net -Partial coverage but seek assistance with a partial deductible; or (c) Patients who qualify for Health Safety Net coverage but have received Medically Necessary Services ineligible for State Programs, Health Safety Net, other governmental programs or private insurance; or (d) Patients who are enrolled in State Programs in which BH Hospitals are not enrolled as a provider and therefore cannot obtain payment; or" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.prompt_pay_not_combined: true (fills an empty field)
    before: empty
    after:  "Financial assistance from the Hospital Supplemental Financial Assistance Program may not be combined with the BH Hospitals Prompt Payment Discounts." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.one_year_all_balances: true (fills an empty field)
    before: empty
    after:  "If a patient is determined to be eligible for financial assistance under the Hospital Supplemental Financial Assistance Program, the determination will apply to all outstanding balances due to BH Hospitals (including accounts referred to collection agencies) for Emergency Services, Urgent Care Services and other Medically Necessary Services covered by the financial assistance. || The determination that a patient is eligible for financial assistance under the Hospital Supplemental Financial Assistance Program will be effective for one year from the date of determination, unless over the course of that year the patient’s family income or insurance status changes to such an extent that the patient becomes ineligible." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.physician_bills: true (fills an empty field)
    before: empty
    after:  "Patients are advised that physician services (whether provided in a hospital setting and whether provided by a BH affiliate) are generally not subject to the Health Safety Net or the Hospital Supplemental Financial Assistance Program discussed in this policy." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.covered_services_only: true (fills an empty field)
    before: empty
    after:  "The list of providers who provide Medically Necessary Services at the BH Hospitals that are covered by the BH Hospitals FAP (including the Hospital Supplemental Financial Assistance Program) and those who are not so covered is maintained in a separate document." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.patient_duties: true (fills an empty field)
    before: empty
    after:  "patients must actively work with the BH Hospitals to verify the patient’s documented financial status and other information that could be used in determining eligibility. || it is the patient’s obligation to provide BH Hospitals with accurate and timely information and documentation || It is still the patient’s responsibility to inform BH Hospitals of all coverage decisions made by the state to ensure accurate and timely adjudication of BH Hospitals bills. || Patients are expected to update their financial information in the event of a change." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.cost_sharing_scope: true (fills an empty field)
    before: empty
    after:  "(2) co- payments, deductibles or coinsurance with State Programs or the Health Safety Net on Emergency Services, Urgent Care Services and other Medically Necessary Services for patients whose income is below 150% of Federal Poverty Income Guidelines (FPIG)" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.above_table_routes: true (fills an empty field)
    before: empty
    after:  "(g) Patients who meet Health Safety Net income criteria for Medical Hardship and have balances (after free care) of $10,000 or more. || Patients who are ineligible for financial assistance from the Hospital Supplemental Financial Assistance Program may be eligible for BH Hospitals Prompt Payment Discounts (as described in the BH Hospital Billing and Collection Policy)." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  apply.counseling_office: true (fills an empty field)
    before: empty
    after:  "Information regarding this policy and assistance with the application process for the Financial Assistance Programs may be obtained from the Financial Counseling Department of each BH Hospital" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220065 BAYSTATE NOBLE HOSPITAL: version 5 waiting for a second check -> version 6 waiting for a second check
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 64, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Noble Hospital Corp. 64%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.residency_counties: ["Franklin", "Hampden", "Hampshire", "Worcester"] (fills an empty field)
    before: empty
    after:  "The Hospital Supplemental Financial Assistance Program is available to certain patients who reside in the BH Hospitals primary service area which includes Franklin, Hampden, Hampshire and Worcester counties." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  programs.state_first: true (fills an empty field)
    before: empty
    after:  "Because patient eligibility under the Hospital Supplemental Financial Assistance Program is contingent upon the patient not being eligible under a State Program or the Health Safety Net, patients must first apply under those programs before || seeking assistance under the Hospital Supplemental Financial Assistance Program. Patients will not be required to submit a separate application to participate in the Hospital Supplemental Financial Assistance Program. Rather, a patient’s application for a State Program or the Health Safety Net will serve as the patient’s application for assistance under the Hospital Supplemental Financial Assistance Program." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.other_coverage_excluded: true (fills an empty field)
    before: empty
    after:  "Patients eligible for health coverage through their (or a family member’s) employer or State Programs will not be eligible for the Hospital Supplemental Financial Assistance Program." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.approval_required: true (fills an empty field)
    before: empty
    after:  "Financial assistance up to 100% will be considered based on the patient’s medical and financial circumstances and must be approved by the BH Senior Vice President of Finance or his or her designee." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.state_qualified_cases: true (fills an empty field)
    before: empty
    after:  "Patients may be eligible for assistance through the Hospital Supplemental Financial Assistance Program only to the extent that the patients or the specific services received are not eligible for assistance under the State Programs or the Health Safety Net, as described further below. || (a) Patients who qualify for State Programs or Health Safety Net but have received Medically Necessary Services prior to effective coverage date or have received Medically Necessary Services ineligible for coverage; or (b) Patients who qualify for Health Safety Net -Partial coverage but seek assistance with a partial deductible; or (c) Patients who qualify for Health Safety Net coverage but have received Medically Necessary Services ineligible for State Programs, Health Safety Net, other governmental programs or private insurance; or (d) Patients who are enrolled in State Programs in which BH Hospitals are not enrolled as a provider and therefore cannot obtain payment; or" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.prompt_pay_not_combined: true (fills an empty field)
    before: empty
    after:  "Financial assistance from the Hospital Supplemental Financial Assistance Program may not be combined with the BH Hospitals Prompt Payment Discounts." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.one_year_all_balances: true (fills an empty field)
    before: empty
    after:  "If a patient is determined to be eligible for financial assistance under the Hospital Supplemental Financial Assistance Program, the determination will apply to all outstanding balances due to BH Hospitals (including accounts referred to collection agencies) for Emergency Services, Urgent Care Services and other Medically Necessary Services covered by the financial assistance. || The determination that a patient is eligible for financial assistance under the Hospital Supplemental Financial Assistance Program will be effective for one year from the date of determination, unless over the course of that year the patient’s family income or insurance status changes to such an extent that the patient becomes ineligible." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.physician_bills: true (fills an empty field)
    before: empty
    after:  "Patients are advised that physician services (whether provided in a hospital setting and whether provided by a BH affiliate) are generally not subject to the Health Safety Net or the Hospital Supplemental Financial Assistance Program discussed in this policy." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.covered_services_only: true (fills an empty field)
    before: empty
    after:  "The list of providers who provide Medically Necessary Services at the BH Hospitals that are covered by the BH Hospitals FAP (including the Hospital Supplemental Financial Assistance Program) and those who are not so covered is maintained in a separate document." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.patient_duties: true (fills an empty field)
    before: empty
    after:  "patients must actively work with the BH Hospitals to verify the patient’s documented financial status and other information that could be used in determining eligibility. || it is the patient’s obligation to provide BH Hospitals with accurate and timely information and documentation || It is still the patient’s responsibility to inform BH Hospitals of all coverage decisions made by the state to ensure accurate and timely adjudication of BH Hospitals bills. || Patients are expected to update their financial information in the event of a change." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.cost_sharing_scope: true (fills an empty field)
    before: empty
    after:  "(2) co- payments, deductibles or coinsurance with State Programs or the Health Safety Net on Emergency Services, Urgent Care Services and other Medically Necessary Services for patients whose income is below 150% of Federal Poverty Income Guidelines (FPIG)" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.above_table_routes: true (fills an empty field)
    before: empty
    after:  "(g) Patients who meet Health Safety Net income criteria for Medical Hardship and have balances (after free care) of $10,000 or more. || Patients who are ineligible for financial assistance from the Hospital Supplemental Financial Assistance Program may be eligible for BH Hospitals Prompt Payment Discounts (as described in the BH Hospital Billing and Collection Policy)." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  apply.counseling_office: true (fills an empty field)
    before: empty
    after:  "Information regarding this policy and assistance with the application process for the Financial Assistance Programs may be obtained from the Financial Counseling Department of each BH Hospital" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
220030 BAYSTATE WING HOSPITAL: version 8 waiting for a second check -> version 9 waiting for a second check
  eligibility.discount_tiers: [{"min_fpl_exclusive": "150", "max_fpl_inclusive": "300", "discount_percent": 60, "applies_to": "gross_charges"}] (fills an empty field)
    before: empty
    after:  "151%-300% Baystate Medical Center 59%** || Baystate Wing Hospital Corp. 60%**" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.residency_counties: ["Franklin", "Hampden", "Hampshire", "Worcester"] (fills an empty field)
    before: empty
    after:  "The Hospital Supplemental Financial Assistance Program is available to certain patients who reside in the BH Hospitals primary service area which includes Franklin, Hampden, Hampshire and Worcester counties." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  programs.state_first: true (fills an empty field)
    before: empty
    after:  "Because patient eligibility under the Hospital Supplemental Financial Assistance Program is contingent upon the patient not being eligible under a State Program or the Health Safety Net, patients must first apply under those programs before || seeking assistance under the Hospital Supplemental Financial Assistance Program. Patients will not be required to submit a separate application to participate in the Hospital Supplemental Financial Assistance Program. Rather, a patient’s application for a State Program or the Health Safety Net will serve as the patient’s application for assistance under the Hospital Supplemental Financial Assistance Program." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.other_coverage_excluded: true (fills an empty field)
    before: empty
    after:  "Patients eligible for health coverage through their (or a family member’s) employer or State Programs will not be eligible for the Hospital Supplemental Financial Assistance Program." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.approval_required: true (fills an empty field)
    before: empty
    after:  "Financial assistance up to 100% will be considered based on the patient’s medical and financial circumstances and must be approved by the BH Senior Vice President of Finance or his or her designee." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.state_qualified_cases: true (fills an empty field)
    before: empty
    after:  "Patients may be eligible for assistance through the Hospital Supplemental Financial Assistance Program only to the extent that the patients or the specific services received are not eligible for assistance under the State Programs or the Health Safety Net, as described further below. || (a) Patients who qualify for State Programs or Health Safety Net but have received Medically Necessary Services prior to effective coverage date or have received Medically Necessary Services ineligible for coverage; or (b) Patients who qualify for Health Safety Net -Partial coverage but seek assistance with a partial deductible; or (c) Patients who qualify for Health Safety Net coverage but have received Medically Necessary Services ineligible for State Programs, Health Safety Net, other governmental programs or private insurance; or (d) Patients who are enrolled in State Programs in which BH Hospitals are not enrolled as a provider and therefore cannot obtain payment; or" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.prompt_pay_not_combined: true (fills an empty field)
    before: empty
    after:  "Financial assistance from the Hospital Supplemental Financial Assistance Program may not be combined with the BH Hospitals Prompt Payment Discounts." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.one_year_all_balances: true (fills an empty field)
    before: empty
    after:  "If a patient is determined to be eligible for financial assistance under the Hospital Supplemental Financial Assistance Program, the determination will apply to all outstanding balances due to BH Hospitals (including accounts referred to collection agencies) for Emergency Services, Urgent Care Services and other Medically Necessary Services covered by the financial assistance. || The determination that a patient is eligible for financial assistance under the Hospital Supplemental Financial Assistance Program will be effective for one year from the date of determination, unless over the course of that year the patient’s family income or insurance status changes to such an extent that the patient becomes ineligible." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.physician_bills: true (fills an empty field)
    before: empty
    after:  "Patients are advised that physician services (whether provided in a hospital setting and whether provided by a BH affiliate) are generally not subject to the Health Safety Net or the Hospital Supplemental Financial Assistance Program discussed in this policy." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.covered_services_only: true (fills an empty field)
    before: empty
    after:  "The list of providers who provide Medically Necessary Services at the BH Hospitals that are covered by the BH Hospitals FAP (including the Hospital Supplemental Financial Assistance Program) and those who are not so covered is maintained in a separate document." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.patient_duties: true (fills an empty field)
    before: empty
    after:  "patients must actively work with the BH Hospitals to verify the patient’s documented financial status and other information that could be used in determining eligibility. || it is the patient’s obligation to provide BH Hospitals with accurate and timely information and documentation || It is still the patient’s responsibility to inform BH Hospitals of all coverage decisions made by the state to ensure accurate and timely adjudication of BH Hospitals bills. || Patients are expected to update their financial information in the event of a change." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.cost_sharing_scope: true (fills an empty field)
    before: empty
    after:  "(2) co- payments, deductibles or coinsurance with State Programs or the Health Safety Net on Emergency Services, Urgent Care Services and other Medically Necessary Services for patients whose income is below 150% of Federal Poverty Income Guidelines (FPIG)" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  eligibility.above_table_routes: true (fills an empty field)
    before: empty
    after:  "(g) Patients who meet Health Safety Net income criteria for Medical Hardship and have balances (after free care) of $10,000 or more. || Patients who are ineligible for financial assistance from the Hospital Supplemental Financial Assistance Program may be eligible for BH Hospitals Prompt Payment Discounts (as described in the BH Hospital Billing and Collection Policy)." [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
  apply.counseling_office: true (fills an empty field)
    before: empty
    after:  "Information regarding this policy and assistance with the application process for the Financial Assistance Programs may be obtained from the Financial Counseling Department of each BH Hospital" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched 2026-11-27 (stored)
Dry run: nothing was written.
```

Stop if any line says `REFUSED`, or if a `note:` line names a field the file fills.

Then apply and rerun:

```sh
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers
cd /opt/waive && docker compose exec app waive atlas correct ma-baystate-tiers --dry-run
```

- **Expected:** `Done.`; the rerun prints `unchanged` for all four, "waiting for a second check".
  Nothing is published yet: the pages keep the recheck notice.

## 5. The AI reviewer checks, then approve records it

The AI reviewer reads `/admin/sheets/<CCN>` and compares the waiting version (8, 8, 6 or 9) with
the policy text, as in "What the AI reviewer checks" above, and writes its reading down; that
written reading is the `--evidence`. The image holds no `docs/`, so on the server give the
reading's URL in the repository (pin the commit). Then, one hospital at a time (not run; fill
the placeholders):

```sh
cd /opt/waive && docker compose exec app waive atlas approve --ccn 220077 --checked-by-kind ai --by "<reviewer label>" --model "<model id>" --evidence "<URL of the written reading in the repository>" --dry-run
cd /opt/waive && docker compose exec app waive atlas approve --ccn 220077 --checked-by-kind ai --by "<reviewer label>" --model "<model id>" --evidence "<URL of the written reading in the repository>"
```

For the reading of 2026-11-27 the label and model are `--by "Claude Opus (alias opus; claude-opus-5-5 per the environment), independent sub-agent, 2026-11-27"
--model claude-opus-5-5 --evidence "https://github.com/Fluffy-SHIBAINU/waive-data/blob/<commit>/docs/reviews/second-read/baystate_ai_second_read_v2_fulltext_2026-11-27.md"`; the model id could not be verified beyond the alias
(`docs/reviews/second-read/README.md`).

- **Expected:** "220077 BAYSTATE MEDICAL CENTER: version 8 checked by an AI reviewer, <reviewer
  label> (<model id>); version 9 published; …". For 220016, 220065 and 220030 the versions are
  8 → 9, 6 → 7 and 9 → 10.
- **Then** `/atlas/220077` shows "Second check by an AI reviewer (<model id>), <date>", and the
  JSON's `second_check` carries the same fields with `published_version`.
- **Refused:** `--checked-by-kind ai` with no `--model` or no `--evidence`, or with evidence that
  is not a file in the repository or a URL under `https://github.com/Fluffy-SHIBAINU/waive-data/`.
  A person's check is `--checked-by-kind person --by "<name>"`, with no `--model` or
  `--evidence`.
- **Stop** if approve says the version "quotes words an audit upheld as wrong".

Then:

```sh
cd /opt/waive && docker compose exec app waive atlas selfcheck --state MA
```

- **Expected:** `0 failed`. Above 300% the self-check now expects no row (the policy names other
  routes), not a denial.

## After a rebuild

The structurer does not yet read `applies_to` or the condition fields, so a rebuild writes the
band without its limit, or drops it, and drops the conditions. The second-check label goes with
the rebuilt version (it covered the earlier one).

- **The scheduler:** Massachusetts is out of it now. If it comes back, each Baystate hospital's
  replaced policy `fap-ed6455ab243320ff` shares the canto.com address with the new copy, so the
  first refresh would see a changed hash and rebuild with the model.
- **What protects the page:** with `WAIVE_REVIEW_REQUIRED_STATES=MA`, any rebuild (scheduler,
  console, `rebuild`) is stored held with a `person_check` item. The page goes to the recheck
  notice instead of publishing an unlimited band (tested).
- **The AI reviewer must not approve** a rebuilt version whose 151–300% band lacks the
  full-charges limit, or that lacks any of the conditions. Run `correct` on it first: it fills
  them on the waiting copy, which then waits for the check again.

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
