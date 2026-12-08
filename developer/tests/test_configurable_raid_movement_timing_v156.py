"""Configurable entry pause and shared movement cadence; no live game input."""
import json
import threading
from types import SimpleNamespace
import pytest
from test_config_followup import config_env, function, load_nodes
from test_recording_retry_recovery import load, Clock, RetryFound
from grid114.profile_analytics import profile_signature

FAMILY='Attack Titan Raid Blood Awakening Optimized'


def test_entry_delay_config_roundtrip_and_family_isolation(config_env,tmp_path):
    e=config_env; tv=e['tv']; e['settings']['family']=FAMILY
    assert tv(FAMILY,'raid_entry_wait')==0.
    assert tv(e['ATTACK_BLOOD_KEY'],'raid_entry_wait')==3.
    spec=next(f for f in e['edit_config_fields'](FAMILY,FAMILY) if f[0]=='raid_entry_wait')
    for bad in ['-1','31','nan','inf','']:
        assert e['parse_cfg_text'](spec,[bad]) is None
    assert e['parse_cfg_text'](spec,['2,5'])==2.5
    e['apply_timings']({FAMILY:{'raid_entry_wait':2.5}})
    import os
    e.update(os=os,json=json,_save_lock=threading.Lock(),config_path=lambda:str(tmp_path/'config.json'),log=lambda s:pytest.fail(s),CONFIG_FILE='config.json')
    load_nodes([function('save_timings'),function('load_timings')],e)
    e['save_timings']();e['settings']['timings']={};e['load_timings']()
    assert tv(FAMILY,'raid_entry_wait')==2.5
    assert tv(e['ATTACK_BLOOD_KEY'],'raid_entry_wait')==3.


@pytest.mark.parametrize('interval',[.1,.25,1.,2.5,60.])
def test_interval_cadence_no_catch_up(interval):
    clock=Clock();events=[]
    e=load(['shifted_movement_pulse'],dict(settings={'move_shifted_interval':interval},state={},time=clock,pydirectinput=SimpleNamespace(keyDown=lambda k:events.append(('down',k,clock.t)),keyUp=lambda k:events.append(('up',k,clock.t)))))
    due=e['shifted_movement_pulse']('w',0.)
    assert due==interval
    clock.t=interval-.001
    assert e['shifted_movement_pulse']('w',due)==due
    clock.t=interval
    due=e['shifted_movement_pulse']('w',due)
    clock.t=interval*10
    due=e['shifted_movement_pulse']('w',due)
    assert due==pytest.approx(11*interval)
    assert [t for a,k,t in events if a=='down']==[0.,interval,10*interval]
    assert all(b[2]-a[2]==pytest.approx(.04) for a,b in zip(events[::2],events[1::2]))
    assert e['shifted_movement_pulse'](None,due)==due


@pytest.mark.parametrize('value,expected',[(.1,.1),(60,60.),(2.5,2.5),(0,None),(-1,None),(61,None),(float('nan'),None),(float('inf'),None),(True,None),('2',None),(None,None)])
def test_interval_validation(value,expected):
    e=load(['clean_move_shifted_interval'],{})
    assert e['clean_move_shifted_interval'](value)==expected


def test_profile_signature_keeps_old_default():
    default={'move_shifted_repeat':True}
    assert profile_signature(default)==profile_signature({**default,'move_shifted_interval':1.})
    assert profile_signature(default)!=profile_signature({**default,'move_shifted_interval':2.5})
    assert profile_signature({})==profile_signature({'move_shifted_interval':2.5})


@pytest.mark.parametrize('terminal',[False,True])
def test_entry_wait_keeps_monitoring_and_rechecks_hud(terminal):
    clock=Clock();calls=[]
    def grab():
        f='human' if clock.t<.10 or clock.t>=.35 else 'loading'
        if terminal and clock.t>=.15:f='result'
        return f
    def check(f):
        calls.append((clock.t,f))
        if f=='result':raise RetryFound()
    e=load(['optimized_wait_marker'],dict(time=clock,tick=lambda **kw:calls.append(('tick',kw)),grab_screen=grab,optimized_terminal_check=check,attack_titan_skip_visible=lambda f,**kw:False,optimized_human_hud=lambda:SimpleNamespace(entry_ready=lambda f:f=='human')))
    d=SimpleNamespace(observe_skills=lambda f,**kw:(False,None,None,None))
    if terminal:
        with pytest.raises(RetryFound):e['optimized_wait_marker'](d,human=True,earliest=.2,allow_colossal=True)
        assert clock.t<.2
    else:
        assert e['optimized_wait_marker'](d,human=True,earliest=.2,allow_colossal=True)=='human'
        assert clock.t>=.35
    assert any(x[0]=='tick' for x in calls)
