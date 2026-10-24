# insured-agb

Pattern: eligibility.insured_patients_covered = true, quoted from the amounts-generally-billed
(AGB) price cap written in other words. Flag (audit 2): 180004 KY, Owensboro Health Muhlenberg
Community Hospital, published v3.

## why it passed
The cited quote (fap-738db57f691c27d1, Plain Language Summary, Exhibit C): "If OH determines that
you are eligible for financial assistance, you will not be personally responsible for paying more
than the amount we generally bill patients having insurance coverage for the same care."

verify_sheet sends the field to insured_field_problem (src/waive/atlas/verify.py:2116-2119). The
shared checks pass: the quote is found, and value_in_quote passes every bool (1771-1773). Then:
- quotes_only_the_agb_cap (529-537) needs _AGB_CLAUSE (526), `amounts? generally billed`, spelled
  out. The quote says "the amount we generally bill": "we" sits between the words and the verb is
  "bill", not "billed". No match, so it returns False.
- _quotes_only_a_price_cap (708-713) needs _PRICE_CAP_CLAUSE (665-668). Its first alternative
  wants `(charged|billed|pay|paid|owe|responsible to pay)\b` and then more/greater/higher. The
  quote has "responsible for paying": `pay\b` fails inside "paying", and "for paying" is not
  "to pay". Its second alternative is the same spelled-out "amounts generally billed". No match.
- _BARE_LABEL (669) does not match a sentence.
- In the True branch (745-752), _INSURED_WORDS (592-595) finds "insurance", so INSURED_REASON
  does not fire. _quotes_only_payment_terms (716) finds no payment-plan, statement or paid-in-full
  phrase. _names_insurance_only_as_absent (724) finds no "no insurance" phrase. Line 752 returns
  None and the field is accepted.

The only insured word in the quote is the AGB comparison group, the people the price is measured
against. That is the reason both auditors gave. The value (true) is right. The same document says
so in §II ("This policy establishes the Financial Assistance Program that is available to
Uninsured Patients and Patients with a balance due after insurance and copays", verified present
in the stored text), but the sheet does not cite that sentence.

## the rule
Field: eligibility.insured_patients_covered, TRUE values only.

Where: inside insured_field_problem (verify.py:733-753), in the `if value:` branch right after the
INSURED_REASON test (746-747):

    if _insured_only_in_agb_benchmark(text):
        return AGB_CAP_REASON

