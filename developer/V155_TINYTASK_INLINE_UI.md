# v1.5.5 — TinyTask Inline Recording UI

Baseline: TheBums_v1.5.5_TinyTask_Recording_Compatibility_Update.zip.

- Embed recording options, Timeline, event editor, resolution conversion controls and Step Debugger in the existing Custom Macro Editor subpage. No new Toplevel for these tools. File pickers, confirmations, and the generic Version History tool still use their existing dialogs.
- Import is non-executing. New imports default to Manual (Original, native actions disabled); verify actual source desktop resolution, then select profile. Existing saved metadata restored when opened. Mission disallows raid chest/cutscene; Manual disallows native reconnect/chest/hybrid. Save validates options automatically and persists metadata without modifying original recording bytes.
- Keep timeline copy changes when navigating between Options/Timeline/Debugger; Save copy exports edits, reimport deliberately to use them. Export original is byte-preserving. Resolution conversion exports a separate copy.
- No changes to playback runtime, parser, native game control, AI, or version number. Known binary encoding limitations are unchanged.

## Validation
Python 3.13.5; focused Tk/Xvfb and recording/studio/input suite: 140 passed, 4 skipped. Three new Tk integration tests passed (mock Settings owner, real recording parser and widgets, no live input): inline import/profile validation, timeline/debugger/navigation/byte-identical export, save/reopen preservation. No full regression or Windows/Roblox live testing; Linux Tk widget tests do not establish Windows layout fidelity.
