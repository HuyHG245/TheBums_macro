"""Strict visual Raid outcome classification. No input or retry authority.

Full headings and their distinguishing first word must both match. The common
COMPLETED suffix is never sufficient evidence for a Raid win.
"""
import cv2
import numpy as np

FILES = {'completed': 'raid_result_completed.png',
         'failed': 'raid_result_retreat_completed.png',
         'retreat_failed': 'raid_result_retreat_failed.png'}
SCALES = tuple(round(.60 + .05*i, 2) for i in range(21))
THRESHOLD = .78
PREFIX_THRESHOLD = .79
MARGIN = .07


def gold(img):
    return cv2.inRange(cv2.cvtColor(img, cv2.COLOR_BGR2HSV), (12, 55, 120), (43, 255, 255))


class RaidResultDetector:
    def __init__(self, templates):
        self.bank = {}
        for kind, img in templates.items():
            if img is None or kind not in FILES:
                continue
            # Supplied references: RAID word ends around x=115/427,
            # RETREAT around x=215/521. Tight-crop before resizing.
            mask = gold(img)
            x,y,w,h = cv2.boundingRect(mask)
            if w < 30 or h < 10:
                continue
            mask = mask[y:y+h, x:x+w]
            prefix = {'completed': .265, 'failed': .405, 'retreat_failed': .58}[kind]
            entries = []
            for scale in SCALES:
                t = cv2.resize(mask, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
                pw = max(1, round(t.shape[1]*prefix))
                entries.append((t, pw))
            self.bank[kind] = entries
        self.retreat_failed_coarse = [cv2.resize(t, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
                                      for t,_ in self.bank.get("retreat_failed", ())]

    def maybe_retreat_failed(self, frame):
        """Cheap candidate only: native FAILED suffix does not match every Retreat font/scale."""
        if frame is None or frame.ndim != 3 or min(frame.shape[:2]) < 100:
            return False
        h,w=frame.shape[:2]
        mask=gold(frame[int(.12*h):int(.34*h),int(.30*w):int(.70*w)])
        if cv2.countNonZero(mask)<100:
            return False
        area=cv2.resize(mask,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
        return any(t.shape[0]<=area.shape[0] and t.shape[1]<=area.shape[1]
                   and cv2.matchTemplate(area,t,cv2.TM_CCOEFF_NORMED).max()>=.68
                   for t in self.retreat_failed_coarse)

    def scores(self, frame):
        if frame is None or frame.ndim != 3 or min(frame.shape[:2]) < 100:
            return {}
        h,w = frame.shape[:2]
        # Normalized capture, result heading centered in upper part of screen.
        x,y = int(.25*w),int(.12*h)
        mask = gold(frame[y:int(.34*h), x:int(.75*w)])
        # Empty or almost empty ROI cannot contain a full title.
        if cv2.countNonZero(mask) < 100:
            return {}
        found = {}
        for kind, entries in self.bank.items():
            for tpl,pw in entries:
                th,tw = tpl.shape
                if th > mask.shape[0] or tw > mask.shape[1]:
                    continue
                # Search only near horizontal center; a suffix at the right of
                # RETREAT COMPLETED must never look like a centered RAID title.
                center = w/2-x
                left = max(0, int(center-tw/2-.055*w))
                right = min(mask.shape[1], int(center+tw/2+.055*w)+1)
                area = mask[:,left:right]
                if area.shape[1] < tw:
                    continue
                _,score,_,(px,py) = cv2.minMaxLoc(cv2.matchTemplate(area,tpl,cv2.TM_CCOEFF_NORMED))
                if score < THRESHOLD:
                    continue
                patch = area[py:py+th,px:px+pw]
                pref = float(cv2.matchTemplate(patch,tpl[:,:pw],cv2.TM_CCOEFF_NORMED)[0,0])
                if not np.isfinite(pref) or pref < PREFIX_THRESHOLD:
                    continue
                score = min(float(score),pref)
                hit = (x+left+px+tw//2,y+py+th//2,score,tw,th)
                if kind not in found or score > found[kind][2]:
                    found[kind] = hit
        return found

    def classify(self, frame):
        # Both classes must be available; otherwise abstain, never guess.
        if set(self.bank) != set(FILES):
            return None
        # Merge the two losing titles before comparing outcome classes.
        outcomes = {}
        for title, hit in self.scores(frame).items():
            kind = 'failed' if title == 'retreat_failed' else title
            if kind not in outcomes or hit[2] > outcomes[kind][2]:
                outcomes[kind] = hit
        hits = sorted(outcomes.items(),key=lambda item:item[1][2],reverse=True)
        if not hits or (len(hits)>1 and hits[0][1][2]-hits[1][1][2]<MARGIN):
            return None
        return hits[0]
