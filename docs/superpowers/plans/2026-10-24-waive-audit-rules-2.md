# Waive audit rules 2 (task 7.20) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reject the field readings the second publication audit upheld, using five narrow rules and a list of upheld findings for the readings no safe rule can catch.

**Architecture:** Each rule is a pure function in `src/waive/atlas/verify.py`, called from one new `elif` in `verify_sheet`, as the 7.17 rules are. The upheld-findings list is a private data file read by the pipeline and passed to `verify_sheet`; it rejects one field on one sheet for as long as that exact quote stands.

**Tech Stack:** Python 3.12, uv, pytest, ruff; SQLite atlas on this Mac.

**Spec:** `docs/reports/publication-audit-2-2026-10-24.md` (the audit). The diagnosis behind every rule, with candidate code, tests and both skeptics' findings, is in `docs/superpowers/plans/2026-10-24-waive-audit-rules-2/` (one folder per pattern; code as `*.py.txt`). Hit lists stay in the private scratch copy, not in this repository.

## Global Constraints

- A rule only rejects a field or holds a sheet. It never writes a value.
- Every rule must catch its flagged sheet for the auditors' reason. A dry check over every stored sheet (`scripts/audit_rules_check.py --db var/waive.db --all --compare-to main`) must show only the hits the diagnosis lists. Any other line stops the task.
- Owner rulings in `data/atlas-eve/_decisions.json` win, as in 7.17 (`_keep_owner_ruled_ceiling`, `owner_ruling_conflict` items).
- No paid calls. Rebuilds use `--reuse-sources`; most fixes land with `waive atlas recheck --withdraw`.
- Lesson of 7.17.10 (`docs/PROGRESS.md`): a heuristic broad enough to catch a few sheets usually rejects correct fields elsewhere. Where a narrowing below is not reproduced exactly, or a new edge wording breaks, drop the rule and add its sheets to the upheld-findings list (Task 5) instead.
- Atlas data never enters the public repository (`scripts/publish_public.sh`). `data/atlas-audit/` is private by being under `data/`.

## Review Focus

- A quote joined from spans (`" || "`): each rule splits it and judges every span (asset A, insured AGB).
- Bulleted or newline lists flattened by `normalize()` (insured AGB H1; asset B list marks B1–B3).
- A sheet whose quote came through hyphen/space squashing in `quote_found`: positions from `text.find` fail. The rule must then not fire (asset A/B, web limit).
- Owner-ruled sheets (040076, Russell 171350, Baptist 180104/180130): the new rules must not override a ruling. The dry check lists `kept as the owner ruled` lines; the count must not drop.
- The 9 scouted states' stale copies on this Mac: a hit there is reported, but the VM is master for them and nothing is pushed.

---

### Task 1: Insured patients covered, quoted from the AGB price cap in other words

**Files:** Modify `src/waive/atlas/verify.py` (`insured_field_problem`, beside `quotes_only_the_agb_cap`). Test `tests/unit/test_verify.py`.

**Interfaces:**
- Produces: `agb_cap_clause_problem(quote: str, value: bool) -> str | None`, which returns `PRICE_CAP_REASON` when `value` is True and insured patients are named only inside a price-cap clause ("the amount we generally bill patients having insurance coverage", "than insured individuals"). `insured_field_problem` calls it after its existing checks.
- Reference: `insured-agb/revised.py.txt` (`agb_cap_clause_problem`, `_comparison_spans`, `_insured_only_in_agb_cap_clause`), hardened by `insured-agb/harden.py.txt`. H1: step aside when the raw quote has a newline, or when the normalized quote has `[•●▪◦■➢·]`, `:\s+\S`, `\s-\s` or `,\s*so\b`. H2: keep the field when the rest of the quote matches `\bout[\s\-‐]+of[\s\-‐]+pocket\b|\bco[\s‐]pay\w*|\bco‐insurance\b`.

