# Runbook: correct the free-care quote on ten Massachusetts sheets

The owner approved fixing these ten on 2026-11-27. Do the steps in order. Each command is meant to
be approved on its own line. Nothing here was run against the server by the author; it waits for
the deploy.

The check of 2026-11-27 (Kindred Product & Architecture, `atlas-check-2026-11-27`) found ten
published sheets with the right free-care number under a sentence that does not support it. The
number stays; only the quote and its source change. The sheets stay published throughout.

| CCN | Hospital | Free care | Quote now | Quote after | Source after |
| --- | --- | --- | --- | --- | --- |
| 220077 | Baystate Medical Center | 150% | a Health Safety Net sentence | `0%-150% 100% 100%` | BH Hospitals Financial Assistance Policy, Exhibit 1 (effective 2026-01-01), downloaded |
| 220016 | Baystate Franklin Medical Center | 150% | the same | the same | the same |
| 220065 | Baystate Noble Hospital | 150% | the same, carried to its end | the same | the same |
| 220030 | Baystate Wing Hospital | 150% | the same | the same | the same |
| 220071 | Massachusetts General Hospital | 150% | the heading of the post-acute/McLean table | the acute-hospital table row | the stored English policy (effective 2026-01-01) |
| 220119 | Brigham and Women's Faulkner Hospital | 150% | the same | the same | the same |
| 220075 | Mass Eye and Ear | 150% | the same | the same | the same |
| 220101 | Newton-Wellesley Hospital | 150% | the same | the same | the same |
| 220035 | North Shore Medical Center | 150% | the same | the same | the same |
| 220083 | BID Needham | 400% | the Chinese translation | the English "Charity Care" sentence | the English policy, downloaded (it prints no effective date) |

`waive atlas correct` reads the corrections file shipped in the image
(`src/waive/atlas/data/corrections-ma-2026-11-27.json`) and writes one new sheet version per
hospital, in one transaction. It refuses, and then writes nothing for any hospital, when a field
no longer holds the value and quote the check found, when a new quote is not in the stored source
word for word, when a downloaded policy's text differs from the copy checked on 2026-11-27, when
`waive atlas recheck` would reject the new quote, or when a hospital is on hold. It downloads two
PDFs (Baystate's policy from baystatehealth.canto.com, BID Needham's English policy from
bidneedham.org; free) and makes no Tavily or model call. Mass General Brigham's policy is
already stored and is used as stored.

Not in this run:

- **Sturdy Memorial (220008):** 150% appears in its policy only as a Health Safety Net threshold. A
  person must decide what the hospital's own limit is. Its sheet is unchanged.
- **The three held hospitals (220074, 220066, 221302):** not in the file, and the command refuses a
  hospital on hold.
- **Baystate's 151–300% discounts (59% to 64%):** Exhibit 1 gives them on gross charges only, with
  0% on co-payments, deductibles and co-insurance. A discount band on a sheet holds one percentage
  and no word on which charges it covers, so it would tell an insured patient their cost-sharing is
  discounted. Left out.
- **A top income limit (assistance ceiling) for Baystate or Mass General Brigham:** the field means
  "no help above this income" and is read only when a sheet has no free-care band and no table.
  Mass General Brigham still helps above 300% when medical bills exceed 30% or 40% of income; the
  bands already end at 300%. Left out.
- **Mass General Brigham's scope:** the policy heads its rate table "For services outlined in
  Section III(C)(2)" (elective, medically necessary care) and gives no table for emergency and
  urgent care. Sheets have no note field to say so; nothing on the sheets is widened or narrowed.

## 1. Deploy the image

Build and switch the image for the commit named in the pull request report, the same way as on
2026-11-27 (docs/PROGRESS.md, "Typed application, wording fixes and SSN scrub deployed"): build
`waive:<commit>` on the VM, change only the `WAIVE_IMAGE` line of `/opt/waive/.env`, then:

```sh
cd /opt/waive && docker compose up -d app
```

No table or column is added. Rollback: set `WAIVE_IMAGE` back to `waive:4e2ecb2` and run the same
command; the old image reads the new sheet versions (they are ordinary versions, and
`effective_date` was already in the schema).

The image carries the reviewed corrections file. Its fingerprint (expect
`3fe14aeee787f81219d7395beae6c61d82c33ecacfe6709258fda565fca563e3`; stop if it differs):

```sh
cd /opt/waive && docker compose exec app python -c "import hashlib; from waive.atlas.corrections import corrections_file; print(hashlib.sha256(corrections_file('ma-2026-11-27').read_bytes()).hexdigest())"
```

## 2. Dry run

