"""Passive AFK Zone recognition and guarded CLAIM-to-menu transition.
Templates are cropped from the user's real gameplay, not full-screen data.
"""
from dataclasses import dataclass
import cv2
import numpy as np

@dataclass(frozen=True)
class ClaimHit:
    x: int
    y: int
    width: int
    height: int
    title_score: float
    button_score: float


def same_claim(a,b):
    return bool(a and b and abs(a.x-b.x)<=max(5,a.width*.06) and
                abs(a.y-b.y)<=max(5,a.height*.12) and
                abs(a.width-b.width)<=a.width*.12 and abs(a.height-b.height)<=a.height*.18)


def gold(frame):
    # Exclude changing scenery by requiring golden text, not a background match.
    return cv2.inRange(frame,(0,120,175),(175,255,255))

class AFKZoneDetector:
    def __init__(self,title,claim):
        if any(x is None or not x.size for x in (title,claim)):
            raise ValueError('AFK Zone templates missing')
        self.title=gold(title)
        # The black CLAIM glyphs inside the button are insensitive to hover brightness.
        self.claim=cv2.cvtColor(claim[8:-8,28:-28],cv2.COLOR_BGR2GRAY)

    def locate(self,frame):
        if not isinstance(frame,np.ndarray) or frame.ndim!=3 or frame.shape[2]!=3:return None
        h,w=frame.shape[:2]
        if h<200 or w<300:return None
        # CLAIM is bottom-centred; the similarly coloured PURCHASE is much higher.
        x0,y0=int(w*.32),int(h*.73)
        roi=frame[y0:int(h*.99),x0:int(w*.68)]
        mask=gold(roi)
        contours,_=cv2.findContours(mask,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
        hits=[]
        for c in contours:
            x,y,bw,bh=cv2.boundingRect(c)
            if not (max(36,w*.035)<=bw<=w*.22 and 12<=bh<=h*.12 and 3.0<=bw/bh<=4.8):continue
            if cv2.contourArea(c)<.70*bw*bh:continue
            x+=x0;y+=y0
            if abs(x+bw/2-w/2)>w*.095:continue
            s=bw/189.
            inner=frame[y+round(8*s):y+bh-round(8*s),x+round(28*s):x+bw-round(28*s)]
            if not inner.size:continue
            gray=cv2.cvtColor(inner,cv2.COLOR_BGR2GRAY)
            normalized=cv2.resize(gray,(self.claim.shape[1],self.claim.shape[0]))
            score=float(cv2.matchTemplate(normalized,self.claim,cv2.TM_CCOEFF_NORMED)[0,0])
            if score<.76:continue
            # Title search in the top central band; infer UI scale from CLAIM.
            top=gold(frame[:int(h*.20),int(w*.25):int(w*.75)])
            best=0.
            for factor in (.91,.95,1.,1.05,1.09):
                tw=max(8,round(self.title.shape[1]*s*factor));th=max(4,round(self.title.shape[0]*s*factor))
                if tw>top.shape[1] or th>top.shape[0]:continue
                tpl=cv2.resize(self.title,(tw,th),interpolation=cv2.INTER_NEAREST)
                best=max(best,float(cv2.minMaxLoc(cv2.matchTemplate(top,tpl,cv2.TM_CCOEFF_NORMED))[1]))
            if best>=.71:hits.append(ClaimHit(x+bw//2,y+bh//2,bw,bh,best,score))
        return hits[0] if len(hits)==1 else None


def claim_to_menu(*, capture, locate, menu_ready, click, check, clock, sleep, timeout=35., max_clicks=3):
    """Require two fresh menu proofs after CLAIM. Click only on repeated stable hits.
    The caller owns focus, pointer and immediate pre-click verification.
    """
    deadline=clock()+timeout; previous=None; menu_streak=0; clicks=0; next_click=0.
    while clock()<deadline:
        check();frame=capture();hit=locate(frame)
        if hit:
            menu_streak=0
            if same_claim(previous,hit) and clock()>=next_click:
                if clicks>=max_clicks:break
                if click(hit):clicks+=1;next_click=clock()+2.
                else:next_click=clock()+.25
                previous=None
            else:previous=hit
        else:
            previous=None
            menu_streak=menu_streak+1 if menu_ready(frame) else 0
            if menu_streak>=2:return True
        sleep(.12)
    return False
