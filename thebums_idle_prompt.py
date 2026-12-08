"""Anchored, multi-resolution Are you still playing? recognition (no input).

Scale is inferred from the filled gold YES button, not screen resolution.
The dynamic countdown bar and the surrounding scene are never templates.
"""
from dataclasses import dataclass
from functools import lru_cache
import cv2
import numpy as np


@dataclass(frozen=True)
class PromptHit:
    x: int
    y: int
    width: int
    height: int
    title_score: float
    yes_score: float


def same_prompt(a, b):
    return (a is not None and b is not None and
            abs(a.x-b.x) <= max(4, a.width*.06) and
            abs(a.y-b.y) <= max(4, a.height*.15) and
            abs(a.width-b.width) <= max(3, a.width*.12) and
            abs(a.height-b.height) <= max(3, a.height*.15))


class IdlePromptDetector:
    def __init__(self, title, yes, yes_panel):
        if any(x is None or x.size == 0 for x in (title, yes, yes_panel)):
            raise ValueError('Idle prompt template missing')
        self.title = cv2.cvtColor(title, cv2.COLOR_BGR2GRAY)
        self.yes = [cv2.cvtColor(x, cv2.COLOR_BGR2GRAY) for x in (yes, yes_panel)]

    @lru_cache(maxsize=192)
    def _resize(self, kind, width, height):
        t = self.title if kind == -1 else self.yes[kind]
        return cv2.resize(t, (width, height), interpolation=cv2.INTER_AREA if width < t.shape[1] else cv2.INTER_CUBIC)

    def _local(self, gray, kind, x, y, scale, pad):
        t = self.title if kind == -1 else self.yes[kind]
        w,h = max(3,round(t.shape[1]*scale)),max(3,round(t.shape[0]*scale))
        x,y=round(x),round(y)
        x0,y0=max(0,x-pad),max(0,y-pad)
        roi=gray[y0:y+h+pad,x0:x+w+pad]
        if roi.shape[0]<h or roi.shape[1]<w:return 0.
        return float(cv2.minMaxLoc(cv2.matchTemplate(roi,self._resize(kind,w,h),cv2.TM_CCOEFF_NORMED))[1])

    def locate(self, frame):
        if not isinstance(frame,np.ndarray) or frame.ndim!=3 or frame.shape[2]!=3:return None
        # Filled button contours are cheap to locate even at unknown positions.
        # RETR_LIST is required: the panel border may surround the button.
        mask=cv2.inRange(frame,(0,125,195),(180,245,255))
        contours,_=cv2.findContours(mask,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
        candidates=[]
        for c in contours:
            x,y,w,h=cv2.boundingRect(c)
            if not (45<=w<=410 and 11<=h<=105 and 3.0<=w/h<=5.0):continue
            if cv2.contourArea(c)<.65*w*h:continue
            candidates.append((x,y,w,h))
        if not candidates:return None
        gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
        hits=[]
        for x,y,w,h in candidates:
            s=w/136.; pad=max(4,round(12*s))
            # YES glyphs from both supplied crops, local to the gold button.
            # The template from the panel is at (162,111), button at (121,106).
            yes=max(self._local(gray,1,x+41*s,y+5*s,s,max(3,round(5*s))),
                    self._local(gray,0,x+41*s,y+5*s,s,max(3,round(7*s))))
            if yes < (.80 if s<.65 else .84):continue
            # Full heading must sit above this exact button, never a global YES.
            title=max(self._local(gray,-1,x-90*s,y-76*s,s*f,pad) for f in (1.,.99,1.01,.98,1.02,.96,1.04))
            if title < (.82 if s<.65 else .84):continue
            hits.append(PromptHit(x+w//2,y+h//2,w,h,title,yes))
        # Ambiguous multiple dialogs: never choose one arbitrarily.
        if len(hits)!=1:return None
        return hits[0]