It writes nothing and prints, per hospital, the value, the quote before and after, and the source:

```sh
cd /opt/waive && docker compose exec app waive atlas correct ma-2026-11-27 --dry-run
```

Expect these lines, then `Dry run: nothing was written.` Version numbers are the live ones of
2026-11-27; a sheet rebuilt since has a higher one, which is fine as long as its `before` quote is
the one shown. `fetched` is the day of the run for the two downloaded policies.

```text
220077 BAYSTATE MEDICAL CENTER: version 5 published -> version 6 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "generally provides payment for certain Medically Necessary Services provided to uninsured patients whose MassHealth Modified Adjusted Gross Income ("MAGI") Household Income or Medical Hardship Family Countable Income is equal to or less than 150% of the Federal Poverty Income Guidelines" [fap-ed6455ab243320ff]
    after:  "0%-150% 100% 100%" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched <today> (downloaded in this run)
220016 BAYSTATE FRANKLIN MEDICAL CENTER: version 5 published -> version 6 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "generally provides payment for certain Medically Necessary Services provided to uninsured patients whose MassHealth Modified Adjusted Gross Income ("MAGI") Household Income or Medical Hardship Family Countable Income is equal to or less than 150% of the Federal Poverty Income Guidelines" [fap-ed6455ab243320ff]
    after:  "0%-150% 100% 100%" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched <today> (downloaded in this run)
220065 BAYSTATE NOBLE HOSPITAL: version 3 published -> version 4 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "generally provides payment for certain Medically Necessary Services provided to uninsured patients whose MassHealth Modified Adjusted Gross Income ("MAGI") Household Income or Medical Hardship Family Countable Income is equal to or less than 150% of the Federal Poverty Income Guidelines, who are not enrolled in MassHealth, eligible for the Premium Assistance Payment Program operated by the Health Connector or subject to a Student Health Plan and who do not have access to affordable insurance." [fap-ed6455ab243320ff]
    after:  "0%-150% 100% 100%" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched <today> (downloaded in this run)
220030 BAYSTATE WING HOSPITAL: version 6 published -> version 7 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "generally provides payment for certain Medically Necessary Services provided to uninsured patients whose MassHealth Modified Adjusted Gross Income ("MAGI") Household Income or Medical Hardship Family Countable Income is equal to or less than 150% of the Federal Poverty Income Guidelines" [fap-ed6455ab243320ff]
    after:  "0%-150% 100% 100%" [fap-bab34c10da4de8cf]
    source fap-bab34c10da4de8cf: BH Hospitals Financial Assistance Policy, effective 2026-01-01, fetched <today> (downloaded in this run)
220071 MASSACHUSETTS GENERAL HOSPITAL: version 6 published -> version 7 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "Family Income % FPG Discount 0 to 150% 100%" [fap-111a492d2aab30fc]
    after:  "Family Income % FPG Acute Care Hospitals listed in Appendix 1 EXCEPT WDH Wentworth-Douglass Hospital (WDH) 0 to 150% 100%1 100%" [fap-111a492d2aab30fc]
    source fap-111a492d2aab30fc: Financial Assistance Policy - Full version (PDF), effective 2026-01-01, fetched 2026-10-02 (stored)
220119 BRIGHAM AND WOMEN FAULKNER HOSPITAL: version 8 published -> version 9 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "Family Income % FPG Discount 0 to 150% 100%" [fap-111a492d2aab30fc]
    after:  "Family Income % FPG Acute Care Hospitals listed in Appendix 1 EXCEPT WDH Wentworth-Douglass Hospital (WDH) 0 to 150% 100%1 100%" [fap-111a492d2aab30fc]
    source fap-111a492d2aab30fc: Financial Assistance Policy - Full version (PDF), effective 2026-01-01, fetched 2026-10-02 (stored)
220075 MASSACHUSETTS EYE AND EAR INFIRMARY -: version 4 published -> version 5 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "Family Income % FPG Discount 0 to 150% 100%" [fap-111a492d2aab30fc]
    after:  "Family Income % FPG Acute Care Hospitals listed in Appendix 1 EXCEPT WDH Wentworth-Douglass Hospital (WDH) 0 to 150% 100%1 100%" [fap-111a492d2aab30fc]
    source fap-111a492d2aab30fc: Financial Assistance Policy - Full version (PDF), effective 2026-01-01, fetched 2026-10-02 (stored)
220101 NEWTON-WELLESLEY HOSPITAL: version 9 published -> version 10 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "Family Income % FPG Discount 0 to 150% 100%" [fap-111a492d2aab30fc]
    after:  "Family Income % FPG Acute Care Hospitals listed in Appendix 1 EXCEPT WDH Wentworth-Douglass Hospital (WDH) 0 to 150% 100%1 100%" [fap-111a492d2aab30fc]
    source fap-111a492d2aab30fc: Financial Assistance Policy - Full version (PDF), effective 2026-01-01, fetched 2026-10-02 (stored)
220035 NORTH SHORE MEDICAL CENTER -: version 6 published -> version 7 published
  eligibility.free_care_max_fpl: 150 (value unchanged)
    before: "Family Income % FPG Discount 0 to 150% 100%" [fap-111a492d2aab30fc]
    after:  "Family Income % FPG Acute Care Hospitals listed in Appendix 1 EXCEPT WDH Wentworth-Douglass Hospital (WDH) 0 to 150% 100%1 100%" [fap-111a492d2aab30fc]
    source fap-111a492d2aab30fc: Financial Assistance Policy - Full version (PDF), effective 2026-01-01, fetched 2026-10-02 (stored)
220083 BETH ISRAEL DEACONESS HOSPITAL - NEEDHAM: version 7 published -> version 8 published
  eligibility.free_care_max_fpl: 400 (value unchanged)
    before: "慈善医疗：根据这项政策，BIDH Needham 将以 100%的折扣向家庭总收 入在目前 FPL 的 400%或以下的病人/担保人提供护理，否则他们将符合 本政策规定的其他资格标准。" [fap-55dd2f98d8f57ead]
    after:  "Charity Care: BIDH Needham will provide care at 100% discount under this policy for patients/Guarantors whose Family Income is at or below 400% of the current FPL, who otherwise meet other eligibility criteria set forth in this policy." [fap-fa1117fc3c53737b]
    source fap-fa1117fc3c53737b: Beth Israel Deaconess Hospital Needham Financial Assistance Policy, no effective date, fetched <today> (downloaded in this run)
220083: note: the next `waive atlas recheck` rejects apply.submit_methods: quote is from a translation while an English document states the income rules
220083: note: the next `waive atlas recheck` rejects apply.window_days_from_first_bill: quote is from a translation while an English document states the income rules
220083: note: the next `waive atlas recheck` rejects contacts.phone: quote is from a translation while an English document states the income rules
220083: note: the next `waive atlas recheck` rejects coverage.facilities: quote is from a translation while an English document states the income rules
```

