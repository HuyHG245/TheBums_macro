The Bums Macro - Recording UI + Attack Rescue Patch

Main changes in this patch:
1. TinyTask recording editor wording is rewritten to be easier to understand.
   - "Options" -> "Overview & options"
   - "Timeline" -> "Event timeline"
   - "Import .rec" -> "Import TinyTask .rec"
   - "Guide" -> "How it works"
   - Detailed explanations are shown under each recording option.

2. Added a new recording setting:
   recording_rescue: off | attack_shift

   UI label:
   "If recording gets stuck late in raid"

   Purpose:
   If an Attack-profile raid recording fails late, or playback ends without a
   verified result, the macro can scan for Attack/Blood human-form HUD or
   Colossal HUD and switch to native shift/colossal combat.

3. Validation rules:
   - Only available for recording macros.
   - Only valid with native_profile: attack.
   - Only valid for raid recordings.
   - Disabled for manual-only playback.

Recommended test path:
1. Open Settings > Macros > your recording.
2. Go to "Overview & options".
3. Set Native helper profile = attack.
4. Set If recording gets stuck late in raid = attack_shift.
5. Save / Apply.
6. Test a normal run first.
7. Then test a failure scenario where the recording reaches late raid / shift area
   but does not complete cleanly.

Important limitation:
This rescue is intentionally conservative. It does NOT blindly guess Retry.
It only takes over if it can positively detect a compatible Attack shift /
Colossal state on the live screen.

SUPERSEDED RESCUE DETAILS: see developer/V155_TINYTASK_READABLE_UI.md.
The current safety gate requires confirmed Colossal form; it does not force a
human-form Shift or take over on focus/geometry errors. Friendly labels replace
raw dropdown codes, but stored .tbmacro metadata values are unchanged.
