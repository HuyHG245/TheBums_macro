**v1.5.6.1 Combat Timing Enhancement (Revision 1):** configurable verified Raid entry wait for Attack Blood Awakening Optimized (0-30 s, default 0), and shared movement tap interval (0.1-60 s, default 1). Original recorded opening timing, Seismic ACK and existing safety checks are preserved. See `developer/V156_CONFIGURABLE_RAID_MOVEMENT_TIMING_HANDOVER.md`. Source update; Windows executable build and live validation of these new options remain pending.

**v1.5.6 Image-driven Attack Actions & Adaptive Raid Entry (source test candidate):** choose the new Image-driven Attack actions playback mode for supported Attack Result-origin recordings. Native visual Retry replaces recorded mouse clicks and fixed loading delay; original keyboard timing is preserved, with Human/Colossal HUD checkpoints. Existing Original and Smart Handoff modes remain available. See `developer/V156_IMAGE_ATTACK_ACTIONS_HANDOVER.md` and `developer/ROADMAP_V156_IMAGE_ACTIONS_QTE.txt`. Female QTE is planned only. Windows playtest required; v1.5.5 release source is unchanged.

<!-- TinyTask inline editor update (v1.5.5): Options, Timeline and Step Debugger are embedded in Custom Macro Editor; see developer/V155_TINYTASK_INLINE_UI.md. Runtime/recording parser unchanged. -->
<!-- Recording compatibility test candidate (v1.5.5): see developer/V155_TINYTASK_PROFILE_COMPATIBILITY.md and guides/custom_macro_commands.txt. Known 20-byte format only; not universal binary compatibility. -->
# The Bums Macro

**v1.5.5 Attack Blood Meteoric Rain update:** Skill 4 before Shift now uses Meteoric Rain, with a slot-local cooldown gate and the actual in-raid Ready icon. The opening and After Shift priority are unchanged.

**v1.5.5 Attack Blood Single Dash Route update (historical):** verified Raid entry, wait 3s, one native D-D, Flash Bang, verified Chaos cooldown, Shift. Both entry and optional Flash-to-Chaos waits are editable; priority remains 4 > 5 > 3.

**v1.5.5 Attack Blood Combat Timing hotfix:** native Outskirts strafe input, bounded Chaos ACK scans, immediate verified Shift, and visual Skill 3 with priority 4 > 5 > 3.

**v1.5.5 Raid Result Classification hotfix:** full `RAID COMPLETED` = Completed; full `RETREAT COMPLETED` or `RETREAT FAILED` = Failed. Unclear or conflicting results are Unknown, excluded from win rate. Raid result/loot/webhook accounting is deduplicated within a running session. Mission classification and native Retry input are retained. See `developer/V155_RAID_RESULT_HOTFIX.md`.

**v1.5.5 Combat Performance & Pattern Recovery test candidate (December 4, 2026):** shared immutable-frame Universal Disconnect cache, freshness-gated reuse of passive negative observations during combat, and Female Raid post-cutscene Skill 3 priority recovery. Legacy checks, shared input, Heatwave lock, and other raid patterns retained. Offline validation only; live Windows combat timing and raid duration still require comparison. See `developer/V155_COMBAT_RECOVERY_HANDOVER.md`.

**v1.5.4 cumulative reconnect stability candidate (December 3, 2026):** supersedes the development candidate v1.5.14 and includes the Female Raid CREATE recovery checkpoint. The selected Female detail heading and CREATE button are jointly verified; a visible list card alone no longer authorizes a rewind to a previously confirmed Female selection. Shared input, legacy detectors, adaptive navigation, Home/Game Page and VN popup recovery are retained. This is a renumbered cumulative build, not the earlier Advanced Macro Studio v1.5.4 archive. Manual installation is required when switching from a higher-numbered development candidate; disable automatic updates during testing. Windows end-to-end verification remains pending. See `developer/FEMALE_CREATE_RECOVERY_HANDOVER.md`.

**v1.5.14 Shared Input & Chest Recovery test candidate:** ordinary Reconnect navigation and Custom Macro use the same positioned click helper (move, 80 ms settle, 1 px nudge, 50 ms settle, dispatch). Verified chest OPEN/FINISH, coordinate chest bursts, modifier controls, native recording Retry, VN popup and legacy navigation also share the input primitives. Retain specialized pacing, window/pointer guards, and visual transition checks. Selected menu steps can retry sooner only if the old control remains visible and the next screen is absent. Female Raid waits the full bounded chest detection period rather than declaring the optional second OPEN unavailable after two seconds. Paid chest dispatch remains capped at one attempt; disappearance is not independent proof of reward receipt. See `developer/V1514_SHARED_INPUT.md`. Windows gameplay verification remains required.

