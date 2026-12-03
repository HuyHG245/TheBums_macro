"""Regression of entry-state gate and manual reconnect route. No desktop input."""
import ast
from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
import thebums_adaptive_reconnect as ar
import thebums_reconnect as rc
import thebums_universal_reconnect as u

ROOT=Path(__file__).resolve().parents[2]
class Clock:
    def __init__(self):self.t=0.
    def monotonic(self):return self.t
    def sleep(self,seconds):self.t+=seconds

def hit(n):return rc.Match(n,100,100,.99,40,20)

class Matcher:
    def find(self,f,n):return hit(n) if n in f else None
    def slot_a_select(self,f):return self.find(f,'slot')

def scanner():
    matcher=Matcher()
    legacy=SimpleNamespace(find_leave_disconnect=lambda f:matcher.find(f,'leave'),
        find_roblox_game_play=lambda f:matcher.find(f,'game_page'),
        find_roblox_home_game=lambda f:matcher.find(f,'home_game'),
        find_roblox_home_shell=lambda f:matcher.find(f,'home_shell'))
    universal=SimpleNamespace(detect=lambda f:u.Dialog(hit('title'),()) if 'disconnect' in f else None)
    return ar.EntryScanner(matcher,legacy,universal)

@pytest.mark.parametrize('frame,kind',[( {'slot'},'slot'),({'game_page'},'game_page'),({'home_game','home_shell'},'home_game'),({'home_shell'},'home_shell'),({'leave','reconnect','slot'},'leave'),({'reconnect','slot'},'reconnect'),({'disconnect','slot','game_page'},'disconnect'),({'disconnect'},'disconnect')])
def test_entry_priority(frame,kind):assert scanner().scan(frame).kind==kind

def test_unknown_does_not_start_route():
    c=Clock();progress=[]
    with pytest.raises(ar.Limit,match='No verified reconnect entry'):
        ar.wait_for_entry(scanner(),lambda:set(),lambda:None,progress.append,clock=c,timeout=2)
    assert progress==['unknown']

def test_loading_then_slot_needs_two_fresh_frames():
    c=Clock();frames=iter([set(),{'slot'},set(),{'slot'},{'slot'}]);seen=[]
    obs,_=ar.wait_for_entry(scanner(),lambda:next(frames),lambda:None,seen.append,clock=c)
    assert obs.kind=='slot' and seen==['unknown','slot','unknown','slot']
    assert c.t>=1.8

def test_modal_cannot_be_treated_as_slot_even_if_slot_marker_present():
    c=Clock();frames=iter([{'slot'},{'disconnect','slot'},{'disconnect','slot'}]);seen=[]
    obs,_=ar.wait_for_entry(scanner(),lambda:next(frames),lambda:None,seen.append,clock=c)
    assert obs.kind=='disconnect' and seen==['slot','disconnect']

@pytest.mark.parametrize('filename',['error277_macro_visible.webp','error277_clean.webp'])
@pytest.mark.parametrize('size',[(1919,1079),(1920,1080),(1366,768),(1280,720)])
def test_real_error277_recognized_without_ocr(filename,size,monkeypatch):
    p=ROOT/'developer/tests/fixtures/reconnect_live'/filename
    if not p.exists():pytest.skip('private screenshot not distributed')
    monkeypatch.setattr(u,'_words',lambda *a,**k:[])
    f=cv2.resize(cv2.imread(str(p)),size)
    d=u.detect(f,fresh=True)
    assert d and {b.name for b in d.buttons}=={'leave','reconnect'}
    assert d.choose(u.RECOVER).source=='universal_geometry'
    assert d.choose(u.RECOVER).x>d.choose(u.EXIT).x
    assert u.modal_present(f)

@pytest.mark.parametrize('size',[(1920,1080),(1366,768),(1280,720)])
def test_blank_loading_is_not_a_dialog(size):
    w,h=size;assert not u.modal_present(np.zeros((h,w,3),np.uint8))

