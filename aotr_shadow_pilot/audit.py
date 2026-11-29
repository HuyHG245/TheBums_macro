"""Bounded local paired diagnostics, separate from Temporal Guard and any action path.
One sample per task per result scan. CV labels are hypotheses, not ground truth.
"""
import math
import hashlib
from pathlib import Path
import cv2
import threading
import uuid
from datetime import datetime, timezone
import time
from collections import deque
import numpy as np
from .heading_locator import HeadingModels, heading_panel
from .onnx_shadow_runtime import LABEL_MAP, ResearchModels

AUDIT_MAX_CAPTURE_AGE=5.0  # diagnostic only, never used for action freshness
AUDIT_QUEUE_CAPACITY=3

LOOT_KINDS={'body','defence','offence','scroll','support'}

def candidate_rgb(screen, match):
    if not isinstance(screen,np.ndarray) or screen.dtype!=np.uint8 or screen.ndim!=3 or screen.shape[2]!=3:return None
    try:
        cx,cy,score,w,h=match
        if not all(math.isfinite(float(v)) for v in match) or not 0<=score<=1:return None
        w,h=int(w),int(h); x,y=int(cx)-w//2,int(cy)-h//2
        if min(w,h)<8 or w*h>262144 or max(w,h)>2048 or min(x,y)<0 or x+w>screen.shape[1] or y+h>screen.shape[0]:return None
        return screen[y:y+h,x:x+w,::-1]
    except (ValueError,TypeError,OverflowError):return None

RETRY_REF=Path(__file__).resolve().parent/'heading_refs'/'retry_full.png'
RETRY_SHA='bc96184c5013aed478955a376985e99b9fdf12cb6ca1faa98c9963614af97b12'

def retry_panel(screen,match):
    # Anchor near the actual verified match, but do not treat a text-only crop as a full button.
    if candidate_rgb(screen,match) is None:return None
    cx,cy,_,w,h=match;cx,cy=int(cx),int(cy)
    rx=max(150,int(w));ry=max(55,int(h))
    x0,y0=max(0,cx-rx),max(0,cy-ry);x1,y1=min(screen.shape[1],cx+rx),min(screen.shape[0],cy+ry)
    return screen[y0:y1,x0:x1,::-1]

def retry_reference():
    raw=RETRY_REF.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=RETRY_SHA:raise ValueError('Retry reference integrity')
    im=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
    if im is None:raise ValueError('Retry reference unreadable')
    return im[:,:,::-1].copy()

def locate_retry(panel,ref):
    best=None
    for scale in (1.,.8,.9,1.1,1.2,.65,1.4,1.6):
        w,h=round(ref.shape[1]*scale),round(ref.shape[0]*scale)
        if w>panel.shape[1] or h>panel.shape[0]:continue
        tpl=cv2.resize(ref,(w,h),interpolation=cv2.INTER_AREA if scale<1 else cv2.INTER_LINEAR)
        _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(panel,tpl,cv2.TM_CCOEFF_NORMED))
        if math.isfinite(score) and (best is None or score>best[0]):best=(float(score),x,y,w,h)
    if best is None:return None,0.
    score,x,y,w,h=best
    return (panel[y:y+h,x:x+w] if score>=.78 else None),score

