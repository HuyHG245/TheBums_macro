# v1.5.0 — second Windows feedback

Baseline: Windows Feedback Hotfix Candidate (220 files). No package export or GitHub change.

- User confirmed Gold/Gem runtime: Raid 365 and 366 and Mission 83. New screenshots replay: 783750 / 3 epic / 1 legendary; 811250 / 2 epic; 1029600 / 155 gem / 3 epic. All three reject Female Serum in strict grid guard. Existing guard was Female Raid-only; now shared by classic loot across modes. No historical correction.
- Both uploaded reconnect videos are byte-identical, duration 56.4 seconds. Video shows Modifier menu and incomplete confirmation. Cannot infer Windows input delivery from a recording alone.
- Image reconnect retries indefinitely with 3–30-second capped route backoff, user Stop remains available. Individual steps retry three times; modifier checkbox re-read before every retry, no blind toggles; START retry only if same verified room remains visible. Rejoin relaunch via existing route when no verified entry screen on subsequent attempts. Popup focus failure in image reconnect is recoverable rather than stopping the macro. Coordinate reconnect unchanged.
- Open Free Chest defaults True, independently saved per built-in raid. Paid chest toggle independent. Finish remains active with both disabled. Legacy custom coordinate chest path also uses setting.
- Blood Awakening (mission) defaults dash -> Skill 5 shift, no strafe. Explicit old command overrides preserved; hidden strafe fields retained for compatibility. Other raid openings unchanged.
- Straight holds W in existing post-shift movement stage; release path and global cleanup include W. Detail counters reuse bundled nine loot images, with color-dot fallback.
- 95 existing tests and 14 new tests passed before final 150ms post-click hover delay; Windows GUI/real input not tested. No detector checkpoint changes. No new ZIP.

## Final offline follow-up
- Reconnect recognizes late verified transitions after an attempted action, only with two fresh frames and the old control absent. PS Code entry excluded.
- Added regression for late transition, ambiguous frames and disconnect, plus actual config schema/save/load and simulated W release in shift_sequence.
- Updated Windows test guide and relevant built-in guides; no reward OCR or checkpoint change.
