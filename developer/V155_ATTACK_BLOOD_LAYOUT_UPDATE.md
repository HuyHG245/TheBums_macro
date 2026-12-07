# v1.5.5 Attack Blood Before Shift layout update

Baseline: TheBums_v1.5.5_Attack_Blood_Fast_Detect_Hotfix.zip.
- Replaced full Before Shift guide layout with user-supplied 415x87 image; refreshed individual Flash Bang, Chaos and Shift guide crops. Skill 1 and 3 are recommended, not recognition requirements.
- Refreshed runtime Flash Bang template from slot 2. Retained calibrated Chaos ready/cooldown templates and stable Shift/key-label geometry: the new ready Chaos crop has fewer usable gold pixels at reduced scale and failed one existing synthetic test. No thresholds weakened. The historical unused slot-3 fallback template is retained; production uses stable HUD geometry.
- No runtime Python logic changes. After Shift priority remains 4 > 5 > 3, no Skill 1. All native behaviors and locked modes remain unchanged.
- Targeted tests: 14 passed, including the prior screenshot and cropped actual cooldown video frame (private local fixtures not distributed), three synthetic scales of the new layout, and changed slot 1/3 interiors. Full regression and Windows live playtest not performed for this asset update.
