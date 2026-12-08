"""Image-gated Attack action compiler; no real Windows input or private fixture required."""
from pathlib import Path
from types import SimpleNamespace
import pytest
import thebums_recording as rec
from test_recording_retry_recovery import Clock,HIT,RetryFound,load


def sample():
    rows=[(0x201,820,550,0,0),(0x202,820,550,100,0)]
    for key,t in [('E',5000),('E',5200),('D',6000),('D',6140),('1',6500),('2',7000),('5',7500),('5',9500),('4',10000),('E',10100),('4',10200),('W',10500),('3',11000),('5',12000)]:
        rows.extend([(0x100,ord(key),1,t,0),(0x101,ord(key),1,t+50,0)])
    return rec.parse(b''.join(rec.RECORD.pack(*row) for row in rows))


def meta(r):
    return dict(type='raid',native_profile='attack',recording_start='result',recording_mode='image',recording=r.encoded(),recording_resolution='1366x768',recording_heatwatch='off',recording_rescue='off')


def test_compiles_raw_keyboard_and_cadence():
    source=sample();plan=rec.compile_attack_actions(source)
    assert plan.prefix==2 and plan.loading_ms==4900
    assert plan.actions.raw()==b''.join(x.bytes() for x in source.events[2:])
    assert plan.actions.events[0].elapsed_ms==0
    assert all(a.elapsed_ms==b.elapsed_ms-5000 for a,b in zip(plan.actions.events,source.events[2:]))
    assert plan.gates==((4,'human'),(16,'colossal'))
    assert rec.metadata(meta(source),[])[3]=='image'


def test_real_recording_exact_cadence():
    path=Path('/mnt/data/attack_raid.rec')
    if not path.is_file():pytest.skip('private recording not bundled')
    r=rec.parse(path.read_bytes());plan=rec.compile_attack_actions(r)
    assert (plan.prefix,plan.loading_ms,len(plan.actions.events),plan.actions.duration_ms)==(70,22187,274,86625)
    assert plan.gates==((8,'human'),(64,'colossal'))
    assert plan.actions.raw()==r.raw()[70*rec.RECORD.size:]
    assert all(a.elapsed_ms==b.elapsed_ms-24875 for a,b in zip(plan.actions.events,r.events[70:]))


@pytest.mark.parametrize('override',[{'native_profile':'female'},{'recording_start':'hud'},{'recording_start':'manual'},{'type':'mission'}])
def test_rejects_incompatible_profile(override):
    with pytest.raises(rec.RecordingError):rec.metadata(dict(meta(sample()),**override),[])


def test_rejects_non_matching_action_pattern():
    raw=sample().raw().replace(rec.RECORD.pack(0x100,ord('E'),1,5000,0),rec.RECORD.pack(0x100,ord('Q'),1,5000,0)).replace(rec.RECORD.pack(0x101,ord('E'),1,5050,0),rec.RECORD.pack(0x101,ord('Q'),1,5050,0))
    with pytest.raises(rec.RecordingError):rec.compile_attack_actions(rec.parse(raw))


@pytest.mark.parametrize('loading,shift_delay',[(.25,0),(8.,0),(1.,2.)])
def test_image_runtime_exact_cadence_and_visual_gates(monkeypatch,loading,shift_delay):
    r=sample();p=rec.compile_attack_actions(r);clock=Clock();s={};logs=[];actions=[];cnt={'retries':0};clicked=[]
    area=dict(left=0,top=24,width=1920,height=1009)
    def screen():
        if not clicked:return 'result'
        age=clock.t-clicked[0]
        if age<loading:return 'loading'
        if age<loading+.4:return 'cutscene'
        if age<loading+5.2+shift_delay:return 'human'
        if len(actions)==len(p.actions.events):return 'failed'
        return 'colossal'
    def click(*a,**kw):clicked.append(clock.t);return True
    class Sender:
        def key(self,vk,scan,flags):actions.append((vk,flags,clock.t,screen()))
        def move(self,*a):pytest.fail('recorded mouse must not be replayed')
        def button(self,*a):pytest.fail('recorded mouse must not be replayed')
    api=SimpleNamespace(resolve=lambda:(1,2),u=None,recording_input=lambda size:Sender(),recording_focus_state=lambda _:('focused','ok'),backend=SimpleNamespace(geometry=lambda:area))
    playback=rec.playback
    monkeypatch.setattr(rec,'playback',lambda r,e,c,release:playback(r,e,c,release,clock=clock.monotonic,sleep=clock.sleep))
    detector=SimpleNamespace(observe_skills=lambda frame,**kw:(frame=='colossal',True,True,True))
    e=load(['recording_runtime','recording_wait_image_marker','recording_handoff_ready'],dict(recording=rec,IS_WIN=True,_background_run_enabled=False,
        _monitor=dict(left=0,top=0,width=1920,height=1080),_StandardFocusAPI=lambda:api,state=s,time=clock,_disconnect_template=None,log=logs.append,
        show=lambda *a:None,recording_guarded_result=lambda f:HIT if f in ('result','failed') else None,
        recording_result_heading=lambda f:f if f in ('result','failed') else None,female_finish_button=lambda f:False,
        recording_start_retry_click=click,recording_profile_ready=lambda f,profile:f=='human',raid_skip_observation=lambda f:(f=='cutscene',False),
        ColossalHUD=lambda *a:detector,_raid_templates={},ATTACK_BLOOD_KEY='attack',tv=lambda *a:.8,
        counters=lambda:(cnt,),push_stats=lambda:None,mission_timeout=lambda:30,tick=lambda **kw:None,grab_screen=screen,
        RETRY_CONFIRM_DELAY=.1,RetryFound=RetryFound,recording_attack_shift_rescue=lambda *a:pytest.fail('fallback disabled')))
    with pytest.raises(RetryFound):e['recording_runtime'](meta(r))
    assert len(clicked)==1 and cnt['retries']==1
    assert len(actions)==len(p.actions.events)
    assert [(a[0],a[1]) for a in actions]==[(v.key()[0],rec.key_flags(v.key()[0],v.message==0x100)) for v in p.actions.events]
    assert actions[0][2]>=loading and actions[0][2]<loading+.25
    assert actions[4][3]=='human' and actions[16][3]=='colossal'
    for i in range(1,len(actions)):
        gap=(p.actions.events[i].elapsed_ms-p.actions.events[i-1].elapsed_ms)/1000
        actual=actions[i][2]-actions[i-1][2]
        if i not in (4,16):assert abs(actual-gap)<.011
        else:assert actual>=gap-.011
    assert 'recording_input_active' not in s and 'recording_watch' not in s


