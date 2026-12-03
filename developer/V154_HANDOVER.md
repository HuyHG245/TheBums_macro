# v1.5.4 — Advanced Macro Studio test candidate

Baseline: TheBums_v1.5.3_Hybrid_Adaptive_Reconnect_Test_Candidate.zip. GitHub main remains v1.5.2. No runtime gameplay, reconnect, AI model or config-schema changes. User requested clear interface language and independent development without waiting for live disconnect samples.

- Visual Workflow Builder edits complete top-level actions, including nested if/repeat blocks, using the existing parser. Retains source comments, refuses metadata relocation/injection and invalid edits. Explicit Apply to draft and Save; no auto-execution. No drag-and-drop graph yet.
- Script test is input-free with bounded repeat simulation, pause points, manual condition assumptions, action history and explicit-wait estimates. Native game-dependent commands do not execute. Not a live gameplay emulator.
- Required Pictures shows missing/available image files, with a manual saved-image preview of the raw OpenCV template match. No live capture, no claim of production detector parity.
- Local per-filename version snapshots before overwrite/rename; integrity checks, explicit restore to draft, no auto-upload. If history cannot be written, user can still explicitly save without a snapshot.
- Human-readable normal status, reconnect progress, compatibility labels and recording test labels. Developer log and script syntax retained.
- Validation: Python 3.13.5, 454 passed, 8 skipped in 26.17s (22 new tests). Pytest emitted full summary; container command later reached tool timeout, so exit status not captured. Four new Tk dialogs created and mapped under Xvfb (840x570, 820x610, 760x450, 820x650); not a full Windows application smoke test. Private test fixtures used locally and excluded from archive. See V154_REGRESSION.txt. No Windows/Roblox test, live preview, EXE build or actual updater transaction verified.
