"""Additive recovery paths; no Windows inputs, no network."""
import ast
import threading
from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
import thebums_universal_reconnect as u
import thebums_reconnect as legacy
from test_universal_reconnect import sample, dialog, harness

ROOT=Path(__file__).resolve().parents[2]

@pytest.mark.parametrize('size',[(1919,1079),(1920,1080),(1366,768),(1280,720)])
def test_real_error1025_outline_row(size):
    p=ROOT/'developer/tests/fixtures/reconnect_live/error1025.webp'
    if not p.exists():pytest.skip('private disconnect fixture not distributed')
    if not u._ocr_executable():pytest.skip('optional Tesseract missing')
    f=cv2.resize(cv2.imread(str(p)),size)
    d=u.detect(f,fresh=True)
    assert d and {b.name for b in d.buttons}=={'leave','reconnect'}
    assert d.choose(u.RECOVER).x>d.choose(u.EXIT).x
    assert legacy.find_error_256_leave(f) is None


def outlined_sample(labels=('Cancel','Retry')):
    f=sample(labels)
    # Replace dark filled button by an outline with background equal to modal.
    cv2.rectangle(f,(750,610),(950,660),(30,)*3,-1)
    cv2.rectangle(f,(750,610),(950,660),(180,)*3,1)
    (tw,th),_=cv2.getTextSize(labels[0],cv2.FONT_HERSHEY_SIMPLEX,.8,2)
    cv2.putText(f,labels[0],(750+(200-tw)//2,635+th//2),cv2.FONT_HERSHEY_SIMPLEX,.8,(180,)*3,2,cv2.LINE_AA)
    return f

@pytest.mark.parametrize('size',[(1920,1080),(1366,768),(1280,720)])
def test_outline_cancel_retry(size):
    if not u._ocr_executable():pytest.skip('optional Tesseract missing')
    d=u.detect(cv2.resize(outlined_sample(),size),fresh=True)
    assert d and {b.name for b in d.buttons}=={'cancel','retry'}


def test_outlined_unknown_companion_blocks_action():
    d=u.detect(outlined_sample(('Confirm','Retry')),fresh=True)
    assert d and not d.buttons


def test_single_recover_retries_once_then_stops():
    nav,d,clicks,_,_=harness(('retry',),lambda t,c:dialog('retry'),stall=2,timeout=5)
    with pytest.raises(u.UnsafeDisconnect):nav.run(d,d)
    assert [x[0] for x in clicks]==['retry','retry']
    assert clicks[1][1]-clicks[0][1]>=2


def test_single_recover_second_attempt_succeeds():
    nav,d,clicks,entries,_=harness(('retry',),lambda t,c:'slot' if len(c)>1 else dialog('retry'),stall=2,timeout=5)
    assert nav.run(d,d) and entries==['slot']
    assert len(clicks)==2


def test_wait_for_incomplete_dialog_before_click():
    nav,d,clicks,entries,_=harness((),lambda t,c:None)
    nav.capture=lambda:'slot' if clicks else dialog('cancel','retry') if nav.clock.t>=1 else d
    assert nav.run(d,d)
    assert clicks[0][0]=='retry' and clicks[0][1]>=1 and entries==['slot']


def test_incomplete_dialog_becomes_slot_without_click():
    nav,d,clicks,entries,_=harness((),lambda t,c:None)
    nav.capture=lambda:'slot' if nav.clock.t>=1 else d
    assert nav.run(d,d) and not clicks and entries==['slot']


def test_rearm_rejects_stale_and_accepts_new_disconnect():
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('publish_reconnect_observation','rearm_image_reconnect','reconnect_watchdog_hit')]
    clock=[100.]
    env={'state':{},'_rc_watch_hit':0.,'_rc_watch_lock':threading.Lock(),'time':SimpleNamespace(time=lambda:clock[0],monotonic=lambda:clock[0]),'RECONNECT_CHECK_INTERVAL':1.}
    exec(compile(ast.Module(body=functions,type_ignores=[]),'main.py','exec'),env)
    publish=env['publish_reconnect_observation'];rearm=env['rearm_image_reconnect'];hit=env['reconnect_watchdog_hit']
    publish('reconnect',99.5);publish('reconnect',99.8);assert hit()
    rearm();assert not hit() and env['state']['rc_next']==101.
    publish('reconnect',99.9);assert not hit() and env['state']['_rc_watch_count']==0
    publish('universal',100.1);assert not hit()
    clock[0]=100.4;publish('universal',100.3);assert hit()
    clock[0]=103.;assert not hit()
