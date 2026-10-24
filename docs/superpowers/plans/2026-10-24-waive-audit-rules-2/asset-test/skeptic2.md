# Second skeptic, asset-test (read-only; no repo or DB writes, no network, pytest -p no:cacheprovider)

Verdict: both clauses NARROW. revised.py as written is unsafe on new wordings; with narrow_s2.py
(plus the optional heading guard) it is safe. No stored outcome changes.

- rescan.py: revised.py on the latest sheets. 260 accepted fields, 14 hits (9 published), reproduced.
- ctx.py, bands.py: every one of the 14 hits read against its cited document and the sheet's bands.
  All 14 are true positives. 340039 is right against its cited source (IRMC's PA application,
  irmc-site-339), but Iredell's own form (fap-29a9d4902b979010) asks for all assets and net worth,
  so its defect is ownership.
- edges_new.py: 15 new edge wordings (N01-N15) and 14 variants. revised.py wrongly drops 8 of the
  15 (N01 N02 N03 N06 N07 N08 N09 N10) and 6 of the variants.
- narrow_s2.py: the proposed narrowing (A1-A2, B1-B4). compare_s2.py measures it: 14/14 latest hits,
  17/17 version triples, 10/10 clause B and 4/4 clause A document sentences, and the first skeptic's
  61 edges are all unchanged. It wrongly drops 2 of the 15 (N08, N10) and 1 variant (V10a).
- heading_guard.py: an optional skip-only guard (a scope heading in the previous sentence) on top
  of narrow_s2. It fixes N08, N10 and V10a, and costs 0 of 15 stored document band sentences and 0
  of the 14 hits.
- shim/test_revised_on_narrow_s2.py: the reviser's tests_revised.py on narrow_s2. 112 passed,
  1 xfailed (U02).
