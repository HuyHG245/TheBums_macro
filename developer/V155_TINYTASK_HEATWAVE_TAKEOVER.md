# v1.5.5 TinyTask Heatwave Watchdog & Raid Loop Recovery

Baseline: TinyTask Native Input Reliability Hotfix.

## Configuration
For Attack Raid / Smart handoff, enable **Monitor Heatwave during playback**. Older recordings retain Off until selected. Set Heatwave lock to 40s (default, matching Female Raid native timed lock) and Ready grace to 2s. Both configurable. With this monitor enabled the runtime may take over native combat and will handle verified Finish even if chest policy was Off; free chest is opened only if explicitly selected. Result-screen recordings own Retry; no additional Retry is injected at the loop boundary. Original/Manual modes and native built-ins are unchanged.

## Runtime
Passive shared capture observes Colossal HUD and strict Heatwave Ready/cooldown; track recorded skill order on key down in verified form. Wait for planned first Skill 4 and avoid takeover when another recorded Skill 4 is imminent. Confirm cooldown on two fresh observations, lock without extending it for repeated key presses, require fresh Ready dwell after unlock. On missed cast, terminate timeline and release held input before takeover. Native lower-skill scheduler and verified visual skill readiness; priority 4, 5, 3. Skill 1 disabled. Recheck live result/Finish/HUD before input. Verified Finish then verified Retry returns to normal recording start gate, restarting at event 1. Won/lost classification unchanged.

A real foreground mismatch (as seen in the supplied log) is not ignored. With monitoring enabled, release recording inputs and wait up to 30s for valid foreground before verifying terminal state or continuing native Colossal combat. No stale timeline resumes; focus/geometry safety remains. Native phase may revalidate after up to three focus interruptions. No blind shift, no paid chest clicks, no blind retry.

## Verification
10 new focused tests passed; expanded selected regression 281 passed, 8 skipped (unavailable fixtures). Real supplied result screenshot: Retry match 0.992619 and strict result failed (0.975350). Actual private .rec parsed 344 events, 111.500 seconds; first recorded 4 at 65.047s. No private files included. Offline simulation only; Windows/Roblox playtest still required. No complete full-suite run or gameplay latency guarantee.
