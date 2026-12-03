"""Actual Error 2 regression (one incident) and bounded navigation simulations."""
from dataclasses import replace
from pathlib import Path
import cv2
import pytest
import thebums_universal_reconnect as u
import thebums_reconnect as rc
import thebums_adaptive_reconnect as ar
from test_universal_reconnect import dialog, harness
ROOT=Path(__file__).resolve().parents[2]

def failed(*names):
    d=dialog(*names)
    return replace(d,title=replace(d.title,name='connection_failed'))

@pytest.mark.parametrize('size',[(1919,1079),(1920,1080),(1366,768),(1280,720)])
def test_real_error2_without_ocr(size,monkeypatch):
    p=ROOT/'developer/tests/fixtures/reconnect_live/error2.webp'
    if not p.exists():pytest.skip('private source fixture not distributed')
    monkeypatch.setattr(u,'_words',lambda *a,**k:[])
    frame=cv2.resize(cv2.imread(str(p)),size)
    d=u.detect(frame,fresh=True)
    assert d and d.title.name=='connection_failed'
    assert {b.name for b in d.buttons}=={'cancel','retry'}
    assert d.preferred_action().name=='cancel'
    assert all(b.source=='universal_geometry' for b in d.buttons)
    assert ar.EntryScanner(rc.ImageMatcher(str(ROOT/'image')),rc,u).scan(frame).kind=='disconnect'

@pytest.mark.parametrize('entry',['home','detail','slot'])
def test_cancel_first_then_verified_navigation(entry):
    nav,_,clicks,entries,_=harness((),lambda t,c:entry)
    d=failed('cancel','retry');nav.capture=lambda:entry if clicks else d
    assert nav.run(d,d)
    assert [n for n,_ in clicks]==['cancel'] and clicks[0][1]<1
    assert entries==[entry]

def test_changed_heading_overrides_retry_even_with_same_buttons():
    d=dialog('cancel','retry');new=failed('cancel','retry')
    nav,_,clicks,entries,_=harness((),lambda t,c:None)
    nav.capture=lambda:'home' if len(clicks)>1 else new if clicks else d
    assert nav.run(d,d)
    assert [n for n,_ in clicks]==['retry','cancel'] and clicks[1][1]-clicks[0][1]<3
    assert entries==['home']

def test_partial_error2_row_waits_for_pair():
    d=failed('cancel');pair=failed('cancel','retry')
    nav,_,clicks,entries,_=harness((),lambda t,c:None)
    nav.capture=lambda:'detail' if clicks else pair if nav.clock.t>=1 else d
    assert nav.run(d,d) and clicks[0][0]=='cancel' and clicks[0][1]>=1

def test_partial_error2_never_retries():
    d=failed('retry');nav,_,clicks,_,_=harness((),lambda t,c:d);nav.capture=lambda:d
    with pytest.raises(u.UnsafeDisconnect):nav.run(d,d)
    assert not clicks

def test_heading_change_before_cancel_never_clicks():
    d=failed('cancel','retry');nav,_,clicks,_,_=harness((),lambda t,c:None)
    nav.capture=lambda:dialog('cancel','retry')
    with pytest.raises(u.UnsafeDisconnect):nav.run(d,d)
    assert not clicks

def test_failed_cancel_stops_without_blind_input():
    d=failed('cancel','retry');nav,_,clicks,entries,_=harness((),lambda t,c:None,timeout=4)
    nav.capture=lambda:d
    with pytest.raises(u.UnsafeDisconnect):nav.run(d,d)
    assert [n for n,_ in clicks]==['cancel'] and not entries
