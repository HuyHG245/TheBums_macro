"""Pure post-Shift scheduler for the two Blood Awakening raids.

One observation / one action at most per tick; game input is owned by main.
Heatwave's two observed cycles are kept separate from the activation attempt.
"""
from dataclasses import dataclass


@dataclass
class StableIcon:
    value: bool = True
    candidate: bool | None = None
    since: float = 0.0
    frames: int = 0

    def invalidate(self):
        self.candidate = None
        self.frames = 0

    def observe(self, value, now, stable_for, min_frames):
        if self.candidate != value:
            self.candidate, self.since, self.frames = value, now, 1
        else:
            self.frames += 1
        if (value != self.value and self.frames >= min_frames
                and now - self.since >= stable_for):
            self.value = value
            return value
        return None


class BloodSkillScheduler:
    """Preserves independent timers and gives Heatwave bounded activation priority.

    ``seismic`` may be a verified ready/not-ready observation, or None when
    no Seismic Shock template is available. False means no positive ready
    evidence, not verified cooldown. None preserves the old skill-5 timer.
    """
    priority = ('4', '5', '3', '1')

    def __init__(self, intervals, now, stable_for=.35, min_frames=3,
                 retry_interval=.5, action_gap=.12,
                 recovery_ready_hold=None, seismic_stable_for=None,
                 seismic_retry_interval=None, nonblocking=False, female_strict=False,
                 female_ready_watchdog=0., female_visual_three=False, female_heat_lock=0., female_fast_visual=False,
                 female_heat_priority=False, female_repeat_ack_frames=1,
                 female_ack_ready_gap=1., female_ack_window=None, enable_skill1=True, visual_three=False,
                 female_five_first=False):
        self.visual_three = bool(visual_three)
        self.female_heat_priority = bool(female_heat_priority)
        self.female_five_first = bool(female_five_first)
        self.female_repeat_ack_frames = max(1, int(female_repeat_ack_frames))
        self.female_ack_ready_gap = float(female_ack_ready_gap)
        self.female_ack_window = female_ack_window
        self.female_dark_count = 0
        self.female_dark_at = None
        self.female_ack_frame_at = None
        self.female_ack_expired = False
        self.female_fast_visual = bool(female_fast_visual)
        self.female_heat_lock = float(female_heat_lock)
        self.female_heat_unlock_at = now
        self.female_strict = bool(female_strict)
        self.female_visual_three = bool(female_visual_three)
        self.female_ready_watchdog = float(female_ready_watchdog)
        self.female_ready_since = None
        self.female_ready_frames = 0
        self.female_watchdog_attempts = 0
        self.intervals = {slot: float(intervals[slot]) for slot in (('5', '3') if self.female_strict or not enable_skill1 else ('5', '3', '1'))}
        self.priority = ('4', '5', '3', '1') if enable_skill1 else ('4', '5', '3')
        if self.female_strict:
            self.priority = ('4', '5', '3') if self.female_five_first else ('4', '3', '5')
        self.female_retry_safe = True
        self.female_last_observation = None
        self.female_press_at = None
        self.female_five_streak = 0
        self.post_cutscene_pending = False
        self.post_cutscene_dark_frames = 0
        self.post_cutscene_observed_at = None
        self.ready_at = dict.fromkeys(self.intervals, now)
        self.stable_for = float(stable_for)
        self.min_frames = int(min_frames)
        self.retry_interval = float(retry_interval)
        self.action_gap = float(action_gap)
        # Optional Female Raid playtest policy. A prolonged, continuously
        # observed bright slot permits one reactivation attempt, NOT a claim
        # that the two cooldown cycles were observed.
        self.recovery_ready_hold = recovery_ready_hold
        self.recovery_needed = False
        # Female-only: a pending visual confirmation is not an exclusive lock.
        self.nonblocking = bool(nonblocking)
        self.last_slot = None
        self.seismic_stable_for = (self.stable_for if seismic_stable_for is None
                                   else float(seismic_stable_for))
        self.seismic_retry_interval = (self.retry_interval if seismic_retry_interval is None
                                       else float(seismic_retry_interval))
        self.seismic_slow_retry = (max(1.5, self.retry_interval) if seismic_retry_interval is None
                                   else max(.75, self.seismic_retry_interval))
        self.heat = StableIcon()
        self.seismic = StableIcon(value=False)
        self.seismic_visual = False
        self.seismic_pending = False
        self.seismic_retry_at = now
        self.seismic_sent_at = None
        self.stage = 'activation_pending'
        self.attempted = False
        self.heat_attempts = 0
        self.seismic_attempts = 0
        self.retry_at = now
        self.next_action = now
        self.confirmed_activations = 0
        self.completed_cycles = 0
        self.last_event = None
        self.last_hud_at = None
        self.require_fresh_heat = False
        self.last_heat_at = None
        self.interrupted_heat_phase = None
        self.max_observation_gap = max(2.0, 3 * self.stable_for)

    def mark_cutscene(self):
        """Female-only resume barrier; preserve confirmed Heatwave and timers."""
        if self.female_strict and self.female_heat_lock > 0 and not self.female_five_first:
            self.post_cutscene_pending = True
            self.post_cutscene_dark_frames = 0
            self.post_cutscene_observed_at = None

    def _post_cutscene_observe(self, now, hud, skill3, observed_at):
        if not self.post_cutscene_pending:
            return
        stamp = now if observed_at is None else observed_at
        previous = self.post_cutscene_observed_at
        if not hud or not 0 <= now-stamp <= .5 or skill3 is not False:
            self.post_cutscene_dark_frames = 0
            self.post_cutscene_observed_at = None
            return
        if previous is not None and stamp <= previous:
            return
        if previous is None or stamp-previous > 1.0:
            self.post_cutscene_dark_frames = 0
        self.post_cutscene_observed_at = stamp
        self.post_cutscene_dark_frames += 1
        if self.post_cutscene_dark_frames >= 2:
            self.post_cutscene_pending = False
            self.last_event = 'Female Raid: post-cutscene Skill 3 cooldown verified; Skill 5 permitted'

    def interrupt_heat(self):
        if self.stage != 'activation_pending' or self.attempted or self.interrupted_heat_phase is not None:
            self.recovery_needed = True
        self.heat.invalidate()
        self.require_fresh_heat = True
        if self.stage == 'activation_pending' and self.attempted:
            self.attempted = False
            self.heat_attempts = 0
            self.interrupted_heat_phase = 0
            self.last_event = 'Heatwave attempt interrupted; toggle held until two observed cycles'
        elif self.interrupted_heat_phase is not None:
            self.interrupted_heat_phase = 0

    def observe(self, now, *, hud, heatwave=False, seismic=None, skill3=None, observed_at=None):
        if self.female_strict:
            if self.female_heat_lock > 0:
                return self._observe_female_timed(now, hud, heatwave, seismic, skill3, observed_at)
            return self._observe_female(now, hud, heatwave, seismic, skill3)
        self.last_event = None
        # Never bridge a key attempt across an unobserved interval. An icon
        # absent after a cutscene/pause is not evidence of the old key's effect.
        gap = (self.last_hud_at is not None and
               now - self.last_hud_at >= self.max_observation_gap)
        if not hud or gap:
            self.interrupt_heat()
            self.seismic.invalidate()
            self.last_hud_at = None
            self.last_heat_at = None
            if not hud:
                return None
        self.last_hud_at = now
        self.seismic_visual = seismic is not None
        if self.seismic_visual:
            self.seismic.observe(bool(seismic), now, self.seismic_stable_for, self.min_frames)
            if (self.seismic_pending and self.seismic.candidate is False
                    and self.seismic.frames >= self.min_frames
                    and now - self.seismic.since >= self.seismic_stable_for):
                self.seismic_pending = False
                self.seismic_attempts = 0
                self.seismic_retry_at = now
                self.last_event = 'Seismic Shock ready icon no longer observed; cooldown unverified'
        else:
            self.seismic.invalidate()
            self.seismic.value = False
            self.seismic_pending = False
        if heatwave is None:
            if self.interrupted_heat_phase is not None:
                self.interrupted_heat_phase = 0
            if (self.last_heat_at is not None and
                    now - self.last_heat_at >= self.max_observation_gap):
                self.interrupt_heat()
            self.heat.invalidate()
            self.require_fresh_heat = True
            edge = None
        else:
            if (self.last_heat_at is not None and
                    now - self.last_heat_at >= self.max_observation_gap):
                self.interrupt_heat()
            self.last_heat_at = now
            edge = self.heat.observe(bool(heatwave), now, self.stable_for, self.min_frames)
        if (self.require_fresh_heat and self.heat.frames >= self.min_frames
                and now - self.heat.since >= self.stable_for):
            self.require_fresh_heat = False
        # Fallback only after evidence was interrupted. Never infer cooldown
        # from a missing HUD or an unknown/dim slot. Stable ready dwell is a
        # bounded retry heuristic; leave cycle/activation counters untouched.
        if (self.recovery_ready_hold is not None and self.recovery_needed
                and (self.interrupted_heat_phase is not None or self.stage == 'second_hidden'
                     or (self.nonblocking and self.stage in ('first_visible', 'true_ready')))
                and heatwave is True and self.heat.frames >= self.min_frames
                and now - self.heat.since >= self.recovery_ready_hold
                and now >= self.next_action):
            self.interrupted_heat_phase = None
            self.stage = 'activation_pending'
            self.attempted = False
            self.heat_attempts = 0
            self.retry_at = now
            self.recovery_needed = False
            self.last_event = 'Heatwave recovery: prolonged verified ready; retry without claiming cooldown cycles'
            return '4'
        if self.interrupted_heat_phase is not None:
            # A key may have succeeded before HUD loss. Require a complete
            # dark/bright/dark/bright sequence; never guess from elapsed time.
            phase = self.interrupted_heat_phase
            stable = (heatwave is not None and self.heat.frames >= self.min_frames
                      and now - self.heat.since >= self.stable_for)
            if stable and bool(heatwave) == (phase % 2 == 1):
                self.interrupted_heat_phase += 1
                if self.interrupted_heat_phase == 4:
                    self.interrupted_heat_phase = None
                    self.completed_cycles = 2
                    self.retry_at = now
                    self.recovery_needed = False
                    self.last_event = 'Heatwave resynchronized after two observed cycles'
                    return '4' if now >= self.next_action else None
        elif self.stage == 'activation_pending':
            # Do not count a key press as an activation. Confirm a stable
            # hidden icon while HUD is observable, following an actual attempt.
            if self.attempted and edge is False:
                self.stage = 'first_visible'
                self.completed_cycles = 0
                self.confirmed_activations += 1
                self.attempted = False
                self.heat_attempts = 0
                self.recovery_needed = False
                self.last_event = 'Heatwave activation CONFIRMED; first cooldown started'
            else:
                # Give timer skills a turn between repeated failed attempts even
                # when a slow capture loop is longer than the retry interval.
                yield_retry = (self.nonblocking and self.heat_attempts >= 2
                               and self.last_slot in ('4', '5')
                               and any(now >= self.ready_at[k] for k in ('3', '1') if k in self.ready_at))
                if (heatwave and self.heat.value and now >= self.retry_at
                        and now >= self.next_action and not yield_retry
                        and not self.require_fresh_heat):
                    return '4'
                # A genuinely unobserved ready icon must not starve every
                # other skill indefinitely. Wait out the debounce, but retain
                # priority immediately when Heatwave becomes visible again.
                # Give an initial key and one prompt retry exclusive priority.
                # Further retries are paced, and other skills can run between them.
                # Unknown observations never hold the entire scheduler hostage.
                if (not self.nonblocking and heatwave is not None and self.heat_attempts < 2 and
                        (heatwave or self.attempted or self.heat.value
                         or self.heat.frames < self.min_frames
                         or now - self.heat.since < self.stable_for)):
                    return None
        elif self.stage == 'first_visible' and edge is True:
            self.completed_cycles = 1
            self.stage = 'second_hidden'
            self.last_event = 'Heatwave first cooldown ended; do not press Skill 4'
        elif self.stage == 'second_hidden' and edge is False:
            self.stage = 'true_ready'
            self.last_event = 'Heatwave second cooldown started'
        elif self.stage == 'true_ready' and edge is True:
            self.completed_cycles = 2
            self.stage = 'activation_pending'
            self.attempted = False
            self.retry_at = now
            self.heat_attempts = 0
            self.recovery_needed = False
            self.last_event = 'Heatwave second cooldown ended; awaiting activation confirmation'
            return '4' if now >= self.next_action else None
        if now < self.next_action:
            return None
        # Don't start a lower animation while a possible higher-priority
        # ready edge is being debounced.
        if not self.nonblocking and self.stage == 'true_ready' and heatwave:
            return None
        if self.seismic_visual:
            if seismic:
                yield_retry = (self.nonblocking and self.seismic_attempts >= 2
                               and self.last_slot in ('4', '5')
                               and any(now >= self.ready_at[k] for k in ('3', '1') if k in self.ready_at))
                if (not yield_retry and self.seismic.value and self.seismic.frames >= self.min_frames
                        and now - self.seismic.since >= self.seismic_stable_for
                        and now >= self.seismic_retry_at):
                    return '5'
                if not self.nonblocking and self.seismic_attempts < 2 and not (self.visual_three and now < self.seismic_retry_at):
                    return None
            if (not self.nonblocking and not seismic and self.seismic_pending and self.seismic_sent_at is not None
                    and now - self.seismic_sent_at < max(.25 if self.seismic_retry_interval < self.retry_interval else .5, 2*self.seismic_stable_for)):
                return None  # brief confirmation grace; never block indefinitely
        elif now >= self.ready_at['5']:
            return '5'
        for slot in ('3', '1'):
            if slot in self.priority and now >= self.ready_at[slot] and (slot != '3' or not self.visual_three or skill3 is True):
                return slot
        return None

    def observe_female_heat_ack(self, now, *, hud, heatwave, observed_at=None):
        """Consume slot evidence tied to a sent key and a newly captured frame.

        Native Female runtime requires two distinct dark frames for subsequent
        activations; the first activation retains immediate strong-dark ACK.
        Never count an old frame, a duplicate observation, or an expired key.
        """
        self.last_event = None
        frame_at = now if observed_at is None else observed_at
        previous = self.female_last_observation
        if self.stage != 'await_first_dark' or not self.attempted:
            return False
        if self.female_press_at is None or frame_at < self.female_press_at:
            return False
        if self.female_ack_frame_at is not None and frame_at <= self.female_ack_frame_at:
            return False
        if observed_at is not None and (frame_at > now or now - frame_at > self.female_ack_ready_gap):
            hud, heatwave = False, None
            frame_at = now
        self.female_last_observation = frame_at
        self.female_ack_frame_at = frame_at
        if (not self.female_ack_expired and self.female_ack_window is not None and
                frame_at - self.female_press_at > self.female_ack_window):
            self.last_event = 'Heatwave: ACK window expired; rechecking Ready'
            self.female_ack_expired = True
            self.female_retry_safe = False
            self.female_ready_since = None
            self.female_ready_frames = 0
            self.female_dark_count = 0
            self.female_dark_at = None
        if hud and heatwave is False and not self.female_ack_expired:
            self.female_ready_since = None
            self.female_ready_frames = 0
            required = self.female_repeat_ack_frames if self.confirmed_activations else 1
            if (self.female_dark_at is None or
                    frame_at - self.female_dark_at > self.female_ack_ready_gap):
                self.female_dark_count = 0
            self.female_dark_count += 1
            self.female_dark_at = frame_at
            if self.female_dark_count < required:
                self.last_event = f'Heatwave: verifying new cooldown ({self.female_dark_count}/{required}); no toggle'
                return False
            self.confirmed_activations += 1
            self.attempted = False
            self.stage = 'heat_locked'
            self.female_heat_unlock_at = now + self.female_heat_lock
            self.female_dark_count = 0
            self.female_dark_at = None
            evidence = 'first verified dark frame' if required == 1 else f'{required} distinct verified dark frames'
            self.last_event = (f'Heatwave: cooldown CONFIRMED on {evidence}; '
                               f'locked for {self.female_heat_lock:g}s')
            return True
        ambiguous = self.female_dark_count > 0
        self.female_dark_count = 0
        self.female_dark_at = None
        interrupted = (ambiguous or not hud or heatwave is not True or previous is None
                       or not 0 <= frame_at - previous <= self.female_ack_ready_gap)
        if interrupted:
            if self.female_retry_safe:
                self.last_event = 'Heatwave: observation interrupted; waiting for fresh Ready evidence'
            self.female_retry_safe = False
            self.female_ready_since = None
            self.female_ready_frames = 0
        # A confirmed cooldown alone starts the 40s lock. After ACK loss,
        # recover using fresh, distinct Ready frames, not another 40s timer.
        if not self.female_retry_safe and hud and heatwave is True:
            if self.female_ready_since is None:
                self.female_ready_since = frame_at
            self.female_ready_frames += 1
            if (self.female_ready_frames >= 2 and
                    frame_at - self.female_ready_since >= 1.0):
                self.female_retry_safe = True
                self.last_event = 'Heatwave: fresh Ready reverified after ACK loss; retry allowed'
        return False

    def _observe_female_timed(self, now, hud, heatwave, seismic, skill3, observed_at=None):
        """Female only: lock on first verified post-key cooldown observation.

        After observation loss, reverify Ready on two distinct frames over
        at least one second. Never start a lock without a confirmed ACK.
        """
        self.observe_female_heat_ack(now, hud=hud, heatwave=heatwave, observed_at=observed_at)
        self._post_cutscene_observe(now, hud, skill3, observed_at)
        if not hud:
            self.female_five_streak = 0
            return None
        if self.stage == 'heat_locked' and now >= self.female_heat_unlock_at:
            self.stage = 'activation_pending'
            self.last_event = 'Heatwave: lock expired; waiting for verified Ready'
        if self.female_fast_visual:
            # A positively observed cooldown re-arms the corresponding skill.
            # Unknown and HUD loss never re-arm, and an unchanged Ready stays
            # subject to the existing anti-spam interval.
            if seismic is False:
                self.seismic_retry_at = now
            if skill3 is False:
                self.ready_at['3'] = now
        if now < self.next_action:
            return None
        five_ready = seismic is True and now >= self.seismic_retry_at
        three_ready = (now >= self.ready_at['3'] and
                       (not self.female_visual_three or skill3 is True))
        heat_eligible = ((self.stage == 'activation_pending' or
                          (self.stage == 'await_first_dark' and self.female_retry_safe))
                         and heatwave is True and not self.female_dark_count
                         and (observed_at is None or 0 <= now - observed_at <= self.female_ack_ready_gap)
                         and now >= self.retry_at)
        if self.female_heat_priority:
            # Opening: no lower skill until a real post-key dark frame confirms
            # the first Heatwave. Later: an eligible Ready Heatwave always wins;
            # do not start lower animations while awaiting a safe Ready retry.
            if heat_eligible:
                return '4'
            if self.confirmed_activations == 0 or self.female_dark_count:
                return None
            if (self.stage in ('activation_pending', 'await_first_dark')
                    and heatwave is True and self.female_retry_safe):
                return None
        elif heat_eligible and (self.stage == 'activation_pending' or
                                self.last_slot != '4' or not (five_ready or three_ready)):
            return '4'
        # Optimized Attack uses the same visual ACK/lock policy but Skill 5 wins.
        # Retain the special post-cutscene Skill 3 barrier only for Female Raid.
        if self.female_five_first and five_ready:
            if observed_at is None or 0 <= now-observed_at <= .5:
                return '5'
            return None
        # Female Raid: Skill 3 wins whenever both lower skills are eligible.
        if three_ready:
            if self.post_cutscene_pending and observed_at is not None and not 0 <= now-observed_at <= .5:
                return None
            return '3'
        if five_ready and not self.post_cutscene_pending:
            return '5'
        return None

    def _observe_female(self, now, hud, heatwave, seismic, skill3=None):
        """Female only. Count verified dark -> bright twice, never elapsed time.

        Unknown observations discard debounce evidence, not proven progress.
        A lost activation acknowledgement may be recovered by observing the
        next dark state. Optional ready watchdog permits a bounded retry
        without claiming that two cycles were observed.
        Seismic uses fresh positive slot evidence, not cross-frame debounce.
        """
        self.last_event = None
        elapsed = (0. if self.female_last_observation is None else
                   now - self.female_last_observation)
        self.female_last_observation = now
        # Debounce tolerates a slow capture loop, but a potential retry needs
        # much closer observations than a verified state transition.
        gap = elapsed > 5.0 or elapsed < 0.
        if not hud or gap or heatwave is None:
            self.heat.invalidate()
        # Count only continuously sampled, positively verified Ready time.
        # Missing HUD, unknown, dark or a long capture gap never counts.
        if not hud or heatwave is not True or elapsed > 3.0 or elapsed < 0.:
            self.female_ready_since = None
            self.female_ready_frames = 0
        if hud and heatwave is True:
            if self.female_ready_since is None:
                self.female_ready_since = now
            self.female_ready_frames += 1
        if self.stage == 'await_first_dark' and (not hud or elapsed > 1.
                                                  or elapsed < 0. or heatwave is None):
            self.female_retry_safe = False
        if not hud:
            self.female_five_streak = 0
            return None
        # Do not lose the completed cycle count on a cutscene. Require fresh
        # stable evidence of the *next* expected state before advancing.
        stable = False
        if heatwave is not None:
            self.heat.observe(bool(heatwave), now, self.stable_for, self.min_frames)
            stable = (self.heat.frames >= self.min_frames and
                      now - self.heat.since >= self.stable_for)
            if heatwave is False and self.stage == 'await_first_dark':
                # Even an unconfirmed dark observation prohibits re-toggling.
                self.female_retry_safe = False
        if stable:
            if self.stage == 'await_first_dark' and heatwave is False:
                self.stage = 'first_visible'
                self.confirmed_activations += 1
                self.completed_cycles = 0
                self.last_event = 'Heatwave: activation observed; cooldown 1 started'
            elif self.stage == 'first_visible' and heatwave is True:
                self.stage = 'second_hidden'
                self.completed_cycles = 1
                self.last_event = 'Heatwave: ready 1/2; DO NOT press Skill 4'
            elif self.stage == 'second_hidden' and heatwave is False:
                self.stage = 'true_ready'
                self.last_event = 'Heatwave: cooldown 2 started'
            elif self.stage == 'true_ready' and heatwave is True:
                self.stage = 'activation_pending'
                self.completed_cycles = 2
                self.heat_attempts = 0
                self.attempted = False
                self.last_event = 'Heatwave: ready 2/2; Skill 4 eligible'
        if now < self.next_action:
            return None
        # A newly eligible Heatwave always gets priority; never press on an
        # unknown/dark slot. Initial form already verified by caller.
        if self.stage == 'activation_pending' and heatwave is True:
            return '4'
        if (self.female_ready_watchdog > 0 and heatwave is True
                and self.female_ready_since is not None
                and self.female_ready_frames >= self.min_frames
                and now - self.female_ready_since >= self.female_ready_watchdog):
            self.last_event = ("Heatwave watchdog: verified Ready for 10s without cooldown; "
                               "recovery activation (not a confirmed double cycle)")
            return "4"
        five_ready = seismic is True and now >= self.seismic_retry_at
        three_ready = (now >= self.ready_at['3'] and
                       (not self.female_visual_three or skill3 is True))
        # At most one early confirmation retry on continuously observed ready.
        # A gap, unknown, or dark state disables this path until full cycles.
        retry_heat = (self.female_ready_watchdog <= 0 and self.stage == 'await_first_dark' and self.female_retry_safe
                      and self.heat_attempts == 1 and heatwave is True and stable
                      and self.female_press_at is not None
                      and .75 <= now - self.female_press_at <= 2.)
        if retry_heat:
            return '4'
        # Optimized Attack uses the same visual ACK/lock policy but Skill 5 wins.
        # Retain the special post-cutscene Skill 3 barrier only for Female Raid.
        if self.female_five_first and five_ready:
            if observed_at is None or 0 <= now-observed_at <= .5:
                return '5'
            return None
        # Female Raid: Skill 3 wins whenever both lower skills are eligible.
        if three_ready:
            return '3'
        if five_ready:
            return '5'
        return None

    def _sent_female(self, slot, now):
        if slot not in self.priority:
            raise ValueError('Female Raid only permits skills 4, 3 and 5')
        self.next_action = now + self.action_gap
        self.last_slot = slot
        if slot == '4':
            if self.female_heat_lock > 0:
                if self.stage == 'activation_pending':
                    self.heat_attempts = 0
                    self.female_retry_safe = True
                self.stage = 'await_first_dark'
                self.attempted = True
                self.heat_attempts += 1
                self.female_press_at = now
                self.female_dark_count = 0
                self.female_dark_at = None
                self.female_ack_frame_at = None
                self.female_ack_expired = False
                self.female_ready_since = None
                self.female_ready_frames = 0
                self.female_last_observation = now
                self.retry_at = now + self.retry_interval
                self.heat.invalidate()
                return
            if self.female_ready_watchdog > 0 and self.stage != 'activation_pending':
                self.female_watchdog_attempts += 1
            self.female_ready_since = None
            self.female_ready_frames = 0
            if self.stage == 'activation_pending':
                self.heat_attempts = 0
                self.female_retry_safe = True
            self.stage = 'await_first_dark'
            self.attempted = True
            self.heat_attempts += 1
            self.female_press_at = now
            self.heat.invalidate()
        elif slot == '5':
            self.female_five_streak += 1
            self.seismic_retry_at = now + .75
        else:
            self.post_cutscene_pending = False
            self.post_cutscene_dark_frames = 0
            self.post_cutscene_observed_at = None
            self.female_five_streak = 0
            self.ready_at['3'] = now + (.75 if self.female_visual_three else self.intervals['3'])

    def sent(self, slot, now):
        """Record a sent key only; never advance Heatwave cooldown here."""
        if self.female_strict:
            return self._sent_female(slot, now)
        if slot not in self.priority:
            raise ValueError("Skill disabled for this scheduler")
        self.next_action = now + self.action_gap
        self.last_slot = slot
        if slot == '4':
            self.attempted = True
            self.heat_attempts += 1
            self.retry_at = now + (self.retry_interval if self.heat_attempts < 2 else max(1.5, self.retry_interval))
        else:
            self.ready_at[slot] = now + (.75 if slot == '3' and self.visual_three else self.intervals[slot])
            if slot == '5' and self.seismic_visual:
                self.seismic_pending = True
                self.seismic_sent_at = now
                self.seismic_attempts += 1
                self.seismic_retry_at = now + (self.seismic_retry_interval if self.seismic_attempts < 2 else self.seismic_slow_retry)
