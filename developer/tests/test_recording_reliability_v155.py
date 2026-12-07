"""Recording input reliability: fake clock / checked input sink, no Windows or game."""
import ctypes as c
from types import SimpleNamespace
from pathlib import Path
import pytest
import thebums_recording as rec
from thebums_input import RecordingDesktopInput, InputRejected
from test_recording_retry_recovery import load, Clock, HIT, RetryFound

class FakeSend:
    def __init__(self,ok=1):self.calls=[];self.ok=ok
    def __call__(self,n,p,size):
        event=p._obj
        if event.kind==0:
            v=event.payload.mouse;self.calls.append((size,0,v.dx,v.dy,v.flags))
        else:
            v=event.payload.key;self.calls.append((size,1,v.vk,v.scan,v.flags))
        return self.ok

def test_checked_sendinput_layout_and_flags():
    send=FakeSend();s=RecordingDesktopInput(SimpleNamespace(SendInput=send),1920,1080)
    s.move(1919,1079);s.button(2);s.key(0x41,0x1e,0);s.key(0x41,0x1e,2)
    size=40 if c.sizeof(c.c_void_p)==8 else 28
    assert send.calls==[(size,0,s.normalize(1919,1920),s.normalize(1079,1080),0x8001),(size,0,0,0,2),(size,1,0,30,8),(size,1,0,30,10)]
    send.ok=0
    with pytest.raises(InputRejected):s.button(4)


def sample():
    rows=[(0x200,820,550,0,0),(0x201,820,550,100,0),(0x202,820,550,200,0),(0x100,0x45,0x12,3200,0),(0x101,0x45,0x12,3300,0)]
    return rec.parse(b''.join(rec.RECORD.pack(*row) for row in rows))


def test_prefix_adaptation_preserves_timestamps_and_source():
    r=sample();raw=r.raw();assert rec.retry_prefix(r)==3
    a=rec.adapt(r,(1366,768),(1920,1080),'client','0,24,1366,704',(0,24,1920,1009))
    assert a.events[0].xy()==(1153,778)
    assert [e.elapsed_ms for e in a.events]==[e.elapsed_ms for e in r.events]
    assert a.events[-1]==r.events[-1] and r.raw()==raw
    with pytest.raises(rec.RecordingError):rec.adapt(r,(1366,768),(1920,1080),'exact')
    assert rec.adapt(r,(1366,768),(1920,1080),'desktop').events[0].xy()==(1153,773)


def test_user_recording_optional_private_sample():
    path=Path('/mnt/data/attack_raid.rec')
    if not path.exists():pytest.skip('private recording not distributed')
    r=rec.parse(path.read_bytes());assert len(r.events)==344 and r.duration_ms==111500
    assert rec.retry_prefix(r)==70 and r.events[70].elapsed_ms-r.events[69].elapsed_ms==22187
    converted=rec.adapt(r,(1366,768),(1920,1080),'desktop')
    clock=Clock();sent=[]
    assert rec.playback(converted,lambda e:sent.append(e),lambda:True,lambda:None,clock=clock.monotonic,sleep=clock.sleep)[0]==344
    assert sent==list(converted.events) and r.raw()==path.read_bytes()


