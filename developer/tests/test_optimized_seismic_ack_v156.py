"""Optimized-only Seismic ACK: real template geometry and simulated runtime."""
from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
from raid_vision import ColossalHUD
from test_recording_retry_recovery import Clock, RetryFound, load

ROOT=Path(__file__).resolve().parents[2]

def hud_frame(mode, scale=1.):
    templates={k:{'normal':cv2.imread(str(ROOT/'image'/file))} for k,file in (
        ('form2','colossal_form2.png'),('form3','colossal_form3.png'),
        ('heat_ready','colossal_heat_ready.png'),('seismic_local','colossal_seismic_ready.png'))}
    d=ColossalHUD(templates);f=np.zeros((1080,1920,3),np.uint8);x,y=870,940
    for k,offset in [('form2',0),('form3',84),('heat_ready',169),('seismic_local',253)]:
        im=d.template(k,scale).copy();h,w=im.shape[:2]
        if mode=='global_dim' or (k=='seismic_local' and mode in ('dark','timer')):
            im=(im*.25).astype(np.uint8)
        if k=='seismic_local' and mode in ('timer','global_dim'):
            cv2.putText(im,'15', (int(w*.25),int(h*.65)),cv2.FONT_HERSHEY_SIMPLEX,.45*scale,(25,190,240),max(1,round(scale)),cv2.LINE_AA)
        if k=='seismic_local' and mode=='missing':im[:]=0
        xx=round(x+offset*scale-w/2); yy=round(y-h/2)
        f[yy:yy+h,xx:xx+w]=im
    return d,f

@pytest.mark.parametrize('scale',[.75,1.,1.15])
@pytest.mark.parametrize('mode,expected',[('ready',True),('timer',False),('dark',None),('missing',None),('global_dim',None)])
def test_seismic_visual_evidence(scale,mode,expected):
    d,f=hud_frame(mode,scale)
    hud,seismic=d.observe_optimized_seismic(f)
    assert seismic is expected
    if mode!='global_dim':assert hud


def runtime(frames, *, delivery=True, skip=(), capture_delay=0.):
    clock=Clock();clock.t=0.;state={};calls=[];it=iter(frames);area={'width':1920}
    api=SimpleNamespace(recording_focus_state=lambda _:('focused','ok'),backend=SimpleNamespace(geometry=lambda:area))
    def grab():
        try: f=next(it)
        except StopIteration:raise RetryFound('test terminal')
        clock.sleep(capture_delay)
        calls.append(('frame',f,clock.t))
        return f
    def tap(key):calls.append(('tap',key,clock.t));clock.sleep(.04);return delivery
    def terminal(f):
        if f=='result':raise RetryFound('result')
    def tick(**kw):
        assert kw=={'defer_raid_skip':True}
        if clock.t>20:raise RetryFound('test timeout')
    detector=SimpleNamespace(observe_optimized_seismic=lambda f: (f!='loading',{'ready':True,'dark':False}.get(f)))
    env=load(['optimized_seismic_until_confirmed'],dict(time=clock,state=state,tick=tick,grab_screen=grab,optimized_terminal_check=terminal,attack_titan_skip_visible=lambda f,**kw:f in skip,_guard_standard_input=lambda *a:None,tap=tap,KEY_ABILITY_LAST='5',log=lambda msg:calls.append(('log',msg))))
    return env['optimized_seismic_until_confirmed'],(detector,api,None,area),calls


def test_no_fixed_gap_and_ack_after_two_fresh_dark_frames():
    run,args,calls=runtime(['ready']+['dark']*10)
    run(*args)
    assert [x for x in calls if x[0]=='tap']==[('tap','5',0.)]
    assert sum(x[:2]==('frame','dark') for x in calls)>=4
    assert 'ACK' in calls[-1][1]


def test_preexisting_dark_unknown_and_hud_loss_not_ack():
    run,args,calls=runtime(['dark']*10+['loading','unknown','ready','dark','unknown','dark','loading','dark']+['dark']*8)
    run(*args)
    assert len([x for x in calls if x[0]=='tap'])==1
    assert calls[-2][:2]==('frame','dark')
    assert 'ACK' in calls[-1][1]


def test_retries_only_on_fresh_ready_and_not_spam():
    run,args,calls=runtime(['ready']*100+['dark']*10)
    run(*args)
    taps=[x[2] for x in calls if x[0]=='tap']
    assert len(taps)==2 and taps[1]-taps[0]>=.75

@pytest.mark.parametrize('frames,kw',[(['dark']*10,{}),(['ready']+['dark']*10,{'delivery':False}),(['ready']*5,{'capture_delay':.51}),(['ready','dark','result'],{}),(['ready','skip','dark','result'],{'skip':('skip',)})])
def test_no_handoff_without_valid_ack(frames,kw):
    run,args,calls=runtime(frames,**kw)
    with pytest.raises(RetryFound):run(*args)
    assert not any(x[0]=='log' and 'cooldown ACK' in x[1] for x in calls)


def test_skip_and_terminal_take_precedence_over_ready():
    run,args,calls=runtime(['ready','result'],skip=('ready',))
    with pytest.raises(RetryFound):run(*args)
    assert not any(x[0]=='tap' for x in calls)


@pytest.mark.parametrize('frames,expected',[(['colossal','loading','colossal','colossal'],4),(['result','skip','colossal','colossal'],4),(['human'],1)])
def test_start_gate_direct_colossal(frames,expected):
    clock=Clock();clock.t=0.;it=iter(frames);seen=[]
    def capture():
        f=next(it);seen.append(f);return f
    family='Attack Titan Raid Blood Awakening Optimized'
    env=load(['wait_for_mission_start'],dict(time=clock,settings={'family':family},state={'manual_start':False},custom_recording_meta=lambda:None,set_status=lambda *a:None,set_step=lambda *a:None,raid_counting=lambda:True,COLOSSAL_RAIDS={family},ATTACK_BLOOD_KEY='Attack Blood',show=lambda *a:None,log=lambda *a:None,ColossalHUD=lambda *a:SimpleNamespace(observe_skills=lambda f:(f=='colossal',None,None,None)),_raid_templates={},tv=lambda *a:True,tick=lambda **kw:None,_background_run_enabled=False,grab_screen=capture,raid_start_ready=lambda f,**kw:f=='human',recording_result_heading=lambda f:'failed' if f=='result' else None,attack_titan_skip_visible=lambda f:f=='skip',FAMILY_LABELS={family:family},RetryFound=RetryFound))
    env['wait_for_mission_start']()
    assert len(seen)==expected
