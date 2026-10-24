# free-care-source (task 7.20.1): free-care limit read from the wrong source

Field: `eligibility.free_care_max_fpl`. Three flags from audit 2, three separate rules:

- **A**: 190060, a Ryan White HIV schedule.
- **B**: 301309, one cutoff for free and discounted care.
- **C**: 180004, a web FAQ that the policy contradicts.

Each rule rejects the field and never writes a value. All three flagged sheets are caught. Reach over all 1,964 stored sheets (879 published, 1,085 held): **5 hits, all on published sheets, all true positives**:

| Rule | Hits | Sheets |
|---|---|---|
| A | 1 | 190060 |
| B | 1 | 301309 |
| C | 3 | 180004, plus its two sister hospitals 180038 and 180070, which the audit did not sample |

Each of the five sheets goes from published to held.

Code is in `candidate.py` and the tests (34, all passing) in `tests.py`. The scan output is `hits.json`, with a review verdict per hit and the variants that were removed. The scripts are in `scripts/`. Line numbers below are for `src/waive/atlas/verify.py`, `publish.py` and `pipeline.py` at ed32928.

## Why the fields passed

The three quotes take the same path through `verify_sheet` (L2009):

1. **The early checks pass.**
   - `value_in_quote` (L2034) is true.
   - `income_limit_problem` (L2053, L1285) finds no other state's heading, no postal code and no other benchmark.
   - `_free_limit_stated` (L2057, L1913 → `states_income_limit` L1708) is true: "At or Below 200% of FPL", "at or below 400% of the … Federal Poverty Guidelines", "up to 300% of the federal poverty level".
2. **No later free-care branch fires.** Each one reads either the quote alone or the field's own document:
   - `free_limit_split_by_service` (L2061);
   - `free_limit_tops_later_band` (L2065);
   - `free_limit_not_free` (L2069);
   - `names_other_states_program` (L2071, New Jersey Charity Care only);
   - `free_band_charges_patient` (L2075);
   - `full_help_band_above` (L2079);
   - `quotes_assistance_ceiling` (L2081).
3. **No sheet-level check holds them.** `publish.sheet_inconsistencies` (L193) has nothing to compare: none of the three sheets has a discount table, and 400 is not above `FREE_CARE_REVIEW_FPL` (L149, strictly > 400).

Per sheet:

- **190060, Lake Charles Memorial.** The quote is the first row of the table in Attachment G ("Ryan White CARE Act Eligibility … annual cap on charges for applicable HIV patients"), which covers LCMH's outpatient HIV clinics only.
  - Nothing in verify.py reads where a quote sits in its document. The only "other program" test is `names_other_states_program`, which covers NJ Charity Care.
  - `free_band_charges_patient` does not fire: "no fees from patient required" is no fee.
  - `full_help_band_above` looks only for a full-help band that starts just above 200, and there is none.
  - History:
    - Versions 1 and 2 quoted the general rule, "does not exceed 201% … full coverage … subject to a minimal fee based on a sliding scale". `free_band_charges_patient` rejects that sentence correctly (L1496 names 190060).
    - The rebuild then picked the Ryan White row, which passed every check.
  - The policy's general tier table gives $0.00 only to "Tier 1 138% or below".
- **301309, Monadnock.** The stored quote is only the bullet "Have gross household income including some assets at or below 400% … (see chart)". It has no free-care words at all, and nothing requires a free-care quote to have them.
  - The words that make 400 a ceiling are in the lead-in just before the bullet: "The Financial Assistance (FA) provides free or discounted care for those who … and:".
  - `quotes_assistance_ceiling` (L514, `_CEILING_WORDING` L489) reads the quote alone, so it never sees the lead-in.
  - `document_conflicts` finds no free-care limit in any of the three documents. Appendix D, which holds the level 1 (100%) and level 2 (55%) cutoffs, is not stored.
