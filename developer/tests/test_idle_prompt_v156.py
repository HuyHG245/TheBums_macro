"""Supplied prompt crop, scale/negative tests, and fake foreground input."""
from pathlib import Path
from types import SimpleNamespace
import ctypes
import threading
import cv2
import numpy as np
import pytest
from thebums_idle_prompt import IdlePromptDetector, PromptHit, same_prompt
from test_recording_retry_recovery import load, Clock
ROOT=Path(__file__).resolve().parents[2]

@pytest.fixture(scope='module')
def detector():
    return IdlePromptDetector(*(cv2.imread(str(ROOT/'image'/('idle_prompt_'+k+'.png'))) for k in ('title','yes','yes_panel')))

@pytest.fixture(scope='module')
def panel():
    return cv2.imread(str(ROOT/'image/idle_prompt_reference.png'))

@pytest.mark.parametrize('scale',[.4,.45,.5,.6,.67,.75,.8,.9,1.,1.1,1.25,1.5,2.,2.5,2.9])
@pytest.mark.parametrize('position',[(20,30),(560,420)])
def test_crop_at_unknown_scale_and_location(detector,panel,scale,position):
    im=cv2.resize(panel,None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
    f=np.zeros((1080,1920,3),np.uint8);x,y=position;h,w=im.shape[:2];f[y:y+h,x:x+w]=im
    hit=detector.locate(f)
    assert hit is not None, (scale,position)
    assert abs(hit.x-(x+168*scale))<=3 and abs(hit.y-(y+104*scale))<=3

@pytest.mark.parametrize('length',[0,60,175,295])
def test_countdown_bar_ignored(detector,panel,length):
    f=panel.copy();f[61:75,15:320]=(35,35,35);f[63:72,20:20+length]=(90,200,245)
    assert detector.locate(f)

@pytest.mark.parametrize('case',['yes_only','title_only','wrong_title','wrong_button','two_popups','empty','retry'])
def test_reject_unanchored_or_ambiguous(detector,panel,case):
    f=np.zeros((480,800,3),np.uint8)
    if case=='yes_only':f[100:135,200:336]=panel[87:122,100:236]
    elif case=='title_only':f[30:70,20:336]=panel[11:51,10:326]
    elif case=='wrong_title':f[50:184,50:385]=panel;f[60:102,55:380]=0
    elif case=='wrong_button':f[50:184,50:385]=panel;f[142:167,195:250]=(100,200,245)
    elif case=='two_popups':f[30:164,30:365]=panel;f[240:374,400:735]=panel
    elif case=='retry':
        tpl=cv2.imread(str(ROOT/'image'/'retry_button.png'))
        if tpl is None:pytest.skip('retry fixture absent')
        h,w=tpl.shape[:2];f[50:50+h,50:50+w]=tpl
    assert detector.locate(f) is None

class Point(ctypes.Structure):
    _fields_=[('x',ctypes.c_long),('y',ctypes.c_long)]


def service(frames,*,focus='focused',paused=False,quit=False,pointer=True,worker=True):
    state={'_idle_prompt_pending':1.,'paused':paused,'quit':quit};clock=Clock();events=[];pos=[100,100];area={'left':20,'top':40,'width':500,'height':300}
    frames=iter(frames);hit=PromptHit(200,150,136,35,.99,.99)
    def capture(_):
        value=next(frames,False)
        return np.full((2,2,4),255 if value else 0,np.uint8)
    def locate(frame):return hit if frame[0,0,0] else None
    def cursor(pt):pt._obj.x,pt._obj.y=pos;return True
    def move(x,y):pos[:]=[x,y];events.append(('move',x,y));clock.sleep(.01)
    def rel(x,y):pos[0]+=x;pos[1]+=y;events.append(('nudge',x,y))
    api=SimpleNamespace(resolve=lambda:(1,2),recording_focus_state=lambda t:(focus,''),backend=SimpleNamespace(geometry=lambda:area),pointer_on_target=lambda t:True,recording_pointer_at=lambda t,x,y:pointer and pos==[x,y],wt=SimpleNamespace(POINT=Point),u=SimpleNamespace(GetCursorPos=cursor))
    original=SimpleNamespace(moveTo=move,moveRel=rel,click=lambda:events.append(('click',*pos)))
    e=load(['_idle_prompt_service','_idle_prompt_handle'],dict(state=state,time=clock,threading=threading,worker=threading.current_thread() if worker else object(),ctypes=ctypes,cv2=cv2,np=np,IS_WIN=True,_background_run_enabled=False,_idle_prompt_detector=SimpleNamespace(locate=locate),_StandardFocusAPI=lambda:api,_sct=SimpleNamespace(grab=capture),pydirectinput=SimpleNamespace(original=original,_held={},_lock=threading.RLock()),show=lambda *a:None,log=lambda *a:None,BackgroundModeUnavailable=type('BG',(Exception,),{})))
    return e,state,events,clock


def test_verified_click_release_then_restore_and_full_pause():
    e,s,events,clock=service([True,True,True,False])
    duration=e['_idle_prompt_service'](lambda:events.append(('release',)))
    assert events==[('release',),('move',220,190),('nudge',1,0),('click',221,190),('move',100,100)]
    assert duration==pytest.approx(clock.t) and duration>.5
    assert '_idle_prompt_pending' not in s and '_idle_prompt_handling' not in s

@pytest.mark.parametrize('frames',[[False],[True,False],[True,True,False]])
def test_no_click_on_stale_or_disappearing_modal(frames):
    e,s,events,_=service(frames);e['_idle_prompt_service'](lambda:None)
    assert not any(x[0]=='click' for x in events)

@pytest.mark.parametrize('kw',[{'focus':'other'},{'paused':True},{'quit':True},{'worker':False}])
def test_never_click_unfocused_paused_stopped_or_observer(kw):
    e,s,events,_=service([True]*20,**kw)
    assert e['_idle_prompt_service'](lambda:None)==0. and not events


def test_pointer_verification_blocks_click():
    e,s,events,_=service([True]*20,pointer=False)
    with pytest.raises(SystemExit):e['_idle_prompt_service'](lambda:None)
    assert not any(x[0]=='click' for x in events)


def test_persistent_popup_bounded():
    e,s,events,_=service([True]*20)
    with pytest.raises(SystemExit):e['_idle_prompt_service'](lambda:None)
    assert sum(x[0]=='click' for x in events)==3


def test_optimized_opening_rebases_at_popup(monkeypatch):
    import thebums_recording as rec
    from thebums_attack_optimized import OPENING
    clock=Clock();sent=[];state={'_idle_prompt_pending':1};area={}
    original=rec.playback
    monkeypatch.setattr(rec,'playback',lambda r,e,c,release:original(r,e,c,release,clock=clock.monotonic,sleep=clock.sleep))
    def handle(release):
        state.pop('_idle_prompt_pending',None);release();clock.sleep(.7);return .7
    api=SimpleNamespace(recording_focus_state=lambda _:('focused',''),backend=SimpleNamespace(geometry=lambda:area))
    sender=SimpleNamespace(key=lambda *a:sent.append((clock.t,*a)))
    e=load(['optimized_play_stage'],dict(recording=rec,state=state,time=clock,_idle_prompt_service=handle,cached_retry_hit=lambda:None,_disconnect_template=None,tick=lambda **kw:None,grab_screen=lambda:'human',optimized_terminal_check=lambda f:None,attack_titan_skip_visible=lambda f:False,log=lambda s:None))
    e['optimized_play_stage'](OPENING,api,(1,2),area,sender)
    assert len(sent)==len(OPENING)
    for actual,(ms,k,sc,down) in zip(sent,OPENING):assert actual[0]==pytest.approx(ms/1000+.7,abs=.001)


def test_retry_preempted_before_click_rechecks_location():
    from types import SimpleNamespace
    calls=[];s={'quit':False,'_idle_prompt_pending':1.};clock=Clock()
    def handle():calls.append('yes');s.pop('_idle_prompt_pending',None);return .4
    api=SimpleNamespace(moveTo=lambda *a:calls.append('move'),moveRel=lambda *a:calls.append('nudge'),click=lambda:calls.append('retry'))
    e=load(['click_at'],dict(state=s,random=SimpleNamespace(randint=lambda *a:0,uniform=lambda *a:.08),time=SimpleNamespace(time=clock.monotonic,sleep=clock.sleep),tv=lambda *a:.1,pydirectinput=api,_idle_prompt_service=handle,grab_screen=lambda:'new',find_retry=lambda f:None))
    assert e['click_at'](100,100,100,35) is False
    assert calls==['move','nudge','yes']


def test_tick_activity_priority_before_disconnect_and_retry():
    calls=[];s={'quit':False,'paused':False,'_idle_prompt_pending':1.}
    class End(Exception):pass
    def handle():calls.append('yes');s.pop('_idle_prompt_pending',None)
    def disconnect():calls.append('disconnect');raise End()
    e=load(['tick'],dict(state=s,check_macro_health=lambda:None,_idle_prompt_service=handle,_disconnect_template=True,reconnect_watchdog_hit=disconnect))
    with pytest.raises(End):e['tick']()
    assert calls==['yes','disconnect']
