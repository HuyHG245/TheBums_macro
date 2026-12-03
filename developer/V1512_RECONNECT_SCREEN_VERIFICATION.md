# v1.5.12 Reconnect Screen Verification — source test candidate

- Includes the previously unexported entry screen gate, real Error 277 regression samples, and manual tests from Game Page / Slot A. See RECONNECT_ENTRY_GATE_WORKING.md for the working checkpoint.
- Verified stalled Reconnect Leave now uses guarded immediate move/click dispatch; visual target checks remain before moving, cursor/window geometry and Pause/Stop/time budget checks remain at the input boundary. VN popup, non-foreground START, coordinate and gameplay input paths remain unchanged.
- Offline tests in this environment: targeted 86 passed; full disjoint groups 313 passed / 4 skipped and 298 passed / 4 skipped, both exit code 0. Total 611 passed, 8 skipped, no failures. Local private screenshots were available for testing but are not included in the distributed source.
- Windows real input, live reconnect, overnight reliability, and actual EXE build are not established. GitHub unchanged.
