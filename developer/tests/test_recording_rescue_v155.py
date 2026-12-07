"""Opt-in Colossal takeover with native scheduler, synthetic HUD and clock only."""
from types import SimpleNamespace
import pytest
from test_recording_retry_recovery import load, Clock, RetryFound, HIT
from test_recording_universal_v155 import sample
from thebums_skill_scheduler import BloodSkillScheduler
import thebums_recording as rec

META=dict(type='raid',native_profile='attack',recording_start='result',recording_rescue='attack_shift')

def simulate(frames, *, blocked=False, chest='off', mode='attack_shift'):
    clock=Clock();source=iter(frames);inputs=[];log=[];guards=[];settings={'family':'custom:example'}
    def guard():
        guards.append(clock.t)
        if blocked:raise RuntimeError('focus lost')
    def tick(**kw):assert settings['family']=='custom:example' and kw=={'scan_retry':False}
    def finish(free):inputs.append(('chest',free));raise RetryFound()
    env=dict(time=clock,settings=settings,log=log.append,show=lambda *a:None,tick=tick,grab_screen=lambda:next(source,'human'),
        recording_guarded_result=lambda frame:HIT if frame=='result' else None,
        recording_result_heading=lambda frame:'unknown' if frame=='header' else None,
        female_finish_button=lambda frame:frame=='chest',recording_finish_chest=finish,
        ColossalHUD=lambda *a:SimpleNamespace(observe_skills=lambda frame,**kw: (True,True,True,True) if frame=='shifted' else (True,None,None,None) if frame=='unknown' else (False,None,None,None)),
        _raid_templates={},tv=lambda fam,key:.1 if key=='heatwave_confirm' else 1.,ATTACK_BLOOD_KEY='Attack blood',
        BloodSkillScheduler=BloodSkillScheduler,mission_timeout=lambda:30.,RETRY_CONFIRM_DELAY=.1,RetryFound=RetryFound,
        tap=lambda key:inputs.append(key) or True,KEY_ABILITY_3RD='4',KEY_ABILITY_LAST='5',KEY_ABILITY_2ND='3')
    load(['recording_attack_shift_rescue'],env)
    return lambda:env['recording_attack_shift_rescue'](dict(META,recording_chest=chest,recording_rescue=mode),'test',guard),inputs,log,guards

@pytest.mark.parametrize('frames',[['human']*3,['shifted','human','shifted'],['unknown']*4])
def test_no_input_without_verified_form_and_ready(frames):
    run,inputs,logs,guards=simulate(frames)
    if frames[0]=='unknown':
        with pytest.raises(RuntimeError,match='timed out'):run()
    else:assert run() is False
    assert inputs==[]

def test_colossal_takeover_reuses_scheduler_then_result():
    run,inputs,logs,guards=simulate(['shifted']*30+['result','result'])
    with pytest.raises(RetryFound):run()
    assert inputs and inputs[0]=='4' and set(inputs)<=set('453')
    assert any('Colossal confirmed' in x for x in logs)

def test_focus_loss_never_takes_over():
    run,inputs,_,_=simulate(['shifted']*3,blocked=True)
    with pytest.raises(RuntimeError,match='focus lost'):run()
    assert not inputs

@pytest.mark.parametrize('chest,expected',[('off',[]),('finish',[('chest',False)]),('free',[('chest',True)])])
def test_chest_policy_preserved(chest,expected):
    run,inputs,_,_=simulate(['chest'],chest=chest)
    if chest=='off':assert run() is False
    else:
        with pytest.raises(RetryFound):run()
    assert inputs==expected

def test_opt_out_no_capture_or_input():
    run,inputs,_,guards=simulate(['shifted']*3,mode='off')
    assert run() is False and inputs==guards==[]

@pytest.mark.parametrize('change',[{'recording_start':'manual'},{'native_profile':'female'},{'recording_rescue':'unknown'}])
def test_metadata_rejects_incompatible_fallback(change):
    with pytest.raises(rec.RecordingError):rec.metadata(dict(META,recording=sample().encoded(),recording_resolution='1366x768',**{})|change,[])
