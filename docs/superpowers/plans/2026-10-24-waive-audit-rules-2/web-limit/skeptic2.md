# Second skeptic: free-care limit read from the wrong source (revised A, B, C)

Hits re-read: all 5 (all published; there are no held hits). All 5 are true positives.
- 190060: the row sits in Attachment G (Ryan White, HIV clinic only). The general table gives $0 only to Tier 1 (138% or below).
- 301309: 400 is the FA ceiling under "free or discounted care … and:". There are two levels (100% and 55%), and their cutoffs are in an Appendix D that is not stored.
- 180004/180038/180070: the FAQ's 300/400 matches the 2019 summary. Policy 100-317 (effective 1/6/26) gives "100% assistance" to 400.

Corpus exposure beyond the stored fields:
- A and B (`rebuild_ab.py`): run on every quote window around a poverty-tied percent in every document that names Ryan White or has a both-kinds lead-in. A fires only on 190060. B fires only on FA ceilings at 11 other hospitals, all wrong as free limits, and today's verifier accepts all of them.
- C (`rebuild_c_all.py`): run on every poverty-tied value on every web page (1,116 sheets). It fires only on discount-band tops, on Owensboro, and on Phoebe Worth 111328 (web page 125, policy 200: a real conflict).

15 new wordings (`edges_new.py`, `run_edges.py`, `edges_new.json`):
- A: 4 of 4 correct wordings rejected (N-A1, N-A2, N-A3, N-A5). The TP N-A4 is missed.
- B: 3 of 4 correct wordings rejected (N-B1, N-B4, N-B5). The TP N-B3 is caught.
- C: 3 of 4 correct wordings held (N-C1, N-C2, N-C3), plus N-C4, which is a real conflict between stored documents. The TP N-C5 is caught.

Narrowing probes (`narrow2.py`, `run_narrow2.py`, `probe_c2.py`):
- A': the caps must be the statute's 5/7/10%. This removes N-A1, N-A2 and N-A5, and reach is unchanged (190060).
- C': only the page's own-help sentences count, and the accusing limit must not be the top of a range. This removes N-C1, N-C2, N-C3 and C20, but it fails on rewordings that have no range (N-C1v, N-C2v).

Verdicts:
- A: unsafe as written (safe with A').
- B: unsafe (301309 becomes a manual call).
- C: safe (its residual is an admin hold of the kind `document_conflicts` already makes).
