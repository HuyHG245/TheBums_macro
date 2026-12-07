"""Opt-in movement pulse and recording startup/input path (all input simulated)."""
from pathlib import Path
from types import SimpleNamespace
import pytest
import thebums_recording as recording
from test_recording_retry_recovery import load, gate, Clock, HIT, RetryFound
from test_config_followup import config_env
from grid114.profile_analytics import profile_signature

@pytest.mark.parametrize('direction,key',[('Left','a'),('Right','d'),('Straight','w'),('Backwards','s'),('Stand',None)])
def test_movement_pulse_cadence(direction,key):
    clock=Clock();events=[]
    e=load(['shifted_movement_key','shifted_movement_pulse'],dict(settings={'move_shifted':direction},KEY_STRAFE='a',KEY_STRAFE_D='d',time=clock,state={},pydirectinput=SimpleNamespace(keyDown=lambda k:events.append(('down',k,clock.t)),keyUp=lambda k:events.append(('up',k,clock.t)))))
    k=e['shifted_movement_key']();assert k==key
    due=0.
    for t in (0.,.1,.99,1.,1.1,4.2,4.21,5.2):
        clock.t=t;due=e['shifted_movement_pulse'](k,due)
    assert [x[2] for x in events if x[0]=='down']==([0.,1.,4.2,5.2] if key else [])
    assert len(events)==(8 if key else 0)
    for a,b in zip(events[::2],events[1::2]):
        assert a[:2]==('down',key) and b[:2]==('up',key) and b[2]-a[2]==pytest.approx(.04)

@pytest.mark.parametrize('flag',['quit','paused','reconnecting','rescuing','retry_processing','raid_chest_active','raid_terminal_wait'])
def test_pulse_never_sends_during_blocked_state(flag):
    e=load(['shifted_movement_pulse'],dict(state={flag:True},pydirectinput=None,time=Clock()))
    assert e['shifted_movement_pulse']('s',0.)==0.


def test_pulse_releases_after_exception():
    clock=Clock();events=[]
    def sleep(_):raise SystemExit
    clock.sleep=sleep
    e=load(['shifted_movement_pulse'],dict(state={},time=clock,pydirectinput=SimpleNamespace(keyDown=lambda k:events.append(('down',k)),keyUp=lambda k:events.append(('up',k)))))
    with pytest.raises(SystemExit):e['shifted_movement_pulse']('s',0.)
    assert events==[('down','s'),('up','s')]


def test_movement_repeat_signature_opt_in_only():
    assert profile_signature({})==profile_signature({'move_shifted_repeat':False})
    assert profile_signature({})!=profile_signature({'move_shifted_repeat':True})


def test_recording_wait_logs_and_focus_gate():
    e,s,events,cnt=gate(['completed']*5,recovery=False)
    logs=[];focus=iter([False,False,True]);e.update(log=logs.append,recording=SimpleNamespace(metadata=lambda *a:(None,(1366,768),None,None)),recording_check_monitor=lambda size:None,recording_foreground_ready=lambda:next(focus))
    e['recording_wait_start']({'recording':'raw','recording_start':'result'})
    assert not events and cnt['retries']==0
    assert logs[0]=='Recording: waiting for verified result; Retry owner=recording'
    assert 'event 1' in logs[-1]


def test_recording_monitor_mismatch_explained():
    e=load(['recording_check_monitor'],dict(_monitor={'left':0,'top':0,'width':1920,'height':1080}))
    with pytest.raises(RuntimeError,match='1366x768 differs from desktop 1920x1080'):
        e['recording_check_monitor']((1366,768))
    e['recording_check_monitor']((1920,1080))


