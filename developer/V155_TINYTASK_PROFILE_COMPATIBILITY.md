# v1.5.5 – TinyTask Recording Profile Compatibility Test Candidate

Baseline: TheBums_v1.5.5_Attack_Blood_Meteoric_Rain_Real_Icon_Hotfix.zip.
No version increment, no GitHub changes, no native Attack Blood combat or AI changes.

## Scope
- Remove Female-only restriction for the established 20-byte EVENTMSG recording format.
- Automatic/native profiles: female, attack (Fritz Acoustic Shells and Blood Flash Bang HUD), mission (existing common mission HUD). Type/profile validation, start gating and reconnect marker follow the chosen profile. Mission chest and cutscene options are disallowed. Raid chest retains existing verified shared controls; no paid chest.
- Manual profile: Original one-shot playback on foreground Roblox after two seconds of stable focus; no automatic Retry, Chest, recovery, result counting or repeats. Existing recordings unchanged. Focus/geometry, Stop/Pause and input-release guards retained.
- Import and Native Features offer profile selection. Original bytes, checksum, timestamps, order, Timeline, conversion and sharing remain intact. Extended standard VK support and explicit double-click events; no guessed unknown format decoding.

## Evidence
Python environment: Python 3.13.5, OpenCV 4.13.0.
Focused offline suite: 257 passed, 11 skipped (private sample/fixture files not bundled). New tests: 27 passed. Tests include synthetic recordings and fake input dispatch, metadata and focus guards, native start routing, previous Attack Blood screenshot Flash Bang recognition (positive), and baseline Attack Blood/result/reconnect/shared input tests.
No full regression run, no actual TinyTask binary sample in this environment, no Windows/Roblox live playback. No guarantee of all .rec formats. Known parser limit: 20-byte records, 2 MiB, 1 hour, balanced key/button transitions, primary monitor, same source resolution, maximized foreground Roblox. Unsupported: wheel, relative mouse, ambiguous key encodings (including distinguishing main/numpad Enter when the recording omits this distinction), extra mouse buttons, unknown record layouts. Reject with event number/message instead of dropping events. Extended keys and double-click event support are tested only in synthetic fixtures and fake input sinks. Recording used on unrelated desktop applications remains outside current app scope.

## Playtest
Import real recordings from different TinyTask versions and input types, compare byte round-trip, timestamp and mouse/keyboard playback against TinyTask on Windows. Supply original failing .rec examples, especially wheel, relative mouse and extra mouse buttons. Keep source files unmodified and do not declare universal compatibility before format-specific tests. Manual profile is intended for unsupported game HUDs, not unsupported binary encodings.
