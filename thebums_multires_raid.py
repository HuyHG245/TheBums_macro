"""Additive, restricted-ROI matches from a real compact-resolution recording.
Never replaces a baseline template. No input or persisted state in this module.
"""
import cv2
import numpy as np

REGIONS = {'skip':(.86,.80,1.,1.), 'header':(.39,.025,.61,.18),
           'finish':(.36,.85,.64,1.), 'open':(.16,.56,.45,.83),
           'recording_retry':(.49,.61,.74,.88)}
THRESHOLDS = {'skip':.89,'header':.88,'finish':.80,'open':.84,'recording_retry':.92}
# Samples are native pixels. Full monitor and Roblox-client normalization
# differ: 766 and 697 pixels high. Adjacent sizes cover variations in client UI.
SCALES = (1080/766,1080/697,1.48,1.30,1.65,1.20,1.77,1.05)

class SupplementalRaidControls:
    def __init__(self):
        self.bank = {}
        self.prepared = {}
    def clear(self):
        self.bank.clear()
        self.prepared.clear()
    def _templates(self, kind, path):
        if kind not in self.bank:
            try:
                img=cv2.imdecode(np.fromfile(path('compat1366_'+kind+'.png'),np.uint8),cv2.IMREAD_COLOR)
            except (OSError,ValueError,cv2.error): img=None
            self.bank[kind]=[] if img is None else [cv2.resize(img,None,fx=s,fy=s,interpolation=cv2.INTER_CUBIC) for s in SCALES]
        return self.bank[kind]
    def _prepared(self, kind, path, hover):
        key = (kind, hover)
        if key not in self.prepared:
            entries = []
            for tpl in self._templates(kind,path):
                if hover:
                    tpl = cv2.bitwise_not(cv2.cvtColor(tpl,cv2.COLOR_BGR2GRAY))
                if tpl.std() < 3:
                    continue
                projection, fraction = None, 0.
                if not hover:
                    # Orthogonal projection of centered BGR vectors onto the
                    # equal-channel axis. Cauchy-Schwarz bounds the best possible
                    # full-color correlation by sqrt(1-f + f*max(r,0)**2).
                    f32 = tpl.astype(np.float32)
                    projection = f32.sum(axis=2)
                    energy = float(np.square(f32-f32.mean(axis=(0,1))).sum())
                    if energy > 0:
                        fraction = min(1., float(np.square(projection-projection.mean()).sum())/(3*energy))
                entries.append((tpl, projection, fraction))
            self.prepared[key] = entries
        return self.prepared[key]

    def _match(self,frame,kind,path,*,hover=False):
        if frame is None or frame.ndim!=3 or min(frame.shape[:2])<100:return None
        h,w=frame.shape[:2]; l,t,r,b=REGIONS[kind]; x,y=int(l*w),int(t*h)
        area=frame[y:int(b*h),x:int(r*w)]
        if hover: area=cv2.cvtColor(area,cv2.COLOR_BGR2GRAY)
        projected = None
        threshold = THRESHOLDS[kind]
        for tpl,projection,fraction in self._prepared(kind,path,hover):
            th,tw=tpl.shape[:2]
            if th>area.shape[0] or tw>area.shape[1]:continue
            # Only reject a scale if its mathematical upper bound is below
            # the original threshold, with extra numerical margin. Otherwise
            # use the original exhaustive color search, never a coarse guess.
            limit = threshold - .035
            if projection is not None and fraction > 1-limit*limit:
                if projected is None:
                    projected = area.astype(np.float32).sum(axis=2)
                approx = float(cv2.matchTemplate(projected,projection,cv2.TM_CCOEFF_NORMED).max())
                if np.isfinite(approx) and (1-fraction + fraction*max(0.,approx)**2) < limit*limit:
                    continue
            _,score,_,pos=cv2.minMaxLoc(cv2.matchTemplate(area,tpl,cv2.TM_CCOEFF_NORMED))
            if np.isfinite(score) and score>=threshold:return (x+pos[0]+tw//2,y+pos[1]+th//2,score,tw,th)
        return None
    def find(self,frame,kind,path,*,side=None):
        if kind=='attack_finish':kind='finish'
        if kind=='open' and side!='left':return None # never infer a paid chest from a free one
        if kind in ('finish','open') and not self._match(frame,'header',path):return None
        return self._match(frame,kind,path) or (self._match(frame,kind,path,hover=True) if kind in ('finish','open') else None)

    def result_heading(self,frame,path):
        """Recording-only corroboration of a compact RAID COMPLETED title.
        Gold text mask avoids reliance on the translucent background; never a click gate alone.
        """
        if frame is None or frame.ndim!=3 or min(frame.shape[:2])<100:return None
        h,w=frame.shape[:2];region=frame[int(.12*h):int(.31*h),int(.28*w):int(.72*w)]
        hsv=cv2.cvtColor(region,cv2.COLOR_BGR2HSV)
        masks=[cv2.inRange(hsv,(12,55,v),(43,255,255)) for v in (130,75)]
        for tpl in self._templates('result',path):
            gold=cv2.inRange(cv2.cvtColor(tpl,cv2.COLOR_BGR2HSV),(12,55,130),(43,255,255))
            if gold.std()<3 or gold.shape[0]>region.shape[0] or gold.shape[1]>region.shape[1]:continue
            if any(float(cv2.matchTemplate(mask,gold,cv2.TM_CCOEFF_NORMED).max())>=.86 for mask in masks):return 'completed'
        return None