verify_sheet's existing branch (2116-2119) records the reason. It comes after every reason the
chain gives today, so it only adds rejections. It reuses AGB_CAP_REASON ("quote states the
amounts-generally-billed cap, not who may apply"): the defect is the one quotes_only_the_agb_cap
already names, in other words.

Mechanics, all on normalize(quote) (runnable code in candidate.py):

    _INSURED_GROUP = (?:(?:commercially |privately )?insured (?:patients?|individuals?|persons?|people|members)
                     |(?:(?:those|all|other) )?(?:patients?|individuals?|persons?|people|those)
                      (?:who have|who are covered by|having|with|that have|covered (?:by|under))
                      (?:an? |any )?(?:health |commercial |private |medical )?(?:insurance|insurers?)(?: (?:coverage|plans?))?)
    _AGB_BENCHMARK = (?:\b(?:amounts?|average)\b(?: [\w'&-]+){0,3}?|\b(?:those|that)) generally
                     (?:bill|bills|billed|charge|charges|charged)\b
                     (?: by (?:the |a |each |our )?[\w'&-]+(?: [\w'&-]+)?)?? (?:to )?  _INSURED_GROUP \b

Reject when _AGB_BENCHMARK matches and, once every benchmark span is cut out, no _INSURED_WORDS
hit is left. The span ends at the insured group and does not run to the end of the clause, so any
other insured mention stays in the quote, and so does a later clause about insured patients.

The wordings come from the 4,587 stored source documents: "the amount we generally bill patients
having insurance coverage", "the amounts that are generally billed to those who have insurance",
"the amount the hospital generally bills to insured patients", "not more than those generally
billed to individuals who have insurance", "equal to that generally charged to insured patients",
"the amount JTDMH / PMC / Harrison Memorial Hospital generally bills patients with/having/that have
insurance", and "those generally billed to those individuals covered under an insurance plan".

## outcome
Reject the field. This is not an income field, so the sheet is never held. withdraw_rejected
republishes 180004 without insured_patients_covered. The rule never writes a value.

The value it drops is correct (true), so the reader loses a right "insured patients are covered"
line until someone re-cites it. Manual one-off for the owner: keep the value true and re-cite
fap-738db57f691c27d1 §II, "This policy establishes the Financial Assistance Program that is
available to Uninsured Patients and Patients with a balance due after insurance and copays".
Exhibit C's "If you are uninsured or have a balance remaining after insurance, you will generally
qualify for discounted ... care" is an alternative. The candidate keeps both sentences (tested).

## reach
- Latest sheets, scanned through verify_sheet with the candidate swapped in and diffed against
  today's report (879 published + 1,085 held = 1,964; 827 documented insured fields): **1 hit
  total, 1 on published sheets**. It is 180004 KY, the flagged sheet. No other field on any sheet
  changes.
- Every stored version, drafts included (1,032 distinct insured value+quote pairs): the candidate
  fires on 7 distinct quotes. 6 are already rejected today by quotes_only_the_agb_cap, because
  they spell out "amounts generally billed" (220066, 220163/220001/220049, 161343, five MO drafts
  260138, 260162, 260191, 260219 and 261309, 301312). The only new one is 180004.
- Possible future citations: across every sentence of every stored document that has both the
  benchmark and an insured word, the candidate newly rejects 12 distinct sentences as True
  (Kettering, PMC, JTDMH, Cleveland Clinic "care discounted to the amount we generally bill insured
  patients", 180004's own summary, and others). I read all 12: each is a cap or discount-level
  sentence whose only insured words are the benchmark group, so each would be a correct catch.

## hits read (all, since there is 1)
- 180004 KY published, insured_patients_covered=true, TRUE POSITIVE. The quote is the Exhibit C
  AGB cap, and "patients having insurance coverage" is the comparison group. The value is right,
  but it is supported only by §II, which the sheet does not cite.

## false positives removed
The scan found no false positive in the stored sheets at any stage, so no stored hit had to go.
Three narrowings were made before scanning, each pinned by a test:
1. TRUE only. The False branch (753) already requires wording that leaves insured patients out,
   and the benchmark cannot supply it. Running the check on False would only risk rejecting a
   real exclusion that sits beside a cap.
2. "that"/"those" count as the amount word only directly before "generally". So a relative
   clause like "Services that are generally billed to insured patients are eligible for financial
   assistance" is not read as the benchmark. "amount(s)"/"average" may take up to three words
   ("amount that PMC generally bills", "amounts that are generally billed").
3. The cut ends at the insured group, not at the end of the clause (_CAP_TAIL). So "Eligible
   patients will not pay more than the amount we generally bill patients having insurance, and
   insured patients may also apply for help with their deductibles" is kept.

Negatives tested as kept: 180004's own §II and Exhibit C sentences; Baptist's "your insurance
does not allow ... limits your payment responsibility to the amounts generally billed"; stored
040055, 301309 and 271330; insured or underinsured patients named beside the cap.

## risks still seen
1. **A right value is lost.** The rule drops 180004's correct true and the sheet republishes
   without it. Only a re-cite restores it, and that is a manual call for the owner (above).
2. **Combined gap, not covered.** Ten document sentences have their only insured words split
   between a "no insurance" description and the benchmark group, e.g. "Patients without insurance
   who qualify for financial assistance cannot be charged more than the amount generally billed
   to patients who have insurance". They would still pass as True, because each of today's checks
   removes only one of the two. No stored sheet cites one. Covering them would mean cutting both
   _NOT_INSURED and the benchmark spans, which is wider than this flag needs, so I did not build
   it.
3. **Pre-existing, outside this pattern.** The 7.17 price-cap rule (_quotes_only_a_price_cap, line
   741) runs before the False branch and rejects a real exclusion that sits beside a cap: "Financial
   assistance is available only to uninsured patients, who will not pay more than the amount ...",
   because "uninsured" is no _INSURED_WORDS hit. No stored False quote has this shape (all
   versions checked). The candidate does not change it, and a test pins today's behaviour.
4. **Wordings not covered:** OCR splits ("a mounts generally billed", "the hospita l"), the
   acronym ("AGB for insured patients", other than what _PRICE_CAP_CLAUSE already catches), and
   benchmarks without "generally" ("the rate paid by commercial insurers", "the charge allowed by
   the patient's insurance carrier"). None is cited for this field today. Widening for them would
   start to reach quotes such as 470024 VT ("for insured patients, ... the charge allowed by the
   patient's insurance carrier"), where insured patients really are named, so I left them out.
5. The benchmark's insured group can be followed by deductible or co-pay words ("... patients
   with insurance, including deductibles"). Those words stay in the quote and keep the field. That
   is the safe direction: such a cap-only quote would still pass.

## files
- candidate.py: _AGB_BENCHMARK, _insured_only_in_agb_benchmark, agb_benchmark_problem(quote, value,
  document_text=None), and insured_field_problem_with_candidate (today's chain, then the candidate).
- tests.py: 21 tests pass (`uv run --frozen pytest -q -p no:cacheprovider <path>/tests.py`). They
  cover the flagged quote, 6 real paraphrases rejected, 10 negatives kept, False values, the
  no-insured-word path, and the stored 180004 sheet through verify_sheet.
- hits.json: the final hit list with verdicts, and the all-version quotes the candidate fires on.
- Working scripts: look.py, survey.py, docsurvey.py, scan.py, sentences.py (output in
  sentences_out.txt), falsecheck.py, final_scan.py, sib.py.

## revised
Skeptic verdict: narrow. I applied the two guards it asked for, G1 and G2, and nothing else. The
optional G3 was offered as "not recommended", so it is not applied. The diagnosis rule is
unchanged: TRUE values only, the same _AGB_BENCHMARK and _INSURED_GROUP, the same cut, reject
with AGB_CAP_REASON, never write a value. Each guard only makes the rule fire less, so the
revised rule can never reject a field the diagnosis rule would have kept.

Field: eligibility.insured_patients_covered, TRUE values only. All matching is on
normalize(quote).strip().

- **G2, one clause.** The rule fires only when the quote has no internal boundary:
  `[.;](?=\s+\S)|\s\|\|\s|•|,\s*(?:and|but|while|however|although)\b` (a "." or ";" followed by
  more text, the " || " join, a bullet, or the 7.17 _CAP_TAIL joints). A quote with several
  clauses goes to today's chain unchanged, because another clause may name insured patients in
  words _INSURED_WORDS does not list (health plan, insurer, third-party payer, coverage,
  cost-sharing). A trailing period, trailing spaces and decimal points ("200.5%") are not
  boundaries (tested).
- **G1, comparison word.** A benchmark span counts only when the text from the start of the quote
  up to the span's "generally" holds
  `\b(?:more|greater|higher|less|exceed\w*|limit\w*|equal|equivalent|discounted to|reduced to)\b`.
  Under G2 the quote is one clause, so this is the start of the clause. It includes the words
  inside the span, so "an amount equal to that generally charged to insured patients" still
  counts. A comparison word after the span does not count. "regardless" and "unless" do not
  match `\bless\b`. Only the spans that pass G1 are cut, so a non-comparison benchmark keeps its
  insured words (tested).
- **Then, as before:** reject when, after the G1 spans are cut, no _INSURED_WORDS hit is left.

Placement: inside insured_field_problem (verify.py:733-753), at the end of the `if value:`
branch. Line 752's `return None` becomes:

    if _insured_only_in_agb_cap_clause(text):
        return AGB_CAP_REASON
    return None

This is still "after INSURED_REASON", as the diagnosis put it, and it is also after the
payment-terms and no-insurance tests. So every reason the chain gives today keeps its label.
This is the order the diagnosis and the skeptic measured: today's chain first, then the new test.
I also checked the other placement, straight after INSURED_REASON (746-747). It gives the same
reason on all 1,032 stored value+quote pairs and on every document quote candidate (0
differences). verify_sheet's existing branch (2116-2119) records the reason. This is not an
income field, so the sheet is never held: withdraw_rejected republishes it without the field.
Code: revised.py (`agb_cap_clause_problem`, `_insured_only_in_agb_cap_clause`,
`insured_field_problem_revised`).

### reach (rescan_revised.py → hits_revised.json)
- **Latest sheets** (879 published + 1,085 held = 1,964; 827 documented insured fields), run
  through verify_sheet with the revised function swapped in and diffed against today. **1 hit in
  total, 1 on a published sheet: 180004 KY v3**, the flagged sheet, rejected with AGB_CAP_REASON.
  No other field on any sheet changes. No existing rejection is lost, and none changes its reason
  (asserted for every sheet).
- **Flagged sheets: 180004, still caught, for the auditors' reason.** The quote is one clause and
  has no internal boundary (G2). "more" comes before "generally" (G1). The only insured words are
  the comparison group "patients having insurance coverage". No flagged sheet is missed.
- **Every stored version** (1,032 distinct value+quote pairs, all documented). The revised rule
  fires on 6 distinct quotes. Five are rejected today by quotes_only_the_agb_cap (220066,
  220163/220049/220001, the five MO drafts, 301312). The only new one is 180004 v3. The raw
  candidate also fired on 161343 v1 draft ("..., and may be eligible for additional discounts").
  G2 now leaves that quote to today's chain, which rejects it anyway (AGB_CAP_REASON), so nothing
  changes there.
- **The 4,587 documents** (569 benchmark sentences, each alone and with the sentence before and
  after). The raw candidate would newly reject 47 quote candidates; the revised rule rejects 15,
  and all 15 are among the raw 47. All 15 are single cap sentences: Kettering ×2, JTDMH, Hegg,
  Sioux Center, HCHA ×2, FRHS, Avera, PMC, MUSC, 180004's own Exhibit C, fap-516fb/fap-0fe43
  ("limit amounts charged to uninsured patients ... to no more than those amounts generally
  charged to insured patients"), and fap-bc406 ("only be billed an amount equivalent to the
  amounts generally charged to individuals with insurance"). The revised rule no longer catches
  2 single "sentences", the Cleveland Clinic application blocks, because their bullets are G2
  boundaries. Each bullet cited on its own is still caught (tested). It also no longer catches
  the 30 two-sentence pairs; none of them is cited today.

### false positives removed
- The skeptic's 12 wordings that the raw candidate wrongly rejects. The revised rule keeps 10 of
  them, each a test asserting that today's chain accepts the quote, the raw candidate rejects it,
  and the revised rule keeps it:
  - removed by G2: E1 (health plan, two sentences), E2 (insurer), E3 (third-party payer), E4
    (Medicare/commercial plan, ";"), E5 (", and" regardless of coverage), E8 (cost-sharing), E16
    (U+2010 "out‐of‐ pocket", ";"), E23 (", and"), E24 (bullets);
  - removed by G1: E7 (benchmark phrase as what the help is applied to).
- Stored sheets: none at any stage. The only stored hit is still the true positive 180004.

### tests (tests_revised.py: 72 pass, 2 xfail strict)
Covered: the flagged quote, passing today and rejected now. 11 one-clause caps still rejected:
the diagnosis's 6 paraphrases (JTDMH, which G3 would have lost, and a Cleveland bullet alone are
among them); MUSC, which G3 would also have lost; and C3–C6, including "equal to that generally
charged". 3 caps rejected today keep today's
reason. The diagnosis's 10 negatives are kept. The skeptic's 10 removed false rejections are kept.
Its other 12 keep wordings (E9–E15, E17–E20, E25) are kept. 9 boundary joints each make the rule
step aside. A trailing period and a decimal point are not boundaries. G1 order and "regardless".
Only comparison spans are cut. False values equal today's result, F1 included. The no-insured-word
path. Not covered and unchanged: the OCR split, "usually bill", "AGB for insured". The Cleveland
block cited whole is left alone. The stored 180004 sheet through verify_sheet: only
insured_patients_covered moves from accepted to rejected, with AGB_CAP_REASON.
xfail (strict): E21 and E22, the residual the skeptic accepted. If a later change keeps them,
they show up as XPASS. A companion test pins that today's chain already rejects the same
sentences when they use the 7.17 verbs ("charged more than", "pay more than") or spell out
"amounts generally billed". The diagnosis's tests.py (21) still passes against candidate.py.

### outcome and owner calls (unchanged)
- Reject 180004's insured_patients_covered (AGB_CAP_REASON). The sheet stays published without
  the field. The dropped value (true) is correct. Manual one-off for the owner: re-cite
  fap-738db57f691c27d1 §II, "This policy establishes the Financial Assistance Program that is
  available to Uninsured Patients and Patients with a balance due after insurance and copays".
  The revised rule keeps that sentence (tested). 180004 also has the upheld free_care_max_fpl flag
  (300 vs 400), which belongs to another pattern group.
- Outside this pattern: normalize() does not fold U+2010 hyphens, so Owensboro's own "out‐of‐
  pocket" misses _INSURED_WORDS. This is reported, not fixed here.

### risks still seen
1. **E21/E22 residual.** A one-clause quote that names insured patients only by payer words
   (health plan, Medicare, commercial insurance) next to the paraphrased cap is still rejected.
   No such sentence is in the 569 benchmark sentences of the 4,587 documents, and none is cited.
   Today's chain already rejects the same shape when it uses the 7.17 cap verbs. G3 would remove
   it, but it would also lose JTDMH and MUSC, so it is not applied.
2. **Less reach for future citations.** A multi-clause quote whose insured words sit only in the
   benchmark is now left to today's chain and would still pass. Examples: the Cleveland block
   cited whole, or a sentence pair. None is cited today.
3. **Still not covered** (as in the diagnosis): OCR splits, benchmarks without "generally", the
   bare "AGB for insured patients", and the "without insurance + benchmark" pairs (risk 2 above).
4. **The pre-existing 7.17 price-cap rejection of a real False exclusion next to a cap** is
   unchanged (tested). No stored False quote has that shape.

### files
revised.py, tests_revised.py, rescan_revised.py, hits_revised.json, look_revised.py (revised vs
the skeptic's narrowed.py: identical on all 37 edge wordings and 47 document candidates).
