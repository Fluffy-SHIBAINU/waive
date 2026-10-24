# Second skeptic: Rule R'' (CLASS_LIMIT_REASON), verdict UNSAFE

- Hits re-read: 1 (281320, published). It is a true positive. On stored data there are no false positives (cross-checked with template_sheets.py and corpus_whatif.py).
- New edge wordings (edges_new.py, edges_real_doc.py): the scale is reachable in all 15, and the rule falsely holds the sheet in 14 of 15 in the harness and 15 of 15 in the real 281320 policy.
  - K1-K8 and K10-K14 are extensions the rule doesn't read. They use words like charity care, write-off, reduced-cost, adjustments or reduction; plural "incomes" or "earning"; number words; "2.25 times"; "FPL is between"; a footnote; or a ';' split.
  - K9 and K15 are structural. A bullet or heading line without a period merges into the class lead-in, so a scale meant for "All other patients" is read as the class's.
- unread_extensions.py found 389 distinct sentences in 236 stored documents that give help at a poverty level above 100% in words the rule ignores. This vocabulary is common, not a corner case.
- One more narrowing was tried (narrow_try.py: exempt any poverty-tied % above N, any floor at N, and a bare income/earning N%). 281320 still fires, but so do K4, K5, K7, K9 and 2 of the 4 pinned residuals.
- No review item is filed for this hold reason: pipeline.py:1203-1210 files one only for PATIENT_SHARE_REASON. A false hold sits unnoticed among the held sheets.
- Recommendation: make 281320 an owner manual call (hold it, or withhold its table, by hand). On stored data the outcome is the same, and the risk goes away.