def runtime(monkeypatch, *, mode='hybrid', fallback_ok=True, departure=True, original_success=False):
    r=sample();clock=Clock();s={};events=[];logs=[];count={'retries':0};clicked=[]
    area=dict(left=0,top=24,width=1366,height=704)
    class Sender:
        def move(self,x,y):events.append(('move',clock.t))
        def key(self,vk,scan,flags):events.append(('key',clock.t))
        def button(self,f):
            events.append(('button',clock.t))
            if f==4 and original_success:s['recording_watch']['departed']=True
    api=SimpleNamespace(resolve=lambda:(1,2),u=None,recording_input=lambda size:Sender(),recording_focus_state=lambda t:('focused','ok'),
        backend=SimpleNamespace(geometry=lambda:area),pointer_on_target=lambda t:True,recording_pointer_at=lambda *a:True)
    def fallback(hit,deadline,strict_guard):
        strict_guard();clicked.append(clock.t);clock.sleep(.2)
        if fallback_ok and departure:s['recording_watch']['departed']=True
        return fallback_ok
    def result(frame):return HIT if not s.get('recording_watch',{}).get('departed') else None
    original=rec.playback
    monkeypatch.setattr(rec,'playback',lambda r,emit,check,release:original(r,emit,check,release,clock=clock.monotonic,sleep=clock.sleep))
    env=load(['recording_check_monitor','recording_runtime','recording_handoff_ready'],dict(recording=rec,IS_WIN=True,_background_run_enabled=False,_monitor={'left':0,'top':0,'width':1366,'height':768},_StandardFocusAPI=lambda:api,state=s,time=clock,_disconnect_template=None,log=logs.append,show=lambda *a:None,recording_guarded_result=result,recording_result_heading=lambda f:'completed' if result(f) else None,recording_start_retry_click=fallback,counters=lambda:(count,),push_stats=lambda:None,mission_timeout=lambda:30,tick=lambda **kw:None,grab_screen=lambda:None,RETRY_CONFIRM_DELAY=.1,RetryFound=RetryFound))
    meta=dict(type='raid',native_profile='attack',recording_start='result',recording_mode=mode,recording=r.encoded(),recording_resolution='1366x768')
    return lambda:env['recording_runtime'](meta),events,clicked,count,logs,s


def test_hybrid_native_retry_rebases_loading_gap(monkeypatch):
    run,events,clicked,cnt,logs,s=runtime(monkeypatch)
    with pytest.raises(RetryFound):run()
    assert len(clicked)==1 and clicked[0]==pytest.approx(1.2)
    assert [t for kind,t in events if kind=='key']==pytest.approx([4.4,4.5])
    assert cnt['retries']==1 and 'recording_input_active' not in s

@pytest.mark.parametrize('mode,ok,departure,expected',[('original',True,False,0),('hybrid',False,False,1),('hybrid',True,False,1)])
def test_retry_failure_never_sends_combat(monkeypatch,mode,ok,departure,expected):
    run,events,clicked,cnt,logs,s=runtime(monkeypatch,mode=mode,fallback_ok=ok,departure=departure)
    with pytest.raises(RuntimeError,match='Retry|result screen'):run()
    assert not [t for kind,t in events if kind=='key'] and len(clicked)==expected and cnt['retries']==0


def test_successful_recorded_retry_is_not_repeated(monkeypatch):
    run,events,clicked,cnt,logs,s=runtime(monkeypatch,original_success=True)
    with pytest.raises(RetryFound):run()
    assert not clicked and [t for kind,t in events if kind=='key']==pytest.approx([3.2,3.3])
    assert cnt['retries']==1

@pytest.mark.parametrize('patch',[{'recording_recovery_after':'nan'},{'recording_recovery_after':'1','recording_mode':'original'},{'recording_allow_shift':'on','recording_rescue':'off'},{'recording_timeout_rejoin':'on','recording_reconnect':'off'},{'recording_scale':'client','recording_client':'0,0,2000,2000'}])
def test_invalid_recovery_metadata(patch):
    meta=dict(type='raid',native_profile='attack',recording_start='result',recording_mode='hybrid',recording_rescue='attack_shift',recording_resolution='1366x768',recording=sample().encoded())|patch
    with pytest.raises(rec.RecordingError):rec.metadata(meta,[])


def test_extended_focus_pause_does_not_create_catchup():
    clock=Clock();times=[];paused=False
    def check():
        nonlocal paused
        if clock.t>=.05 and not paused:
            paused=True;clock.sleep(.5);return .5
        return True
    r=sample()
    sent,late,handoff=rec.playback(r,lambda e:times.append(clock.t),check,lambda:None,clock=clock.monotonic,sleep=clock.sleep)
    assert sent==5 and not handoff and times==pytest.approx([0,.6,.7,3.7,3.8])


