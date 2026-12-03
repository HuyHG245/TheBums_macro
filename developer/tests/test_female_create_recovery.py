"""Regression for Female Raid detail visible while the list card remains on screen."""
from pathlib import Path
import cv2
import numpy as np
import pytest
import thebums_reconnect as rc
import thebums_adaptive_reconnect as adaptive
from test_adaptive_reconnect import Clock, Matcher, flow, controller

ROOT=Path(__file__).resolve().parents[2]

@pytest.fixture
def scene():
    matcher=rc.ImageMatcher(str(ROOT/'image'))
    frame=np.zeros((1080,1920,3),np.uint8)
    for key,x,y in [('female_detail_title',599,309),('female_create_button',805,819)]:
        t=matcher.templates[key];h,w=t.shape[:2];frame[y:y+h,x:x+w]=t
    return matcher,frame

@pytest.mark.parametrize('size',[(1920,1080),(1366,768),(1280,720)])
def test_detail_and_create(scene,size):
    matcher,frame=scene
    f=cv2.resize(cv2.resize(frame,size),(1920,1080))
    hit=matcher.find(f,'raid_create_female')
    assert hit and hit.source=='opencv_female_detail'
    assert abs(hit.x-889)<5 and abs(hit.y-838)<5
    assert matcher.find(f,'female_selected')

@pytest.mark.parametrize('erase',[(599,309,1002,358),(805,819,973,858)])
def test_both_anchors_required(scene,erase):
    matcher,frame=scene;x,y,X,Y=erase;frame[y:Y,x:X]=0
    assert matcher._female_detail_create(frame) is None

def test_not_rewind_on_card_only():
    ctl,_,f=controller(dest='female');i=next(i for i,v in enumerate(f._route()) if v[0]=='Select Female Titan')
    ctl.complete(i);ctl.begin(i+1)
    obs=ctl.scanner.scan({'female_raid'});assert obs and obs.index==i
    assert not ctl._allowed(obs)
    assert ctl._allowed(ctl.scanner.scan({'female_raid','attack_selected'}))

def test_existing_create_skips_redundant_female_click(monkeypatch):
    clock=Clock();monkeypatch.setattr(rc,'time',clock)
    f=flow(dest='female');f.capture=lambda:{'female_raid','raid_create_female'}
    f.click=lambda _:pytest.fail('must not click selected card')
    assert f._step(5,7,'Select Female Titan','female_raid','female_selected',timeout=4)

def test_disconnect_has_priority(monkeypatch):
    clock=Clock();monkeypatch.setattr(rc,'time',clock)
    f=flow(dest='female');f.capture=lambda:{'female_raid','raid_create_female'}
    f.disconnect=lambda _:True
    with pytest.raises(rc.NewDisconnect):f._female_create_already_visible()