@pytest.mark.parametrize('kind,frames,expected',[('entry',['result']*3+['loading']*2+['cutscene']*2,'cutscene'),('entry',['result']*100,'timeout'),('entry',['loading']*2+['failed']*2,'terminal'),('human',['cutscene']*3+['human']*2,'human'),('colossal',['human']*3+['colossal']*2,'colossal'),('colossal',['finish'],'terminal')])
def test_visual_marker_states(kind,frames,expected):
    clock=Clock();s={};watch={'departed':kind!='entry'};it=iter(frames)
    e=load(['recording_wait_image_marker'],dict(state=s,time=clock,_disconnect_template=None,grab_screen=lambda:next(it,'loading'),
      recording_result_heading=lambda f:f if f in ('result','failed') else None,recording_guarded_result=lambda f:HIT if f in ('result','failed') else None,
      female_finish_button=lambda f:f=='finish',recording_profile_ready=lambda f,p:f=='human',raid_skip_observation=lambda f:(f=='cutscene',False),log=lambda *a:None))
    det=SimpleNamespace(observe_skills=lambda f,**kw:(f=='colossal',None,None,None))
    assert e['recording_wait_image_marker'](kind,watch,lambda:None,1.,det)==expected
    if expected=='timeout':assert not watch['departed']


def test_entry_failure_restarts_without_keyboard_or_duplicate_retry(monkeypatch):
    r=sample();clock=Clock();s={};logs=[];clicked=[];cnt={'retries':0}
    area=dict(left=0,top=24,width=1366,height=704)
    def screen():
        if not clicked:return 'result'
        return 'loading' if clock.t<.16 else 'failed'
    def click(*a,**kw):clicked.append(clock.t);return True
    api=SimpleNamespace(resolve=lambda:(1,2),u=None,recording_input=lambda size:object(),recording_focus_state=lambda _:('focused','ok'),backend=SimpleNamespace(geometry=lambda:area))
    monkeypatch.setattr(rec,'playback',lambda *a,**k:pytest.fail('terminal during loading must never start the keyboard sequence'))
    e=load(['recording_runtime','recording_wait_image_marker','recording_handoff_ready'],dict(recording=rec,IS_WIN=True,_background_run_enabled=False,
        _monitor=dict(left=0,top=0,width=1366,height=768),_StandardFocusAPI=lambda:api,state=s,time=clock,_disconnect_template=None,log=logs.append,
        show=lambda *a:None,recording_guarded_result=lambda f:HIT if f in ('result','failed') else None,recording_result_heading=lambda f:f if f in ('result','failed') else None,
        female_finish_button=lambda f:False,recording_start_retry_click=click,recording_profile_ready=lambda f,p:False,raid_skip_observation=lambda f:(False,False),
        counters=lambda:(cnt,),push_stats=lambda:None,mission_timeout=lambda:30,tick=lambda **kw:None,grab_screen=screen,
        RETRY_CONFIRM_DELAY=.1,RetryFound=RetryFound,recording_attack_shift_rescue=lambda *a:pytest.fail('terminal before fallback')))
    with pytest.raises(RetryFound):e['recording_runtime'](meta(r))
    assert len(clicked)==1 and cnt['retries']==1
    assert 'recording_input_active' not in s and 'recording_watch' not in s