**v1.5.13 Connection Recovery & CODES Hover test candidate:** recognizes verified Connection Failed / Cancel+Retry dialogs (including Error 2) and selects Cancel immediately, then reuses verified Home / Game Page / Slot A navigation. Adds an optional real hovered CODES template in the existing central menu region; legacy templates and edge recognition remain intact. The VIP Servers input and Generate remain distinct from the right-side Redeem panel. Includes the v1.5.12 reconnect test controls and fast click path. Windows input and overnight reliability remain unverified. See `developer/V1513_CONNECTION_RECOVERY.md`.

**v1.5.12 Reconnect Screen Verification test candidate:** verifies the current screen before starting Slot A navigation, supports the Error 277 samples with additive dialog/word recognition, and provides manual reconnect tests from Game Page or Slot A. Test controls are under Recovery > Reconnect > Image Recognition; default stops before START, optional START does not run combat. Verified stalled Leave uses the same immediate guarded click as ordinary image navigation. VN popup, coordinate mode, modifiers and gameplay retain their existing safeguards. See `developer/RECONNECT_ENTRY_GATE_WORKING.md` for the prior working-source checkpoint. Windows validation is still required.

**v1.5.11 Fast Reconnect Click test candidate:** foreground image-navigation uses pre-verified targets, immediate move/click dispatch with cursor/window and pause/stop checks, then existing visual transition verification. CODES verifies Generate and button position before moving, not while hovering. Universal disconnect and stalled Leave safety paths, Coordinate Recognition and gameplay inputs are unchanged. Windows click delivery remains unverified. See `developer/V1511_FAST_RECONNECT_CLICK.md`.

**v1.5.10 CODES navigation hotfix candidate:** dedicated CODES click with cursor settling, fresh target verification, color-independent glyph fallback, and protection against clicking again when Generate is visible. Offline verified; real hover and Windows input still require validation.

**v1.5.9 private server code hotfix candidate:** additive, Generate-anchored blank-code recognition, separate typing/verification status, and pause/deadline protection. See `developer/V159_PS_CODE_HOTFIX.md`. Actual reported Windows freeze not yet reproduced.


**v1.5.8 reconnect resilience candidate:** Adds recognition of outlined disconnect buttons, short observation of incomplete dialogs and a bounded extra attempt for a single recovery button. Image Reconnect re-arms after verified success without the former foreground cooldown. Existing recognition and navigation remain in place. See `developer/V158_RECONNECT_RESILIENCE.md`. Windows playtest remains required.

**v1.5.7 Release Readiness test candidate (not a stable release):** cumulative v1.5.3–v1.5.6 source with developer-only archive integrity checks and a Windows validation checklist. No Windows EXE has been built or published. See `developer/V157_HANDOVER.md`.

**v1.5.6 Session Explorer test candidate:** read-only session filtering, record-quality flags, selected-session summary with reward coverage and anonymized CSV export. Existing session journal and reward estimators are not modified. See `guides/session_explorer.txt`.

**v1.5.5 Performance & Compatibility Diagnostics test candidate:** read-only display guidance, recent measured stage timings and optional saved-image recognition benchmark with median, 95th percentile and maximum latency. No runtime thresholds or scheduling changes. See `guides/performance_check.txt`.

**v1.5.4 Advanced Macro Studio test candidate:** visual top-level action editing using the existing parser, input-free script test, pause points, local version snapshots, required pictures and offline screenshot preview. See `guides/advanced_macro_studio.txt`. Existing runtime and reconnect behavior retained. Windows gameplay and standalone build remain unverified.

**Windows source · Setup · Build · Update**

The Bums Macro is an independent keyboard/mouse automation application for Roblox: Attack on Titan Revolution. It is not affiliated with Roblox or the game. Use it in accordance with applicable game rules.

> **Status:** v1.5.5 combat performance & pattern recovery source test candidate (not a GitHub release); Windows end-to-end reconnect and EXE validation remain pending. P0/P2 gameplay was user-confirmed stable; this final cleanup still requires a Windows smoke/playtest. Reconnect, the updater and several beta features still require Windows/Roblox end-to-end verification. **Background Mode is In Development and cannot be enabled.** The default Standard Mode remains available.

