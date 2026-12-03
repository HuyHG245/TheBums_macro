"""Offline picture match preview, never a production click authority."""
from pathlib import Path
from time import perf_counter
import cv2
import numpy as np


def read_picture(path):
    if not path:raise ValueError('Required picture is missing')
    p=Path(path)
    if p.stat().st_size>25*1024*1024:raise ValueError('Picture file is too large')
    img=cv2.imdecode(np.fromfile(p,dtype=np.uint8),cv2.IMREAD_COLOR)
    if img is None or img.shape[0]*img.shape[1]>16_000_000:raise ValueError('Invalid or oversized picture')
    return img


def preview_match(screenshot,template):
    frame,tpl=read_picture(screenshot),read_picture(template)
    h,w=frame.shape[:2];th,tw=tpl.shape[:2]
    if th>h or tw>w or min(th,tw)<2:raise ValueError('Picture does not fit screenshot')
    if np.max(np.std(tpl.astype(np.float32),axis=(0,1)))<1e-4:raise ValueError('Picture has no distinctive detail')
    start=perf_counter();res=cv2.matchTemplate(frame,tpl,cv2.TM_CCOEFF_NORMED);_,score,_,(x,y)=cv2.minMaxLoc(res);ms=(perf_counter()-start)*1000
    canvas=frame.copy();cv2.rectangle(canvas,(x,y),(x+tw-1,y+th-1),(0,210,255),2)
    scale=min(1,760/w,480/h);canvas=cv2.resize(canvas,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA) if scale<1 else canvas
    return canvas,dict(score=score,elapsed_ms=ms,width=w,height=h,x=x,y=y)
