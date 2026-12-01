# Female Serum — screenshot-derived alternate template

- Source: user-supplied 1920x1080 Female Raid Completed screenshot (2026-11-30).
- The final reward card shows a red Female Serum syringe and displayed quantity **2**.
- Added `image/loot_female_serum_result_alt.png` (48x48 icon-area crop, without quantity text or card border).
- Registered as an **additional** `female_serum` template; existing template and threshold remain unchanged.
- Low-quality mode uses the normal alternate only as an optional fallback, pending verified low-quality samples.
- The existing loot counter records confirmed item kinds, **not** actual per-card quantity. Quantity=2 in this screenshot is ground truth for later quantity-reading work; this patch does not add quantity OCR.
- No gameplay or Windows validation was performed. The screenshot is one positive example, insufficient to claim generalization or zero false positives.