- **180004, Owensboro Health Muhlenberg.** The quote comes from the system's FAQ page (`web-378082c0ab26ee03`): "up to 300% … eligible for 100% financial assistance". Policy 100-317, effective 1/6/26 (`fap-738db57f691c27d1`), says "at or below 400% of the Federal Poverty Guidelines are eligible for 100% assistance".
  - `publish.document_conflicts` (L255) is the existing check for two of the hospital's documents disagreeing. It reads free-care sentences through `free_care_limits_stated` (L1736), which uses `_FREE_SENTENCE` (L1150) and `_FREE_IN_PLAIN_WORDS` (L1727).
  - Those patterns know "100% financial assistance" but not a bare "100% assistance". So the policy "names no limit" and nothing conflicts.
  - Even had it matched, `document_conflicts` runs only at build (pipeline L1643) and in `confirm_domain` (L2091). It does not run in `recheck_sheets` (L1824) or `withdraw_rejected` (L1865).
  - History: the Eve import (version 1) had published 400 from the policy. The rebuild (versions 2 and 3) chose the FAQ.

## The rules

All matching runs on `normalize()`d text.

### A. `from_ryan_white_schedule(quote, document_text)`

**Reason:** `OTHER_PROGRAM_SCHEDULE_REASON = "quote is from the policy's Ryan White HIV schedule, not its financial assistance rules"`.

