# v1.5.5 Attack Blood Single Dash Route

Baseline: TheBums_v1.5.5_Attack_Blood_Fritz_Route_Fast_ACK_Hotfix.zip

Verified Flash Bang entry -> configurable 3.0s guarded wait -> one native Right Dash (D-D) -> Skill 2 -> optional configurable 0.0s wait -> visually ready Chaos (4) -> two fresh positive cooldown frames -> native Shift (5) -> 4 > 5 > 3. No camera or back dash. Old opening timing keys are ignored on config load; Fritz timing is unchanged.

Only attack_blood_opening changed among top-level runtime functions. Configuration schema, labels, guide and README updated. Native Skip, terminal/retry, chest, Shift and scheduler code unchanged. No model or asset changes.

Validation: Python syntax 109 files passed. Focused pytest: 89 passed, 5 skipped (private fixture overlay unavailable), 12.38 seconds. Suites: attack_blood_update, config_followup, raid_result_v155, shared_input_v1514, female_priority_435. Full regression not run; no Windows/Roblox live test. Timing is a target; guarded scan/input may add latency. No GitHub changes.