@pytest.mark.parametrize('start_screen',['slot','game_page'])
@pytest.mark.parametrize('start_after',[False,True])
def test_manual_route_from_game_or_slot(start_screen,start_after,monkeypatch):
    c=Clock();monkeypatch.setattr(rc,'time',c)
    original=ar.Controller;monkeypatch.setattr(ar,'Controller',lambda scanner:original(scanner,clock=c.monotonic))
    current={start_screen};clicks=[];mods=[];progress=[]
    class RouteMatcher(Matcher):
        def slot_a_select(self,f):return hit('slot_select') if 'slot' in f else None
    m=RouteMatcher()
    nexts={'game_page':{'slot'},'slot_select':{'play_small'},'play_small':{'lobby'},'lobby':{'play_large'},'play_large':{'missions'},'missions':{'outskirts'},'outskirts':{'outskirts_selected','create'},'create':{'start'},'start':{'game_ready'}}
    def click(h):
        nonlocal current
        clicks.append(h.name);current=nexts[h.name]
    monkeypatch.setattr(rc,'find_leave_disconnect',lambda f:None)
    monkeypatch.setattr(rc,'find_roblox_game_play',lambda f:hit('game_page') if 'game_page' in f else None)
    monkeypatch.setattr(rc,'find_roblox_home_game',lambda f:None)
    monkeypatch.setattr(rc,'find_roblox_home_shell',lambda f:None)
    entry=ar.EntryScanner(m,rc,SimpleNamespace(detect=lambda f:None))
    obs,frame=ar.wait_for_entry(entry,lambda:current,lambda:None,clock=c)
    assert obs.kind==start_screen
    if obs.kind=='game_page':
        assert rc.RobloxLeaveNavigator(m,lambda:current,click,lambda:None,lambda *a:None).run(first_frame=frame)
    obs,_=ar.wait_for_entry(entry,lambda:current,lambda:None,clock=c);assert obs.kind=='slot'
    flow=rc.ImageReconnectFlow(m,lambda:current,click,lambda:None,lambda _:False,lambda *a:progress.append(a),lambda _:None,lambda f:'game_ready' in f,before_start=lambda:mods.append(True) or True,adaptive=True)
    flow.stop_before_start=not start_after
    assert flow.run();assert mods==[True]
    assert ('game_page' in clicks)==(start_screen=='game_page')
    assert ('start' in clicks)==start_after
    assert clicks.count('slot_select')==1


def test_production_and_manual_route_wiring():
    root=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    fn={n.name:n for n in root.body if isinstance(n,ast.FunctionDef)}
    production=ast.unparse(fn['image_reconnect_rejoin']);manual=ast.unparse(fn['start_reconnect_test'])
    assert 'adaptive_rc.EntryScanner(' in production and 'adaptive_rc.wait_for_entry(' in production
    assert "if kind == 'slot':" in production
    assert 'flow.stop_before_start' in production
    assert 'image_reconnect_rejoin(' in manual and 'test_from=from_screen' in manual
    assert 'macro_main(' not in manual and 'session_history(' not in manual and 'reconnect_launch(' not in manual


def test_exhausted_step_can_resume_only_one_extra_time():
    from test_adaptive_reconnect import controller
    ctl,_,_=controller();ctl.begin(1);ctl.action(0)
    obs=ctl.recover({'play_small'},{'play_small'})
    assert obs and obs.index==1
    assert ctl.recover({'play_small'},{'play_small'}) is None


def test_exhausted_step_does_not_bypass_private_server_code():
    from test_adaptive_reconnect import controller
    ctl,_,_=controller('ps_code');ctl.begin(2);ctl.action(0)
    assert ctl.recover({'generate'},{'generate'}) is None
    ctl.complete(2)
    assert ctl.recover({'generate'},{'generate'}).label=='Generate Private Server'


def test_exhausted_step_does_not_reissue_started_room():
    from test_adaptive_reconnect import controller
    ctl,_,_=controller();ctl.begin(len(ctl.scanner.route));ctl.start_issued=True
    assert ctl.recover({'start'},{'start'}) is None


def test_exhausted_step_requires_consistent_state():
    from test_adaptive_reconnect import controller
    ctl,_,_=controller();ctl.begin(1);ctl.action(0)
    assert ctl.recover({'play_small'},{'slot_select'}) is None
