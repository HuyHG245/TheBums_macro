"""AFK recovery: visual anchors, bounded CLAIM and normal reconnect receipt parity."""
from pathlib import Path
from types import SimpleNamespace
import ctypes
import threading
import cv2
import numpy as np
import pytest
import thebums_reconnect as rc
import thebums_adaptive_reconnect as ar
from thebums_afk_zone import AFKZoneDetector, ClaimHit, claim_to_menu
from test_recording_retry_recovery import load, Clock
from test_adaptive_reconnect import Matcher
ROOT=Path(__file__).resolve().parents[2]
TITLE=cv2.imread(str(ROOT/'image/afk_zone_title.png'))
CLAIM=cv2.imread(str(ROOT/'image/afk_zone_claim.png'))
DETECTOR=AFKZoneDetector(TITLE,CLAIM)

@pytest.mark.parametrize('size',[(1024,576),(1280,720),(1366,768),(1920,1080),(2560,1440),(3840,2160)])
@pytest.mark.parametrize('client',[False,True])
def test_both_anchors_required_at_scaled_resolution(size,client):
    f=np.zeros((1078,1918,3),np.uint8)
    f[40:98,800:1120]=TITLE;f[931:982,866:1055]=CLAIM
    if client:f=f[24:1032]
    r=DETECTOR.locate(cv2.resize(f,size));assert r and abs(r.x-size[0]/2)<4

@pytest.mark.parametrize('case',['claim_only','title_only','purchase','wrong_position','empty'])
def test_negative(case):
    f=np.zeros((1078,1918,3),np.uint8)
    if case in ('title_only','purchase','wrong_position'):f[40:98,800:1120]=TITLE
    if case=='claim_only':f[931:982,866:1055]=CLAIM
    if case=='wrong_position':f[650:701,866:1055]=CLAIM
    if case=='purchase':
        f[931:982,866:1055]=CLAIM;f[940:975,895:1025]=(100,210,245)
        cv2.putText(f,'PURCHASE',(897,962),cv2.FONT_HERSHEY_SIMPLEX,.6,(0,0,0),2)
    assert DETECTOR.locate(f) is None

HIT=ClaimHit(960,956,189,51,.99,.99)

def simulate(frames, *, timeout=4., success=True, interrupted=False):
    clock=Clock();calls=[];frames=iter(frames)
    def cap():return next(frames,'unknown')
    def check():
        if interrupted and clock.t>.1:raise SystemExit
    return claim_to_menu(capture=cap,locate=lambda f:HIT if f=='afk' else None,
        menu_ready=lambda f:f=='menu',click=lambda hit:calls.append(hit) or success,
        check=check,clock=clock.monotonic,sleep=clock.sleep,timeout=timeout),calls

@pytest.mark.parametrize('frames,clicks',[
 (['afk','afk','loading','menu','menu'],1),(['menu','menu'],0),
 (['afk','loading','menu','menu'],0),(['afk','afk','loading','menu','unknown','menu','menu'],1)])
def test_wait_for_verified_menu(frames,clicks):
    ok,calls=simulate(frames);assert ok and len(calls)==clicks

def test_bound_claim_attempts():
    ok,calls=simulate(['afk']*300,timeout=10.);assert not ok and len(calls)==3

def test_unconfirmed_click_never_skips_to_route():
    ok,calls=simulate(['afk']*80,timeout=2.,success=False);assert not ok and calls

def test_stop_preempts_claim():
    with pytest.raises(SystemExit):simulate(['afk']*30,interrupted=True)

@pytest.mark.parametrize('mode',['public','ps_code','gamepass'])
@pytest.mark.parametrize('destination',['mission','attack','female'])
def test_from_menu_uses_original_route_except_slot(mode,destination):
    f=rc.ImageReconnectFlow(Matcher(),lambda:None,lambda _:None,lambda:None,lambda _:False,lambda *a:None,
        lambda _:None,lambda _:True,server_mode=mode,ps_code='example' if mode=='ps_code' else '',destination=destination)
    routes=[];f._run_legacy_route=lambda route:routes.append(route) or True
    assert f.run(from_menu=True) and f.run()
    assert routes[0]==routes[1][1:] and routes[1][0][1]=='slot_select'

@pytest.mark.parametrize('mode',['public','ps_code','gamepass'])
@pytest.mark.parametrize('dest',['mission','attack','female'])
def test_full_route_simulation_from_menu(monkeypatch,mode,dest):
    clock=Clock();monkeypatch.setattr(rc,'time',clock)
    old=ar.Controller;monkeypatch.setattr(ar,'Controller',lambda scanner:old(scanner,clock=clock.monotonic))
    current={'play_small','codes','generate','ps_input'};clicks=[];typed=[];mods=[]
    transitions={'play_small':{'lobby'},'ps_input':current,'generate':{'play_large'} if mode=='gamepass' else {'lobby'},
        'lobby':{'play_large'},'play_large':{'missions'} if dest=='mission' else {'raids'},
        'missions':{'outskirts'},'outskirts':{'outskirts_selected','create'},'create':{'start'},
        'raids':{'attack_selected','raid_create_attack'} if dest=='attack' else {'attack_selected','female_raid'},
        'female_raid':{'female_selected','raid_create_female'},'raid_create_attack':{'raid_start'},
        'raid_create_female':{'raid_start'},'start':{'hud'},'raid_start':{'hud'}}
    def click(hit):
        nonlocal current
        clicks.append(hit.name);current=transitions[hit.name]
    def type_code(code):
        nonlocal current
        typed.append(code);current={'play_small','codes','generate'}
    f=rc.ImageReconnectFlow(Matcher(),lambda:current,click,lambda:None,lambda _:False,lambda *a:None,type_code,
        lambda f:'hud' in f,server_mode=mode,ps_code='example' if mode=='ps_code' else '',destination=dest,
        before_start=lambda:mods.append(True) or True,adaptive=True)
    assert f.run(from_menu=True)
    assert 'slot_select' not in clicks and clicks[-1]==('start' if dest=='mission' else 'raid_start')
    assert mods==[True] and typed==(['example'] if mode=='ps_code' else [])

