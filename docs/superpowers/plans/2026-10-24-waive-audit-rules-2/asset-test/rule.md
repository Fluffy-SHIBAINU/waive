# asset-test (eligibility.asset_test read from the wrong place)

Flags (audit 2): 521326 ThedaCare New London WI (`false` from the NHSC clinics' waiver) and 500077
Providence Holy Family WA (`true` from a general sentence whose own paragraph exempts households
under 300% FPL). Both are caught. Scratch work, all read-only, is in this folder. No repo file and
no DB was written.

## why it passed

`eligibility.asset_test` is a boolean, so `value_in_quote` (verify.py:1771-1773) returns True
without reading anything. Its only real check is `quote_supports_asset_test` (verify.py:572-586),
called from verify_sheet at verify.py:2120-2123. That check reads **the quote alone**. The
document (`text`, verify.py:2025) is used only by `quote_found` (verify.py:2028).

- **521326**: the quote is "Asset testing is not required for financial assistance for NHSC
  facilities. Patients will not be denied ...". `_ASSET_WORDS` (541) matches. `_ASSET_NEGATED`
  matches on its `asset test(?:ing)? is not (?:required|...)` alternative (551). `_ASSET_PARTIAL`
  (557-562) finds nothing, so `return negated and not partial` (586) is True for `False`. Nothing
  asks whose waiver this is. The waiver is item 4 of "Appendix B - National Health Service Corp
  (NHSC)" in fap-a60df6ebc3267ca9. It covers Primary Care and Behavioral Health at the listed TC
  Physicians clinics and rural health clinics, not the hospital. The hospital policy (V.B.3.b)
  asks for checking, savings, stock and IRA statements.
- **500077**: the quote is "A patient's income, certain assets, and expenses will be used in
  assessing ...". `_ASSET_WORDS` matches, `_ASSET_TESTED` (564) matches "used", and nothing is
  negated, so line 585 returns True for `True`. The same paragraph of fap-c6623441d6342973 ends
  "Also, assets will not be considered for households under 300% of the federal poverty level,
  except for Medicare patients who do not also have Medicaid insurance". The verifier never reads
  that sentence, because nothing reads the document. Even when that sentence is the quote, it
  passes as `true`: `_ASSET_NEGATED` wants "not considered" and misses "will not **be**
  considered", while `_ASSET_TESTED` matches "considered". Nine Eve v1 drafts of WA Providence
  hospitals (500002, 500019, 500026, 500054, 500058, 500077, 500152, 501309, 501326) carry exactly
  that: `true` from "assets will not be considered for households under 300%".

Today's verify_sheet accepts all 260 stored asset_test fields (153 of them on published sheets).
That includes both flagged ones.

## rule

Field: `eligibility.asset_test` only. Code: `candidate.py`
(`asset_test_problem(quote, value, document) -> str | None`). Two clauses, both regex on
`normalize()` text, with no model call:

**A. `false` quoted from an NHSC clinic waiver** (`asset_waiver_for_clinics_only`). The value is
False, and the quote names the National Health Service Corps or Michigan's MSLRP
(`\bnhsc\b|\bnational health services? corps?\b|\bmslrp\b|\bstate loan repayment program\b`).
If the quote doesn't, the rule checks the sentence or sentences the quote sits in, so a quote
cut before "for NHSC facilities" is still read in place (every span of a `" || "` quote, every
occurrence). The NHSC sliding fee is a federal clinic program, and its asset waiver covers visits
at the listed NHSC sites, never the hospital's FAP.
Reason: `ASSET_CLINIC_WAIVER_REASON = "quote is the asset waiver of the NHSC clinics' sliding fee,
not the hospital's policy"`.

**B. `true` against the policy's own income-band exemption** (`assets_left_out_for_an_income_band`).
The value is True, and the quote or the cited document has a sentence that leaves assets out for
an income band. The sentence must have both parts in one clause, in either order, with at most
100 characters between them:
- the exemption: an asset noun ("assets", "monetary/liquid assets", "asset test/testing/
  information/documentation/verification", "proof of assets") followed by "(will|shall|does) not
  (be) considered|counted|used|reviewed|required|applicable|apply|performed|...". The order can
  also be reversed: "not require / not perform / not required to provide / need not provide" +
  asset noun, or "no asset test|limit|criteria".
- the band: a person or income word ("households", "families", "patients", "applicants",
  "individuals", "income", ...) followed by a comparator ("under", "below", "at or below",
  "less than", "up to", "greater than", "above", "over", "in excess of", ...) and an FPL
  percentage. No "asset" or "resource" word may come between them, so an asset limit stated in
  FPL units ("family assets in excess of 600% of the FPL") is not a band.

A sentence is skipped when it, or the sentence on either side, names a clinic program or a list
of sites: NHSC, MSLRP, rural health clinic(s), rural facilities or clinics, FQHC or "federally
qualified", "service areas that participate", "at these/the following facilities". Such a band
belongs to clause A's world, not to the hospital's own policy (Bellin, Aspirus, AdventHealth's
rural-clinic sliding fee).
Reason: `ASSET_INCOME_BAND_REASON = "the policy leaves assets out for some incomes; a yes-or-no
asset test misstates it"`.

The rule never writes a value. For B in particular it does not write `false`. Providence's
Medicare-only exception, and the asset test that does apply above the band (Gundersen and IRMC
above 200%), do not fit one boolean.

**Where:** in verify_sheet, directly after the existing branch at verify.py:2120-2123:

```python
elif path == "eligibility.asset_test" and (
    reason := asset_test_problem(cited.quote or "", bool(cited.value), text)
):
    report.rejected.append((path, reason))
```

Put the helpers beside `quote_supports_asset_test` (after verify.py:586). `SPAN_SEPARATOR` and
`normalize` are already in the module. Both reasons, prefixed with "eligibility.asset_test: ",
fit `cli.NOTES_CHARS` (160).

## outcome

**Reject the field.** The sheet is not held. asset_test is not an income rule: it is not in
`publish.CRITICAL_PATHS` or `HOLDING_REASONS`. Losing it changes only the warning
`eligibility.ASSET_WARNING` ("This hospital also looks at savings and other assets."), which
eligibility.py:88 shows on every result. Dropping a wrong `true` removes a false deterrent.
Dropping a wrong `false` removes a false promise. `recheck --withdraw` applies it at no model cost.

## reach

Scope: the latest version of all 1,964 stored sheets (879 published, 1,085 held), 260 asset_test
fields accepted today.

- **16 hits, 10 on published sheets.** Clause A: 9 hits (5 published: 140011, 361334, 521303,
  521326, 521355; held: 520045, 520160, 521334, 521346). Clause B: 7 hits (5 published: 340039,
  330141, 390173, 500077, 521344; held: 330279, 500002).
- Both flagged sheets are among them (521326 by A, 500077 by B).
- I read all 16 against their documents: 16 true positives, 0 false positives (one line each in
  `hits.json`).
- All versions (1,440 asset_test rows, 797 distinct value/quote/source triples, drafts included):
  19 triples hit. Each is one of the same two kinds. Among them are the 9 WA Providence v1 drafts
  that read `true` from "assets will not be considered for households under 300%", Everett's
  (500014) draft that quotes the general sentence, and an older published Adena Regional version
  (360159 v1, the NHSC waiver).
- Collateral, clause A: of the 66 distinct sentences in all 4,587 stored documents that today's
  rule would accept as a `false` quote, A rejects 6. All 6 are NHSC clinic waivers: ThedaCare and
  Adena's "NHSC certified Clinics", "(not required at NHSC sites)", Astera's "(assets are not
  considered for NHSC program.)", and "assets are not considered for forgiveness of clinic
  balances" beside it.
- Collateral, clause B: across all documents, the exemption fires on 14 distinct sentences in 20
  documents. Each is a hospital-wide band:
  - Providence WA (4 policies, plus careroute's summary of it), under 300%
  - BronxCare, at or below 200%
  - IRMC and ACMH, proof of assets does not apply at or below 200%
  - Catholic Health LI, above 150%
  - TidalHealth, at or below 200%
  - Grande Ronde, at or below 200%
  - Gundersen St. Joseph's and Boscobel, at or below 200%
  The scope guard skips 4 sentences: Bellin's NHSC service areas (×2), Aspirus's NHSC facilities,
  and AdventHealth's rural-clinic sliding fee.
- No asset_test=`true` sheet has a band only in another of its documents. Reading the cited
  document is enough, and the rule does not need to look sheet-wide.

## false positives removed

1. **AdventHealth, 6 published sheets** (FL 100007, 100014, 100057, 100319, 100363 and TX
   450152). The first draft checked scope only inside the band sentence. These sheets were then
   hit through "Eligibility for sliding fee discounts for patients at or below 200% ... shall not
   require asset verification". That sentence belongs to the "Rural facilities and clinics ...
   NHSC/HRSA" paragraph, which is named in the sentences before and after it, not to the
   hospital's FAP. Fixed by checking scope in the sentence on each side as well. These sheets
   have a real, different problem (see manual calls), but this rule would have rejected them for
   the wrong reason.
2. **careroute.ai guide page** (fap-cd9ff81781f7678d, document level only). A 16,000-character
   unpunctuated "sentence" put "assets not considered" and "at or below 300% FPL" thousands of
   characters apart. Fixed by requiring the exemption and the band in one clause, at most 100
   characters apart.
3. **Presumptive criteria** "household income ... at or below 150% of the FPG and you do not have
   assets" (fap-1a5960c80b07ceb1, fap-36549c34112a75c2, summary-d54081cd540f224a; document level
   only). "do not have" was removed from the negation forms.
4. Splitting sentences on parentheses was dropped before any scan, so a parenthetical band like
   Gundersen's "(An asset test is not applicable ... )" stays whole.

## risks

- **Clause B and a sheet that helps nobody inside the exempt band.** A band "at or below N"
  always covers the poorest readers, so `true` always misleads someone. An "above N" band (New
  York's 150%) could, in principle, sit wholly above a sheet's help. Then `true` would be right
  for every reader the sheet helps, and B would drop a correct value. Both current cases (330141,
  330279) give free care to 300%, so this does not happen today. A guard comparing N with the
  sheet's top band would need sheet data. I left it out.
- **Clause B on a document's other clinic wording.** The scope guard knows NHSC, MSLRP, RHC,
  FQHC, "rural facilities/clinics", "service areas that participate" and "at these facilities".
  A clinic band worded some other way, with no such word in or beside its sentence, would be read
  as hospital-wide. None exists in the stored documents.
- **Clause A drops `false` where the hospital itself may be an NHSC site.** One stored policy,
  fap-4cbbb9fee901f756, exempts "balances incurred at hospitals that participate in the NHSC
  and/or MSLRP" (no sheet quotes it as `false`). Critical access hospitals can be NHSC sites. If
  such a hospital's sheet quoted that clause, A would drop a value that may be right. That loses
  a field, not a wrong value.
- **Clause A widens via exact `find`.** A quote found only through `quote_found`'s
  hyphen-and-space squash is checked on its own text, without its sentence.
- **Medicare-only patients lose the warning** at Providence WA (500077, 500002) when the field is
  dropped. The auditor accepted leaving it out.
- **Side finding, not part of this rule.** `_ASSET_NEGATED` (543-554) misses "will/shall not be
  considered|used|counted". So "assets shall not be considered when determining eligibility for
  financial assistance" passes as `true` and fails as `false`. 43 distinct sentences in the
  stored documents read that way. Among latest stored fields only 330279 is affected, and B
  already catches it, as it does the 9 WA drafts. A fix ("(?:be )?" after "not") would interact
  with `_ASSET_PARTIAL`'s "$10,000 shall not be counted" exemptions, so it needs its own
  measurement.

## manual calls for the owner (no safe mechanical rule)

- **AdventHealth "an asset means test may also be applied to Medicare recipients only"**: 6
  published (FL 100007, 100014, 100057, 100319, 100363; TX 450152) and 2 held (FL 100072,
  100109). `true` warns every non-Medicare reader. By the audit's 500077 reasoning that is a
  misreading. But `_ASSET_PARTIAL` lists "may (also) be applied" on purpose (task 7.9) as meaning
  assets are tested, so this needs the owner's ruling, not a regex. The same goes for OH 360009
  ("Medicare patients only: ... we are required ... to perform an asset test").
- **CA 050254**: "Monetary Assets may be considered ... under the charity care policy only and not
  for eligibility under the discounted payment policy" (published, `true`). The asset test covers
  one program. There is no FPL band, so B passes it.
- **MA 220052 Signature Brockton**: `false` from the Self Pay Discount's "no income or asset
  criteria requirements associated with this discount" (published). The value may be right under
  Health Safety Net, but the quote is from another program. A deictic "this discount/program"
  rule also fires on Scheurer's correct "no asset test used for this determination" (231310,
  231313), so it is unsafe without resolving what "this" refers to.
- **IL 140185** (held): `false` from "UNINSURED PATIENT ASSET REQUIRED DOCUMENTATION (information
  not required if you have insurance)". Assets are required for uninsured patients, so the value
  is a misread negation. Another pattern.
