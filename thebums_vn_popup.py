"""Anchored Roblox VN modal. Never search globally for a generic X."""
from pathlib import Path
from functools import lru_cache
import cv2
import numpy as np

@lru_cache(maxsize=4)
def _assets(folder):
    return {k:cv2.imdecode(np.fromfile(Path(folder)/('rc_vn_'+k+'.png'),np.uint8),cv2.IMREAD_COLOR)
            for k in ('title','logo','close')}

def locate(frame,folder):
    if not isinstance(frame,np.ndarray) or frame.ndim!=3:return None
    h,w=frame.shape[:2]
    t=_assets(str(folder)); xa,ya=int(.30*w),int(.015*h)
    if any(v is None for v in t.values()):return None
    roi=frame[ya:int(.16*h),xa:int(.70*w)]
    gray=cv2.cvtColor(roi,cv2.COLOR_BGR2GRAY)
    small=cv2.resize(gray,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
    for s in (1.,.95,1.05,.90,1.10,.85,1.15,.80,1.20,.75,1.25,.70,1.30,.65,1.40,.60,1.50):
        title=cv2.resize(t['title'],None,fx=s,fy=s); th,tw=title.shape[:2]
        if roi.shape[0]<th or roi.shape[1]<tw:continue
        coarse=cv2.resize(cv2.cvtColor(title,cv2.COLOR_BGR2GRAY),None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
        if coarse.shape[0]>small.shape[0] or coarse.shape[1]>small.shape[1]:continue
        _,v,_,(dx,dy)=cv2.minMaxLoc(cv2.matchTemplate(small,coarse,cv2.TM_CCOEFF_NORMED))
        if v<.70:continue
        a,b=max(0,2*dx-5),max(0,2*dy-5)
        q=roi[b:2*dy+th+5,a:2*dx+tw+5]
        if q.shape[0]<th or q.shape[1]<tw:continue
        _,v,_,(dx,dy)=cv2.minMaxLoc(cv2.matchTemplate(q,title,cv2.TM_CCOEFF_NORMED))
        if v<.84:continue
        x,y=xa+a+dx,ya+b+dy
        def local(key,ox,oy,threshold):
            tpl=cv2.resize(t[key],None,fx=s,fy=s); hh,ww=tpl.shape[:2]
            px,py=round(x+ox*s),round(y+oy*s); pad=max(4,round(9*s))
            a,b=max(0,px-pad),max(0,py-pad)
            q=frame[b:py+hh+pad,a:px+ww+pad]
            if q.shape[0]<hh or q.shape[1]<ww:return None
            _,score,_,(i,j)=cv2.minMaxLoc(cv2.matchTemplate(q,tpl,cv2.TM_CCOEFF_NORMED))
            return (a+i+ww//2,b+j+hh//2,float(score)) if score>=threshold else None
        logo=local('logo',39,54,.85); close=local('close',-116,-1,.86)
        if logo and close and .18*w<close[0]<.62*w and .015*h<close[1]<.22*h:
            return close
    return None