class Audit:
    def __init__(self, telemetry, factory=None, clock=time.monotonic, crop_store=None):
        self.telemetry=telemetry;self.clock=clock;self.factory=factory or (lambda:HeadingModels(threads=1))
        self.crop_store=crop_store
        self.cv=threading.Condition();self.pending=deque();self.worker=None;self.closed=False;self.active=False
        self.generation=0;self.session=None;self.seen=set();self.disabled=set()
    def record(self,event,**fields):
        if self.telemetry:self.telemetry.record(event,**fields)
    def _invalidate(self):
        for job in self.pending:self.record('audit_cancelled',**job[1],reason='lifecycle_reset')
        self.pending.clear();self.generation+=1;self.session=None;self.active=False;self.seen.clear()
    def reset(self,session=None):
        # Hard lifecycle boundary: pause, stop, close; legacy API retained.
        with self.cv:
            self._invalidate();self.session=session;self.active=session is not None and not self.closed;self.cv.notify_all()
    def begin_scan(self,session):
        # A new scan is NOT a stop. Queued diagnostics retain their original scan ID.
        with self.cv:
            if self.closed:return False
            self.session=session;self.active=True;self.seen.clear();return True
    def close(self):
        with self.cv:
            self.closed=True;self._invalidate();self.cv.notify_all()
            return self.worker is None or not self.worker.is_alive()
    def submit(self,task,roi,ts,frame,cv_label,cv_score,threshold,geometry,*,candidate_box=None,frame_shape=None):
        with self.cv:
            fields=dict(session=self.session,frame=frame,task=task,research_only=True,audit_schema_version=2)
            def skip(reason):
                self.record('audit_skipped',**fields,reason=reason);return False
            if not self.active or self.closed:return skip('inactive')
            if task in self.seen:return skip('already_sampled')
            if task in self.disabled:return skip('task_disabled')
            if task not in LABEL_MAP:return skip('unsupported_task')
            try:age=self.clock()-float(ts)
            except (ValueError,TypeError,OverflowError):return skip('invalid_timestamp')
            if not math.isfinite(age) or age<0:return skip('invalid_timestamp')
            fields['capture_age_ms']=age*1000
            if age>AUDIT_MAX_CAPTURE_AGE:return skip('capture_expired')
            if not isinstance(roi,np.ndarray) or roi.dtype!=np.uint8 or roi.ndim!=3 or roi.shape[2]!=3 or min(roi.shape[:2])<8 or max(roi.shape[:2])>2048 or roi.shape[0]*roi.shape[1]>262144:return skip('invalid_roi')
            if not all(math.isfinite(float(v)) and 0<=float(v)<=1 for v in (cv_score,threshold)):return skip('invalid_score')
            fields.update(audit_id=uuid.uuid4().hex,cv_label=cv_label,cv_score=float(cv_score),threshold=float(threshold),geometry=geometry,cv_certain=bool(cv_score>=threshold),roi_width=roi.shape[1],roi_height=roi.shape[0],submitted_utc=datetime.now(timezone.utc).isoformat())
            if candidate_box is not None:fields['candidate_xywh']=[int(v) for v in candidate_box]
            if frame_shape is not None:fields['frame_wh']=[int(v) for v in frame_shape]
            if len(self.pending)>=AUDIT_QUEUE_CAPACITY:self.record('audit_queue_full',**fields,reason='queue_full');return False
            self.pending.append((self.generation,fields,float(ts),roi.copy()));self.seen.add(task)
            self.record('audit_submitted',**fields)
            if self.worker is None:
                self.worker=threading.Thread(target=self._run,daemon=True,name='aotr-paired-audit');self.worker.start()
            self.cv.notify();return True
    def _run(self):
        model=None;retry_ref=None;model_hashes={}
        while True:
            with self.cv:
                self.cv.wait_for(lambda:self.closed or self.pending)
                if self.closed:return
                gen,fields,ts,roi=self.pending.popleft()
            task=fields['task'];started=self.clock();outcome={}; crop=None
            try:
                if started-ts>AUDIT_MAX_CAPTURE_AGE:outcome=dict(reason='expired_before_inference')
                else:
                    if model is None:model=self.factory()
                    if task=='terminal':
                        roi,locator,score,margin=model.locate(roi)
                        outcome.update(locator_label=locator,locator_score=score,locator_margin=margin)
                    elif task=='retry':
                        if retry_ref is None:retry_ref=retry_reference()
                        roi,score=locate_retry(roi,retry_ref)
                        outcome.update(locator_score=score)
                    if roi is None:outcome.update(reason='locator_abstain')
                    else:
                        crop=roi
                        model.last_prediction_details=None
                        label,confidence=ResearchModels.predict(model,task,roi)
                        details=model.last_prediction_details
                        if details is not None:
                            outcome['raw_label']=details['raw_label']
                            guard=details.get('guard')
                            if guard is not None:
                                outcome.update(guard_label=guard['label'],guard_similarity=guard['similarity'],guard_margin=guard['margin'])
                                outcome['guard_rejections']=[reason for failed,reason in ((guard['label']!=details['raw_label'],'label_mismatch'),(guard['similarity']<.96,'similarity_below_threshold'),(guard['margin']<.035,'margin_below_threshold')) if failed]
                        if task not in model_hashes:
                            model_hashes[task]=hashlib.sha256((model.model_root/f'{task}.onnx').read_bytes()).hexdigest()
                        outcome['model_sha256']=model_hashes[task]
                        if not math.isfinite(confidence) or not 0<=confidence<=1 or label not in LABEL_MAP[task]+['other']:raise ValueError('invalid prediction')
                        accepted=confidence>=.98 and label not in ('other','__background__') and (task!='terminal' or label==locator)
                        relation=('agree' if label==fields['cv_label'] else 'disagree') if accepted else 'abstain'
                        outcome.update(reason='inferred',label=label,confidence=confidence,accepted=accepted,relation=relation)
            except Exception as exc:
                outcome.update(reason='error',error_type=type(exc).__name__)
            finished=self.clock()
            with self.cv:
                if gen!=self.generation or self.closed:
                    # Retain diagnostic reason, but do not publish an eligible result or save a crop.
                    self.record('audit_stale',**fields,reason='lifecycle_reset',inference_reason=outcome.get('reason','unknown'));continue
                if outcome['reason']=='error':self.disabled.add(task)
                self.record('audit_result',**fields,**outcome,elapsed_ms=(finished-started)*1000,result_age_ms=(finished-ts)*1000,late_diagnostic=finished-ts>AUDIT_MAX_CAPTURE_AGE)
            # Disk I/O is on the audit worker, outside the queue lock. A valid result
            # committed before Stop may finish writing; invalidated jobs never save.
            if self.crop_store is not None and crop is not None and outcome.get('relation') in ('disagree','abstain'):
                try:
                    status,digest=self.crop_store.save(crop, {**fields,**outcome,'run':getattr(self.telemetry,'run',None)})
                    self.record('audit_crop',**fields,reason=status,pixel_sha256=digest)
                except Exception as exc:self.record('audit_crop',**fields,reason='storage_error',error_type=type(exc).__name__)
    def observe(self,screen,ts,frame,terminal,threshold,loot,loot_threshold):
        rows=[(m[2],k) for k,m in terminal if k in ('completed','failed') and math.isfinite(m[2])]
        if rows:
            score,kind=max(rows)
            # Also audit uncertain candidates: the temporal bridge can reject old
            # frames after slow legacy matching, but the research path stays useful.
            self.submit('terminal',heading_panel(screen),ts,frame,'mission_'+kind,score,threshold,'heading_panel')
        else:self.record('audit_skipped',session=self.session,frame=frame,task='terminal',reason='no_cv_candidate')
        rows=[(m[2],k,m) for k,m in loot if k in LOOT_KINDS and math.isfinite(m[2]) and m[2]>=max(.0,loot_threshold-.12)]
        if rows:
            score,kind,m=max(rows,key=lambda x:x[0]);roi=candidate_rgb(screen,m)
            box=None
            if roi is not None:
                cx,cy,_,w,h=m;box=(int(cx)-int(w)//2,int(cy)-int(h)//2,int(w),int(h))
            self.submit('loot',roi,ts,frame,'loot_'+kind,score,loot_threshold,'legacy_candidate_crop',candidate_box=box,frame_shape=(screen.shape[1],screen.shape[0]) if roi is not None else None)
        else:self.record('audit_skipped',session=self.session,frame=frame,task='loot',reason='no_supported_cv_candidate')
    def retry(self,screen,ts,match,threshold):
        return self.submit('retry',retry_panel(screen,match),ts,'verified_retry','retry',match[2],threshold,'full_button_locator')
