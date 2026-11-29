"""Read-only temporal shadow confirmation. Does not emit macro actions."""
from dataclasses import dataclass
from math import isfinite
from .onnx_shadow_runtime import Observation, ROUTES, LABEL_MAP

@dataclass(frozen=True)
class TemporalResult:
    label: str | None
    reason: str
    streak: int = 0
    production_override: bool = False

class TemporalGuard:
    def __init__(self, required=3, min_gap=.05, max_gap=.5):
        if type(required) is not int or required < 1 or not all(isfinite(v) for v in (min_gap,max_gap)) or not 0 < min_gap <= max_gap:
            raise ValueError('invalid temporal config')
        self.required=required; self.min_gap=min_gap; self.max_gap=max_gap
        self.reset()
    def reset(self):
        self.session=None; self.context=None; self.last={}; self.streak={}
    def begin(self,session):
        if not isinstance(session,str) or not session: raise ValueError('invalid session')
        self.reset(); self.session=session
    def observe(self,session,context,frame,timestamp,obs,enabled=False,paused=False,conflict=False):
        def stop(reason):
            self.streak.clear(); return TemporalResult(None,reason)
        if enabled is not True or paused is not False: return stop('inactive')
        if session != self.session or self.session is None: return stop('session_mismatch')
        if not isinstance(context,str) or not isinstance(obs,Observation):return stop('invalid_input')
        if type(frame) is not int or frame < 0 or type(timestamp) not in (float,int) or not isfinite(timestamp) or timestamp<0:return stop('invalid_clock')
        if context != self.context: self.streak.clear(); self.context=context
        task=obs.task
        if not isinstance(task,str) or task not in ROUTES or context not in ROUTES[task]:return stop('context_mismatch')
        prev=self.last.get(task)
        if prev and (frame<=prev[0] or timestamp<=prev[1]):return stop('stale_frame')
        self.last[task]=(frame,timestamp)
        if conflict is not False or obs.production_override is not False:return stop('conflict')
        if obs.reason!='research_only' or obs.label not in LABEL_MAP[task] or obs.label in ('other','__background__') or type(obs.confidence) not in (float,int) or not isfinite(obs.confidence) or not .98<=obs.confidence<=1:return stop('abstain')
        old=self.streak.get(task)
        if old and timestamp-old[2]<self.min_gap:return stop('too_fast')
        n=old[1]+1 if old and old[0]==obs.label and timestamp-old[2]<=self.max_gap else 1
        self.streak[task]=(obs.label,n,timestamp)
        return TemporalResult(obs.label if n>=self.required else None,'shadow_confirmed' if n>=self.required else 'pending',n)