- **Owner-scope notes seen on the way**: 340039 Iredell (NC) cites what looks like Indiana
  Regional Medical Center's application (IRMC). 330279 Mercy Buffalo and 330141 Long Island
  Community cite Catholic Health Long Island's policy.

## files

- `candidate.py`: the rule.
- `tests.py`: 31 tests, all pass. They use the flagged quotes and the real passages for every
  negative: Montana Providence without the band, Bellin, Aspirus, AdventHealth, asset limits in
  FPL units, Touro, Scheurer, Kaiser and others.
- `hits.json`: summary and 16 hits with verdicts.
- `scan.py`: the sheet scan at the rule's place in verify_sheet.
- `allversions.py`: every stored version.
- `docscan.py`: every document sentence clause B fires on.
- `collateral.py`: clause A on every `false`-passing document sentence.
- `variants.py`: the earlier drafts' hits.
- `notbe.py`: the side finding.

## revised

The skeptic gave both clauses the verdict **narrow**. I applied exactly the narrowings it asked
for (skeptic/narrow3.py) and nothing else. `revised.py` is self-contained: it imports only
`_ASSET_NEGATED`, `SPAN_SEPARATOR` and `normalize`, all already in verify.py. On every stored
sheet, version, document and edge wording, its output is identical to narrow3's (checked case by
case). Both clauses still only **reject** the field and never write a value. Field:
`eligibility.asset_test`. Outcome unchanged: the field is rejected, the sheet is not held, and
`recheck --withdraw` applies it at no model cost.