- [ ] **Step 1: Failing tests.** `test_insured_covered_from_the_agb_cap_in_other_words_is_rejected` with 180004's quote ("If OH determines that you are eligible for financial assistance, you will not be personally responsible for paying more than the amount we generally bill patients having insurance coverage for the same care.") gives `PRICE_CAP_REASON`. Port `tests_revised.py.txt`'s CAUGHT and KEPT cases, plus the second skeptic's S1–S4 and S6–S8 as kept. Value False never fires.
- [ ] **Step 2: Run** `uv run pytest tests/unit/test_verify.py -k agb_cap -q`; it fails.
- [ ] **Step 3: Implement** `agb_cap_clause_problem` with H1 and H2, and call it from `insured_field_problem`.
- [ ] **Step 4: Gate**, then the dry check: exactly one new line, `KY 180004 eligibility.insured_patients_covered`.
- [ ] **Step 5: Commit** `fix(verify): insured patients named only in the AGB price cap, in other words`.

### Task 2: A free-care limit from a web page that the hospital's own policy contradicts

**Files:** Modify `src/waive/atlas/verify.py` (a new branch for `eligibility.free_care_max_fpl` after `full_help_band_above`, and `HOLDING_REASONS`). Test `tests/unit/test_verify.py`.

**Interfaces:**
- Produces: `WEB_LIMIT_CONTRADICTED_REASON` (in `HOLDING_REASONS`, so the sheet is held for an admin with both documents in view) and `policy_contradicts_web_limit(value: Decimal, source_id: str, documents: Mapping[str, str]) -> bool`. It is true only when the cited source is an Eve web page (`web-` id), the sheet's other documents include a policy, and that policy's own free-care limits (`free_care_limits_stated_c`) are stated and exclude `value`.
- Reference: `web-limit/revised.py.txt` (`free_care_limits_stated_c`, `page_limits`, `policy_contradicts_web_limit`, `policy_texts_for`), rule C in `web-limit/rule.md` and `web-limit/skeptic2.md` ("safe"). Rules A (Ryan White) and B (two-level) are **not** ported: both skeptics judged them unsafe, and their sheets go to Task 5.

- [ ] **Step 1: Failing tests** from `tests_revised.py.txt` (rule C cases): 180004, whose web page says 300 while FAP 100-317 gives 100% assistance to 400, is held. A page agreeing with the policy is kept, and a non-`web-` source never fires.
- [ ] **Step 2–3:** run (fails), then implement.
- [ ] **Step 4: Gate**, then the dry check: the 3 sheets the diagnosis lists (180004 among them), and no other.
- [ ] **Step 5: Commit** `fix(verify): a web page's free-care limit that the hospital's own policy contradicts holds the sheet`.

### Task 3: Asset test read from a clinic-only waiver, or against the policy's own income-band exemption

**Files:** Modify `src/waive/atlas/verify.py` (a new branch right after the existing `eligibility.asset_test` branch, helpers beside `quote_supports_asset_test`). Test `tests/unit/test_verify.py`.

**Interfaces:**
- Produces: `ASSET_CLINIC_WAIVER_REASON`, `ASSET_INCOME_BAND_REASON`, and `asset_test_problem(quote: str, value: bool, document_text: str, state: str | None = None) -> str | None`. Clause A (value False) means the quote is the NHSC/MSLRP clinics' sliding-fee waiver. Clause B (value True) means the cited document leaves assets out for an income band.
- Reference: `asset-test/revised.py.txt` with the second skeptic's narrowing `asset-test/narrow_s2.py.txt`:
  - A1: split into spans, then sentences. One sentence must be an NHSC waiver, and every other sentence must name no asset, resources, savings, net-worth, means-test, income or eligibility word.
  - A2: the waiver sentence matches `_ASSET_NEGATED`, has the program object after the negation with no `,;:` between them, and names no hospital or medical center.
  - B1: only `o`, `4`/`4.`, `a.`, `•` and `▪` are list marks.
  - B2: scope and Medicaid words are checked on the full lead.
  - B3: skip when the text before the last list mark ends with `:`.
  - B4: "proof of assets" counts only as "proof of assets does (do) not apply".
  - The heading guard `asset-test/heading_guard.py.txt` skips when the previous sentence names an exhibit, addendum, appendix or attachment, or says "applies to". Never add "only".
- Outcome: reject the field. Asset test is not an income rule, so the sheet is not held.

