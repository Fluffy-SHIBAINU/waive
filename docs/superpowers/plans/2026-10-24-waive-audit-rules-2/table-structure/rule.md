# table-structure

Pattern group: discount tables read with the wrong structure (eligibility.discount_tiers).
Flags (audit 2, group 05, both upheld): 521338 WI Columbus Community Hospital, 271329 MT Madison Valley Medical Center.
Line numbers are in src/waive/atlas/verify.py at ed32928. Nothing in the repository was touched. The scratch files (candidate.py, tests.py, scan.py, hits.json, work/) are all in this folder.

## why it passed

Both sheets' latest versions pass every current check. I ran verify_sheet and each predicate on them: no field is rejected (work/why.py). In both, the error is in how the table's cells were paired with bands. Every check today asks only whether the numbers appear in the quote, or looks for one specific wording.

(1) 521338 WI. Source fap-28b5f633119f7434 is Prairie Ridge Health's Community Care Program, item 4, "The sliding scale used, and the discount percentages". The quote holds the whole table: one header of four balance columns ("$ 1 - 1000 | $ 1001 - 3500 | $ 3501 - 10,000 | $ 10,000+") and rows such as "251% - 300% 60% 70% 90% 100%". The sheet stores 70/60/57/57, which is the first column only.
- value_in_quote (L1771-1783, with _lower_bound_in L1786) passes, because 201, 250 and 70 (and so on) all appear in the quote.
- quotes_patient_share (L131) and tiers_rise_with_income (L247) pass. The stored tiers fall (70, 60, 57, 57).
- discount_range_in_quote (L224) returns an empty set, so there is no range.
- tiers_need_hardship (L279), tier_is_additional (L309) and insured_only_table (L336) find no hardship, "additional" or insured wording.
- The table rules come closest, but none of them asks whether a row holds more than one column:
  - wrong_regulated_column (L447) stops at once unless the quote contains "hscrc-regulated" and "non-hscrc" (L455).
  - tiers_split_by_service (L474) wants "inpatient outpatient".
  - _row_percents (L371) is called only from those two rules and _band_stated. It would even misread this table: it reads 60 characters past the 201-250% row into "200% or less 100% 100% 100% 100%".
- So verify_sheet's discount_tiers chain (L2047-2115) falls through to accept (L2129).

(2) 271329 MT. Source fap-2fee6b2401ab6f51 is laid out horizontally. "Discount Amount 100% 90% 80% 70%  60% 50% 40% 30% 20%" (nine cells) sits over "% of FPG 100% 115% 125% 135% 138% 150% 175% 185% 200% 250%" (ten cells). The sheet paired the two rows from the left and ran out of discounts, so 200-250% repeats 20%. The policy's own example ("$46,375 is at 175% ... a discount of 50%") contradicts the sheet's 40% for 150-175%. The application packet (fap-3a2aa9c4bdd7e054) prints the missing cell, "MCAID EXP.", at 138%.
- value_in_quote passes: every bound and every percentage appears somewhere in the quote.
- tiers_rise_with_income passes: 90 down to 20, then 20 again, never rises.
- Nothing in verify.py reads a horizontal table or counts its cells, and _row_percents finds no row labels at all (it returns None for every tier).
- The duplicated 20% breaks no rule.

## rule

Two required predicates, both new elif branches in verify_sheet's eligibility.discount_tiers chain. They go right after the tiers_split_by_service branch (L2114-2115), so each is the last tiers reason. Both only reject the field; neither writes a value. Code: candidate.py.

**T1 `tiers_split_by_balance(quote, tiers, document_text)`, catches 521338.**
- Rejects the tiers when both of these hold:
  - A header row of two or more dollar column heads ("$ 1 - 1000", "$10,000+", "<$1,000", "over $10,000") sits side by side, with only spaces between the heads. The header must end at most three words before the table's first percentage or one of its band labels. It is read from the quote, or, when the quote has none, from the 300 document characters just before the quote.
  - A stored tier's own row holds exactly one percentage per dollar head, and those percentages are not all the same. The row is read by row_cells: the cells right after the tier's band label, stopping at the next label, including "N% or less".
- Reason: BALANCE_COLUMNS_REASON = "the table gives each income band a different discount for each size of bill".
- Call: `tiers_split_by_balance(cited.quote or "", cited.value, text)`.