The rule fires when every place the document holds the quote meets all three conditions (the quote's first span, 80 characters, is used to find it):

1. **The quote sits under a part heading.** The last part heading before the quote, within 6,000 characters, is a labelled part: "attachment", "appendix", "exhibit" or "addendum", followed by one letter, a number up to 99, or a roman numeral.
   - The label must head the part, not point at it.
   - It is not a heading when "see", "in", "per", "under", "(", "found in" or similar comes before it.
   - It is not a heading when ".", ")", "," or ";" comes after it.
2. **The heading's title says "Ryan White".** The title is up to 80 characters on either side of the label. It never reaches past the label before, the label after, or the quote.
3. **The part's own text names "Ryan White" or "HIV"** between the heading and the quote.

- **Fields:** all of `INCOME_LIMIT_PATHS`. A Ryan White row is never the general policy's limit. The only hit today is a free-care field.
- **Placement:** a new `elif path in INCOME_LIMIT_PATHS and from_ryan_white_schedule(cited.quote or "", text)`, right after the `income_limit_problem` branch (L2053). Both are wrong-source tests.
- **Outcome:** reject the field, and add the reason to `HOLDING_BESIDE_A_TABLE_REASONS`.
  - When a discount table stays, it would publish with nothing below its first band, where the policy's real free band is.
  - On 190060 there is no table. Dropping the field leaves no income rule, so `decide_status` holds the sheet.

### B. `free_limit_under_both_kinds_lead_in(quote, document_text)`

**Reason:** `FREE_LIMIT_BOTH_KINDS_REASON = "the quote's lead-in gives this limit to free and discounted care alike, not to free care"`. Its meaning is the same as `CEILING_REASON`, but it tells the admin that the lead-in decided.

The rule fires only when all of these hold:

- **The quote names no free care itself.** None of these match the quote: `_FREE_SENTENCE`, `_FREE_WORDING`, `_FREE_MARKERS`, `_FREE_IN_PLAIN_WORDS`, `states_the_poverty_line`.
- **The lead-in names both kinds of help, at every place the document holds the quote.**
  - The lead-in is the 250 characters before the quote, cut at the end of the previous sentence (`(?<=[.;!?])\s`).
  - It must say "free or discounted|reduced|low-cost" or "full or partial".
- **No free care besides.** Once that phrase is removed, the lead-in names no free care (`_FREE_SENTENCE`, `_FREE_MARKERS`).
- **None after the quote either.** The 60 characters after the quote name no free care, so a table row's "100%" keeps it.

- **Field:** `free_care_max_fpl`.
- **Placement:** after `full_help_band_above` (L2079) and before `quotes_assistance_ceiling` (L2081), which it extends to the lead-in.
- **Outcome:** reject the field. It does not hold the sheet, the same as `CEILING_REASON`.
  - A table kept under a "free" limit of 400 would already be held by `sheet_inconsistencies` (free limit above the first band).
  - 301309 has no other income rule, so `decide_status` holds it.

### C. `policy_contradicts_web_limit(source_id, value, policy_texts)`

**Reason:** `WEB_LIMIT_CONTRADICTED_REASON = "the free-care limit is quoted from a web page; the hospital's policy states another"`.

The rule fires only when both hold:

- **The value comes from a web page.** The field's own source is of class "web". Source ids are `<class>-<sha16>` (the scout's, or Eve's through the import), and all 1,056 "web-" documents are HTML pages of the hospital's site.
- **The policies contradict it.** Among the sheet's other policy documents (class "fap", kind hospital_web, present, not set aside), at least one names free-care limits, and no policy that names limits names `value`.

The free-care sentences are read by `free_care_limits_stated_c`. It is `free_care_limits_stated` plus "100% assistance", with three exclusions:

- "up to (a) 100% assistance" does not count;
- a `_HEDGED_UP_TO_FULL` sentence does not count (owner decision B);
- a sentence that names co-pays, co-insurance, deductibles or out-of-pocket costs (`_COST_SHARING`) does not count.

- **Field:** `free_care_max_fpl`.
- **Placement:** in `verify_sheet`, after B. It gathers the policies from `sheet.sources` and `documents` minus `set_aside` (`policy_texts_for`).
  - It belongs in `verify_sheet`, not `document_conflicts`, because `recheck --withdraw` reaches published sheets through `verify_sheet` at no cost.
- **Outcome:** reject the field, and add the reason to `HOLDING_REASONS`, so the sheet is always held. Two of the hospital's own documents disagree, which is an admin's call, as `document_conflicts` already treats it.
  - The admin can restore 400 from the policy; the rule writes nothing.
- **Keep the widened reading local to this rule.** Putting "100% assistance" into the shared `free_care_limits_stated` would make `document_conflicts` hold 341324 at its next build (see below).

## Reach (final candidates, every stored sheet)

| rule | state | ccn | status | value | quote (excerpt) | verdict |
|---|---|---|---|---|---|---|
| A | LA | 190060 | published | 200 | "At or Below 200% of FPL Free Care (no fees from patient required)" | TP, flagged: Attachment G row; Tier 1 ≤138% is the only $0 band |
| B | NH | 301309 | published | 400 | "Have gross household income including some assets at or below 400% …" | TP, flagged: lead-in "free or discounted care"; levels 1 and 2 in an unstored Appendix D |
| C | KY | 180004 | published | 300 | "Incomes up to 300% of the federal poverty level are eligible for 100% financial assistance." | TP, flagged: policy 100-317 gives 100% to 400% |
| C | KY | 180038 | published | 300 | same FAQ | TP, not sampled: the same policy names Owensboro Health Regional Hospital |
| C | KY | 180070 | published | 300 | same FAQ | TP, not sampled: the same policy names Twin Lakes Medical Center |

Totals: 5 hits, all on published sheets.

Every hit field passes verification today. Once the new rejections join the current ones, all 5 sheets go from published to held (`decide_status`, scan in `scripts/scan.py`).

## False positives removed

### C, first draft: "100% assistance" read inside the symmetric `document_conflicts`

The draft had 4 hits. It also held **NC 341324 (The Outer Banks Hospital)**:

- The published 300 is quoted from ECU Health's 06/2026 policy ("Discount of 100% for individuals with incomes 0%-300% FPL"), which names Outer Banks Health Hospital.
- Only the hospital's older page says "Patients will qualify for 100% assistance … Income below 200%".
- So the value was right and the hold would have cost readers a correct sheet.

Fix: check only values quoted from a web page against the policy, never the reverse. The same narrowing then asked every policy that names a limit to disagree, so an older stored policy cannot hold a page that the current policy agrees with.

### A, loosened: any program word in the part title

The loosened version looked for NHSC, sliding fee, clinic, physician, Medicaid or behavioral health in the title. It had 41 income-field hits; all but 190060 are the hospital's own scale:

- **Bellin (520049):** "This appendix is for Bellin locations that are not participating in the NHSC program".
- **Aspirus (16 fields):** "Addendum 1: Financial Assistance Program Guidelines and Sliding Fee Schedule".
- **ThedaCare (521326, 521303, 521355, …):** the "heading" was an entry in a list of appendices, "Appendix B- National Health Service Corp (NHSC) Appendix C- 2026 AGB".

Fix: the rule names only Ryan White. The title may not reach past a neighbouring label, which handles appendix lists. The part's text must name Ryan White or HIV again.

### B, loosened: any `_CEILING_WORDING` in the lead-in

This version also counted "eligible for financial assistance". It had 28 hits:

- Mercy's presumptive clause (20 sheets);
- Nebraska 281363's "eligible for financial assistance under this policy: a. financially indigent … 150%";
- previous-sentence lead-ins in FL, MA, OH and VT.

Fix: name both kinds of help, cut at the previous sentence, and require no free care in the lead-in, the quote or the 60 characters after it.

Seven correct fields have a "free or discounted assistance … :" lead-in, and all are kept because their own quote names free care: FL 100289, OH 360077, 360091, PA 390070, SD 430027, 430097, MI 231337.

## Tests (`tests.py`, 34 passing)

Real quotes and excerpts from the stored documents, plus constructed wordings marked as such.

- **A rejects:**
  - the LCMH row, in Attachment G alone and in the policy around it;
  - a Ryan White tier row.
- **A keeps:**
  - the same policy's "Tier 1 138% or below $0.00";
  - Ryan White named in the body;
  - a "(see Attachment G)" cross-reference;
  - a list of appendices that mentions Ryan White;
  - the part after the Ryan White attachment;
  - Bellin's non-NHSC appendix;
  - a quote that is not in the document.
- **B rejects:** Monadnock, and a "full or partial … if you: o …" shape.
- **B keeps:**
  - Medina's and Sanford's quotes, which name free care themselves;
  - a lead-in that ends with a period;
  - "free or discounted care as follows: Free care: …";
  - a table row followed by "100%";
  - Nebraska's "eligible for financial assistance" lead-in;
  - a missing quote.
- **C:**
  - `free_care_limits_stated_c` reads Owensboro's "100% assistance" as {400}.
  - It rejects the Owensboro FAQ.
  - It keeps:
    - a value quoted from the policy (341324);
    - a policy that agrees;
    - "may be eligible for up to 100% assistance";
    - "100% assistance with co-pays and deductibles";
    - a policy with no free-care limit;
    - a policy naming the value among other limits;
    - no policy;
    - an older disagreeing policy beside a current agreeing one.
- **Stored sheets:**
  - 190060, 301309, 180004, 180038 and 180070 are hit;
  - 341324 is kept by all three rules;
  - the first C draft does hit 341324.

## Risks I still see

1. **A is a one-sheet rule.** Ryan White is named in 7 of the 4,587 stored documents, and heads a part over an income quote in only one of them.
   - It relies on the policy labelling its parts ("Attachment G").
   - It misses an unlabelled HIV section, and a Ryan White schedule titled only "HIV clinic sliding fee". The rule does not count HIV alone in a title, because nothing in the corpus shows it.
   - It could fire falsely only if an unlabelled general table followed a Ryan White attachment within 6,000 characters, and the text between them named HIV. That shape is not in the corpus.
   - Other programs' clinic-only schedules have no safe mechanical rule. NHSC and rural health clinic sliding fees sit next to the hospital's own scale ("not participating in the NHSC"), so they are a manual call for the owner. ThedaCare 521326's asset test (another group) is the same kind of problem.
2. **B depends on the lead-in surviving text extraction**, in reading order, within 250 characters and the same sentence.
   - A flattened two-column layout can separate the two, which means a miss, not a false rejection.
   - The 301309 sheet then has no income rule and is held. Its true free band (the level 1 cutoff) is in an unstored Appendix D, so the right answer needs the document, not a rule.
3. **C depends on the document classes in the source ids** ("web" vs "fap" from the id prefix).
   - The "web-" ids come from Eve's drafts through `eve_import.import_to_db`. This repo's scout writes only fap, application, summary and billing (`scout.CLASS_ORDER`).
   - So a hospital scouted here never has a "web" source, and C cannot fire on it. Its FAQ-like pages arrive as "billing" or "summary", which item 5 shows is not safe to include.
   - `refresh.doc_class_of` maps "web" to "fap". When 7.20.2 ports this, it should read the prefix itself and never call `doc_class_of`.
4. **C inherits how loosely `free_care_limits_stated` reads.** It takes every poverty-tied percentage in any free-care sentence, so a policy whose only free sentence ties full help to a different percentage would hold a correct web value.
   - Example: Medicaid-eligible patients "at or below 138% … 100% charity", where the free limit itself is written in words.
   - That is a hold for an admin, not a lost value, and it does not occur today.
5. **Rejected and not narrowed:**
   - **C on values quoted from summaries, applications or billing pages.** It would add 12 hits, and 40 more if run policy against policy. Most are already held, and several are correct readings next to another free sentence. Not safe.
   - **Holding any 400% free limit with no table** (`FREE_CARE_REVIEW_FPL` ≥ 400). It would hold 22 published sheets, most of them real free care to 400%.
6. **The remedy for every hit is manual.**
   - The rules reject and hold; the right values (138 for 190060, the policy's 400 for the Owensboro three, unknown for 301309) are the admin's to restore.
   - On 180004 the policy body says 400%, but its plain-language summary says 450% for uninsured patients. The policy's own conflict is also the admin's call.

## Scripts (read-only)

All in `scripts/`:

- `common.py`: loaders over the atlas copy; all hospital sources, as `repo.sources_for` returns them.
- `scan.py`: final scan; writes `hits.json`.
- `scan_c.py`, `near_b.py`, `near_c.py`, `probe_a.py`: variants and near misses.
- `trace.py`: why each flagged field passed.
- `survey_a.py`, `survey_b.py`: first surveys.
- `show.py`, `ctx.py`, `doc.py`: readers.

## revised

The skeptic re-read all five hits against the full documents and confirmed all of them as true positives. It still asked to **narrow** all three rules, because each diagnosis version wrongly rejected most of the correct constructed wordings it was given (A 12 of 15, B 13 of 20, C 11 of 18). C also had one real-document false positive:

- **Cape Fear Valley, NC (340028, 340071, 340188, 341315).** A rebuild quoting the web page's correct 200 would have been held.

I applied each narrowing exactly as asked; there are no other changes. The code is in `revised.py` and is self-contained. Each rule still only rejects a field (and C, or A beside a table, holds the sheet); none writes a value.

### What changed

- **A. `from_ryan_white_schedule(quote, document_text)`.** The diagnosis's three conditions stay, and one is added.
  - New condition: at every place the document holds the quote, the 200 normalized characters after the quote's first span must hold at least two income caps matching `\b\d{1,2} ?(?:%|percent) of (?:[\w']+ ){0,3}income\b`.
  - These are the Ryan White statutory annual-cap tiers (5%, 7% or 10% of annual gross income). Lake Charles Memorial's rows read "… 7% of annual gross income … 10% of annual gross income".
  - A hospital's own sliding scale has no such tiers. Neither does a state law's single cap ("25% of family income", Illinois) or a lone "annual cap" line.
- **B. `free_limit_under_both_kinds_lead_in(quote, value, document_text, hospital_texts)`.** The diagnosis's B stays as `_under_both_kinds_lead_in`, and two conditions are added. They are checked over the field's own document plus `hospital_texts`, which is verify_sheet's `documents`: every hospital source, as recheck and withdraw pass them.
  - **(ii)** At least one document names a partial band (`_PARTIAL_BAND`): "N% discount|reduction|assistance|write-off|charity|adjustment" with N from 1 to 99, "discount of N%", "partial discount|assistance|…", or "sliding fee|scale". Monadnock's policy (fap-13c0ffea8e12971e) has "level 2 (55% discount)".
  - **(iii)** No document names an income band above the value (`band_tops`). That covers every poverty-tied percentage (`_tied_percents(_poverty_text(...))`), every range top (`(?<![\d.$])(\d{2,3})(?:\.\d+)? ?% ?(?:-|–|to|and) ?(\d{2,3})(?:\.\d+)? ?%`), and "between X% and Y%".
  - B claims the value is the ceiling for any help, so a band above it disproves the claim. With no partial band anywhere, the cutoff is simply the free limit.
- **C. `policy_contradicts_web_limit(source_id, value, policy_texts, web_text)`.** The diagnosis's conditions stay: the value is quoted from a web page, and every policy that names a limit disagrees with it. Two conditions are added, with no word lists.
  - **(1)** `free_care_limits_stated_c` also splits sentences after a period that closes a bracket: `(?<=[.;])\)?\s+` in place of `(?<=[.;])\s+` (`_SENTENCES_C`; the shared `_SENTENCES` is unchanged). Cape Fear's "(… 100% assistance …) Discount … between 201% and 400%" then names no free limit.
  - **(2)** The web page's own text (the field's document) must name at least one of the policies' limits, either among its poverty-tied percentages or in `assistance_limits_stated` (`page_limits`). Owensboro's FAQ says "A minimum of 80% assistance is available for incomes up to 400%", and policy 100-317 gives 100% assistance to 400%. The two documents describe one scale and disagree only on where full help stops.

The outcomes and placement are those of the diagnosis:

- **A:** reject. `OTHER_PROGRAM_SCHEDULE_REASON` joins `HOLDING_BESIDE_A_TABLE_REASONS`.
- **B:** reject without a hold.
- **C:** reject. `WEB_LIMIT_CONTRADICTED_REASON` joins `HOLDING_REASONS`.

**Port simulation.** `revised.verify_sheet_revised` is the repo's `verify.verify_sheet`, taken from its source at run time with three new elifs inserted (the repository itself is not changed):

- A goes right after the `income_limit_problem` branch.
- B and C go after `full_help_band_above` and before `quotes_assistance_ceiling`.

The branches call `free_limit_under_both_kinds_lead_in(cited.quote, cited.value, text, documents.values())` and `policy_contradicts_web_limit(cited.source_id, cited.value, policy_texts_for(sheet, documents, cited.source_id, set_aside), text)`. `revised.holds_the_sheet` is `pipeline._holds_the_sheet` with the two new holds.

### Reach (`hits_revised.json`, `scripts_revised/scan_revised.py`)

Every stored sheet (1,964: 879 published, 1,085 held) went through both the current `verify_sheet` and `verify_sheet_revised`, over all of the hospital's sources. Each sheet's status was then judged as `withdraw_rejected` would: drop the rejected fields, hold on the holding reasons, then `decide_status`.

The population was 1,876 documented income fields and 1,410 free-care fields, 81 of them quoted from web pages.

| Rule | Hits | Published | Sheets | Status today → revised |
|---|---|---|---|---|
| A | 1 | 1 | 190060 | published → held |
| B | 1 | 1 | 301309 | published → held |
| C | 3 | 3 | 180004, 180038, 180070 | published → held |

- **5 hits, all on published sheets.** They are the same five as the diagnosis, and calling the diagnosis's rules directly gives the identical set. All three flagged sheets are still caught, each for the auditors' reason.
- Every hit field is accepted today.
- No other field's reason changes anywhere in the corpus, and no other sheet's status changes.
- The scan judges status without owner rulings or set-aside documents, as the diagnosis's scan did.

**Margins on the real hits (`scripts_revised/margins.py`):**

- **A, 190060:** exactly two caps within 200 characters ("7% of annual gross income", "10% of annual gross income"). That is the minimum (see risks).
- **B, 301309:** the partial band is "55% discount" in the policy fap-13c0ffea8e12971e. The highest band top in any of the hospital's three documents is 400, which equals the value and is not above it.
- **C, 180004, 180038 and 180070:** the policies name {400}, the page names {300, 400}.

### Negative checks

- **Cape Fear Valley, the skeptic's false positive.** For all four sheets (340028, 340071, 340188, 341315), I built a rebuild whose free-care field quotes the page's "Charity (indigent) - household income that is equal to or less than 200% …" (web-d2c67f8bfff0fbae).
  - The current verifier accepts it.
  - The diagnosis's C held it: it read the policy as {400}.
  - The revised C reads the policy as {} and keeps it.
  - Today these sheets have no free-care field, so this is a simulated rebuild, not a stored hit.
- **341324, The Outer Banks Hospital** (the first draft's false positive) is still kept.

### Edge wordings (the skeptic's 61, `edge_cases.py`, `scripts_revised/edges_revised.json`)

Every wording was run through the current `verify_sheet` and `verify_sheet_revised`. A wrongly rejected field is one the current verifier accepts and the revised one rejects.

| Rule | Correct wordings | Diagnosis wrongly rejects | Revised wrongly rejects | Constructed true positives caught |
|---|---|---|---|---|
| A | 15 | 12 | 0 | 1 of 3 (A18) |
| B | 20 | 13 | 0 | 1 of 3 (B18) |
| C | 18 | 11 | 1 (C20) | 1 of 2 (C16, the real Owensboro texts) |

These are the skeptic's figures, reproduced.

- **Accepted misses.** Each is a constructed true positive that lacks the documents' own supporting text:
  - A13 and A14: no tiered caps after the row;
  - B17 and B21: no partial band anywhere;
  - C15: the page names no band at the policy's limit.
- **Residual: C20.** The policy's only sentence that is read is a county-resident "100% assistance" at 400, which equals the page's own discount ceiling. The policy's general free sentence ("owe nothing") is not read. The result is a hold for the admin, never a written value, and the shape is not in the corpus. The skeptic tried a stricter version (accusing sentences in a strict form, plus an exclusion word list) and it did no better, so the two-condition version stands.

### Tests (`tests_revised.py`: 164 passed, 2 xfailed)

- **Carried over from `tests.py`** with the revised signatures: every keep case still keeps.
  - LCMH's free row is still rejected, from Attachment G and from the policy around it.
  - Monadnock is rejected when its policy's "level 2 (55% discount)" is among the hospital texts.
  - The Owensboro FAQ is rejected against policy 100-317 (verbatim FAQ excerpt with the 80% sentence).
- **New tests for the narrowings**, each set against the diagnosis rule where that shows the change:
  - **A:** needs two caps after the row; the schedule's last rows (7%, 10%) are accepted misses.
  - **B:** needs a partial band somewhere; is kept when another document names a band above the value (a "between" phrase, a range, a poverty-tied 450%).
  - **C:** splits after ".)"; needs the page to name the policy's limit.
- **Skeptic's false positive, as negative tests:**
  - the verbatim Cape Fear policy and page excerpts: the diagnosis's C reads the policy as {400} and fires, the revised C does not;
  - the four stored Cape Fear sheets rebuilt with the page's 200: accepted today, held by the diagnosis's C, kept by `verify_sheet_revised`.
- **All 61 edge wordings, twice:**
  - through the rule functions, atlas-free (59 wordings; C1 and C16 need stored documents);
  - through the current and the revised verifier (atlas copy).
  - The keep cases must stay kept. C20 is marked `xfail(strict=True)`, so a change in it shows. The five accepted misses are asserted as misses.
- **Stored sheets:**
  - 190060, 301309, 180004, 180038 and 180070 are accepted today, rejected by `verify_sheet_revised` with their rule's reason, and judged held;
  - 341324 is kept.

The original `tests.py` still passes: 34 tests.

### Risks still open

1. **A sits exactly at its threshold on its one real hit.** 190060 has exactly two caps within 200 characters. A different text extraction that pushed the 10% row past 200 characters, or split it off, would turn the hit into a miss. A miss is never a false rejection. Any Ryan White row with fewer than two capped rows after it is a miss, including the schedule's own lower rows.
2. **B depends on the hospital's other documents.**
   - (ii) and (iii) read every document in verify_sheet's `documents`, set-aside ones included, as the skeptic specified.
   - A set-aside document that names a partial band could let B fire; one that names a higher band keeps the field.
   - When a hospital's documents gain or lose a stored file, B's verdict can change. That is a re-check, not a written value.
3. **C rests on two signals of wording.**
   - It needs the page to name the policy's limit, so a page that names only its own value is never held (C15, an accepted miss).
   - Its "every policy must disagree" guard depends on wording, as the skeptic noted: Owensboro's 2019 application ("generally qualify for free … 300%") reads as no limit.
   - The Owensboro policy's own plain-language summary says 450%. That conflict is still the admin's call.
4. **The diagnosis's other risks stand unchanged:**
   - "web-" ids come only from Eve's drafts;
   - `refresh.doc_class_of` maps "web" to "fap", so the port must read the prefix itself;
   - other programs' clinic-only schedules (NHSC, rural health clinic) have no safe mechanical rule and remain a manual call for the owner.
5. **Every remedy is manual.** The rules reject and hold. Restoring 138 for 190060, the policy's 400 for the Owensboro three, and Monadnock's unstored Appendix D level-1 cutoff is the admin's job.

### Files (read-only scripts)

- `revised.py`: the three revised rules, `verify_sheet_revised` and `holds_the_sheet`.
- `tests_revised.py`: the tests.
- `edge_cases.py`: the skeptic's 61 wordings, as data.
- `hits_revised.json`: the rescan, with hits, status changes, the diagnosis's direct hits for comparison, and the negative checks.
- `scripts_revised/`:
  - `harness.py`: case sheets and verdicts;
  - `collect_edges.py`;
  - `edges_revised.py` and `edges_revised.json`;
  - `scan_revised.py`;
  - `margins.py`;
  - `excerpts.py` and `look.py`: readers.

The repository was not touched (git status clean). There were no network or paid calls.
