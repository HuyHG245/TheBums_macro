"""Built-in Attack Blood Optimized. Derived keyboard cadence only, no user recording."""
from thebums_buff import BuffHUD
import thebums_recording as recording

# Source event 79–110 (D-D, 1 x3, 2 x3, 5 x8); 111–134 (5 x12).
# Milliseconds from first event of each phase.
OPENING = ((0, 'd', 32, True), (78, 'd', 32, False), (141, 'd', 32, True), (219, 'd', 32, False), (1344, '1', 2, True), (1437, '1', 2, False), (1547, '1', 2, True), (1625, '1', 2, False), (1734, '1', 2, True), (1828, '1', 2, False), (5953, '2', 3, True), (6062, '2', 3, False), (6156, '2', 3, True), (6250, '2', 3, False), (6375, '2', 3, True), (6453, '2', 3, False), (7391, '5', 6, True), (7484, '5', 6, False), (7547, '5', 6, True), (7625, '5', 6, False), (7687, '5', 6, True), (7781, '5', 6, False), (7828, '5', 6, True), (7906, '5', 6, False), (7984, '5', 6, True), (8047, '5', 6, False), (8125, '5', 6, True), (8203, '5', 6, False), (8266, '5', 6, True), (8344, '5', 6, False), (8422, '5', 6, True), (8484, '5', 6, False))
SEISMIC = ((0, '5', 6, True), (125, '5', 6, False), (234, '5', 6, True), (328, '5', 6, False), (422, '5', 6, True), (515, '5', 6, False), (625, '5', 6, True), (734, '5', 6, False), (843, '5', 6, True), (937, '5', 6, False), (1062, '5', 6, True), (1140, '5', 6, False), (1265, '5', 6, True), (1343, '5', 6, False), (1468, '5', 6, True), (1547, '5', 6, False), (1672, '5', 6, True), (1750, '5', 6, False), (1859, '5', 6, True), (1953, '5', 6, False), (2062, '5', 6, True), (2125, '5', 6, False), (2265, '5', 6, True), (2312, '5', 6, False))
SHIFT_GAP_MS = 19610

def action_record(rows):
    return recording.parse(b''.join(recording.RECORD.pack(0x100 if down else 0x101, ord(key.upper()), scan, ms, 0) for ms,key,scan,down in rows))

class OptimizedHumanHUD(BuffHUD):
    """Verify human Shift anchor + key labels and Chaos in slot 2, never old slot 4."""
    def entry_ready(self, frame):
        g = self.locate(frame)
        if g is None:
            return False
        x,y,s = g
        return any(self.classify(frame, name, x-84*s, y, s) == 'ready'
                   for name in ('chaos_slot2', 'chaos_guide'))
