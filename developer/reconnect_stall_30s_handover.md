# Reconnect fallback — 30 seconds

- Integrated Windows Test Candidate already had a 12s continuous-modal fallback. Changed the default to 30s in the working source only.
- Existing 85s navigation deadline, Error 256 / Leave-only path, Home/detail/Slot A navigation and foreground click safety retained.
- Stalled Leave re-verifies two fresh captures without waiting for a vanished modal to reappear. A missing target or evidence of navigation prevents a click.
- User Error 278 screenshot: existing anchored title + dark Leave and scaled Reconnect matched (both approximately 1.0); no new image template needed. Same screenshot only, not a live test.
- 73 focused tests passed (65 previous + 8 new simulated-clock cases). Windows / actual Roblox navigation not verified. Previously exported ZIP unchanged; no new ZIP or GitHub modifications.
