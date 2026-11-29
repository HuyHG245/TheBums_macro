"""Optional asynchronous, observation-only bridge. No macro imports or action callbacks.
One worker, one pending ROI, bounded diagnostics. Explicit lifecycle. RGB uint8 only.
Caller must use real monotonic capture timestamps and unique session IDs.
"""
from collections import Counter,deque
from dataclasses import dataclass
from math import isfinite
import threading,time
import numpy as np
from .onnx_shadow_runtime import ResearchModels,observe,ROUTES
from .onnx_temporal_guard import TemporalGuard

@dataclass(frozen=True)
class Event:
 session:str
 context:str
 task:str
 frame:int
 captured_at:float
 label:str|None
 reason:str
 confidence:float|None
 temporal_label:str|None
 elapsed_ms:float
 production_override:bool=False

class ShadowBridge:
 def __init__(self,*,enabled=False,threads=1,rate_hz=10,history_limit=256,max_age=.5,model_factory=None,clock=time.monotonic,telemetry=None):
  if type(enabled) is not bool or type(threads) is not int or not 1<=threads<=4 or type(rate_hz) not in (int,float) or not isfinite(rate_hz) or not 1<=rate_hz<=10 or type(history_limit) is not int or not 1<=history_limit<=4096 or not isinstance(max_age,(int,float)) or not isfinite(max_age) or not .05<=max_age<=.5:raise ValueError('invalid bridge configuration')
  self.telemetry=telemetry
  self.enabled=enabled;self.clock=clock;self.max_age=max_age;self.interval=1/rate_hz;self.factory=model_factory or (lambda:ResearchModels(threads=threads));self.cv=threading.Condition();self.events=deque(maxlen=history_limit);self.stats=Counter();self.generation=0;self.session=None;self.context=None;self.paused=False;self.closed=False;self.worker=None;self.pending=None;self.last={};self.disabled_tasks=set()
 def _record(self,kind,**fields):
  if self.telemetry is not None:
   self.telemetry.record(kind,**fields)
 def _invalidate(self):
  if self.pending is not None:
   self.stats['cancelled_pending']+=1
   self._record('cancelled_pending',session=self.pending[1],frame=self.pending[4])
  self.generation+=1;self.pending=None;self.events.clear();self.cv.notify_all()
 def start(self,session):
  if not isinstance(session,str) or not session:raise ValueError('invalid session')
  with self.cv:
   if self.closed:raise RuntimeError('bridge closed')
   self._invalidate();self.last.clear();self.session=session;self.context=None;self.paused=False
   if self.enabled and self.worker is None:
    self.worker=threading.Thread(target=self._run,daemon=True,name='aotr-shadow');self.worker.start()
 def set_context(self,context):
  if not isinstance(context,str):raise ValueError('invalid context')
  with self.cv:
   if context!=self.context:self._invalidate();self.context=context
 def pause(self):
  with self.cv:self._invalidate();self.paused=True
 def resume(self):
  with self.cv:self._invalidate();self.paused=False
 def stop(self):
  with self.cv:self._invalidate();self.session=None;self.context=None
 def close(self,timeout=1.):
  with self.cv:
   self._invalidate();self.closed=True;self.session=None;w=self.worker
  if w is not None:w.join(timeout)
  return w is None or not w.is_alive()
 def snapshot(self):
  with self.cv:return dict(self.stats),list(self.events)
 def submit(self,session,context,task,frame,captured_at,roi,*,cv_uncertain,conflict=False):
  # No caller waits for inference. A brief mutex protects only lifecycle and a bounded ROI copy.
  with self.cv:
   def reject(reason,reset=False):
    self.stats[reason]+=1
    self._record(reason,session=session,frame=frame,task=task)
    if reset:self._invalidate()
    return False
   if self.closed or not self.enabled or self.session is None or self.paused:return reject('inactive')
   if session!=self.session or context!=self.context:return reject('session_or_context_mismatch')
   if not isinstance(task,str) or task not in ROUTES or context not in ROUTES[task]:return reject('unsupported_route')
   if task in self.disabled_tasks:return reject('task_disabled_after_error')
   if conflict is not False or cv_uncertain is not True:return reject('conflict_or_cv_certain',True)
   now=self.clock()
   if type(frame) is not int or frame<0 or type(captured_at) not in (int,float) or not isfinite(captured_at) or captured_at>now or now-captured_at>self.max_age:return reject('invalid_or_expired_capture',True)
   if not isinstance(roi,np.ndarray) or roi.dtype!=np.uint8 or roi.ndim!=3 or roi.shape[2]!=3 or min(roi.shape[:2])<8 or max(roi.shape[:2])>2048 or roi.shape[0]*roi.shape[1]>262144:return reject('invalid_roi',True)
   key=(context,task);prev=self.last.get(key)
   if prev and (frame<=prev[0] or captured_at<=prev[1]):return reject('stale_frame',True)
   if prev and captured_at-prev[1]+1e-9<self.interval:return reject('throttled')
   self.last[key]=(frame,captured_at)
   if self.pending is not None:
    self.stats['replaced_pending']+=1
    self._record('replaced_pending',session=self.pending[1],frame=self.pending[4])
   self.pending=(self.generation,session,context,task,frame,captured_at,roi.copy());self.stats['submitted']+=1;self.cv.notify();return True
 def _run(self):
  models=None;guard=TemporalGuard();epoch=None
  while True:
   with self.cv:
    self.cv.wait_for(lambda:self.closed or self.pending is not None)
    if self.closed:return
    job=self.pending;self.pending=None
   gen,session,context,task,frame,ts,roi=job
   if self.clock()-ts>self.max_age:
    with self.cv:self.stats['expired_before_inference']+=1
    self._record('expired_before_inference',session=session,frame=frame,task=task)
    guard.reset();epoch=None;continue
   st=time.perf_counter()
   try:
    if self.telemetry is not None:self.telemetry.job.fields=dict(session=session,frame=frame,task=task)
    self._record('worker_started',session=session,frame=frame,task=task)
    if models is None:models=self.factory()
    o=observe(models,task,context,roi,True,True)
    if o.reason=='inference_error':raise RuntimeError('inference failed')
    if gen!=epoch:guard.begin(session);epoch=gen
    result=guard.observe(session,context,frame,ts,o,enabled=True) if task!='loot' else None
    event=Event(session,context,task,frame,ts,o.label,o.reason,o.confidence,result.label if result else None,(time.perf_counter()-st)*1000)
   except Exception:
    with self.cv:
     self.disabled_tasks.add(task);self.stats['inference_error']+=1
     self._record('inference_error',session=session,frame=frame,task=task)
     if gen==self.generation:self._invalidate()
    guard.reset();epoch=None;continue
   with self.cv:
    if self.closed or gen!=self.generation or self.clock()-ts>self.max_age:
     self.stats['discarded_stale_result']+=1
     self._record('discarded_stale_result',session=session,frame=frame,task=task)
     guard.reset();epoch=None;continue
    self.events.append(event);self.stats['processed']+=1
    self._record('processed',session=session,frame=frame,task=task,label=event.label,confidence=event.confidence,reason=event.reason,temporal_label=event.temporal_label,elapsed_ms=event.elapsed_ms)
    if event.label is None:self._record('abstained',session=session,frame=frame,task=task)
    if result and result.label:
     self.stats['confirmed']+=1
     self._record('confirmed',session=session,frame=frame,task=task,label=result.label)
