"""Bounded foreground recovery; no capture changes, no foreign-window clicks."""
from collections import deque
import time
import threading


class FocusGuardError(RuntimeError):
    pass


class ForegroundGuard:
    def __init__(self, api, clock=time.monotonic, sleep=time.sleep):
        self.api=api
        self.clock=clock
        self.sleep=sleep
        self.target=None
        self.recoveries=deque()
        self.lock=threading.RLock()

    def check(self, action, cancelled, allow_rebind=False):
        """Return True only if focus was restored; otherwise no input side effects."""
        with self.lock:
            if cancelled():
                raise FocusGuardError('Run stopped or paused before input')
            if self.target is None:
                self.target=self.api.resolve()
            elif not self.api.valid(self.target):
                if not allow_rebind:
                    raise FocusGuardError('Roblox window changed or closed')
                self.target=self.api.resolve()
            target=self.target
            if not target or not self.api.valid(target):
                raise FocusGuardError('Verified Roblox window unavailable')
            restored=False
            if not self.api.focused(target):
                now=self.clock()
                while self.recoveries and now-self.recoveries[0]>=30:
                    self.recoveries.popleft()
                if len(self.recoveries)>=2:
                    raise FocusGuardError('Repeated foreground interruption')
                self.recoveries.append(now)
                # Windows may reject SetForegroundWindow. Never bypass it by
                # synthetic Alt presses or clicking an unrelated window.
                for _ in range(2):
                    if cancelled() or not self.api.valid(target):
                        raise FocusGuardError('Roblox unavailable during focus recovery')
                    self.api.activate(target)
                    self.sleep(.10)
                    if self.api.focused(target):
                        restored=True
                        break
                if not restored:
                    raise FocusGuardError('Could not restore Roblox foreground')
            if cancelled() or not self.api.valid(target) or not self.api.focused(target):
                raise FocusGuardError('Roblox focus changed before input')
            if restored and action in ('position','click'):
                # A coordinate decision taken before a focus change is stale.
                raise FocusGuardError('Coordinate input interrupted by focus loss; restart from verified game screen')
            if action=='click':
                if not self.api.pointer_on_target(target):
                    raise FocusGuardError('Mouse target covered by another window')
            if cancelled() or not self.api.focused(target):
                raise FocusGuardError('Roblox focus changed at input boundary')
            return restored
