"""PS input fallback on synthetic composites of original templates; no Windows input."""
from pathlib import Path
import ast
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
import thebums_reconnect as rc

ROOT=Path(__file__).resolve().parents[2]

def composite(scale=1.,anchor=True,duplicate=False):
    m=rc.ImageMatcher(str(ROOT/'image'))
    f=np.zeros((1080,1920,3),np.uint8)
    parts=[('ps_input',345,895,scale)]
    if anchor:parts.append(('generate',250,975,1.))
    if duplicate:parts.append(('ps_input',345,840,scale))
    for n,x,y,s in parts:
        t=cv2.resize(m.templates[n],None,fx=s,fy=s,interpolation=cv2.INTER_CUBIC)
        h,w=t.shape[:2];f[y-h//2:y-h//2+h,x-w//2:x-w//2+w]=t
    return m,f

@pytest.mark.parametrize('scale',[.75,1.,1.25,1.5])
def test_shifted_and_scaled_private_input(scale):
    m,f=composite(scale)
    hit=m.find(f,'ps_input')
    assert hit and hit.source=='opencv_ps_anchor' and abs(hit.x-345)<=2 and abs(hit.y-895)<=2

@pytest.mark.parametrize('anchor,duplicate',[(False,False),(True,True)])
def test_unverified_or_ambiguous_field(anchor,duplicate):
    m,f=composite(anchor=anchor,duplicate=duplicate)
    assert m._private_input_fallback(f) is None


def test_blank_marker_cannot_authorize_typing_without_generate():
    m=SimpleNamespace(find=lambda f,key: rc.Match(key,100,950,.99,91,16) if key=='ps_input' else None)
    flow=rc.ImageReconnectFlow(m,lambda:None,lambda _:pytest.fail('unsafe click'),lambda:None,lambda _:False,lambda *a:None,lambda _:pytest.fail('unsafe typing'),lambda _:False,server_mode='ps_code',ps_code='example')
    flow._wait_for=lambda *a,**kw:m.find(None,'ps_input')
    with pytest.raises(rc.ReconnectError):flow._step(3,8,'Enter PS Code','ps_input','generate')


def test_input_stage_and_two_frame_receipt():
    from test_adaptive_reconnect import Clock
    c=Clock();events=[];state={'ps_input','generate'}
    m=SimpleNamespace(find=lambda f,key: rc.Match(key,100,950,.99,91,16) if key in f else None)
    def enter(_):
        events.append('typed');state.remove('ps_input')
    def progress(*a):events.append(a[3])
    flow=rc.ImageReconnectFlow(m,lambda:state,lambda _:events.append('click'),lambda:None,lambda _:False,progress,enter,lambda _:False,server_mode='ps_code',ps_code='example')
    flow._sleep=c.sleep
    assert flow._step(3,8,'Enter PS Code','ps_input','generate')
    assert events==['Detecting','Clicking','click','Typing','typed','Verifying','Confirmed']
