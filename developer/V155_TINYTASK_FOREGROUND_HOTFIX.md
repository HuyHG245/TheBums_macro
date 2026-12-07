# v1.5.5 TinyTask Foreground Hotfix
Baseline: TinyTask Inline Recording UI Update. Version unchanged.

User observed a stop at 14:54:27 after playback began at 14:54:18 (344 events, 111.500s, Hybrid, 1920x1080). The original check conflated foreground mismatch, minimized window, and invalid target. Screenshot alone does not prove which condition occurred.

Recording-specific changes: validate pinned root HWND and PID; accept a foreground descendant of that exact root only if same PID; distinguish NULL, foreign window, invalid target. Retry transient NULL/foreign samples for at most 75ms during playback wait only, with no held input and no new input until verification. Never activate another window or rebind a changed target. Existing absolute timing and 100ms lateness limit remain; no pause/resume or timeline skip. Recheck before input, after geometry read and after cursor move. Report event index and HWND/PID or occluded coordinates. True loss with held input stops and uses existing release cleanup. Native non-recording guard unchanged.

Offline: 130 passed, 7 skipped in selected recording/shared-input suite (including 15 new focus cases). Windows live playback and full regression not performed. User's 344-event .rec was not supplied, so exact failure not replayed. Keep macro window off game area; if still stopping, provide new log and original recording if comfortable. No GitHub change.