**Where.** In verify_sheet, directly after the existing asset_test branch (verify.py:2120-2123).
verify_sheet already holds `sheet`, so the state is passed in:

```python
elif path == "eligibility.asset_test" and (
    reason := asset_test_problem(cited.quote or "", bool(cited.value), text, sheet.hospital.state)
):
    report.rejected.append((path, reason))
```

### A. `false` quoted from an NHSC clinic waiver (`asset_waiver_for_clinics_only`), narrowed

1. **The quote's own text only.** `_sentences_around` is gone, along with its bug: its
   right-hand search started after the quote's own full stop, so any quote ending in "." spilled
   into the next sentence. None of the 9 stored hits needed the widening.
2. Every span of the quote (split on `" || "`) that matches today's `_ASSET_NEGATED` must name the
   program as the waiver's **object**:
   `\b(?:for|at)\s+(?:the\s+)?(?:nhsc|national health services? corps?(?:\s*\(nhsc\))?|mslrp|(?:michigan\s+)?state loan repayment program(?:\s*\(mslrp\))?)\s+(?:certified\s+|approved\s+|participating\s+)?(?:clinic\s+)?(?:facilit(?:y|ies)|sites?|locations?|clinics?|program)\b(?=\s*(?:[.;,:)"\]]|$)|\s+at\b)`.
   The lookahead means the program must end the clause, so "for NHSC facilities and the hospital"
   does not count.
