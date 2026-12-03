"""Offline state/transition simulation; no Windows mouse, keyboard or network."""
from types import SimpleNamespace
import pytest
import thebums_reconnect as rc
import thebums_adaptive_reconnect as a
import thebums_universal_reconnect as u

class Clock:
    def __init__(self):self.t=0.
    def monotonic(self):return self.t
    def sleep(self,s):self.t+=s

def marker(name, x=100, source='opencv'):
    return rc.Match(name,x,100,.99,40,20,source)

class Matcher:
    advisor='existing-advisor'
    def find(self,frame,name):
        return marker(name) if name in frame else None
    def slot_a_select(self,frame):return self.find(frame,'slot_select')

def flow(mode='public',dest='mission',**kw):
    return rc.ImageReconnectFlow(Matcher(),lambda:set(),lambda _:None,lambda:None,lambda _:False,lambda *a:None,lambda _:None,lambda _:False,server_mode=mode,ps_code='test' if mode=='ps_code' else '',destination=dest,**kw)

def controller(mode='public',dest='mission',**kw):
    c=Clock();f=flow(mode,dest);s=a.StateScanner(f.matcher,f._route(),mode,dest)
    return a.Controller(s,clock=c.monotonic,interval=1.,grace=1.,**kw),c,f

@pytest.mark.parametrize('dest,frame,label',[
 ('mission',{'slot_select'},'Select Slot A'),('mission',{'play_small'},'Open Public Servers'),('mission',{'lobby'},'Join Lobby'),('mission',{'play_large'},'Open Missions Menu'),('mission',{'missions'},'Select Missions'),('mission',{'missions','outskirts'},'Select Outskirts'),('mission',{'missions','outskirts','outskirts_selected','create'},'Create Mission'),('mission',{'start','create'},'Room START'),('attack',{'raids'},'Select Raids'),('attack',{'raid_create_attack'},'Create Raid'),('female',{'raids','female_raid'},'Select Female Titan'),('female',{'raids','female_raid','raid_create_female'},'Create Raid'),('female',{'raid_start'},'Room START')])
def test_state_scan(dest,frame,label):
    ctl,_,f=controller(dest=dest);assert ctl.scanner.scan(frame).label==label
    assert f.matcher.advisor=='existing-advisor'

@pytest.mark.parametrize('mode,frame,label',[
 ('ps_code',{'codes'},'Ensure VIP Servers'),('ps_code',{'codes','generate','ps_input'},'Enter PS Code'),('ps_code',{'generate'},'Generate Private Server'),('gamepass',{'codes','generate'},'Generate Gamepass Server')])
def test_private_states(mode,frame,label):
    ctl,_,_=controller(mode);assert ctl.scanner.scan(frame).label==label

@pytest.mark.parametrize('frame',[set(),{'slot_select','play_small'},{'create'},{'outskirts_selected'},{'slot_select','start'}])
def test_unknown_or_conflict_abstains(frame):
    ctl,_,_=controller();assert ctl.scanner.scan(frame) is None

def test_two_consistent_observations_required():
    ctl,c,_=controller();ctl.begin(0);ctl.action(0);ctl.miss({'play_small'},'slot_select');c.sleep(1.);ctl.miss({'play_small'},'slot_select');c.sleep(1.)
    with pytest.raises(a.Redirect) as e:ctl.miss({'play_small'},'slot_select')
    assert e.value.index==1


def test_changed_state_resets_consensus():
    ctl,c,_=controller();ctl.begin(0);ctl.action(0);ctl.miss({'play_small'},'slot_select');c.sleep(1.);ctl.miss({'play_small'},'slot_select');c.sleep(1.);ctl.miss(set(),'slot_select');c.sleep(1.);ctl.miss({'play_small'},'slot_select');c.sleep(1.)
    with pytest.raises(a.Redirect):ctl.miss({'play_small'},'slot_select')


def test_expected_marker_resets_consensus():
    ctl,c,_=controller();ctl.begin(0);ctl.action(0);ctl.miss({'play_small'},'slot_select');c.sleep(1.);ctl.miss({'play_small'},'slot_select');ctl.seen_expected();c.sleep(1.);ctl.miss({'play_small'},'slot_select');c.sleep(1.);ctl.miss({'play_small'},'slot_select')


def test_forward_skips_only_noncritical_steps():
    ctl,_,_=controller();obs=ctl.scanner.scan({'missions','outskirts','outskirts_selected','create'});assert not ctl._allowed(obs)
    ctl.action(0);ctl.action(1);ctl.action(2);assert ctl._allowed(obs)
    assert not ctl._allowed(ctl.scanner.scan({'start'}));ctl.action(6);assert ctl._allowed(ctl.scanner.scan({'start'}))