def test_actual_recording_runtime_dispatch_if_available(monkeypatch):
    path=Path('/mnt/data/fem raid(2).rec')
    if not path.exists():pytest.skip('private sample not distributed')
    rec=recording.parse(path.read_bytes());clock=Clock();events=[];logs=[];state={};cnt={'retries':0}
    area={'left':0,'top':24,'width':1366,'height':704}
    u=SimpleNamespace(keybd_event=lambda vk,scan,flags,extra:events.append(('key',vk,scan,flags)),
        SetCursorPos=lambda x,y:events.append(('move',x,y)) or True,
        mouse_event=lambda flags,*a:events.append(('mouse',flags)))
    api=SimpleNamespace(resolve=lambda:(123,456),valid=lambda target:True,focused=lambda target:True,pointer_on_target=lambda target:True,u=u,backend=SimpleNamespace(geometry=lambda:dict(area)))
    api.recording_input=lambda size:SimpleNamespace(move=u.SetCursorPos,key=lambda vk,scan,flags:u.keybd_event(vk,scan,flags,0),button=lambda flags:u.mouse_event(flags,0,0,0,0))
    api.recording_pointer_at=lambda target,x,y:api.pointer_on_target(target)
    original=recording.playback
    def play(r,emit,check,release):
        def simulate(e):
            emit(e)
            if e.elapsed_ms>=4000:state['recording_watch']['departed']=True
        return original(r,simulate,check,release,clock=clock.monotonic,sleep=clock.sleep)
    monkeypatch.setattr(recording,'playback',play)
    class End(Exception):pass
    def result(*a):return HIT
    e=load(['recording_check_monitor','recording_runtime'],dict(recording=recording,IS_WIN=True,_background_run_enabled=False,_monitor={'left':0,'top':0,'width':1366,'height':768},_StandardFocusAPI=lambda:api,state=state,time=clock,_disconnect_template=None,log=logs.append,show=lambda *a:None,counters=lambda:(cnt,),push_stats=lambda:None,mission_timeout=lambda:120,tick=lambda **kw:None,grab_screen=lambda:None,recording_guarded_result=result,RETRY_CONFIRM_DELAY=.4,RetryFound=End))
    meta={'recording':rec.encoded(),'recording_resolution':'1366x768','type':'raid','native_profile':'female','recording_start':'result'}
    with pytest.raises(End):e['recording_runtime'](meta)
    expected=[];flags={'left':(2,4),'right':(8,16),'middle':(32,64)}
    for event in rec.events:
        if event.message in recording.KEY_MSG:
            expected.append(('key',*event.key(),0 if event.message in (0x100,0x104) else 2))
        else:
            expected.append(('move',*event.xy()))
            if event.message in recording.BUTTONS:
                b,down=recording.BUTTONS[event.message];expected.append(('mouse',flags[b][0 if down else 1]))
    assert events==expected and cnt['retries']==1 and 'recording_input_active' not in state
    assert any('playback started' in x for x in logs) and any('372/372 events sent' in x for x in logs)


@pytest.mark.parametrize('enabled',[False,True])
def test_legacy_shift_sequence_repeat_option(config_env,enabled):
    from test_config_followup import function,load_nodes
    clock=Clock();events=[];e=config_env
    clock.time=clock.monotonic
    def wait(seconds,*a,**kw):
        clock.sleep(seconds)
        if clock.t>=2.15:raise SystemExit
    e.update(settings={'family':'Blood Awakening','move_shifted':'Backwards','move_shifted_repeat':enabled},state={'mission_t0':0},tv=lambda f,k:0,_raid_templates={},time=clock,log=lambda _:None,show=lambda *a:None,set_step=lambda _:None,spam_key_for=lambda *a:None,wait=wait,tap=lambda k:None,mission_timeout=lambda:120,pydirectinput=SimpleNamespace(keyDown=lambda k:events.append(('down',k,clock.t)),keyUp=lambda k:events.append(('up',k,clock.t))))
    load_nodes([function('shifted_movement_pulse'),function('shift_sequence')],e)
    with pytest.raises(SystemExit):e['shift_sequence']()
    downs=[t for a,k,t in events if a=='down'];assert len(downs)==(3 if enabled else 1)
    assert all(b-a>=1 for a,b in zip(downs,downs[1:]))
    assert events[-1][0]=='up' and all(k=='s' for a,k,t in events)


@pytest.mark.parametrize('enabled',[False,True])
def test_raid_pulse_only_after_valid_hud_and_not_in_cutscene(enabled):
    from thebums_skill_scheduler import BloodSkillScheduler
    clock=Clock();clock.time=clock.monotonic;events=[]
    frames=iter(['hud','cutscene','nohud','hud','hud','hud','hud','hud'])
    seen=[None]
    def grab():
        f=next(frames,None)
        if f is None:raise SystemExit
        clock.sleep(.4);seen[0]=f;return f
    det=SimpleNamespace(observe_skills=lambda f:(f=='hud',False,False,False))
    env=dict(settings={'family':'Female Raid','move_shifted':'Backwards','move_shifted_repeat':enabled},state={'mission_t0':0},tv=lambda *a:0,KEY_STRAFE='a',KEY_STRAFE_D='d',KEY_ABILITY_3RD='4',KEY_ABILITY_LAST='5',KEY_ABILITY_2ND='3',time=clock,BloodSkillScheduler=BloodSkillScheduler,log=lambda _:None,grab_screen=grab,tick=lambda **kw:None,attack_titan_skip_visible=lambda f,**kw:f=='cutscene',check_colossal_chest=lambda f,**kw:None,mission_timeout=lambda:120,pydirectinput=SimpleNamespace(keyDown=lambda k:events.append(('down',k,clock.t,seen[0])),keyUp=lambda k:events.append(('up',k,clock.t,seen[0]))))
    e=load(['shifted_movement_key','shifted_movement_pulse','blood_colossal_priority'],env)
    with pytest.raises(SystemExit):e['blood_colossal_priority'](det)
    if enabled:
        assert events and all(k=='s' and f=='hud' for a,k,t,f in events)
        downs=[t for a,k,t,f in events if a=='down'];assert len(downs)>=2
        assert all(b-a>=1. for a,b in zip(downs,downs[1:]))
        assert [a for a,k,t,f in events]==['down','up']*(len(events)//2)
    else:assert not events
