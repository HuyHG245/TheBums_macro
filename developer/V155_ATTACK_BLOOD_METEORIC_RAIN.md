# Attack Blood Meteoric Rain update (v1.5.5)
Baseline: Single Dash Route Update.
- New full before-shift guide and Meteoric Rain ready template from user-supplied 616x130 image. Flash Bang fallback template from same image; original retained.
- Skill 4 before shift is Meteoric Rain; unchanged native opening and after-shift priority 4 > 5 > 3. Existing flash_to_chaos_delay config key retained for compatibility.
- No real Meteoric Rain cooldown capture supplied. Production detector uses slot-local peripheral icon matching, reduced brightness and bright countdown evidence, not the old Chaos dark template. Two fresh positive observations after cast still mandatory. Simulated cooldowns are not real gameplay validation.
- Focused tests: 62 passed, 5 skipped (missing private fixtures), test_attack_blood_update.py and test_raid_result_v155.py. Full regression and Windows playtest not run.
- No baseline files deleted, no AI model or other macro changes, no GitHub changes.