def test_private_code_receipt_mandatory_and_rewind_clears_it():
    ctl,_,_=controller('ps_code');ctl.begin(2);gen=ctl.scanner.scan({'generate'});assert not ctl._allowed(gen)
    ctl.action(0);ctl.complete(2);assert ctl._allowed(gen)
    ctl.action(3);ctl.action(4);ctl.begin(5);assert ctl.issued=={0,3,4};ctl.redirect(1);assert not ctl.confirmed and ctl.issued=={0}


def test_no_adaptive_redirect_after_start():
    ctl,c,_=controller();ctl.begin(7);ctl.start_issued=True
    for _ in range(10):ctl.miss({'slot_select'},'start');c.sleep(1.)
    assert ctl.redirects==0


def test_budgets():
    ctl,c,_=controller(max_redirects=0);ctl.begin(0);ctl.action(0);ctl.miss({'play_small'},'slot_select');c.sleep(1.);ctl.miss({'play_small'},'slot_select');c.sleep(1.)
    with pytest.raises(a.Limit):ctl.miss({'play_small'},'slot_select')
    c.sleep(1000)
    with pytest.raises(a.Limit):ctl.check()


def test_ai_only_marker_rejected():
    f=flow();f.matcher.find=lambda frame,name:marker(name,source='hybrid_ai') if name=='play_small' else None
    assert a.StateScanner(f.matcher,f._route(),'public','mission').scan(set()) is None


def test_initial_slot_cannot_be_skipped_without_receipt():
    ctl,_,_=controller();assert not ctl._allowed(ctl.scanner.scan({'play_small'}))
    ctl.action(0);assert ctl._allowed(ctl.scanner.scan({'play_small'}))


def test_end_to_end_normal_route_and_modifiers(monkeypatch):
    clock=Clock();monkeypatch.setattr(rc,'time',clock)
    original=a.Controller;monkeypatch.setattr(a,'Controller',lambda scanner:original(scanner,clock=clock.monotonic))
    current={'slot_select'};clicks=[];progress=[];mods=[]
    nexts={'slot_select':{'play_small'},'play_small':{'lobby'},'lobby':{'play_large'},'play_large':{'missions'},'missions':{'outskirts'},'outskirts':{'outskirts_selected','create'},'create':{'start'},'start':{'hud'}}
    def click(hit):
        nonlocal current
        clicks.append(hit.name);current=nexts[hit.name]
    f=rc.ImageReconnectFlow(Matcher(),lambda:current,click,lambda:None,lambda _:False,lambda *x:progress.append(x),lambda _:None,lambda f:'hud' in f,before_start=lambda:mods.append(True) or True,adaptive=True)
    assert f.run();assert clicks==list(nexts);assert mods==[True]
    assert not any('Adaptive resume' in x[2] for x in progress)

def test_end_to_end_later_map_after_lobby(monkeypatch):
    clock=Clock();monkeypatch.setattr(rc,'time',clock)
    import thebums_adaptive_reconnect as ar
    original=ar.Controller;monkeypatch.setattr(ar,'Controller',lambda scanner:original(scanner,clock=clock.monotonic))
    current={'slot_select'};clicks=[]
    nexts={'slot_select':{'play_small'},'play_small':{'lobby'},'lobby':{'outskirts_selected','create'},'create':{'start'},'start':{'hud'}}
    def click(h):
        nonlocal current
        clicks.append(h.name);current=nexts[h.name]
    f=rc.ImageReconnectFlow(Matcher(),lambda:current,click,lambda:None,lambda _:False,lambda *x:None,lambda _:None,lambda f:'hud' in f,adaptive=True)
    assert f.run();assert clicks==list(nexts)


def test_end_to_end_rewind_to_slot(monkeypatch):
    clock=Clock();monkeypatch.setattr(rc,'time',clock)
    import thebums_adaptive_reconnect as ar
    original=ar.Controller;monkeypatch.setattr(ar,'Controller',lambda scanner:original(scanner,clock=clock.monotonic))
    current={'slot_select'};clicks=[]
    nexts={'slot_select':{'play_small'},'play_small':{'lobby'},'lobby':{'play_large'},'play_large':{'missions'},'missions':{'outskirts'},'outskirts':{'outskirts_selected','create'},'create':{'start'},'start':{'hud'}}
    def click(h):
        nonlocal current
        clicks.append(h.name);current={'slot_select'} if h.name=='lobby' and clicks.count('lobby')==1 else nexts[h.name]
    f=rc.ImageReconnectFlow(Matcher(),lambda:current,click,lambda:None,lambda _:False,lambda *x:None,lambda _:None,lambda f:'hud' in f,adaptive=True)
    assert f.run();assert clicks[:6]==['slot_select','play_small','lobby']*2


