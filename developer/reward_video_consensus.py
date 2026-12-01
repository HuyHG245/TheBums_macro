"""Offline replay comparison only. No live observer, input, or ledger writes.
Frame IDs must be supplied by a trusted decoder for a single source/run.
A decoded frame ID proves a separate sample, not a distinct game render.
"""
from collections import deque
from math import isfinite
from grid114.reward_preview import Evidence, CURRENCY_LABELS

class ReplayConsensus:
    def __init__(self):
        self.baseline = Evidence()
        self.tail = deque(maxlen=3)
        self.last_id = -1
        self.last_t = -1.
        self.candidates = {}

    def add(self, frame_id, timestamp, values):
        if (type(frame_id) is not int or frame_id <= self.last_id or
                not isinstance(timestamp, (float, int)) or not isfinite(timestamp)
                or timestamp <= self.last_t):
            return False
        if self.last_id >= 0 and timestamp - self.last_t >= 2:
            self.tail.clear()
        self.last_id, self.last_t = frame_id, timestamp
        self.baseline.add(timestamp, values)
        self.tail.append(values.copy())
        for k, v in values.items():
            self.candidates.setdefault(k, set()).add(v[0])
        return True

    def compare(self):
        baseline = self.baseline.estimates()
        candidate = dict(baseline)
        if len(self.tail) != 3 or self.baseline.tail[-1][0] - self.baseline.tail[0][0] < .4:
            return baseline, candidate
        for key in CURRENCY_LABELS:
            seq = [v.get(key) for v in self.tail]
            if (None not in seq and len(self.candidates.get(key, ())) == 1
                    and len({v[0] for v in seq}) == 1):
                candidate[key] = seq[0][0]
        return baseline, candidate