How to read it:

- **Any line with `REFUSED`: stop and report it.** Nothing was written. `changed since the check`
  means the hospital replaced its policy file again (Baystate did on the morning of 2026-11-27):
  those quotes need a new check. `its quote is no longer the one the check found` means the sheet
  was rebuilt since: a person reads it. To leave a hospital out on the owner's word, repeat
  `--ccn` for each one to keep (for example `--ccn 220071 --ccn 220119 --ccn 220075 --ccn 220101
  --ccn 220035`) and dry-run again.
- **Mass General Brigham's source line may read `no effective date`,** followed by `its text does
  not say "Current Version Effective Date: 01/01/2026": effective date left empty`. The server's
  stored copy was read through Tavily, not the PDF reader the check used, and may lay out the
  first page differently. That is acceptable: the quote is still corrected, and no date is shown
  that the stored text does not state.
- **Needham's four `note:` lines are expected.** Storing the English policy sets aside the Chinese
  policy and the Spanish application those four fields quote (the pipeline's translation rule).
  The next `waive atlas recheck --withdraw` drops them, or the next rebuild re-reads them from
  English documents. The free-care correction does not depend on them. Their number depends on
  what the server has stored; a note on `eligibility.free_care_max_fpl` or on `sheet` would be a
  refusal instead.

## 3. Apply

The same command without `--dry-run`:

```sh
cd /opt/waive && docker compose exec app waive atlas correct ma-2026-11-27
```

Expect the same lines and `Done.` Running it again changes nothing: every hospital then reads
`version N published, unchanged`.

## 4. Check

The atlas pages and their JSON are open to everyone, so these need no sign-in.

Each JSON is published with the same value, the new quote, its source and the source's effective
date:

```sh
for c in 220077 220016 220065 220030 220071 220119 220075 220101 220035 220083; do curl -s https://waive.kindred-ai.dev/atlas/$c.json | python3 -c 'import json,sys; d=json.load(sys.stdin); f=d["eligibility"]["free_care_max_fpl"]; s=[x.get("effective_date") for x in d["sources"] if x["id"]==f["source_id"]]; print(d["hospital"]["ccn"], d["status"], f["value"], f["source_id"], s, f["quote"][:60])'; done
```

Expect (`[None]` for the Mass General Brigham five if the dry run said `effective date left
empty`):

```text
220077 published 150 fap-bab34c10da4de8cf ['2026-01-01'] 0%-150% 100% 100%
220016 published 150 fap-bab34c10da4de8cf ['2026-01-01'] 0%-150% 100% 100%
220065 published 150 fap-bab34c10da4de8cf ['2026-01-01'] 0%-150% 100% 100%
220030 published 150 fap-bab34c10da4de8cf ['2026-01-01'] 0%-150% 100% 100%
220071 published 150 fap-111a492d2aab30fc ['2026-01-01'] Family Income % FPG Acute Care Hospitals listed in Appendix 1
220119 published 150 fap-111a492d2aab30fc ['2026-01-01'] Family Income % FPG Acute Care Hospitals listed in Appendix 1
220075 published 150 fap-111a492d2aab30fc ['2026-01-01'] Family Income % FPG Acute Care Hospitals listed in Appendix 1
220101 published 150 fap-111a492d2aab30fc ['2026-01-01'] Family Income % FPG Acute Care Hospitals listed in Appendix 1
220035 published 150 fap-111a492d2aab30fc ['2026-01-01'] Family Income % FPG Acute Care Hospitals listed in Appendix 1
220083 published 400 fap-fa1117fc3c53737b [None] Charity Care: BIDH Needham will provide care at 100% discount
```

Each page shows the new quote (expect `1` for each):

```sh
for c in 220077 220016 220065 220030; do curl -s https://waive.kindred-ai.dev/atlas/$c | grep -c '"0%-150% 100% 100%"'; done
for c in 220071 220119 220075 220101 220035; do curl -s https://waive.kindred-ai.dev/atlas/$c | grep -c 'EXCEPT WDH Wentworth-Douglass Hospital (WDH) 0 to 150% 100%1 100%"'; done
curl -s https://waive.kindred-ai.dev/atlas/220083 | grep -c '"Charity Care: BIDH Needham will provide care at 100% discount'
```

No page shows the old free-care quote (expect `0` for each):

```sh
for c in 220077 220016 220065 220030; do curl -s https://waive.kindred-ai.dev/atlas/$c | grep -c 'provided to uninsured patients whose MassHealth Modified'; done
for c in 220071 220119 220075 220101 220035; do curl -s https://waive.kindred-ai.dev/atlas/$c | grep -c 'Family Income % FPG Discount 0 to 150%'; done
curl -s https://waive.kindred-ai.dev/atlas/220083 | grep -c 'BIDH Needham 将以 100%的折扣'
```

The effective date shows beside the source (expect `1` or more for each Baystate page, and for each
Mass General Brigham page when its date was set):

```sh
for c in 220077 220016 220065 220030 220071 220119 220075 220101 220035; do curl -s https://waive.kindred-ai.dev/atlas/$c | grep -c 'in effect from 2026-01-01'; done
```

The published count is unchanged (expect `"published": 1454`, as after the 2026-11-27 deploy):

```sh
curl -s https://waive.kindred-ai.dev/stats | python3 -c 'import json,sys; print(json.load(sys.stdin)["sheets"])'
```

By eye, on a phone: https://waive.kindred-ai.dev/atlas/220077 and
https://waive.kindred-ai.dev/atlas/220071. The free-care card shows the new quote, then the
policy's name and "in effect from 2026-01-01".

## Afterwards: what the scheduler may do

The VM's scheduler refreshes stored documents. A refresh that finds a document changed rebuilds
the sheet with the model, and a rebuild may quote another sentence.

- **Baystate:** its policy and billing-policy files were replaced on its site on 2026-11-27, so
  the next refresh of the four Baystate hospitals rebuilds them, with or without this correction.
- **BID Needham:** a refresh reads a PDF on the hospital's own site through Tavily, which never
  hashes the same as the downloaded copy, so the next refresh of Needham rebuilds it (with the
  English policy stored, from English documents).
- **Mass General Brigham:** the stored copy is used as stored, so a refresh finds it unchanged.

After a rebuild, dry-run again. `unchanged` means the rebuild kept the corrected quote. A rebuild
that quoted the old sentence again shows it as `before` and can be corrected again. A rebuild
that quoted a third sentence is refused (`its quote is no longer the one the check found`) and
needs a person. To stop a rebuild from publishing the old quotes at all, they can be recorded as
upheld audit findings (`waive atlas record-findings`); that is the owner's call and is not part of
this run.

## Undo

Nothing is deleted: every earlier version stays in the database with its diff, listed at
`/admin/sheets/<ccn>`. To go back, a corrections file with `was` and `quote` swapped (and the old
source as `stored_id`) is run the same way.