def test_human_shift_requires_two_cooldowns_and_no_blind_repeat():
    from thebums_skill_scheduler import BloodSkillScheduler
    def run(frames):
        clock=Clock();source=iter(frames);inputs=[]
        env=load(['recording_attack_shift_rescue'],dict(time=clock,log=lambda *a:None,show=lambda *a:None,tick=lambda **kw:None,grab_screen=lambda:next(source,'blank'),recording_guarded_result=lambda f:None,recording_result_heading=lambda f:None,female_finish_button=lambda f:False,ColossalHUD=lambda *a:SimpleNamespace(observe_skills=lambda f,**kw:(False,None,None,None)),attack_blood_hud=lambda:SimpleNamespace(chaos_state=lambda f:'cooldown' if f=='human_cd' else 'ready' if f=='human_ready' else None),_raid_templates={},tv=lambda *a:.8,ATTACK_BLOOD_KEY='Attack Blood',BloodSkillScheduler=BloodSkillScheduler,KEY_ABILITY_LAST='5',tap=lambda key:inputs.append(key) or True,mission_timeout=lambda:30))
        meta=dict(type='raid',native_profile='attack',recording_start='result',recording_rescue='attack_shift',recording_allow_shift='on')
        assert not env['recording_attack_shift_rescue'](meta,'test',lambda:None)
        return inputs
    assert run(['human_cd','human_ready','human_cd'])==[]
    assert run(['human_cd']*20)==['5']


def test_checkpoint_releases_timeline_before_native_takeover(monkeypatch):
    r=sample();clock=Clock();s={};events=[];logs=[];count={'retries':0}
    area=dict(left=0,top=24,width=1366,height=704)
    class Sender:
        def move(self,x,y):events.append(('move',clock.t))
        def key(self,vk,scan,flags):events.append(('key',clock.t))
        def button(self,f):events.append(('button',f));s['recording_watch']['departed']=True
    api=SimpleNamespace(resolve=lambda:(1,2),u=None,recording_input=lambda size:Sender(),recording_focus_state=lambda t:('focused','ok'),backend=SimpleNamespace(geometry=lambda:area),pointer_on_target=lambda t:True,recording_pointer_at=lambda *a:True)
    original=rec.playback
    monkeypatch.setattr(rec,'playback',lambda r,emit,check,release:original(r,emit,check,release,clock=clock.monotonic,sleep=clock.sleep))
    def rescue(meta,reason,guard):
        guard();assert 'checkpoint' in reason and 'recording_watch' not in s
        events.append(('rescue',clock.t));raise RetryFound()
    env=load(['recording_check_monitor','recording_runtime','recording_handoff_ready'],dict(recording=rec,IS_WIN=True,_background_run_enabled=False,_monitor={'left':0,'top':0,'width':1366,'height':768},_StandardFocusAPI=lambda:api,state=s,time=clock,_disconnect_template=None,log=logs.append,show=lambda *a:None,recording_guarded_result=lambda f:None,recording_result_heading=lambda f:None,female_finish_button=lambda f:False,ColossalHUD=lambda *a:SimpleNamespace(observe_skills=lambda f,**kw:(True,True,True,True)),_raid_templates={},tv=lambda *a:.8,ATTACK_BLOOD_KEY='Attack Blood',recording_attack_shift_rescue=rescue,counters=lambda:(count,),push_stats=lambda:None,mission_timeout=lambda:30,tick=lambda **kw:None,grab_screen=lambda:None,RetryFound=RetryFound))
    meta=dict(type='raid',native_profile='attack',recording_start='result',recording_mode='hybrid',recording_rescue='attack_shift',recording_recovery_after='1',recording=r.encoded(),recording_resolution='1366x768')
    with pytest.raises(RetryFound):env['recording_runtime'](meta)
    assert events[-1][0]=='rescue' and not any(e[0]=='key' for e in events) and count['retries']==1
