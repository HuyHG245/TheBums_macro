# Attack Blood Meteoric Rain real in-raid icon hotfix (v1.5.5)
Baseline: TheBums_v1.5.5_Attack_Blood_Meteoric_Rain_Update.zip.
- User-supplied 64x55 in-raid Ready crop: aligned at x=9, y=5 in the existing 80x85 slot template; normalized correlation against old template was 0.990158. Replace those pixels losslessly in PNG; retain the existing border/key label to preserve geometry. Guide standalone icon is the exact new crop; full five-slot layout remains unchanged.
- No runtime Python changes: the current loader reads the updated asset. Existing user asset_override for this filename takes precedence. No configuration, input, cooldown threshold, scheduler, AI or other macro changes.
- Focused tests: 79 passed, 5 skipped (private HUD fixtures absent); attack blood, raid result and shared input suites. Four new tests include exact pixel equality and HUD at 80/100/120% with synthetic cooldown and missing/dim-only negatives. No real Meteoric Rain cooldown image or Windows playtest; full regression not run.
- Python AST syntax: 109/109. No source files deleted. No GitHub changes.
