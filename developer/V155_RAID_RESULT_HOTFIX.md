# v1.5.5 Raid Result Classification Hotfix

Baseline: TheBums_v1.5.5_Attack_Blood_Before_Shift_Layout_Update.zip.

- New distinct templates are derived from user-supplied heading crops. The full heading AND first word must match in the central upper ROI across supported scales. Shared COMPLETED suffix is not sufficient. Missing templates or ambiguity cause abstention. No AI model changes.
- All existing raid-counting modes (including custom type: raid) use the same strict visual outcome. Outskirts and other modes that the baseline counts as Mission retain Mission semantics. Native combat and Retry click verification remain intact. Legacy suffix matching may still suspend combat as safety evidence but cannot decide a Raid result.
- Normal/low-quality and fast/recording paths share classification. Fast mode uses the already-verified pre-click frame. Different class observations in one multi-frame scan cause Unknown. A clear final pre-click observation can resolve a missing earlier observation but not a conflicting one.
- One outcome and webhook per raid cycle within the worker session, including Retry cancellation/recovery; per-kind dedup of native Retry loot. A new cycle receives a new result. Starting a new worker session on an old result screen can still re-read that screen, as in the baseline; no persistent result fingerprint or historical counter rewrite. Raid script addwin/addlose no longer directly increments a result; verified heading at Retry is authoritative. Mission script functions are unchanged.
- Unknown is logged and journaled separately, shown in Session Analytics details and Session Explorer/CSV. Win rate uses only Completed + Failed. Existing historical counters and history are not corrected retroactively. Existing loot matching and reward observer are retained; failed raids can yield real rewards.
- Attack Blood layout, Chaos verification and 4 > 5 > 3 scheduler remain unchanged. Female Raid Blood Awakening and Outskirts Blood Awakening stay locked. No GitHub or EXE publication.

Validation: see V155_RAID_RESULT_REGRESSION.txt. Offline real retreat screenshot plus supplied victory crop (synthetic placements/scales); full victory screenshot and live Windows/Roblox playtest unavailable. Original full screenshot is not bundled. Source integrity gate is not live gameplay validation.
