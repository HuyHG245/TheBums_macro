"""Conservative Female Serum estimate for an already verified reward grid.
Never changes legacy loot counts or supplies gameplay input. Reference is the
retained screenshot-derived icon, without the printed quantity.
"""
from hashlib import sha256
from collections import OrderedDict
from pathlib import Path
import cv2
import numpy as np
from .perks import number


def icon_score(tile, reference):
    if (not isinstance(tile, np.ndarray) or tile.ndim != 3 or
            tile.shape[2] != 3 or min(tile.shape[:2]) < 20 or
            reference is None or reference.ndim != 3 or
            reference.shape[0] > 52 or reference.shape[1] > 70):
        return 0.0
    normalized = cv2.resize(tile, (70, 70), interpolation=cv2.INTER_AREA)
    value = float(cv2.matchTemplate(normalized[:52], reference, cv2.TM_CCOEFF_NORMED).max())
    return value if np.isfinite(value) else 0.0


class SerumReader:
    def __init__(self, bank, path=None, number_reader=number):
        path = Path(path) if path else Path(__file__).resolve().parents[1] / 'image' / 'loot_female_serum_result_alt.png'
        # imread can fail for non-ASCII Windows install paths. Decode bytes
        # instead, using the same fixed, validated bundled reference.
        try:
            self.reference = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
        except (OSError, cv2.error):
            self.reference = None
        self.bank = bank
        self.number_reader = number_reader
        self.cache = OrderedDict()

    def quantity(self, tile):
        key = (tile.shape, sha256(tile.tobytes()).digest())
        if key not in self.cache:
            first = self.number_reader(tile, self.bank)
            second = self.number_reader(cv2.convertScaleAbs(tile, alpha=.94), self.bank) if type(first) is int and first > 0 else None
            self.cache[key] = first if type(first) is int and first > 0 and first == second else None
            if len(self.cache) > 128:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]

    def read(self, frame, rows, excluded=()):
        # All matching slots must be readable, not just the best one. Never
        # count a slot already classified as a different reward.
        slots = []
        for row in rows:
            for x, y, w, h in row:
                if (x // 8, y // 8) in excluded:
                    continue
                tile = frame[y:y+h, x:x+w]
                if icon_score(tile, self.reference) >= .95:
                    quantity = self.quantity(tile)
                    if quantity is None:
                        return None
                    slots.append((x // 8, y // 8, quantity))
        if not slots:
            return None
        return sum(s[2] for s in slots), sha256(repr(slots).encode()).hexdigest()


def verified_serum_hit(frame, reference, panel):
    """Icon-only legacy counter guard: no OCR or whole-screen lookalikes."""
    from .panel_v114 import match
    from .result_grid_replay import grid
    if reference is None or panel is None:return None
    header=match(frame,panel['tpl'])
    if panel['slope']*header+panel['bias']<0:return None
    best=None
    for row in grid(frame):
        for x,y,w,h in row:
            score=icon_score(frame[y:y+h,x:x+w],reference)
            if score>=.95 and (best is None or score>best[2]):
                best=(x+w//2,y+h//2,score,w,h)
    return best