3. No such span may match `\bhospitals?\b|\bmedical cent(?:er|re)s?\b`.

What each hit matched: "for nhsc facilities" on ThedaCare ×7 and Adena Pike, and "for national
health services corps (nhsc) location [at SIH Primary Care ...]" on SIH Herrin.

### B. `true` against the policy's own income-band exemption (`assets_left_out_for_an_income_band`), narrowed

The open regex is gone. In its place is a closed sentence template, run on `normalize()`d
sentences of the quote and of the cited document:
`[lead-in] <exemption> [filler] for|to|on|if|when|where <band> [tail]`.

- **Exemption first, bare subject.** The subject is `proof of assets | an asset test(ing) |
  asset testing | (monetary) assets`, not preceded by retirement / liquid / business / exempt /
  excluded / protected / certain / other / of. It is followed by `[will|shall|does|do|is|are]
  not [be] considered|counted|used|required|applicable|apply|applied|reviewed|evaluated|taken
  into account`. The other allowed forms are `not perform|conduct|require|use|consider [an] asset
  test(ing)|assets` and `no asset test(ing)`. The filler is optional: `in|when determining
  assistance|eligibility` or `to determine eligibility`.
- **Band straight after, BELOW-type comparators only.** The band starts with a person word
  (households, families, patients, applicants, individuals, persons, guarantors, a patient ...).
  At most 60 characters follow, with no asset or resource word and no comma. Then comes one of
  under, below, less than, at or below, "at, or below,", up to, not exceeding, no more/greater
  than, equal to or less than, less than or equal to. Then `N% [of] [the] [current|most current]
  FPL|FPG|federal poverty|poverty`. Band-first sentences never fire, and neither do above,
  greater than, over or in excess of.