**T2 `horizontal_rows_misaligned(quote, tiers)`, catches 271329.** Rejects the tiers when the quote has both of these rows, side by side:
- a discount row: three or more single percentages of at most 100 that only fall or only rise, labelled with discount/assistance/adjustment/reduction/write-off in its own label. The label is cut at the last sentence end and carries no poverty word.
- an income row: three or more cells (bands or thresholds, "N% or less" read as one cell), labelled FPL/FPG/FPIG/poverty/federal, whose tops strictly rise (or fall), with no two neighbouring cells one point apart.

All of the following must also hold:
- the discount row is shorter than the income row;
- every stored discount is in the discount row, and every stored band's top is in the income row;
- the reading is not a fence (N boundaries, with the N-1 discounts between them);
- some stored band sits in an income column that has no discount cell once the rows are lined up from the left.

A cell written in words at either end of the discount row ("N/A", "None", "Varies") counts as a cell.

Reason: MISALIGNED_ROWS_REASON = "the table's discount row and income row have different numbers of columns".

**T1g `tiers_split_by_balance_grid` (OPTIONAL, no flag needs it).** Same header as T1. It rejects when a stored band's block (every percentage up to the next band label) holds a whole number, two or more, of rows with one percentage per head, not all the same. It catches Henry Mayo Newhall 050624 (CA, published). Its Appendix C has columns "Discount from Total Charges" <$1,000 … >$100,000 (eight heads) by net-asset sub-rows, and the 201-400% block holds 75/100/50 where the sheet stores a flat 75. Audit 1 (docs/reports/publication-audit-2026-10-24.md:80) and 7.17 left this sheet to the owner as a one-off. Adopt T1g only if the owner wants a rule to hold it.

## outcome

Reject eligibility.discount_tiers and **hold the sheet**. Add BALANCE_COLUMNS_REASON and MISALIGNED_ROWS_REASON to verify.HOLDING_REASONS (L1418). pipeline._holds_the_sheet / _holding_reasons then hold the sheet both on a build (pipeline.py L1198) and in withdraw_rejected (L1927), as they do for PATIENT_SHARE_REASON. An admin review item carrying the dropped table's quote, like patient_share_table, would help the person fixing it. That is optional.

Why hold rather than only drop (work/consequence.py runs evaluate_eligibility):
- 521338 without its tiers publishes "free care to 200%" alone. A family of 4 at $90,000 goes from "60% discount" today to **not_eligible** ("this policy helps up to 200%"). The table actually gives that household 60-100%. Dropping the tiers alone makes the answer worse and changes what the reader does.
- 271329 has no other income rule. decide_status already holds it once the tiers go (no income rule). The hold reason keeps this the same for a sibling that also has a free-care limit.
- 050624 (T1g) behaves like 521338.

## reach

Scan of every stored sheet: 1,964 latest sheets (879 published, 1,085 held), 443 documented tier fields. Code: scan.py; output: hits.json.

| rule | hits total | on published | sheets |
|---|---|---|---|
| T1 | 1 | 1 | 521338 WI (flagged) |
| T2 | 1 | 1 | 271329 MT (flagged) |
| **T1 + T2 (recommended)** | **2** | **2** | both flagged sheets, nothing else |
| T1g (optional) | 1 | 1 | 050624 CA (owner one-off from audit 1) |

- No hit was already rejected by an earlier reason, so each hit is a new rejection.
- I read all three hits against their documents. All three are true positives; the one-line reasons are in hits.json.
- Latent reach over all 4,587 stored documents, structure only (work/latent_t1.py, latent_t1_all.py, latent_docs.py):
  - T1's layout appears in three documents. All three are real balance-size tables: Prairie Ridge (flagged), Cameron Regional (fap-939ee2e8cfd7d868, 260057 MO; "Account Balance <$1,000 … >$50,000") and Tomah Health (fap-c373295e7f0050d0, 521320 WI; "the amount of the hospital bill as shown in the tables below"). Neither of the last two stores tiers today, so a rebuild that stores one column of either is caught.
  - T1g adds only Henry Mayo.
  - T2's structure is left in two documents: Madison Valley (flagged) and Copley (fap-c47b78c38c061fd3, 471305). A correct reading of Copley does not fire (tested).

Tests: tests.py has 32 tests and all pass (`uv run --frozen python -m pytest -q <folder>/tests.py`). The flagged quotes are copied verbatim, and the negatives are stored quotes or document text from other hospitals.

## false positives removed

