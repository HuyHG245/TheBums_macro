# v1.5.5 — TinyTask Terminal Restart Hotfix

Baseline: TinyTask Heatwave Watchdog & Raid Loop Hotfix.

## Observed Windows report
The provided Activity log contains two successful recording restarts and a third playback that stopped at event 279/344 with foreground PID different from Roblox. The error snapshot shows RETREAT FAILED and a Retry button. Offline matching on the supplied full-size error screenshot: strict failed heading 0.930677, Retry 0.992231. The original templates already recognize this screen. The exact duration of result visibility before the exception and the identity of the other foreground process are not known.

## Changes
- Smart Handoff terminal and foreground recovery no longer depends on enabling Heatwave Monitoring. Manual and Original playback retain their existing focus guards.
- Active Hybrid playback checks the recording-specific result path on every passive capture eligible for Retry scans, rather than every other capture. A guarded result+Retry candidate stops the old timeline; two fresh terminal matches at the same position are required before closing the cycle. No extra duplicate heading match for already verified passive results.
- Result handoff is checked before focus interruption. After release of recorded input, passive terminal verification is permitted during focus interruption, with no clicks or key presses. If no result is found, wait at most 30 seconds for verified Roblox foreground, periodically checking for terminal results; never resume a stale timeline. A verified result returns through existing RetryFound/ledger/start gate. The next recording cannot start until Roblox foreground and the declared origin are verified. No extra Retry click for Result-origin recordings.
- Initial result is excluded until departure, disconnect/Stop retain priority, and unchanged geometry is still required before input. Heatwave and combat scheduler unchanged. Updated inline Smart Handoff description and logs showing Heatwave monitoring status.

## Validation
Focused regression: 288 passed, 15 skipped, zero failed (Python 3.13.5, Linux, simulated input and private screenshot tests). Skipped tests include unavailable private fixtures or display-dependent checks. No direct Windows or Roblox live validation. No whole-suite regression performed. Full source archive manifest verified; private logs, recording and screenshot not distributed. No GitHub change.
