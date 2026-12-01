"""Compact fallback screening must preserve exhaustive color matches."""
from pathlib import Path
import cv2
import numpy as np
import pytest
from thebums_multires_raid import SupplementalRaidControls, REGIONS, THRESHOLDS, SCALES
ROOT=Path(__file__).resolve().parents[2]
def path(n):return str(ROOT/'image'/n)
class Exhaustive(SupplementalRaidControls):
    def _match(self,frame,kind,path,*,hover=False):
        h,w=frame.shape[:2]; l,t,r,b=REGIONS[kind]; x,y=int(l*w),int(t*h)
        area=frame[y:int(b*h),x:int(r*w)]
        if hover:area=cv2.cvtColor(area,cv2.COLOR_BGR2GRAY)
        for tpl in self._templates(kind,path):
            if hover:tpl=cv2.bitwise_not(cv2.cvtColor(tpl,cv2.COLOR_BGR2GRAY))
            th,tw=tpl.shape[:2]
            if th>area.shape[0] or tw>area.shape[1] or tpl.std()<3:continue
            _,score,_,pos=cv2.minMaxLoc(cv2.matchTemplate(area,tpl,cv2.TM_CCOEFF_NORMED))
            if np.isfinite(score) and score>=THRESHOLDS[kind]:return (x+pos[0]+tw//2,y+pos[1]+th//2,score,tw,th)
        return None
@pytest.mark.parametrize('kind',['skip','header','finish','open','recording_retry'])
@pytest.mark.parametrize('scale',[SCALES[0],SCALES[-1]])
def test_exact_match_parity(kind,scale):
    rng=np.random.default_rng(152); frame=rng.integers(20,180,(1080,1920,3),dtype=np.uint8)
    a,b=Exhaustive(),SupplementalRaidControls()
    assert a._match(frame,kind,path)==b._match(frame,kind,path)
    tpl=cv2.resize(cv2.imread(path('compat1366_'+kind+'.png')),None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
    l,t,r,d=REGIONS[kind];x,y=int(l*1920)+5,int(t*1080)+5;h,w=tpl.shape[:2]
    frame[y:y+h,x:x+w]=tpl
    expected=a._match(frame,kind,path)
    assert expected is not None and b._match(frame,kind,path)==expected
    b.clear();assert not b.prepared and not b.bank
@pytest.mark.parametrize('client',[False,True])
def test_video_matches_exhaustive(client):
    video=Path('/mnt/data/20261201-0943-05.3444844.mp4')
    if not video.exists():pytest.skip('private video not distributed')
    cap=cv2.VideoCapture(str(video));a,b=Exhaustive(),SupplementalRaidControls()
    try:
        for sec in [0,12,25,28,35,40,50,60,70,85,100,105,110,115,119]:
            cap.set(cv2.CAP_PROP_POS_MSEC,sec*1000);ok,img=cap.read();assert ok
            if client:img=img[24:721]
            img=cv2.resize(img,(round(img.shape[1]*1080/img.shape[0]),1080))
            for kind in ('skip','header','finish'):
                assert b.find(img,kind,path)==a.find(img,kind,path),(sec,kind)
    finally:cap.release()