- **T1 first idea: dollar amounts anywhere in the quote, and a row with two or more different percentages.** This gave 20 extra hits, 3 of them published:
  - 19 Mercy sheets (AR 040010 041300 041303 041305 041318; MO 260001 260023 260059 260065* 260077 260160 261316 261317 261335; OK 370047 371304 371310 371313* 371317*; * = published). Their two columns are "Hospital Discount | Physician Discount" (80%/70% at 201-300%; a hospital sheet's 80% is its own column), and their dollars are income ranges by family size inside the rows.
  - Lawrence County 141344, where the dollars are income by family size under the bands.

  Requiring a header row of dollar heads right above a band row, with exactly one cell per head, removed all 20.
- **T1 first draft read the header only before the quote's first percentage, and looked back into the document only when the quote began with a percentage.** That missed Cameron's layout, where the "0 - 100% of FPL" label comes before the heads, and a quote starting at "101 - 150% of FPL …". I widened it to "right before any band label" and skipped "of FPL" after a label. No new sheet hits came from this; the latent reach stays at the three balance tables.
- **T2 first draft: count mismatch only, with the fence exception.** No sheet hit beyond 271329, but 10 structural mismatches across stored documents. In 5 of those, a correct reading would have been rejected on a rebuild (work/v1_check.py):
  - South Peninsula 021313 writes its bands as their two ends ("200% 201% 250% 251% 350%").
  - 040071 has "150% or less" as its first cell, which the draft did not read.
  - 161361 has "125% or below".
  - Beatrice 281364 is a vertical table read across as one row.
  - Copley 471305's last column is a cap written in words.

  These fixes removed all five:
  - "N% or less/below" is read as one cell;
  - both rows must be monotonic;
  - rows with neighbouring cells one point apart are skipped;
  - a stored band must sit in an income column with no discount cell under left alignment.

  Each of the five is now a negative test.
- **T2 label (a miss, not a false positive).** The label was the 60 characters before the row. In Madison Valley's own document that reads "2023 FPG are listed below. Discount Amount …", and the "FPG" made the discount row look like an income row. The label is now cut at the last ". " or "; ". I tried cutting at ": " too and reverted it, because it would drop "Discount:" labels (Scheurer).

## risks

1. **Order in the elif chain.** As the last tiers branches, a T1/T2 table that an earlier non-holding reason (range, hardship, additional, insured, regulated column, service split) rejects first would publish without its tiers instead of being held. None does today. Moving T1/T2 up to just after the PATIENT_SHARE branch (L2047) would make the hold certain, but would also pre-empt the INCOME_LIMIT_PATHS other-state/other-basis reasons, which should only drop.
2. **The same reject-only gap already exists in the precedent.** MedStar 210018 and 210062 are published today with their tiers dropped by R10 (REGULATED_COLUMN_REASON) and free care to 200 kept. A family of 4 at $90,000 is told not_eligible, while MedStar gives 60% at 251-300% (work/precedent.py). Tufts and Berkshire (R11) are held, with no income rule left. Owner's call whether R10/R11 should hold too. This is outside this group but the same family of errors.
3. **T2 rejects any reading of a short discount row**, the auditors' own included (gap at 138%). From the policy quote alone, no pairing can be checked. The right table has to be quoted from the packet. A quote of the packet's table (with its "MCAID EXP." cell) does not fire T2 (tested). T2 also **misses** a left pairing that stops at the last discount (drops 250%): the shift is still there, but no stored band lacks a cell (tested as a known miss).
4. **T2 sees only labelled rows** (a discount word, or a poverty word). An unlabelled horizontal table (Lawrence County 141344's income row has no label) is never read, so a mismatch there would pass.
5. **T1 depends on text extraction.** It depends on the dollar heads staying side by side in the extracted text. Words between them, or an extra non-dollar column (for example a "Notes" column), would make it miss. It cannot fire falsely that way.
6. **T1 fires whichever column a sheet stores**, including the largest. Under the current schema (one percentage per band), a balance-split table can never be published. The audit's suggested repair ("first column shown only as a labelled minimum") needs a schema or display decision from the owner; this rule only holds.
7. **Holding 521338 hides a correct free-care field** (200%) until a person fixes the table. This matches the patient-share precedent, and dropping only would be worse (see outcome).
8. **T1g's grid branch counts cells in a whole band block.** It is safe on today's corpus, where only Henry Mayo has that layout. A differently shaped grid could pass or fail by luck of the count, so it stays optional. The owner's one-off ruling on 050624 decides whether to adopt it.

## revised

I applied the skeptic's verdicts exactly:
- **T1 is narrowed** with conditions A, B, C, D and F.
- **T1g stays optional** and is narrowed the same way: the narrowed header, and it counts only the first unbroken run of percentages.
- **T2 is dropped**, because the skeptic judged it unsafe.

Nothing else changed. Code: revised.py, written out in one place. It behaves exactly like the skeptic's checked skeptic/narrowed.py (t1_f, t1g_f, dollar_columns_f). I checked that equivalence in work/check_equiv.py on:
- all 50 edge wordings;
- all 1,322 stored tier fields across all 4,308 sheet versions, each with no document, the cited document, and the document only when the quote is found in it;
- 4,090 document windows.

There were 0 mismatches.

**T1 `tiers_split_by_balance(quote, tiers, document_text)`, revised.** Reject `eligibility.discount_tiers` only when both of these hold:

(1) A dollar header row sits right above the table's rows:
- **Two or more heads, side by side.** Only spaces may come between the heads.
- **(B) Each head is a range or an open bound.** A range "$a - $b" needs a < b. An open-low bound ("<", "under", "less than", "below", "up to") may only be the first head. An open-high bound (">", "over", "above", "$a+", "and over", "or more") may only be the last. A bare amount is never a head. Each head starts at or above where the one before it ends; equal counts.
- **(D) The first head starts at or below $1,000.**
- **(C, F) The header ends right before a row label, with no words between.** A row label is a band ("201% - 250%"), "N% or less/greater", "<N%" or "over N%". A bare percentage never counts. Each label form is matched on its own.
- **(A) Read the header only up to the first label whose row has a percentage cell.**
- **Look-back.** When the quote has no such header, read the 300 document characters just before the quote, but only when the quote itself starts with a row label.

(2) A stored tier's own row (row_cells) holds exactly one percentage per head, and they are not all the same.

Reason: BALANCE_COLUMNS_REASON = "the table gives each income band a different discount for each size of bill".

**T1g `tiers_split_by_balance_grid`, revised (OPTIONAL).** It uses the same header. It rejects when the first unbroken run of percentages after a stored band's label holds a whole number (two or more) of rows, each with one percentage per head, not all the same. Same reason.

**Outcome (unchanged).** Reject the field and hold the sheet: add BALANCE_COLUMNS_REASON to verify.HOLDING_REASONS (L1418). I re-ran work/consequence.py:
- If 521338 drops only its tiers, it publishes as "free care to 200%".
- A family of 4 at $90,000 then goes from "discount 60" to "not_eligible".
- 050624 behaves the same way (75 → not_eligible).

Holding is therefore right for both.

**Code path (unchanged).** In src/waive/atlas/verify.py verify_sheet, add a new last elif in the tiers chain, after the tiers_split_by_service branch (L2114-2115):

```python
elif path == "eligibility.discount_tiers" and tiers_split_by_balance(cited.quote or "", cited.value, text)
```

If the owner adopts T1g, add `or tiers_split_by_balance_grid(...)`. pipeline._holding_reasons then holds the sheet, both on a build (pipeline.py L1198) and in withdraw_rejected (L1927).

**T2 is dropped, and Madison Valley 271329 goes to the owner as a manual call.** A merged cell (one 25% spanning the last two income columns) has text identical to 271329's error, so no mechanical narrowing separates the two. A scan of all 4,587 documents finds the only distinguishing evidence, a worked example, in Madison Valley's own document alone.

The owner's options:
- **Re-cite** the packet fap-3a2aa9c4bdd7e054 with the auditors' reading: >100-115:90, >115-125:80, >125-135:70, no discount at 135-138 ("MCAID EXP."), >138-150:60, >150-175:50, >175-185:40, >185-200:30, >200-250:20.
- **Hold it by hand.**
- **Adopt a rule after all.** If the owner prefers a rule and accepts that a merged-cell table would be held, the narrowest is T2 + E + H + dup (skeptic/narrowed_t2.py, t2_dup.py).

### reach (scan_revised.py → hits_revised.json)

Latest sheets: 1,964 (879 published, 1,085 held), with 443 documented tier fields.

| rule | hits total | on published | sheets |
|---|---|---|---|
| T1 (revised) | 1 | 1 | 521338 WI (flagged) |
| T1g (revised, optional) | 1 | 1 | 050624 CA (the owner's one-off from audit 1) |
| T2 | dropped | | 271329 MT (flagged) goes to the owner |

- **No change to T1 or T1g hits.** Compared with the diagnosis, no hit was removed or added on a latest sheet; the only change is that T2's 271329 is gone. No earlier tiers reason rejects either hit (`already_rejected_by` is null), so each is a new rejection and the hold is not pre-empted.
- **Every stored version** (4,308 versions, 1,322 tier fields) adds two more hits:
  - 050624 v1 and v2;
  - Cameron 260057 v1 draft. It stored the first column of "Account Balance <$1,000 … >$50,000" (60/50/40/30). This is a true positive. The latest version (v2, held) has no tiers.
- **Latent reach over all 4,587 documents** is unchanged: Prairie Ridge, Cameron, Tomah and Henry Mayo (T1g). All four are real bill-size tables.

**Flagged sheets:**
- **521338 is caught, for the auditors' reason.** Its four heads tile from $1 to $10,000+. The 201-250% row holds 70/85/95/100. It is caught whichever column is stored (tested for the three columns the schema can hold).
- **271329 is not caught**, because T2 was dropped. It goes to the owner, as above.

### tests (tests_revised.py, 89 pass; tests.py's 32 still pass on candidate.py)

- **Kept from tests.py:** every T1 and T1g test, and every T1 negative (MedStar, Mercy, the Minnesota patient-share table, Lawrence County, prose, family-size header).
- **Removed:** the T2 tests. In their place:
  - a check that revised.py has no T2;
  - a check that 271329's stored quote, and the auditors' reading of it, pass untouched.
- **Added as negatives:** every false positive the skeptic found:
  - T1: E1, E2, E3, E4, E5, E9, E11, E15, E17, N1, N3, R3b and R5. R5 is pre-empted by the patient-share reason anyway.
  - T1g: G1 and G2.
  - The T2 wordings H1, H9, H10, H15, H16, H17, H18 and H19, which nothing in the revised set rejects.
  - The skeptic's other correct wordings, which neither version rejects: E6, E7, E8, E12, E13, E14, N2, N4, N6 and R1.
- **Added as positives:**
  - E16, E18, N7, R4 and R6 (one column of a bill-size table);
  - Cameron's v1 draft quote with its document.
- **Pinned as they are:**
  - accepted misses: E10 (an asset grid from $10,000), N5 (cumulative "up to" heads), N8 (a rows-only quote below a non-header row), and 521338's v1 joined-rows draft;
  - the contrived over-reach R2 and R3, which still fire;
  - the residual shape from risk 1, both with a heading between (kept) and without one (fires).
- **One test per narrowing condition** (A, B, C, D, F), including 15 heads_tile cases.

### risks after the narrowing

1. **Contrived over-reach still fires.** R2 and R3 still fire, as the skeptic accepted. I probed one more shape (work/probe_revised.py): an income table written as $0-based ranges ("8 $0 - $54,150 $54,151 - $108,300"), followed directly by a two-column scale with no heading or column heads between them, fires in the quote or through the look-back. With the scale's own heading or column heads between them, it does not fire (tested). No stored document has this layout: the latent scan finds only the four real tables. I added no condition for it, because the task was to apply exactly the skeptic's narrowings.
2. **An asset grid that starts at or below $1,000** (for example "$0 - $5,000 | $5,001 - $10,000 | over $10,000") is still caught. Storing one column of it is still wrong, but the reason says "size of bill". None is stored.
3. **Accepted misses:**
   - cumulative "up to $1,000 | up to $5,000" heads;
   - asset grids from above $1,000;
   - a quote of rows alone that starts below a non-header row (521338's v1 draft is one, superseded by v2);
   - heads separated by words or an extra non-dollar column. T1 cannot fire falsely that way.
4. **Order in the elif chain (unchanged).** Because T1 is the last tiers branch, an earlier non-holding reason would publish the sheet without its tiers instead of holding it. None does today.
5. **T1g is the owner's call.** Adopting it holds Henry Mayo 050624, which audit 1 and 7.17 left to the owner.

Files (all in this folder):
- revised.py
- tests_revised.py
- scan_revised.py
- hits_revised.json
- work/check_equiv.py
- work/classify_edges.py
- work/probe_revised.py
- work/cameron_v1.py

The repository is untouched (git status clean). No network or paid calls were made.
