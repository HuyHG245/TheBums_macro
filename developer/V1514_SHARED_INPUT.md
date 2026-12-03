# v1.5.14 Shared Input & Chest Recovery

Baseline: v1.5.13 Connection Recovery Test Candidate. No OpenCV templates, detector thresholds or AI model checkpoints changed.

## Changes
- New `thebums_input.py` centralizes move/settle/nudge/settle/dispatch. Default 80 ms before a one-pixel nudge and 50 ms afterwards, derived from the existing Custom Macro input path. Specialized existing burst pacing and the non-standard START settling exception remain. Existing recorded mouse events are not rewritten.
- Reconnect keeps pre-movement visual verification and live window/geometry/cursor/Pause/Stop checks. Do not reacquire a hover-sensitive button after movement. CODES continues to skip clicks when GENERATE is already visible.
- After four seconds without transition, selected ordinary menu actions may retry when two observations confirm the old control is still present and the next marker absent. Unknown/loading states keep the longer wait; GENERATE, CREATE, START and code entry are excluded from the shortened retry path. Existing attempt and recovery budgets retained.
- Chest OPEN/FINISH uses pre-movement fresh visual confirmation and the shared input sequence. Female Raid no longer treats two seconds without right OPEN as definitive unavailability. Each chest has the existing 30-second acquisition budget. Paid chest remains limited to one dispatch; an uncertain explicit false response does not authorize another paid click. Logs distinguish dispatch from observed disappearance.
- Coordinate-based chest selection keeps saved positions and single paid dispatch. Modifier and native recording Retry paths retain their own recognition and focus gates; normal gameplay click bursts retain their existing repeat intervals.

## Validation
Python offline regression: three disjoint groups covering all 38 test files, with 641 passed, 8 skipped, 0 failed (exit 0 for each group). Earlier single-suite run hit the tool timeout after 90%; not counted as a completed result. Includes 13 new offline tests of shared timing, focus loss, uncertain dispatch, menu retry timing, and delayed/missing/unconfirmed paid chest. Existing v1.5.11 click-order assertions intentionally updated for the superseding input contract. Private fixtures used locally and excluded from the ZIP. No real mouse input or live Roblox was tested; standalone Windows build and overnight reliability remain unverified. Source test candidate only, not a GitHub release.