- [ ] **Step 1: Failing tests:** `tests_revised.py.txt` (112 cases + 1 xfail) and the second skeptic's N01–N10 and V02a/V02b, with the outcomes `skeptic2.md` gives.
- [ ] **Step 2–3:** run (fails), then implement.
- [ ] **Step 4: Gate**, then the dry check: clause A on the 9 hits (ThedaCare ×7, Adena Pike 361334, SIH Herrin 140011); clause B on the 5 (500077, 521344, 390173, 340039 and 500002); nothing else.
- [ ] **Step 5: Commit** `fix(verify): asset tests from clinic-only waivers or against an income-band exemption`.

### Task 4: A discount that depends on the size of the bill

**Files:** Modify `src/waive/atlas/verify.py` (beside `tiers_split_by_service`, and `HOLDING_REASONS`). Test `tests/unit/test_verify.py`.

**Interfaces:**
- Produces: `BALANCE_COLUMNS_REASON` ("the table gives each income band a different discount for each size of bill", in `HOLDING_REASONS`: holding hides 521338's correct free care until a person fixes the table, which is the patient-share precedent) and `tiers_split_by_balance(quote: str, tiers: list[DiscountTier], document_text: str | None = None) -> bool`.
- Reference: `table-structure/revised.py.txt` with the second skeptic's `narrowed2.py.txt`:
  - D2: when the first head is a range, its top is at or below $10,000.
  - G: the row label right after the header has percentages of its own before the next label.
  - H: the stored percentage is one of its own row's cells.
- `tiers_split_by_balance_grid` (T1g, Henry Mayo 050624) and the misaligned-rows rule (T2, 271329) are **not** ported. 050624 stays the owner's call from 7.17; 271329 goes to Task 5.

- [ ] **Step 1: Failing tests:** `tests_on_narrowed2.py.txt` (87 cases unchanged; the 2 that the narrowing flips are kept) and the skeptic's X1, X3, X4, X5 and X8 as kept.
- [ ] **Step 2–3:** run (fails), then implement.
- [ ] **Step 4: Gate**, then the dry check: 521338 (and 260057 if its latest version still carries the table), nothing else.
- [ ] **Step 5: Commit** `fix(verify): discount tables by bill size hold the sheet`.

### Task 5: Upheld audit findings, for readings no safe rule catches

Rulings of 2026-10-24 (7.20.3), replacing this task's first draft:
- Findings are stored in the database as resolved `audit_finding` review items, the way owner rulings are (`eve_import.record_owner_rulings` and `stored_ruling`), because the server's container image carries no `data/` folder. `data/atlas-audit/_findings.json` stays the private source of truth.
- The 18 uninsured-only bands are **not** listed. Dropping such a band hides a discount from uninsured readers, Waive's main audience; showing it misleads only insured readers in that band. Fixing them takes a population label on discount bands, a schema change for a later task. The 7 "same wording, not caught" sheets wait for that task as well.
- A finding says whether it holds the sheet (`hold`), instead of relying on the reason's membership in `HOLDING_REASONS`.

**Files:**
- Create `src/waive/atlas/findings.py` and `scripts/write_audit_findings.py` (one-off; writes the data file from the stored quotes).
- Create the data file `data/atlas-audit/_findings.json` (private: the publish script strips `data/`).
- Modify:
  - `src/waive/config.py`: `audit_findings: Path = Path("data/atlas-audit/_findings.json")`.
  - `src/waive/atlas/verify.py`: an `upheld` parameter on `verify_sheet`, and the two reasons.
  - `src/waive/atlas/pipeline.py`: pass `upheld=stored_findings(session, ccn)` wherever `verify_sheet` judges a stored hospital's sheet (build, `withdraw_rejected`, `confirm_domain`, recheck).
  - `src/waive/cli.py`: `waive atlas record-findings`.
- Tests: `tests/unit/test_findings.py`, `tests/unit/test_verify.py`, `tests/unit/test_pipeline.py`, `tests/unit/test_cli*.py`.

**Interfaces:**
- `Finding`: a frozen dataclass with fields
  - `quote_sha256: str`;
  - `reason: str` (the finding's own words);
  - `hold: bool`;
  - `audit: str`;
  - `upheld_by: str`.
- `quote_key(quote: str) -> str` is the SHA-256 hex of `normalize(quote)`.
- `load_findings(path: Path) -> dict[str, dict[str, Finding]]`, keyed by CCN, then field path. A missing file gives `{}`, and a malformed entry is skipped with a logged warning.
- `record_findings(session, findings: Mapping[str, Mapping[str, Finding]]) -> int`: one resolved `audit_finding` item per (ccn, field, quote_sha256). It is idempotent, so a rerun records nothing, and it returns how many it recorded.
- `stored_findings(session, ccn: str) -> dict[str, Finding]`: the newest finding per field.
- `verify.py`:
  - `AUDIT_FINDING_REASON = "an audit upheld that this reading is wrong"` and `AUDIT_FINDING_HOLD_REASON = "an audit upheld that this reading is wrong; a person must fix it"`. The hold reason is in `HOLDING_REASONS`.
  - `verify_sheet(..., upheld: Mapping[str, Finding] | None = None)`: right after the set-aside check, a field whose path is in `upheld` and whose `quote_key` matches is rejected. It gets the hold reason when `finding.hold` is true, the plain reason otherwise. The finding's own `reason` must reach the admin, in the rejection text or in the verification item, within `cli.NOTES_CHARS`.
  - A rebuild that quotes something else is judged afresh: the hash no longer matches.
- `waive atlas record-findings [--file PATH]` records the file's entries and prints the count.
- File entries: `{"ccn", "field", "quote_sha256", "reason", "hold", "audit", "upheld_by"}`. The script writes them from each sheet's latest stored quote (no hand-typed hashes):
  - **Novant 340014, 340015, 340053, 340171:** `eligibility.discount_tiers` and `eligibility.free_care_max_fpl` where the latest version carries them.
    - reason: "the table is for insured patients only; uninsured patients get a 100% adjustment"
    - hold: false; audit "task 7.17.10"; upheld_by "six review rounds".
  - **NE 281320, `eligibility.discount_tiers`:**
    - reason: "the policy gives this scale only to the Financially Indigent, whom it defines as at or below 100% FPL"
    - hold: true.
  - **MT 271329, `eligibility.discount_tiers`:**
    - reason: "the discount row is paired one column off the FPL row"
    - hold: true.
  - **LA 190060, `eligibility.free_care_max_fpl`:**
    - reason: "the limit comes from the Ryan White HIV clinic schedule; the general table gives free care only to 138%"
    - hold: true.
  - **NH 301309, `eligibility.free_care_max_fpl`:**
    - reason: "400% is the cutoff for any help in a two-level policy, not the free-care limit"
    - hold: true.
  - The last four have audit "publication audit 2 (2026-10-24)" and upheld_by "auditor and skeptic".

- [ ] **Step 1: Failing tests.**
  - `load_findings`: a missing file, a good entry, a malformed one.
  - `record_findings` and `stored_findings`: idempotent; the newest per field wins.
  - `verify_sheet`: rejects on a hash match; ignores a changed quote; holds only when `hold`.
  - Pipeline: `withdraw_rejected` drops a listed field on a published sheet and republishes it (or holds it for a hold finding), and an owner ruling still wins.
  - The CLI command records and reports the count.
- [ ] **Step 2–3:** run (fails), then implement; write the data file with the script.
- [ ] **Step 4: Gate**, then the dry check: record the findings into a scratch copy of the atlas, then run `scripts/audit_rules_check.py --db <that copy> --all --compare-to main`. It must show exactly the listed sheets' fields (and holds), nothing else.
- [ ] **Step 5: Commit** `feat(atlas): upheld audit findings reject a field for as long as its quote stands`.

### Task 6: Recheck, exports, report

- [ ] `uv run waive atlas recheck`, then `recheck --withdraw`, which acts on its list per LOOP.md. Rebuild with `--reuse-sources` only where a rule needs the model's reading.
- [ ] Regenerate the exports for every state whose sheets changed, and `uv run waive atlas report`.
- [ ] Add an "After the rules" section to `docs/reports/publication-audit-2-2026-10-24.md`: counts per rule and the owner calls that remain (Henry Mayo 050624; AdventHealth's Medicare-only asset test; 050254; 220052; 140185; and the 11 hospitals whose assistance ceiling reads as a free limit under a two-level lead-in, noted by the second free-care skeptic: 030007, 130003, 231306, 260006, 261328, 261340, 301312, 330090, 490018, 501332, 520076, for a separate rule).
- [ ] Tick 7.20 in `docs/PROGRESS.md`, log, commit.