- **Closed tail.** After the band only `[level(s)|guidelines|standard(s)|limit(s)]` and
  punctuation may follow, or `, except for <up to 3 words> patients ...`, or `when determining
  eligibility [for ...]`.
- **Closed lead-in.** It is counted from the last list marker (`o`, `-`, `4.`, `a.`, •, ▪, `)`,
  `]`) or from the sentence start. It may hold only also / however / additionally / note /
  further(more), or "<one word> will". It may not hold campus / clinic / center / location /
  site / facility / department / program / services.
- **Skips.** A sentence is skipped when it names presum | catastroph | self-pay | prompt pay |
  uninsured discount. It is skipped when the matched clause names Medicaid / medical assistance /
  CHIP. The candidate's clinic scope guard still applies to the sentence and to the one on each
  side. **New:** it is also skipped when those three sentences name a US state other than
  `sheet.hospital.state`.

What each hit matched:
- Providence WA 500077 and 500002: "also, assets will not be considered for households under 300%
  of the federal poverty level, except for medicare patients ..." (cited document).
- IRMC 390173: "proof of assets does not apply to applicants at or below 200% of the current
  federal poverty level." (quote).
- Gundersen Boscobel 521344: "(an asset test is not applicable to families with annual income at
  or below 200% of the most current fpg)." (quote).
- Iredell 340039: the same IRMC sentence after a list marker "4 o" (cited document).

### reach (revised)

Scope: the latest version of all 1,964 stored sheets, 260 asset_test fields that today's
verify_sheet accepts (153 on published sheets). File: `hits_revised.json`.

- **14 hits, 9 on published sheets** (the diagnosis had 16 and 10).
  - Clause A: 9 hits, unchanged. Published: 140011, 361334, 521303, 521326, 521355. Held:
    520045, 520160, 521334, 521346.
  - Clause B: 5 hits. Published: 340039, 390173, 500077, 521344. Held: 500002.
- **Both flagged sheets are still caught, for the auditors' reasons.** 521326 matches "for nhsc
  facilities" in its own quote. 500077 matches the auditors' own sentence in
  fap-c6623441d6342973.
- All 14 are true positives. The diagnosis read each one against its document and the skeptic
  re-read each one. 340039 is a true positive against its cited source, but that source is
  Indiana Regional Medical Center's (PA) application, so its real defect is ownership.
- **No longer hit (to the owner):**
  - NY 330141 Long Island Community (published `true`): the skeptic's false positive. The
    exemption is above 150% and liquid-only, which under 7.9 means assets are tested.
  - NY 330279 Mercy Buffalo (held): the same Catholic Health sentence, as the quote itself.
- **All versions.** 390 distinct value/quote/source triples are accepted today (797 in all).
  The candidate hit 19, the revised rule hits 17. The two it drops are the same two NY sheets.
  The 17 include the 9 WA Providence v1 drafts and Everett 500014's draft.
- **Documents (4,587 stored).**
  - Clause B fires on 10 distinct sentences in 14 documents (the candidate: 20 documents). It
    no longer fires on the 3 Catholic Health "greater than 150%" applications and policies, or
    on the 3 Catholic Health "exclude from consideration the following assets" lists.
  - Clause A rejects 4 of the 66 false-supporting document sentences: ThedaCare/Adena "NHSC
    certified Clinics", "(not required at nhsc sites)", and Astera's "(assets are not considered
    for nhsc program.)" ×2.
  - **Correction to the skeptic's note ("the same 6 document sentences"):** it is 4 of the
    candidate's 6. The two now missed are Astera's "assets are not considered for forgiveness of
    clinic balances" and an application row that the old widening ran into that sentence. Both
    are clinic waivers caught only through clinic scope or widening, and no sheet quotes either.
    The cost is a missed rejection on a future sheet, never a wrong rejection.
- **Edge wordings (skeptic, 61 in four rounds; `revised_work/edges_revised.py`).**
  - Wrongly drops 1 correct field: U02, a heading three sentences above the band (the candidate
    dropped 40).
  - Misses by design: A06 (a quote cut before "for NHSC facilities") and R09 (the same-state
    law lead-in "As required by Washington law, ...").
  - The 4 contested wordings (SNAP/WIC, Ohio HCAP, MA HSN, "except that assets exceeding ...")
    are all kept.

### tests (revised)

