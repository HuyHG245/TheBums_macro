"""Research-only central heading locator; runs inside shadow worker, not legacy scanner."""
from pathlib import Path
import hashlib
import math
import cv2
import numpy as np
from .onnx_shadow_runtime import ResearchModels

ROOT=Path(__file__).resolve().parent/'heading_refs'
REFERENCE_HASHES={
    'mission_completed': '4a24ea386432788cd50d724fca473dd3a78500957caeabb78f80e4d4598d1299',
    'mission_failed': 'eac47e4077b23b5173ac025ed75ad80df9013745e37cefc6a14aa9377b056c2c',
}
CANONICAL_WIDTH=653  # central 34% of 1920px reference screen
MIN_SCORE=.78
MIN_MARGIN=.08


def heading_panel(bgr):
    """View only: no extra screenshot or resizing on macro thread."""
    if not isinstance(bgr,np.ndarray) or bgr.dtype!=np.uint8 or bgr.ndim!=3 or bgr.shape[2]!=3:return None
    h,w=bgr.shape[:2]
    if not (640<=w<=3500 and 480<=h<=1440 and 1.2<=w/h<=2.5):return None
    x0,x1=int(w*.33),int(w*.67);y0,y1=int(h*.10),int(h*.31)
    p=bgr[y0:y1,x0:x1,::-1]
    if p.shape[0]*p.shape[1]>262144:return None
    return p


class HeadingModels(ResearchModels):
    def __init__(self,telemetry=None,**kw):
        super().__init__(**kw);self.refs=None;self.telemetry=telemetry
    def _references(self):
        if self.refs is None:
            refs={}
            for label,digest in REFERENCE_HASHES.items():
                raw=(ROOT/(label+'.png')).read_bytes()
                if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError('heading reference checksum mismatch')
                bgr=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
                if bgr is None:raise ValueError('heading reference unreadable')
                refs[label]=cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB)
            self.refs=refs
        return self.refs
    def locate(self,panel):
        h,w=panel.shape[:2]
        new_h=round(h*CANONICAL_WIDTH/w)
        if not 70<=new_h<=350:return None,'invalid_panel_geometry',0.,0.
        image=cv2.resize(panel,(CANONICAL_WIDTH,new_h),interpolation=cv2.INTER_AREA if w>=CANONICAL_WIDTH else cv2.INTER_CUBIC)
        candidates=[]
        for label,tpl in self._references().items():
            th,tw=tpl.shape[:2]
            if th>new_h or tw>CANONICAL_WIDTH:continue
            _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(image,tpl,cv2.TM_CCOEFF_NORMED))
            if math.isfinite(score):candidates.append((float(score),label,x,y,tw,th))
        candidates.sort(reverse=True)
        if len(candidates)!=2:return None,'locator_unavailable',0.,0.
        score,label,x,y,w,h=candidates[0];margin=score-candidates[1][0]
        if score<MIN_SCORE or margin<MIN_MARGIN:return None,'locator_abstain',score,margin
        return image[y:y+h,x:x+w],label,score,margin
    def predict(self,task,roi):
        if task!='terminal':raise ValueError('heading pilot supports Terminal only')
        crop,label,score,margin=self.locate(roi)
        if crop is None:
            if self.telemetry:self.telemetry.record('locator_abstain',reason=label,score=score,margin=margin)
            return 'other',1.
        if self.telemetry:self.telemetry.record('onnx_attempt')
        predicted,confidence=super().predict(task,crop)
        if self.telemetry:self.telemetry.record('onnx_completed',label=predicted,confidence=confidence,locator_label=label,locator_score=score,locator_margin=margin)
        return (predicted,confidence) if predicted==label else ('other',confidence)
