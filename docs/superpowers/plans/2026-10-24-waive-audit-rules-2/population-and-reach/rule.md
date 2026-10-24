# population-and-reach

Pattern group: a band for one population, or a scale the eligibility clause cannot reach
(`eligibility.discount_tiers`). Flags from audit 2: Sentara Halifax (490013, VA) and Memorial
Community Health (281320, NE). Both are upheld in `audit-2-flags.json`.

Files in this folder:
- `candidate.py`: the two rules, as runnable predicates.
- `tests.py`: 24 pytest cases, all passing.
- `scan.py`: scans every stored sheet.
- `hits.json`: the 19 final hits, each with a verdict, plus the misses that share the same wording.
- `effect.json`: what each hit's status becomes.
- `scripts/`: exploration, review and measurement scripts (`broad_reach.py`, `freecare_side.py`, `nearmiss.py`, `review.py`).

Data: all 1,964 latest sheets in the atlas copy (879 published, 1,085 held); 443 of them have a documented table.

## Why it passed

### 490013 Sentara Halifax: the 300-400% band at 80%

The field has value `[300-400: 80%]` and source `web-6188200f7ec69bce` (the hospital's own sentara.com page). Quote: "Additionally, uninsured patients whose household income is between 300% and 400% of the federal poverty level with less than $50,000 in available assets will receive a 80% discount."

`verify_sheet` (verify.py:2009) accepts the field at line 2129. Each check it passes:
- `quote_found` (63) succeeds.
- `value_in_quote` (1771) succeeds: 300 through `_lower_bound_in`, plus 400 and 80.
- At 2047, `quotes_patient_share` and `tiers_rise_with_income` do not apply: there is one tier and no patient-share words.
- At 2053, `income_limit_problem` finds nothing.
- At 2092, `discount_range_in_quote` returns the empty set: "between 300% and 400%" is an income band, not a discount range.
- `tiers_need_hardship` and `tier_is_additional` do not fire. "Additionally" is not `_ADDITIONAL`'s "additional N% discount".
- At 2104-2109, `insured_only_table` (336-363) returns False at line 345, because the quote names "uninsured" (`_OTHER_POPULATION`).

The 7.17 table rule R9 only catches the mirror case, a table given to insured patients only. Nothing in verify.py or in `publish.sheet_inconsistencies` checks a band given only to uninsured or self-pay patients. `DiscountTier` (schema.py:76) has no field for who a band covers.

The same sheet's `insured_patients_covered=true` passes `insured_field_problem` (733). Its quote, "free care is available to insured patients whose household income is 300% or below…", names insured patients.

At publish time, `sheet_inconsistencies` sees free care to 300 and a band from 300. There is no gap and no dead band, so the sheet publishes with a general 80% band.

### 281320 Memorial NE: the 125-225% scale

The field has value `[125-150: 90, 150-175: 75, 175-200: 50, 200-225: 25]` and source `fap-60b93dbfa9ea7480`. Quote: "FPL 225% 200% 175% 150% 125% / Discount 25% 50% 75% 90% 100%".

Every number is in the quote, so `value_in_quote` passes. The discounts fall as income rises, so `tiers_rise_with_income` is False. No range, hardship or additional-discount wording appears.

`insured_only_table` finds no population word within 250 characters before the table and returns False at line 355.

Each check reads only the quote, or (R9) its 250-character lead-in for a population. No rule compares the bands with an income limit the policy sets elsewhere, here §I.A: "To qualify as Financially Indigent, … equal to or less than 100% of Federal Poverty Level". `verify.assistance_limits_stated` does find that 100. But it is used only by `publish.document_conflicts`, and only for a sheet that publishes a ceiling and nothing else (publish.py:284-286). `sheet_inconsistencies` compares the bands only with the sheet's own free-care and ceiling fields, and this sheet stores neither.

The sheet's `insured_patients_covered` quote is that same §I.A sentence. It passes because it says "Underinsured".

## The rules

### Rule P: a band for uninsured patients only (`UNINSURED_BAND_REASON`)

Field: `eligibility.discount_tiers`. Reason text: "the band is for uninsured patients only, and insured patients get other help".

The rule rejects the table when all of these hold:
1. **The sheet covers insured patients.** It publishes `insured_patients_covered = true`, documented, with its quote in its source, and `insured_field_problem(quote, True)` returns None (`sheet_covers_insured`).
2. **The quote gives some tier to uninsured patients only** (`uninsured_only_tiers`).
   - The quote is split before normalizing into sentences, bullets (•, ▪, the PDF's U+F0A7) and `||` spans.
   - Every piece that states the tier's band and discount (`verify._band_stated`) names uninsured or self-pay people as who gets it: `uninsured|unsured|self-pay` + patients/individuals/persons/applicants/households/guarantors, or "be/is/are uninsured".
   - No such piece names an insured word. That means `verify._INSURED_WORDS` (insured, underinsured, insurance, deductible, co-pay, out-of-pocket), or "coverage", "all patients", "regardless" or "high medical costs".
   - "self-pay balance", "self pay price" and "(Includes Uninsured Discount)" are not people.
3. **The document gives insured patients a rule of their own that leaves the band out** (`insured_get_another_rule`). Some sentence that names insured patients shows the band is not theirs, in one of two ways:
   - every poverty-level percentage in it is at or below the band's start (Sentara "insured … 300% or below"; Atrium "0% and 300%"); or
   - it names the band's two ends with another discount (AdventHealth: insured 75% at 251-400%).

   No insured passage may do either of these. Each passage runs from the start of its sentence to 600 characters on, or to where uninsured patients come back.
   - Restate the band with the same discount.
   - Point back at the uninsured help: "same discounts/scale/…", "as uninsured patients", "the discounts above", "as described above", "also applies", "as well".
4. **No population-free sentence of the document states the band** (`stated_for_everyone`). If one does, the band is everyone's.

Where it goes: a new `elif` in `verify_sheet`, among the `eligibility.discount_tiers` branches, after the `INSURED_TABLE_REASON` branch (2104-2109) and before `wrong_regulated_column` (2110). Compute `covers_insured = sheet_covers_insured(sheet, documents)` once before the loop, as `insured_table` is (2020). The predicates sit beside `insured_only_table` and `uninsured_get_same_tiers` (324-445) and reuse `_band_stated`, `_UNINSURED_LEAD`, `_INSURED_WORDS`, `_tied_percents` and `_poverty_text`.

Outcome: **reject the field only; do not hold the sheet.**
- Every Rule P hit keeps its free-care band, and each published one stays published (`effect.json`). That band is right for both populations everywhere except 490113 (see Risks, item 5). Holding would hide the free-care band at all 18 Rule P hospitals, eight of them published today.
- This follows R9 (`INSURED_TABLE_REASON`), which drops an insured-only table without holding.
- The loss: an uninsured reader at 300-400% (Sentara) or 251-400% (AdventHealth) no longer sees the band (see Risks).

### Rule R: a scale the class's own income limit cannot reach (`CLASS_LIMIT_REASON`)

Field: `eligibility.discount_tiers`. Reason text: "the policy gives the scale only to a class of patients whose income limit is below the band".

The rule rejects the table when all of these hold (`class_limit_below_band`):
1. **The table's lead-in names one class.** Within the 250 characters before the quote, with no sentence break, the lead-in limits the table to patients who "qualify (for financial assistance) as <class> are/is/will/shall/may …". Exactly one class may be named: "Financially Indigent or Medically Indigent" never matches.
2. **The document defines that class with one income limit.** Its "To qualify as <class>, … must … income of equal to or less than / at or below / not exceed / no more than / up to N% of … poverty" clause, up to the clause's end, gives one limit N (`class_income_limit`).
   - There is no second way into the class (medical bills, catastrophic costs, medically indigent).
   - Definitions that disagree are skipped.
3. **A tier lies wholly above N**: `min_fpl_exclusive >= N`. A band that straddles N is left alone.

Where it goes: a new `elif` in `verify_sheet`, beside Rule P, after the R9 branch.

Outcome: **reject the field, and hold the sheet.** Add `CLASS_LIMIT_REASON` to `verify.HOLDING_REASONS` (1418), so `pipeline._holds_the_sheet` holds it.
- The policy contradicts itself, and only a person can say which clause the hospital applies. If the scale is real, losing it changes what readers at 126-225% would do. If it is not, publishing it misleads them.
- For 281320 the hold changes nothing: once the table goes the sheet has no income rule, and `decide_status` (publish.py) holds it anyway (`effect.json`: held).

## Reach

| Rule | Hits (all stored) | Published | Held | Flagged sheet caught |
|---|---|---|---|---|
| P | 18 | 8 | 10 | 490013 ✓ |
| R | 1 | 1 | 0 | 281320 ✓ |
| Total | **19** | **9** | 10 | both |

All 19 are new rejections: today's `verify_sheet` accepts every one of these tables. I read every hit against its document; all 19 are true positives (one-line reasons in `hits.json`).
- **Sentara ×9** (VA 490004, 490013, 490044, 490046, 490057, 490077, 490093, 490113, 490119): each hospital's own page gives insured patients free care at or below 300% (200% at 490113) and nothing above it. The 300-400% band is uninsured-only, and the system FAP says the same.
- **Atrium/Advocate ×5** (GA 111330; NC 340004, 340047, 340096, 340119): insured patients get 100% on the self-pay balance at 0-300% and nothing at 301-400%. The 75% band at 301-400% is for uninsured patients only.
- **AdventHealth ×4** (FL 100057, 100072, 100118): uninsured patients get 98% at 251-400%; insured patients get 75% of the out-of-pocket balance, at the committee's discretion. FL 100109 has the same split at 97% and 50%.
- **Memorial NE 281320**: §III.B gives the scale only to the Financially Indigent, and §I.A caps that class at 100% FPL.

Effect of the published hits:
- The nine published hits lose their only band. The eight Rule P sheets keep free care (250 or 300) and stay published.
- 281320 is held.
- No held sheet becomes publishable. 100109 loses its "free care above the first band" inconsistency but stays held on `document_conflicts` (its FAP states 200 and 500).

## False positives removed, and narrower choices

None of the final rule's hits is a false positive. These are the steps taken while narrowing it, and the broader versions rejected for their false positives:

- **v1 (`hits_v1.json`, 14 hits).** `stated_for_everyone` split the raw document on line breaks. That cut Atrium's wrapped sentence "uninsured patients … with a household income / between 301% and 400% …" in two and read the second half as a population-free statement of the band. Splitting the normalized text by sentence and bullet fixed it. This was a miss, not a false positive; Atrium's five sheets came in.
- **Insured income rule, read too far.** The rule first counted a poverty-level percentage anywhere in the 600 characters after "insured patients". That lets a later sentence about someone else count, so it now has to be in the very sentence that names insured patients.
- **Positive evidence required.** The rule first fired on any insured income rule. It now needs that rule to end at or below the band, or to give the band another discount.
  - "Insured patients up to 400% FPL are eligible for financial assistance under this policy" is no longer evidence (pinned in a test). Those patients may get the same scale.
  - No stored hit was lost.
- **Same-help wording** blocks the rule. Pinned in tests: "same discounts", "as described above", the band restated for insured patients, the band stated with no population.
- **Not people:** "self-pay balance" (McKenzie 351302) and "self pay price" (Saline 041331). "patients with high medical costs" counts as insured.
- **Rejected broad Rule R:** "every assistance limit the document states (`verify.assistance_limits_stated`) is below a band".
  - It hits 32 sheets, 11 of them published.
  - The ones I read are two-level policies whose free-care line was taken for an eligibility limit: Essentia Sandstone 241309 ("Fully discounted care … at or below 200%", then 50% at 201-300%), SSM St Joseph 260005, Central Vermont 470001 (free to 250%, then 40% at 250-400%) and Berkeley 510008.
  - This is the 7.17.10 failure again, so Rule R stays tied to the class-gated lead-in. It reaches one sheet.
- **Rejected Rule P on wording alone (free care).** About 100 free-care quotes name uninsured or self-pay patients only: Adventist Health's "charity care … for Self-Pay Patients at or below 200%", CommonSpirit's "Uninsured Patients whose Family Income is at or below 200%…", and others. Nearly all are the right limit for the policy, so no wording rule applies to free care.
- **Not adopted: Rule P without condition 1.** Dropping the "sheet says insured covered" condition adds three published AdventHealth sheets: FL 100014, FL 100364 and TX 450152. They are the same misread, but the sheet stores no insured field, so the auditors' stated reason (insured=true on the same sheet) does not apply. This is an owner option, not in the rule.

## Risks still seen

1. **A correct value is lost for uninsured readers.** Rule P withholds a band that is right for uninsured patients:
   - Sentara: 80% at 300-400% with assets under $50,000.
   - Atrium: 75% at 301-400%.
   - AdventHealth: 98% at 251-400%.

   An uninsured reader in those ranges now sees only free care and might not apply. The real fix is a population field on `DiscountTier` (or one table per population), which is a schema change for the owner. Until then, withholding follows R9's precedent and the auditors' "label it or withhold it".
2. **Rule P wording risks on documents not yet seen.**
   - An insured sentence whose poverty-level percentage is a screening line, not their help limit, could count as evidence when insured patients in fact get the same scale. The only guard is the same-help phrases. Example: "insured patients at or below 300% are screened for Medicaid", with the scale applying to them silently.
   - A policy may define "uninsured" to include patients whose services insurance does not cover. Then an "uninsured-only" band reaches some insured patients.
   - A population given only in a table's row or column label is not read. Cedars-Sinai 050625 (published, insured=true) published its "Uninsured" row, 95/90/85/85, while underinsured patients get 90/80/70/60. This is a related miss that Rule P does not catch.
3. **Rule R is one template.** It fits Baird Holm's "To qualify as <class>" / "Patients who qualify for financial assistance as <class>" wording, used at NE, SD and WI critical-access hospitals.
   - Four stored tables use it. Only 281320's limit (100%) sits below its bands; York 281336, Memorial Health Care Systems 281339 and Upland Hills 521352 have limits at the top of their scales (200, 300, 400).
   - Any other wording of an unreachable scale is not caught and stays a manual call.
4. **Dropping a band hides its tier checks.** The table is the input to `sheet_inconsistencies`' gap and dead-band checks. On stored sheets this unholds nothing (100109 stays held on `document_conflicts`), but a rebuild could publish a free-care limit that only the table's inconsistency used to hold.
5. **Related published values outside this rule, for the owner:**
   - **490113 Sentara Northern Virginia** publishes `free_care_max_fpl=300` from "Free care is available to uninsured patients whose household income is 300% or below". The same page gives insured patients free care only at or below 200%, so an insured reader at 201-300% is misled. A free-care twin of Rule P (an uninsured-only free-care quote plus an insured free-care sentence with a lower limit) hits only this sheet on stored data. It was measured (`scripts/freecare_side.py`), not proposed.
   - **361322 Bluffton Hospital** (Blanchard Valley Health System; published) gives uninsured patients the bands. Its `insured_patients_covered=true` rests on "options for both insured and uninsured patients". Which field is wrong is a manual call; Rule P leaves it alone by design.
   - **490130 Riverside Walter Reed** (published; its sibling 490143 Riverside Doctors' is held): "Be uninsured … 201-400% … 75% write off". The sheet has no insured field and the policy states no insured income rule, so it is not caught.
   - **Cedars-Sinai 050625**: see risk 2.

## revised

The skeptic re-read all 19 hits; all are true positives. It then tested each rule on realistic wordings where the published table is correct. The verdicts:
- **Rule P (unsafe): dropped.**
- **Rule R (narrow): kept as R''.** It keeps the candidate's three conditions and adds the skeptic's seven, r1-r7.

Code: `revised.py`. Tests: `tests_revised.py` (59 cases, all passing; the 24 cases in `tests.py` still pass). Scan: `scan_revised.py` writes `hits_revised.json`. Probes: `scripts/compare_revised.py`, `scripts/probe_residual.py`.

### Rule P is dropped (`UNINSURED_BAND_REASON`)

The rule infers from the document's silence that insured patients do not get the band. A policy can extend a band to insured patients in endless ways. The skeptic wrote 29 such wordings over four rounds:
- "the uninsured discount schedule is applied to the patient balance remaining after insurance"
- "Patients with Medicare may receive the same reduction"
- "whether or not they carry a health plan"
- "Sentara Health Plans members are eligible for the same discount"

The candidate wrongly rejects all 29. Three narrowings failed:
- **P'** keeps all 18 hits but still rejects 14 of the 29.
- **P-strict** loses 9 true hits (Atrium ×5, AdventHealth ×4) and still rejects 7.
- **P-strict2** needs a mission-statement exemption to keep the flagged 490013, and still rejects W3, W4 and W5.

Each new round of about five wordings found 3-5 new false rejections in the latest version. That is the 7.17.10 pattern. A wrong fire and a right fire both withhold a band that is correct for uninsured readers, so there is no safe trade.

**For the owner: manual calls.** All 18 stored hits are true positives, and today's `verify_sheet` accepts every one. Eight of them are published; they are marked † below.
- **Sentara ×9:** VA 490004†, 490013† (the flagged sheet), 490044†, 490046, 490057†, 490077†, 490093, 490113†, 490119.
  - Insured patients get free care to 300% (200% at 490113) and nothing above.
  - The 300-400% band at 80% (75% at 490113) is for uninsured patients only.
- **Atrium ×5:** GA 111330†; NC 340004, 340047, 340096, 340119.
  - Insured patients get 100% of the self-pay balance at 0-300%, and nothing at 301-400%.
  - The 75% band is for uninsured patients only.
- **AdventHealth ×4:** FL 100057†, 100072, 100109, 100118.
  - Uninsured patients get 98% at 251-400% (97% from 201% at 100109).
  - Insured patients get 75% (50% at 100109) of the out-of-pocket balance, at the committee's discretion.

The lasting fix is a population field on `DiscountTier`, which is a schema decision. Until then the owner chooses between two options:
- withhold each band by hand;
- leave it published, where it misleads insured readers at 300-400%.

The related one-offs in the diagnosis's no-rule list are unchanged: 490113's free-care field, Cedars-Sinai 050625, Bluffton 361322, AdventHealth 100014/100364/450152, and Riverside 490130. The listing is in `hits_revised.json` under `owner_calls_from_rule_p`.

### Rule R'': a scale the class's own income limit cannot reach (`CLASS_LIMIT_REASON`)

Field: `eligibility.discount_tiers`. Reason text: "the policy gives the scale only to a class of patients whose income limit is below the band".

The rule rejects the table when every one of these holds (`revised.class_limit_below_band`):
1. **The lead-in names one class.** The table's lead-in sits within the 250 characters before its quote, with no sentence break. It gives the table to patients who "qualify (for financial assistance) as <one class> are/is/will/shall/may …". Two classes ("Financially Indigent or Medically Indigent") never match.
2. **r1: the lead-in is not negated.** No `\b(not|fail(s|ed)? to|unable to|never|cannot)\b` stands in the 25 characters before "qualif" ("Patients who do not qualify as …").
3. **r2: the predicate is the table's own.** No comma appears between the class name and the start of the quote ("… will receive a 100% discount, and patients … are eligible for the following sliding fee scale:").
4. **r3: the class has exactly one income limit N.** Each "To qualify as <class>" definition is read to the end of its sentence (to ".", at most 400 characters), not to the end of its clause. The rule does not fire when any of these is true:
   - a definition offers a second way in (medical bills, catastrophic costs, medically indigent);
   - a definition ties more than one distinct percentage to the poverty level (`verify._tied_percents` on `verify._poverty_text`);
   - definitions disagree.
5. **Some tier lies wholly above N** (`min_fpl_exclusive >= N`). A tier that straddles N is left alone.
6. **r4: no other sentence extends help above N.** "Other" means outside the table. No such sentence ties a percentage above N to the poverty level beside an eligibility word: eligib\*, qualif\*, "financial assistance", discount\*, sliding, scale, "income limit", indigen\*.
7. **r4b: the same for a bare income percentage.** This covers one written without poverty words: `\bincome\b[^.;%]{0,40}?N ?(%|percent)` with N above the limit, beside an eligibility word or the class name. A percentage "of" a non-poverty noun does not count, so Memorial's "Net Worth in excess of 225% of total outstanding medical bills" passes.
8. **r5: the scale is mentioned nowhere else.** This reads the document outside the lead-in sentence and the table. The lead-in sentence starts at the last ". " or "; " before the class mention. No sentence there says sliding, scale(s), chart(s), table(s) or schedule(s).
9. **r6: no floor at N.** No sentence states one ("above|over|exceed(s|ing)|more than|greater than|in excess of N%") beside an eligibility word.
10. **r7: no other discount wording.** Outside the lead-in and the table, no discount\* word appears. The template's own phrases are exempt: "free or discounted care" and "Discounts granted to eligible patients under this policy will be taken from gross charges".

Two implementation choices in `revised.py` differ from the skeptic's scratch code (`skeptic/narrow.py` + `skeptic/narrow_r2.py`). Each can only make the rule fire less:
- The table is the quote's first span, found whole in the normalized document. The skeptic matched its first 80 characters and measured the end by the whole quote, which runs too far for a quote of several spans.
- r6 reads the limit r3 found. The skeptic used the candidate's clause-level reading, which can return None and so skip r6.

`scripts/compare_revised.py` checks both on every stored documented table (442) and on all 21 skeptic wordings. The two agree everywhere.

Where it goes:
- A new `elif` in `verify_sheet` (verify.py:2009), among the `eligibility.discount_tiers` branches. It sits after the R9 `INSURED_TABLE_REASON` branch (2104-2109) and before `wrong_regulated_column` (2110).
- `CLASS_LIMIT_REASON` joins `verify.HOLDING_REASONS` (1418), so `pipeline._holds_the_sheet` holds the sheet.
- Rule P gets no branch.

Outcome: **reject the field and hold the sheet.** The policy contradicts itself, and only a person can say which clause the hospital applies.

### Reach (all 1,964 stored sheets; 443 have a table, 442 of them documented and quote-found)

| Rule | Hits | Published | Held | Flagged sheet caught |
|---|---|---|---|---|
| R'' | 1 | 1 | 0 | 281320 ✓ |
| P (dropped) | 0 | 0 | 0 | 490013 ✗ (owner manual call) |

- **281320, Memorial Community Health (NE), published.** It is a true positive, re-read against `fap-60b93dbfa9ea7480`. Today's `verify_sheet` accepts the table, so this is a new rejection.
  - With the table dropped and `document_conflicts` recomputed, the sheet becomes **held**. It would be held even without the hold, because no income rule is left.
  - No held sheet becomes publishable.
- **The template's other stored tables are not hit.** York General 281336, Memorial Health Care Systems 281339 and Upland Hills 521352 (all published) have limits at the top of their scales.
- **Flagged sheets.**
  - 281320 is caught, for the auditors' reason: the scale's lead-in reaches only a class capped at 100% FPL.
  - **490013 is not caught.** Only Rule P read its uninsured-only band, and the table has no class lead-in for Rule R'' to read. It goes to the owner with the other 17 Rule P hits.

### Tests (`tests_revised.py`, 59 cases)

- **Rejected (4 documents):**
  - the Memorial excerpt;
  - Memorial with the template's "free or discounted care", "Discounts granted …" and AGB paragraph (this pins r7's exemptions);
  - the skeptic's two controls.
  - Each also asserts `class_income_limit` = 100.
- **Not rejected: the skeptic's 18 distinct wordings where the scale is reachable.** These are R1-R6, S1, S3, S5, S6, S7, T1, T10, T11, T12 and U1-U3. One parametrised test also confirms that the candidate as written rejected all of them except T12, so each case tests a narrowing.
- **No limit read (2):** the r3 cases R4 and R5.
- **The diagnosis's negatives, kept.** These include York 200%, Upland 400%, two classes, the medical-bills alternative, no lead-in, disagreeing definitions and a straddling band. Three were added: no definition, quote not in document, and an empty table.
- **Pinned residual, see below (4 fire, 1 control does not).**
- **Rule P is gone.** The Sentara table is not rejected.

### Risks still seen

1. **Extensions that use none of the words the rule reads still fire.** The skeptic named "The Hospital may extend this assistance to patients above the Financially Indigent limit." `scripts/probe_residual.py` found three more that also fire, all pinned in the tests:
   - "… between 101% and 225% of the Federal Poverty Level may receive partial assistance"
   - "Households up to 225% … are also covered"
   - "… above the Financially Indigent limit may receive reduced charges"

   The same sentence with "partial financial assistance" does not fire. Because the outcome is a hold, a false fire withdraws the sheet until an owner looks; it never publishes a wrong value. The only stored document the rule fires on, 281320's policy, has no such sentence (re-read).
2. **It covers one template.** It fits Baird Holm's "To qualify as <class>" plus "Patients who qualify for financial assistance as <class>", used at NE, SD and WI critical-access hospitals. It needs the definition and the lead-in in the table's own document.
   - Any other wording of an unreachable scale is not caught and stays a manual call.
   - A lead-in with an inserted clause is a miss. "as Financially Indigent, as defined above, are eligible …" fails the lead-in pattern, which needs the verb right after the class. "as Financially Indigent are, as defined above, eligible …" fails r2.
3. **Hold versus drop.** For 281320 the hold changes nothing. On a future false fire it would hide the sheet's free-care band too, where a plain drop would hide only the table. The diagnosis chose the hold because the policy contradicts itself. The hold means an owner decides before anything is published, and a false fire costs a review, not a wrong value.