`tests_revised.py`: **112 passed, 1 xfailed (strict)**.
- Three diagnosis tests were flipped by design:
  - `test_quote_cut_before_nhsc_is_kept_no_widening`
  - `test_joined_quote_with_a_hospital_wide_span_is_kept`
  - `test_exemption_above_a_band_kept_for_the_owner` (330279)
- **The skeptic's false positive as a negative test.**
  `test_skeptic_false_positive_catholic_health_li_kept` uses 330141's verbatim quote and its
  verbatim exclusions list plus the "greater than 150%" sentence from fap-78d722f99fdbff5d. The
  atlas test also pins 330141 and 330279 to None.
- **The skeptic's 40 synthetic false rejections as negative tests**
  (`test_skeptic_false_rejection_kept`, 9 under A and 31 under B). U02 is `xfail(strict=True)`,
  so the known residual stays visible.
- Further tests:
  - the other correct edges (B17, B20, T02) are kept;
  - the 12 positive edges still reject;
  - the 2 misses by design and the 4 contested wordings are pinned as kept;
  - the other-state guard alone: the same sentence beside "Washington addendum." is kept for OR
    and rejected for WA;
  - a span naming the hospital is kept;
  - a joined quote where every negating span names the sites is rejected;
  - from the atlas: the 2 flagged sheets, and all 16 diagnosis hits pinned (14 reasons, 2 None).
- The diagnosis's own `tests.py` run against revised.py (`revised_work/test_old_on_revised.py`):
  28 pass and the 3 by-design tests fail, as the skeptic reported.

### risks (revised)

- **Clause A: a critical access hospital that is itself an NHSC site,** quoted as "... not
  required ... for NHSC sites" without naming the hospital, still loses a possibly correct
  `false`. That costs a field, never a wrong value.
- **Clause A no longer catches cut quotes.** A quote cut before "for NHSC facilities", or a clinic
  waiver that names the clinics but not the program, stays accepted. No stored sheet does either
  today. This is a miss, so the wrong `false` stays published until a person sees it.
- **Clause B misses by design:**
  - same-state law lead-ins ("As required by Washington law, ...");
  - longer subjects ("The hospital will not perform asset testing");
  - band-first sentences;
  - above-type bands;
  - contested state-program bands.

  In each case `true` stays published, which is today's behaviour.
- **Clause B: the other-state guard** can trip on a place name ("Washington County", "Indiana
  Regional Medical Center" next to a PA band). That skips the rejection, so the failure is a miss,
  never a false rejection. It did not trip on 390173 or 340039.
- **Clause B: scope set more than one sentence away** (U02's heading) is not reachable
  mechanically. Such a band would be read as hospital-wide, and only the asset warning is lost.
- **Clause B and Providence's Medicare-only patients** lose the asset warning when the field is
  dropped (500077, 500002), as the auditor accepted.

### manual calls added for the owner

- **NY 330141 Long Island Community** (published `true`): Catholic Health LI's partial,
  liquid-only exemption above 150% FPL. Is `true` an overstatement that may stay, or a misreading?
- **NY 330279 Mercy Buffalo** (held): the quote itself says liquid assets will not be considered
  above 150%. The side-finding fix to `_ASSET_NEGATED` ("will not **be** considered") would reject
  it under ASSET_REASON. It also quotes Catholic Health Long Island's policy for a Buffalo
  hospital.
- **NC 340039 Iredell** (published): clause B rejects it correctly against its cited source, but
  that source is IRMC's (PA) application. Iredell's own FAP application asks for all assets and
  net worth, so `true` may be right for Iredell. This belongs to the owner-scope rule.
- The diagnosis's manual calls stand unchanged: AdventHealth ×8 and OH 360009 (Medicare-only),
  CA 050254, MA 220052 and IL 140185.

### files (revised)

- `revised.py`: the rule as it would go into verify.py.
- `tests_revised.py`: the tests (112 passed, 1 xfail).
- `hits_revised.json`: the summary, the 14 hits with matched evidence and verdicts, the 2
  sheets no longer hit (with the reason), the 17 version hits, and the document sentences for
  each clause.
- `revised_work/`:
  - `scan_revised.py` and `scan_out.txt`: the rescan.
  - `edges_revised.py`: the 61 edges, revised against narrow3.
  - `collateral_a_diff.py`: clause A document sentences, candidate against revised.
  - `test_old_on_revised.py`: the diagnosis tests run on revised.
  - `dump_edges.py` and `edges_literal.txt`: the edge texts copied into the tests.

The repository was not touched (git status clean). There were no network or paid calls, and
pytest ran with `-p no:cacheprovider`.