def test_legacy_flow_default_unchanged():
    f=flow();calls=[];f._run_legacy_route=lambda route:calls.append(route) or True
    assert f.run() and calls==[f._route()] and f.adaptive is None


def test_new_disconnect_wins_over_scanner(monkeypatch):
    clock=Clock();monkeypatch.setattr(rc,'time',clock)
    f=flow(adaptive=True);f.capture=lambda:{'slot_select','disconnect'};f.disconnect=lambda frame:'disconnect' in frame;f.click=lambda _:pytest.fail('click during disconnect')
    with pytest.raises(rc.NewDisconnect):f.run()


def test_dialog_transition_retry_timer_is_independent():
    def dialog(*names):return u.Dialog(marker('title'),tuple(marker(n,100+i*100) for i,n in enumerate(names)))
    c=Clock();clicks=[];first=dialog('leave','reconnect');second=dialog('cancel','retry')
    def capture():
        if len(clicks)==3:return 'home'
        if clicks and c.t>=12:return second
        return first
    nav=u.Navigator(capture,lambda h:clicks.append((h.name,c.t)),lambda:None,lambda f:f=='home',lambda f:True,detector=lambda f,**kw:f if isinstance(f,u.Dialog) else None,clock=c)
    assert nav.run(first,first);assert [x[0] for x in clicks]==['reconnect','retry','cancel'];assert clicks[2][1]-clicks[1][1]>=30

@pytest.mark.parametrize('markers,label',[
 ([('slot_a',610,355),('select',610,620)],'Select Slot A'),
 ([('play_small',960,600)],'Open Public Servers'),
 ([('lobby',960,590)],'Join Lobby'),
 ([('play_large',1600,820)],'Open Missions Menu'),
 ([('missions',490,480),('outskirts',1300,640)],'Select Outskirts'),
 ([('outskirts_selected',840,375),('create',960,815)],'Create Mission'),
 ([('start',1100,830)],'Room START')])
def test_real_template_composite(markers,label):
    from pathlib import Path
    import numpy as np
    root=Path(__file__).resolve().parents[2]
    m=rc.ImageMatcher(str(root/'image'))
    f=flow();s=a.StateScanner(m,f._route(),'public','mission')
    frame=np.zeros((1080,1920,3),np.uint8)
    for name,x,y in markers:
        t=m.templates[name];h,w=t.shape[:2]
        frame[y-h//2:y-h//2+h,x-w//2:x-w//2+w]=t
    assert s.scan(frame).label==label


def test_legacy_wait_hands_off_to_retry_dialog(monkeypatch):
    c=Clock();monkeypatch.setattr(rc,'time',c)
    old=marker('leave');clicks=[];d=u.Dialog(marker('title'),(marker('cancel',100),marker('retry',200)))
    def capture():
        if clicks:return 'slot'
        return 'old' if c.t<8 else d
    monkeypatch.setattr(rc,'find_leave_disconnect',lambda f:None)
    monkeypatch.setattr(rc,'find_roblox_home_game',lambda f:None)
    monkeypatch.setattr(rc,'find_roblox_game_play',lambda f:None)
    monkeypatch.setattr(rc,'find_reconnect_dialog_leave',lambda f:old if f=='old' else None)
    nav=rc.RobloxLeaveNavigator(SimpleNamespace(slot_a_select=lambda f:f=='slot'),capture,lambda h:pytest.fail('unexpected legacy click'),lambda:None,lambda *a:None)
    def fallback(frame):
        if not isinstance(frame,u.Dialog):return False
        newer=u.Navigator(capture,lambda h:clicks.append((h.name,c.t)),lambda:None,lambda f:f=='slot',lambda f:True,detector=lambda f,**kw:f if isinstance(f,u.Dialog) else None,clock=c)
        return newer.run(frame,frame)
    nav.unknown_disconnect=fallback
    assert nav.wait_after_reconnect();assert [x[0] for x in clicks]==['retry'];assert clicks[0][1]>=8


def test_adaptive_modifier_failure_blocks_start(monkeypatch):
    clock=Clock();monkeypatch.setattr(rc,'time',clock)
    original=a.Controller;monkeypatch.setattr(a,'Controller',lambda scanner:original(scanner,clock=clock.monotonic))
    current={'slot_select'};clicks=[]
    nexts={'slot_select':{'play_small'},'play_small':{'lobby'},'lobby':{'outskirts_selected','create'},'create':{'start'}}
    def click(h):
        nonlocal current
        clicks.append(h.name);current=nexts[h.name]
    f=rc.ImageReconnectFlow(Matcher(),lambda:current,click,lambda:None,lambda _:False,lambda *x:None,lambda _:None,lambda f:False,before_start=lambda:False,adaptive=True)
    with pytest.raises(rc.ReconnectError,match='Modifier restoration'):f.run()
    assert 'start' not in clicks
