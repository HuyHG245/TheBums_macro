"""Optional, fail-closed modifier restoration before lobby START.
Use independently calibrated 1080p-normalized UI crops, never blind toggles.
No key injection, direct Roblox API, or dependency on the combat scheduler.
"""
from __future__ import annotations
from pathlib import Path
import time
import cv2
import numpy as np
from thebums_reconnect import Match, ReconnectError, NewDisconnect

MODIFIERS = ('oddball', 'injury_prone', 'chronic_injuries', 'fog', 'time_trial')
MODES = ('mission','attack','female')
LABELS = dict(zip(MODIFIERS, ('Oddball','Injury Prone','Chronic Injuries','Fog','Time Trial')))


def applicable(mode):
    if mode not in MODES: raise ValueError('Unsupported modifier profile')
    return MODIFIERS if mode=='mission' else MODIFIERS[1:]


def clean_profiles(raw):
    if not isinstance(raw,dict): raw={}
    result={}
    for mode in MODES:
        p=raw.get(mode,{})
        if not isinstance(p,dict): p={}
        selected=p.get('selected',[])
        if not isinstance(selected,list): selected=[]
        result[mode]={'enabled':p.get('enabled') is True,
                      'selected':[k for k in applicable(mode) if k in selected]}
    return result


def required_names(mode):
    return ('open','room','panel','close',*(f'{key}_{state}' for key in applicable(mode) for state in ('on','off')))


def load_templates(folder, mode):
    """Only named PNG files; reject flat, oversized, or missing crops."""
    root=Path(folder); result={}
    for name in required_names(mode):
        p=root/(name+'.png')
        try:
            if p.stat().st_size>2_000_000: raise ValueError('oversized')
            a=cv2.imdecode(np.frombuffer(p.read_bytes(),np.uint8),cv2.IMREAD_COLOR)
        except (OSError,ValueError,cv2.error): a=None
        if a is None or min(a.shape[:2])<8 or a.shape[0]>280 or a.shape[1]>650 or float(a.std())<5:
            raise ReconnectError(f'Modifiers: invalid or missing {name}.png ({mode})')
        result[name]=a
    for key in applicable(mode):
        a,b=result[key+'_on'],result[key+'_off']
        if a.shape!=b.shape:
            raise ReconnectError(f'Modifiers: {key} ON/OFF crops must have identical dimensions')
        if float(cv2.matchTemplate(a,b,cv2.TM_CCOEFF_NORMED)[0,0])>.94:
            raise ReconnectError(f'Modifiers: {key} ON/OFF crops insufficiently distinct')
    return result


def locate(frame, template, name, threshold=.88):
    """Unique best match within the central lobby/menu area, exact calibrated scale."""
    if not isinstance(frame,np.ndarray) or frame.ndim!=3: return None
    h,w=frame.shape[:2]; x0,y0=int(w*.15),int(h*.12);x1,y1=int(w*.85),int(h*.91)
    roi=frame[y0:y1,x0:x1];th,tw=template.shape[:2]
    if roi.shape[0]<th or roi.shape[1]<tw: return None
    scores=cv2.matchTemplate(roi,template,cv2.TM_CCOEFF_NORMED)
    _,score,_,(x,y)=cv2.minMaxLoc(scores)
    if not np.isfinite(score) or score<threshold: return None
    # Reject a second spatially separate instance instead of picking arbitrarily.
    scores[max(0,y-th//2):y+th//2+1,max(0,x-tw//2):x+tw//2+1]=-1
    if float(scores.max())>=score-.04: return None
    return Match(name,x+x0+tw//2,y+y0+th//2,float(score),tw,th,'modifiers')


def close_to(a,b):
    return a is not None and b is not None and abs(a.x-b.x)<=10 and abs(a.y-b.y)<=10


class ModifierRestore:
    def __init__(self, templates, mode, selected, capture, click, check, disconnect, lobby,
                 progress=lambda _:None, sleep=time.sleep, clock=time.monotonic):
        self.templates=templates;self.mode=mode;self.selected=set(selected)
        self.capture=capture;self.click=click;self.check=check;self.disconnect=disconnect
        self.lobby=lobby;self.progress=progress;self.sleep=sleep;self.clock=clock
        if not self.selected.issubset(applicable(mode)): raise ReconnectError('Invalid modifier profile')

    def frame(self):
        self.check();f=self.capture()
        if self.disconnect(f): raise NewDisconnect('Disconnected while restoring modifiers')
        return f

    def hit(self,f,name): return locate(f,self.templates[name],name)

    def stable(self, reader, timeout=8):
        end=self.clock()+timeout;previous=None
        while self.clock()<end:
            value=reader(self.frame())
            if value is not None and previous is not None and value[0]==previous[0] and close_to(value[1],previous[1]):
                return value
            previous=value;self.sleep(.22)
        raise ReconnectError('Modifiers: state could not be verified')

    def state(self,f,key):
        if not self.hit(f,'panel'):return None
        on=self.hit(f,key+'_on');off=self.hit(f,key+'_off')
        if on is not None and off is not None:return None
        if on:return True,on
        if off:return False,off
        return None

    def panel_control(self,f,name):
        if not self.hit(f,'panel'):return None
        h=self.hit(f,name)
        return (name,h) if h else None

    def lobby_control(self,f):
        h=self.hit(f,'open') if self.lobby(f) and self.hit(f,'room') and not self.hit(f,'panel') else None
        return ('open',h) if h else None

    def verified_click(self,reader,expected):
        fresh=reader(self.frame())
        if fresh is None or fresh[0]!=expected[0] or not close_to(fresh[1],expected[1]):
            raise ReconnectError('Modifiers: control changed before click')
        self.click(fresh[1])

    def run(self):
        self.progress('Opening verified modifier menu')
        self.verified_click(self.lobby_control,self.stable(self.lobby_control))
        for key in applicable(self.mode):
            reader=lambda f,k=key:self.state(f,k)
            desired=key in self.selected
            current=self.stable(reader)
            if current[0]!=desired:
                self.progress('Applying '+LABELS[key])
                self.verified_click(reader,current)
                self.stable(lambda f: (v if (v:=reader(f)) and v[0]==desired else None))
        # Re-read all rows on TWO new frames; don't start if any state is unknown.
        def verified_panel(f):
            for key in applicable(self.mode):
                v=self.state(f,key)
                if v is None or v[0]!=(key in self.selected):return None
            return self.panel_control(f,'close')
        self.verified_click(verified_panel,self.stable(verified_panel))
        self.stable(self.lobby_control)
        self.progress('Modifiers verified; lobby START may proceed')
        return True
