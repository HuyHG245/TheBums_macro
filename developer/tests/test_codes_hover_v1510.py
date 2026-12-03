"""Synthetic hover transforms and injected click sequence; never send desktop input."""
from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
import thebums_reconnect as rc

ROOT=Path(__file__).resolve().parents[2]

def image_matcher():return rc.ImageMatcher(str(ROOT/'image'))

def frame_with(m, kind='inverse', duplicate=False):
    t=m.templates['codes'];h,w=t.shape[:2]
    if kind=='inverse':t=255-t
    elif kind=='bright':t=cv2.convertScaleAbs(t,alpha=.7,beta=65)
    elif kind=='grey':t=cv2.cvtColor(cv2.cvtColor(t,cv2.COLOR_BGR2GRAY),cv2.COLOR_GRAY2BGR)
    f=np.full((1080,1920,3),40,np.uint8)
    f[820:820+h,950:950+w]=t
    if duplicate:f[750:750+h,690:690+w]=t
    return f

@pytest.mark.parametrize('kind',['original','bright','grey','inverse'])
def test_codes_color_changes(kind):
    m=image_matcher();f=frame_with(m,kind);hit=m.find(f,'codes')
    assert hit and (hit.x,hit.y)==(1008,837)
    assert m._codes_hover_fallback(f) is not None
    if kind=='original':assert hit.source=='opencv'
    if kind=='inverse':assert hit.source=='opencv_codes_edges'

@pytest.mark.parametrize('duplicate',[True,False])
def test_edges_reject_ambiguous_or_blank(duplicate):
    m=image_matcher();f=frame_with(m,duplicate=True) if duplicate else np.zeros((1080,1920,3),np.uint8)
    assert m._codes_hover_fallback(f) is None

def simulate(case):
    calls=[];orig=rc.Match('codes',100,200,.99,117,35);current=rc.Match('codes',100,200,.99,113,31,'opencv_codes_edges')
    if case=='moved':current=rc.Match('codes',125,200,.99,113,31)
    if case=='missing':current=None
    def find(f,key):
        if key=='generate':return orig if case=='opened' else None
        return current
    def guard():
        if case=='paused' and ('move',100,200) in calls:raise rc.ReconnectError('paused')
    def click():calls.append(('click',));return False if case=='rejected' else None
    opts=dict(matcher=SimpleNamespace(find=find),capture=lambda:'fresh',disconnect=lambda f:case=='disconnect',
        to_screen=lambda x,y:(x,y),input_api=SimpleNamespace(moveTo=lambda x,y:calls.append(('move',x,y)),moveRel=lambda x,y:calls.append(('nudge',x,y)),click=click),guard=guard,pointer_safe=lambda x,y:case!='focus',sleep=lambda s:calls.append(('sleep',s)))
    return calls,lambda:rc.click_codes_verified(orig,**opts)

@pytest.mark.parametrize('case',['moved','missing','paused','focus','disconnect'])
def test_no_click_after_target_or_context_changed(case):
    calls,run=simulate(case)
    with pytest.raises(rc.ReconnectError):run()
    assert ('click',) not in calls

def test_hover_verified_click():
    calls,run=simulate('ok');assert run() is True
    assert calls==[('move',100,200),('sleep',.05),('nudge',1,0),('sleep',.25),('click',)]

def test_late_open_skips_toggle():
    calls,run=simulate('opened');assert run() is False
    assert ('click',) not in calls

def test_click_rejection_reported():
    calls,run=simulate('rejected')
    with pytest.raises(rc.ReconnectError,match='click rejected'):run()
    assert calls.count(('click',))==1

def test_late_generate_receipt_while_codes_remains():
    from test_adaptive_reconnect import Clock
    c=Clock();clicks=[];calls=[];hit=rc.Match('codes',100,200,.99,117,35)
    m=SimpleNamespace(find=lambda f,n:hit if n=='codes' else None)
    flow=rc.ImageReconnectFlow(m,lambda:None,lambda h:clicks.append(h),lambda:None,lambda _:False,lambda *a:None,lambda _:None,lambda _:False)
    def wait(n,**kw):
        calls.append(n)
        return hit if n=='codes' or calls.count('generate')>=2 else None
    flow._wait_for=wait;flow._sleep=c.sleep
    assert flow._step(1,3,'Open VIP Servers','codes','generate')
    assert len(clicks)==1 and calls==['codes','generate','generate']