## Unified Settings & Modifier Refinement — DEVELOPMENT TEST ONLY

The seven configuration editors (Reconnect, Failsafe, Edit Configs, built-in commands, Custom Macro, Guide and Asset Override) now open as embedded pages of the existing Settings window. Back returns to the previous page; unsaved script edits are protected. File dialogs, coordinate picker/recording overlays and compact runtime stats remain separate by design. Modifiers use a compact per-mode profile selector, avoid waiting repeatedly for absent rows and verify visible rows together on two independent captures. The existing click/scroll/disconnect guards and recognition thresholds are retained. Test buttons temporarily minimize the main window and show the outcome after a non-START test. Production must remove the test buttons and runner after validation. Windows playtest remains required; no measured live speedup is claimed.

## Modifier video calibration — DEVELOPMENT TEST ONLY

The supplied Mission/Attack/Female menu recording revealed a scrollable list. This candidate bundles tight UI-only label and checkbox templates and uses a bounded, verified scroll routine shared by Reconnect and two isolated test buttons. See `guides/modifiers.txt`. Legacy 1920x1080, maximized English Roblox only; unsupported geometry/focus/unknown state blocks START. Time Trial ON, live Windows input and other screen sizes remain unverified. Profiles default OFF. Remove development test buttons before release.

## v1.5.2 source update

- Custom Macro Studio and TinyTask recording integration, multi-resolution Skip/Chest fallback, optional Female opening turn and Discord Details emoji cache. See `V152_DEVELOPMENT_STATUS.md` for scope and remaining limits.
- Move While Shifted: **Backwards** holds S in the existing Ability 5 movement stage. Optional Tap movement key every 1s; Stand emits no movement.
- Compact detection performance: cached prepared templates and conservative single-channel correlation bound before original full-color matching. Original thresholds, scale order and native detectors retained. TinyTask start hotfix and updated Female Raid skill/artifact guide included. Offline timing improved on the supplied 1366p video; Windows end-to-end timing still unverified.
- Original/Hybrid playback, reconnect and adaptive detection still require Windows validation. Auto Modifier remains a known issue.

## v1.5.1 changes

- Female Raid after Shift: priority Heatwave (4) → Skill 3 → Seismic Shock (5); unchanged 40-second Heatwave lock. Buff before Shift uses the real-cooldown detector; Black Flare is the entry marker with buffs on or off.
- Image Recognition is the default reconnect method. Shared UI templates from the supplied samples are included in every source distribution/build, and image mode requires no user screenshots or coordinate setup. Public/Gamepass modes do not require a PS Code; PS Code mode requires the user's own code. Reconnect remains opt-in. Previously calibrated Legacy setups and explicit method choices are preserved; unused legacy defaults migrate to Image Recognition. Shiki/custom routes not supported by Image Recognition can still use Legacy.
- Unicode-safe template loading, compact-resolution detection and anchored Roblox VN popup handling. Known issues: Auto Modifier is not stable; keep profiles off unless testing. Reward Analytics remains beta; exact Discord UI icons are not yet bundled. Windows click reliability and updater/EXE validation remain pending.

## Quick start — source test candidate

**v1.5.0 candidate:** Optional user-facing OpenCV Reward Analytics estimates, using existing glyph/panel/icon assets. No PyTorch requirement for this path; no new capture, scan acceleration or synchronous reward processing. Gem disabled pending positive label evidence; estimates are explicitly not confirmed totals. See guides/reward_analytics.txt. Independent label/quantity benchmark and Windows test remain pending.

**v1.4.9 candidate:** Optional pre-START modifier profiles (Mission/Attack/Female), image and coordinate Reconnect integration. No blind toggles: requires locally calibrated images, off by default. See guides/modifiers.txt. No real menu calibration or Windows playtest is claimed.

**v1.4.8 candidate:** Read-only Compatibility Check in Roblox settings and exported diagnostics, offscreen monitor selection fallback, reject untranslatable Windows client rectangles, and reject stale adaptive coordinate mapping. Legacy remains default. Secondary-monitor input, DPI and HUD still require Windows validation.

**v1.4.7:** Performance profiling and conservative review are complete. No measured runtime acceleration is claimed. Developer profiling, shadow pilot, forced Failsafe hotkey and manual debug image dumps are excluded from the distribution; archived P2 source preserves research. User Diagnostics remains under Detection only. Performance Mode, validated Hybrid AI path, Grid reward analytics, gameplay, thresholds and scheduler are retained. Existing user settings, assets and statistics are not deleted.

