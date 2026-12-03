# v1.5.7 — Release Readiness test candidate

Cumulative development checkpoint based on the v1.5.3 Hybrid Adaptive Reconnect source, through v1.5.4 Studio, v1.5.5 diagnostics and v1.5.6 Session Explorer. Main GitHub stays v1.5.2 at 0030109fcf4bf70c66f90e3bcecd96da2dcc8d4e; no new GitHub action requested or performed. This is source only, not a stable release or an EXE.

## Source package check
Run `python developer/release_preflight.py PATH_TO_ZIP --previous-zip PREVIOUS_ZIP` from the extracted source (standard library only). It verifies a bounded archive, safe Windows-compatible paths, no case collisions, required files, manifest SHA-256/size parity, Python syntax and agreement between main.py and Windows version metadata. It also summarizes source differences against a prior ZIP. The internal manifest is an integrity check, NOT publisher authentication or a comprehensive secret scanner. Review the archive contents before publishing. Never run an untrusted ZIP merely because a manifest passes.

## Regression
506 passed, 8 skipped, zero failures/errors in 26.45 seconds (514 tests in JUnit). 24 new preflight tests. The full pytest summary and JUnit XML were produced; the tool wrapper subsequently reported timeout, so process exit status was not captured. Private gameplay fixtures were used locally and are not included in distributable source. Earlier test logs and limitations are retained in V153/V154/V155/V156 documentation. No new AI training, gameplay optimization or independent accuracy claim.

## Windows acceptance still required (one cumulative candidate)
1. Extract to a separate directory; back up the existing application and user settings. Source test: setup.bat then run.bat. Stop the macro before editing and diagnostics. Do not rely on unattended overnight use yet.
2. Confirm existing modes, user hotkeys, Stop/Pause, built-in Retry, loot, Failsafe and Original/Hybrid recording. Test v1.5.3 Reconnect/Leave, 256, 278, 277 Cancel/Retry transition, recovery after skipped/backward screens, known slot/server selection and modifier failure blocking START. Collect a real 277 screenshot only if it naturally appears; never expose private server code.
3. Exercise v1.5.4 Visual Builder/Script Editor round trip, nested actions, recording timeline, input-free test, restore a local draft and save, missing picture checks. Test display/recognition diagnostics and CSV export. Verify window layout and scaling on target Windows machines. Test Auto Modifier separately (existing known issue; do not enable unattended).
4. Build with build.bat; verify version properties and SHA-256. Test on a clean Windows environment without Python for standalone EXE. Confirm no weakened security and normal elevation consent. No prebuilt EXE provided here.
5. Test update/rollback between two verified Windows builds in a separate test installation; verify digest, readiness, failure recovery and rollback. Do not automatically publish or deploy until approval. Re-run compatibility and live performance checks on actual devices.

## Deferred
Full drag-and-drop visual node graph, live screenshot recognition preview, full multi-device calibration/benchmark, Auto Modifier corrections, independent reward labels/model benchmark, Windows build/updater transaction tests, stable AI integration, GitHub main update/release. Existing runtime and detectors retained. Use this cumulative candidate rather than testing every intervening checkpoint.
