"""Bounded diagnostic stage timings; never changes decisions or captures."""
from time import perf_counter


class ScanStageTimings:
    def __init__(self, enabled=True, clock=perf_counter):
        self.enabled = enabled
        self.clock = clock
        self.stats = {}
        self.started = clock() if enabled else 0.

    def call(self, stage, fn, *args, **kwargs):
        if not self.enabled:
            return fn(*args, **kwargs)
        start = self.clock()
        try:
            return fn(*args, **kwargs)
        finally:
            ms = max(0., (self.clock() - start) * 1000.)
            n, total, peak = self.stats.get(stage, (0, 0., 0.))
            self.stats[stage] = (n + 1, total + ms, max(peak, ms))

    def report(self, reset=False):
        message = '; '.join(f'{key}: n={n} mean={total/n:.1f}ms max={peak:.1f}ms'
                            for key, (n,total,peak) in sorted(self.stats.items())) or 'no samples'
        if reset:
            self.stats.clear()
            self.started = self.clock()
        return message

    def expire_if_old(self):
        if self.enabled and self.clock() - self.started >= 30.:
            self.stats.clear()
            self.started = self.clock()