**Auto Update v1.4.6:** One-file EXE only; no source or Python required by users. Nonblocking installer preparation, 60-second Ready timeout, one alternate local launch after a silent timeout or early exit only when the first helper is confirmed stopped, cancel during preparation, parent-side diagnostics, repeated staged digest verification and verified rollback. If preparation fails, the current EXE stays intact; use Ready again or open the official release from the dialog. This requires a Windows build and real two-version update test. A user stuck on an older EXE may need one manual installation of v1.4.6.

**v1.4.6 completion:** Safe abandoned-reservation recovery uses an authorization journal and OS process-liveness evidence. A retained `.new` is reusable only after matching the current official release URL, size and SHA-256; otherwise a fresh verified download is required. Disk space is checked before download and before backup/replacement. Startup health now checks decoding of six bundled core images and the presence of the bundled updater. The worker clears failed-start reservations in memory. **Settings → Detection → Export Diagnostics** produces a shareable JSON report with categorized activity and handoff events, display dimensions and categorized health checks; it deliberately excludes raw logs, usernames, paths, settings, credentials and screenshots. Legacy or ambiguous locks are never deleted automatically; use the official EXE in a separate folder if recovery cannot be proven safe. A crash with no runnable EXE requires manual recovery from the official release or verified backup. The separate development overlay contains regression fixtures and a Windows validation workflow (no automatic production release). Windows CI and real two-version game-machine playtests remain pending.

**Female Raid loot addition (v1.4.6 candidate):** Crystal Necklace, Scarlet Blossom (existing `vessel` counter), Female Scars and Female Shard. Screenshot-derived templates use the existing OpenCV loot confirmation; Discord bot mode can register the supplied icons. Webhook-only mode has built-in emoji IDs for all four Female Raid special loot items; Settings > Discord > Loot emoji IDs can override them; when an inline emoji is unavailable, a second embed attaches the actual local loot artwork and counts, preserving the original screenshot. Special loot stays in the corresponding raid report, not in Dashboard Details. Counters retain the existing one-confirmed-kind-per-result semantics, not item quantity OCR. Low quality falls back to the normal artwork until genuine low-render samples exist. Offline samples are not an independent benchmark.

**Female Raid v1.4.5:** Removed the extra 40-second uncertainty guard. After interrupted Heatwave ACK, at least two fresh Ready observations spanning one second permit a retry; missing HUD, unknown and dark observations reset recovery evidence. Confirmed activation still locks Heatwave for 40 seconds. First/repeat ACK requirements and other raid routines are unchanged. Live playtest required.

**Extra Failsafe hotfix:** Level 1 keeps the original rescue. Level 2 triggers at twice the active mission/raid deadline if the round has not ended, interrupts rescue, verifies the Roblox menu / Leave / Confirm Leave sequence, and hands off to the existing Auto Rejoin route if enabled and configured. If Leave or Rejoin cannot be verified, the macro stops safely. This candidate has offline tests only; live Windows/Roblox verification remains outstanding.

**This source contains no prebuilt Windows EXE.** Extract to a separate folder, especially if you already have a working installation.

1. Install **Python 3.10+ on Windows** and check **Add Python to PATH**.
2. Double-click **`setup.bat`** once (internet connection required for dependencies).
3. Double-click **`run.bat`** to open the Beta application.
4. Optionally double-click **`build.bat`** to build `TheBumsMacro.exe` on Windows.

Reward Analytics (Beta) is available under Detection, off by default. The previous Grid research launcher and data remain in the archived v1.4.7 source and research projects, not active in this release candidate.

If the app does not open, run ` .venv\Scripts\python.exe main.py ` in a terminal from this folder to see any error messages.

**Beta caution:** Test with your existing setup backed up. Do not depend on the new reconnect, automatic update, or rollback during an unattended overnight session until tested on your Windows/Roblox installation.

## 1. Download the application