@pytest.mark.parametrize('manual,reconnecting',[(False,False),(True,False),(False,True)])
def test_afk_interrupts_timeline_never_resumes_old_events(manual,reconnecting):
    class Disconnected(Exception):pass
    s={'_idle_prompt_pending':1.,'_afk_zone_pending':1.,'_idle_prompt_only':manual,'reconnecting':reconnecting};calls=[]
    e=load(['_idle_prompt_service'],dict(state=s,threading=threading,worker=threading.current_thread(),Disconnected=Disconnected,log=lambda _:None))
    if reconnecting:assert e['_idle_prompt_service'](lambda:calls.append('release'))==0 and not calls
    else:
        with pytest.raises(SystemExit if manual else Disconnected):e['_idle_prompt_service'](lambda:calls.append('release'))
        assert calls==['release']

@pytest.mark.parametrize('enabled,method,missing',[(False,'image',[]),(True,'coordinates',[]),(True,'image',['PS Code']),(True,'image',[])])
def test_recovery_respects_server_settings(enabled,method,missing):
    events=[]
    e=load(['reconnect_rejoin'],dict(settings={'reconnect':{'enabled':enabled,'method':method}},reconnect_missing=lambda:missing,
        image_reconnect_rejoin=lambda reason:events.append(reason) or True,notify_disconnect_once=lambda _:pytest.fail('AFK is not a disconnect'),log=lambda _:None))
    if enabled and method=='image' and not missing:assert e['reconnect_rejoin']('AFK Zone: CLAIM recovery') and events
    else:
        with pytest.raises(SystemExit):e['reconnect_rejoin']('AFK Zone: CLAIM recovery')
        assert not events

class Point(ctypes.Structure):
    _fields_=[('x',ctypes.c_long),('y',ctypes.c_long)]

@pytest.mark.parametrize('case',['success','disappeared','wrong_focus','pointer_unsafe'])
def test_guarded_claim_click_boundary(case):
    s={};clock=Clock();calls=[];pos=[0,0];area={'left':20,'top':24,'width':1918,'height':1008};captures=0
    def cap(_):
        nonlocal captures
        captures+=1
        value=0 if captures>=4 and case=='disappeared' else (0 if 'click' in calls else 255)
        return np.full((2,2,4),value,np.uint8)
    def locate(f):return HIT if f[0,0,0] else None
    api=SimpleNamespace(resolve=lambda:(1,2),backend=SimpleNamespace(geometry=lambda:area),
        recording_focus_state=lambda _:('other' if case=='wrong_focus' else 'focused',''),
        recording_pointer_at=lambda _,x,y:case!='pointer_unsafe' and pos==[x,y])
    def move(x,y):pos[:]=[x,y];calls.append('move')
    def nudge(x,y):pos[0]+=x;pos[1]+=y
    original=SimpleNamespace(moveTo=move,moveRel=nudge,click=lambda:calls.append('click'))
    e=load(['afk_claim_to_menu'],dict(state=s,time=clock,cv2=cv2,np=np,_afk_zone_detector=SimpleNamespace(locate=locate),
        _idle_prompt_detector=None,IS_WIN=True,_background_run_enabled=False,_StandardFocusAPI=lambda:api,
        _sct=SimpleNamespace(grab=cap),grab_screen=lambda:np.zeros((2,2,3),np.uint8),pydirectinput=SimpleNamespace(original=original),
        image_rc=SimpleNamespace(ReconnectError=rc.ReconnectError,find_leave_disconnect=lambda f:False),
        universal_rc=SimpleNamespace(modal_present=lambda f:False),release_all_keys=lambda:calls.append('release'),show=lambda *a:None,log=lambda _:None))
    class MenuMatcher:
        def find(self,f,name):return rc.Match(name,10,10,.99,20,20) if name in ('play_small','codes') else None
        def slot_a_select(self,f):return None
    if case in ('wrong_focus','pointer_unsafe'):
        with pytest.raises(rc.ReconnectError):e['afk_claim_to_menu'](MenuMatcher(),lambda:None)
        assert 'click' not in calls
    else:
        assert e['afk_claim_to_menu'](MenuMatcher(),lambda:None)
        assert calls.count('click')==(1 if case=='success' else 0)
    assert '_afk_claim_handling' not in s
