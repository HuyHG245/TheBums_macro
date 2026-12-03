# v1.5.10 — CODES navigation hotfix

User report: cursor moves over CODES but the private-server input panel does not open. Actual hover screenshot not supplied. v1.5.9 used the ordinary move/nudge/click sequence, with no post-hover template check on the first click. A hover-induced mismatch can prevent later retries; input delivery and timing are alternative hypotheses.

- Preserve legacy OpenCV thresholds, compact path, AI advisor, other click paths and v1.5.9 private-input fallback.
- Add a CODES-only glyph edge-magnitude fallback in the existing ROI, rejecting ambiguous duplicate high-score matches.
- For foreground Windows CODES only, move/nudge and settle 250 ms after nudge; verify target on a new frame and pointer/focus safety before click. Never guess coordinates or click an unverified moved target. Skip click if Generate already visible.
- Check stable Generate before repeating CODES after an attempted click, even if CODES remains visible.
- Fifteen new offline tests: original, recolored, grayscale, inverted glyphs, ambiguous/blank images, fake input, interruption, late panel transition and rejected click. Synthetic hover variants do not establish Roblox's actual hover appearance.
- All regression tests partitioned by test files: 339 passed/6 skipped, 203 passed/2 skipped, both exit 0. A prior uninterrupted invocation timed out before summary and is not counted. Private screenshots used for validation are excluded from distribution.
- Windows click and actual CODES transition are unverified. No GitHub update.