1. Open the [official Releases page](https://github.com/HuyHG245/TheBums_macro/releases/latest).
2. Expand **Assets** and download `TheBumsMacro.exe`.
3. Save the EXE in a folder you can write to, such as `Documents\TheBumsMacro`.
4. Launch it. Windows may request administrator consent because of the keyboard/mouse input requirements.

A prebuilt EXE does **not** require Python. Download only from the official repository.

## 2. Run from source

1. Install **Python 3.10+** for Windows and enable **Add Python to PATH**.
2. Download the repository with **Code → Download ZIP** and extract it, or clone it:

   ```powershell
   git clone https://github.com/HuyHG245/TheBums_macro.git
   cd TheBums_macro
   ```

3. Double-click **`setup.bat`** to create a Python environment and install dependencies.
4. Double-click **`run.bat`** to launch the app.

Please use **Windowed Screen, not Fullscreen** for Roblox. The optional Adaptive Resolution setting can capture the Roblox client area on supported Windows configurations.

## 3. Build the Windows EXE

Double-click **`build.bat`** to make the self-contained `TheBumsMacro.exe` in the project directory and `dist`.

For a folder-based distribution run:

```powershell
.\build.bat onedir
```

The build uses PyInstaller and embeds the `image/` templates, `guides/` and the local `updater.ps1` helper. Folder-based builds must remain together. The build may request UAC approval at launch; it does not bypass Windows security.

## 4. Updating the application

Click **Updates** in the main window to compare your installed version with the latest GitHub Release.

For a future release that ships the verified Update Manager, the app can download and verify a new EXE and install it without manual ZIP extraction. **It can install immediately before the first Start in a fresh app session, or after an explicit Stop and full worker exit. It cannot install during an active, paused, reconnecting, rescuing or unexpectedly ended session.** Downloads can be prepared in advance.

In **Settings → App → Update Manager**, choose whether to enable **Automatic Updates**, **Auto Download** and **Install automatically when safely idle** or **Ask before installing**. Automatic Updates start **OFF** by default.

Update transactions retain the previous EXE for rollback if the newly installed EXE fails its startup check. Failed builds are recorded to avoid repeated automatic reinstalls. **Update History** shows the last 20 records. Real-world verification is required before depending on these capabilities.

If a release does not provide a verifiable Windows EXE asset with SHA-256, the application refuses automatic installation and offers the release page instead.

## 5. Personal settings and troubleshooting

Your personal data normally lives in **`Documents\The Bums`**, separately from the application executable. This includes configurations, statistics, user-created macros, diagnostics and local settings.

For common problems:

- Python missing: install Python 3.10+ and run `setup.bat` again.
- Build failed: check the terminal output and install dependencies with an internet connection.
- Screen recognition problems: use **Settings → Detection → Run Diagnostics** and save its local report.
- Unexpected macro errors: inspect the locally saved **Error Snapshots** (private PS code screens are not captured).
- Failed update: check **Update History** and see if the previous executable was restored.

Do not share private server codes, bot tokens, webhooks, or your personal configuration files publicly.

## 6. Official links

- [Repository](https://github.com/HuyHG245/TheBums_macro)
- [Latest release](https://github.com/HuyHG245/TheBums_macro/releases/latest)
- [Issue tracker](https://github.com/HuyHG245/TheBums_macro/issues)

**The Bums Macro — keyboard/mouse automation only.**

## Hybrid AI (Beta) — source development option

A local, CPU-only Hybrid AI verification integration is available in this
working source tree. **Standard/OpenCV recognition is still the default**;
existing `image/` templates and all gameplay macros are preserved. The Beta
option only considers borderline candidates in Retry, Loot and Image Reconnect.
It uses no API or cloud inference. Existing OpenCV recognition images remain unchanged.

**Background Mode — In Development:** The toggle in **Settings → Roblox** is
visible but disabled (cannot be switched on). It is disabled for gameplay and
old saved settings/presets cannot re-enable it. Windows testing showed that
Roblox could be captured while unfocused but did not accept tested keyboard,
click or camera messages. **Standard Mode** is the supported choice. The
experimental Background Input Diagnostics interface and module have been
removed from this source release. Ordinary **Settings → Detection → User
Diagnostics** remains available.

**No trained, gameplay-validated ONNX model is bundled in this source version.**
Users can opt in via Settings > Detection > Recognition Engine. Until an
independently verified model is installed, the UI explicitly displays
Standard/OpenCV ACTIVE and Opt-in pending. The opt-in preference is saved;
restart or toggle off/on with the macro stopped to retry model initialization.
No unvalidated model is enabled. Standard/OpenCV continues to work. Model training uses **one shared model for all users**, not
one model per machine. Training utilities, regression fixtures and research reports are retained in the separate development archive, not in this runtime source tree.

**When a verified shared model is released**, it will be shipped with the app.
`setup.bat` will automatically install its CPU runtime for source users;
`build.bat` will automatically embed both the model and its CPU runtime into
Windows EXE releases. End users will not install or train model files manually.
No API, cloud inference or user training is involved. Standard/OpenCV and
original recognition PNGs remain supported.

## Settings navigation and session tools (development build)

**Settings** replaces the Dashboard inside the same main window and provides a
left sidebar: **Keybinds, Macros, Recovery, Roblox, Detection, Discord, App**.
Select **Settings → Macros → Session Analytics** for an in-page overview of
recorded sessions, completed and failed runs, completion rate, reconnects,
errors, a recent-session chart and session list. The local journal is bounded;
these are the *recorded events* available on this machine, not guaranteed
all-time server statistics. A last session with 0 runs can be normal even when
the totals from earlier sessions are nonzero.

Select **Settings → Macros → Config Presets** to save, apply, duplicate, rename
and delete named presets without opening another window. New local presets
capture the full `settings` snapshot, including all macro timing overrides,
Recovery, Detection, Discord, Roblox, Keybinds and App options. **Local preset
storage also contains private PS codes and credentials**: treat the saved
`config_presets.json` as sensitive, just like your normal settings file.
Older macro-only presets remain readable. Stop the macro before applying or
changing presets; a second click confirms overwrite and delete.

**Offline preset sharing:** select a saved preset and click **Generate Share Code**
then **Copy Code**. Send the self-contained `TBP1...` text to the recipient;
no account, server or API is required. They paste it into the same page and
click **Import Code**, then can select **Apply**. Repeated imports receive
independent names. The code includes portable options but *never* includes
private PS codes, Discord bot tokens, webhook URLs, Discord user/channel IDs,
window geometry or a device's retry-scale cache. Import never auto-applies.
Applying an imported preset disables Auto Reconnect until checked locally;
existing private credentials on the recipient's computer are not overwritten.
Code checksums detect accidental corruption, **not impersonation**; accept codes
only from people you trust. Codes may be long because they contain the settings.
Custom macro script files and replacement recognition images are not settings
and are not included in the share code.

**Image Reconnect:** the original Reconnect-button flow remains supported.
For a Leave-only disconnect, OpenCV confirms the Leave dialog and button,
then accepts either Roblox Home **or directly the Attack on Titan Revolution
game detail page**; the correct route proceeds through the blue triangle Play
button to Slot A and the existing server/mission steps. These branches have
been simulated without Windows; actual Roblox behavior must still be tested.

**Settings → Detection** contains recognition settings and diagnostics.
**Settings → Roblox** contains monitor selection, adaptive resolution,
Performance Mode and **Background Mode (In Development, disabled)**. Keep Roblox
in **Windowed** mode for normal macro use.

**Testing status:** The inline Settings pages have passed a virtual-display
Tkinter smoke test and pure-data tests in a non-Windows development environment.
Actual Roblox input, capture, updates, notifications and crash recovery still
need Windows-level verification before being considered production ready.

## Stability / Shared Scan (v1.4)

**Background input remains unavailable.** The Background Mode switch is labeled
*In Development*, is non-interactive, and cannot be enabled using old
configuration files or imported presets. User-triggered Background Input
Diagnostics and the unused experimental diagnostic module are not distributed.

**Shared Screenshot / Smart Scan:** The passive Retry and Reconnect watchdog
continues to use a single capture per polling cycle. Its normalized BGR frame
can now also be reused by the foreground *non-decisive* Retry and Disconnect
scans if it is less than 180 ms old and matches the current capture geometry.
Any Retry verification just before clicking, mission start verification and
Reconnect step/state verification still take a **fresh capture**, never the
shared cache. Performance Mode adjusts polling frequency; pausing and active
Reconnect also reduce the passive scan rate. Diagnostic reports show the count
of shared frames published and reused. This is a conservative optimization,
not a complete replacement of every screenshot call in the macro.

**Macro Health Monitor:** Script-stage/step changes are tracked separately
from countdown redraws. If a running mission shows no step change for 210
seconds, or a Reconnect stage shows no step change for 130 seconds, the monitor
logs one warning, records a health event and attempts an existing protected
error snapshot. Idle waiting and Pause are excluded. This diagnostic **does not
invent recovery clicks or restart Roblox**, and is not proof that the game
responded to any key. Existing mission failsafe, Retry, and Reconnect logic
remains responsible for actual recovery.

**Validation:** Existing recognition tests and additional in-memory
state/cache/safety tests were run on Linux. Windows/Roblox gameplay
compatibility has not been established for the new performance changes.


## Settings & Analytics UI responsiveness (2026-11-22)

Settings is now a page inside the main application window. Returning to the
Dashboard hides the existing Settings widgets instead of destroying and
recreating all nine pages. Switching tabs preserves scroll position and avoids
full-page slide redraws. Rebuilding the Settings interface is still intentional
when the theme changes. Session Analytics avoids redrawing unchanged history,
and hovering a bar in **Results by Session** displays that session's Completed,
Failed, total results, macro and start time directly on the chart (no new
window). These behaviors were tested on a Linux virtual Tk display; final
rendering on Windows should be checked during normal beta use.

### Private Server Code (PS Code)

The PS Code field in Recovery > Reconnect accepts mixed-case letters and digits.
Use **Show PS Code** to visually check the exact code; it starts masked.
PS Code is saved locally and excluded from shared preset codes and diagnostics.
Image Reconnect now types each alphanumeric character with explicit key-down/up
and a short delay to reduce missed characters on Roblox. Entry still requires
Roblox to have focus in Standard Mode.

### Reward Analytics — current candidate and historical research

The previous PyTorch Grid review launcher is archived in v1.4.7. This candidate uses the optional OpenCV-only user-facing estimates, not the research environment variable or review log collection.


## Auto Update reliability (v1.4.1)

The official one-file Windows EXE supports bounded download retries, in-session HTTP Range resume, progress, cancellation, verified staging and safe-idle-gated installation. The installer rechecks the SHA-256 digest and uses a transaction-specific startup marker. Source and onedir builds use manual downloads. A stale update reservation requires confirmation that all macro and installer processes have exited before manual cleanup. Windows end-to-end playtest is required.

### v1.5.0 candidate — foreground / popup protection
- Standard Windows macro input checks the verified Roblox HWND and process ID before key-down, cursor movement and click. No new screenshot, worker, threshold, scheduler or input cadence change in the normal focused path.
- When a running macro loses foreground, Windows SetForegroundWindow is attempted at most twice per episode (two episodes per 30 seconds). A recovered keyboard action can continue; stale absolute coordinates are refused. Clicks require the actual cursor hit target to belong to Roblox. Persistent/unsafe input stops the run and sends the existing error webhook if enabled. No foreign popup is dismissed. Pause and Stop are respected; key-up cleanup remains unchanged. Rebind is allowed only during existing reconnect.
- The input check reduces risk of commands being sent outside Roblox; it is not a guarantee against visual occlusion, focus races, or a game-side failure. Standard Windows input is not isolated window capture. If a popup obscures a needed game region, recognition may still fail. Use Windows Do Not Disturb and close notification-generating apps for overnight runs.
- Offline tests use simulated window/focus APIs and HUD replay. Real Windows focus restoration and popup playback remain unverified. No change to Reward Analytics: the supplied multipart archive is incomplete (.004 only); Gold/Gem/EXP work remains pending.

### v1.5.5 TinyTask Native Input & Playback Reliability test candidate
See `developer/V155_TINYTASK_NATIVE_INPUT_RELIABILITY.md` for recording input changes, recovery settings and Windows test instructions. In Smart handoff, the recognized result-screen opening click block can fall back to one verified native Retry without shortening the recording's loading interval. Optional in-memory desktop/client scaling, progress checkpoint, verified missed-Shift recovery and timeout rejoin are configured inside the recording editor. Original `.rec` bytes are preserved.


### v1.5.6 test candidate — Attack Titan Raid Blood Awakening Optimized

Select the built-in Optimized macro directly in Settings > Macros > Abilities. Native Skip and slot-2 Chaos recognition start the exact extracted opening (D-D, 1, 2, Shift, Seismic Shock) without TinyTask loading time. After verified Colossal form, Skill 5 Seismic Shock is sent on Ready without the original fixed Shift gap; two fresh cooldown observations are required before the native visual scheduler takes over (4 > 5 > 3; confirmed 40s Heatwave lock). The built-in Guide lists the exact required layout, memories and artifacts. No recording import required. Existing modes remain available. Windows playtest required; see developer/V156_ATTACK_BLOOD_OPTIMIZED_HANDOVER.md.
