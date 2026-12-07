"""Exercise the real config schema and persistence without starting Tk/Roblox."""
import ast
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
import pytest

ROOT=Path(__file__).resolve().parents[2]
TREE=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))

def function(name):
    return next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)

def assigned(name):
    return next(n for n in TREE.body if isinstance(n,ast.Assign) and any(isinstance(v,ast.Name) and v.id==name for v in n.targets))

def load_nodes(nodes,env):
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'main.py','exec'),env)

@pytest.fixture
def config_env():
    start=assigned('LOOT_SCAN_STEP').lineno
    end=function('tv').lineno
    nodes=[assigned('RETRY_CLICK_TIME'),assigned('RETRY_CLICK_INTERVAL')]+[n for n in TREE.body if start<=n.lineno<=end]
    env={}
    load_nodes(nodes+[function('apply_timings')],env)
    env['settings']={'timings':{},'family':'Female Raid'}
    return env

def test_open_free_chest_defaults_and_roundtrip(config_env,tmp_path):
    e=config_env; raids=e['COLOSSAL_RAIDS']; tv=e['tv']
    for f in raids:
        assert tv(f,'open_free_chest') is True
        assert tv(f,'open_chest2') is False
        assert any(spec[0]=='open_free_chest' and spec[1]=='Open Free Chest' for spec in e['edit_config_fields'](f,f))
    e['apply_timings']({raids[0]:{'open_free_chest':False,'open_chest2':True},raids[1]:{'open_free_chest':True},raids[2]:{'open_free_chest':'invalid'}})
    path=tmp_path/'config.json'
    e.update(os=os,json=json,_save_lock=threading.Lock(),config_path=lambda:str(path),log=lambda s:pytest.fail(s),CONFIG_FILE='config.json')
    load_nodes([function('save_timings'),function('load_timings')],e)
    e['save_timings']();e['settings']['timings']={};e['load_timings']()
    assert tv(raids[0],'open_free_chest') is False and tv(raids[0],'open_chest2') is True
    assert tv(raids[1],'open_free_chest') is True and tv(raids[1],'open_chest2') is False
    assert tv(raids[2],'open_free_chest') is True

def test_straight_releases_w_on_retry(config_env):
    e=config_env; calls=[]
    class Retry(Exception):pass
    def wait(seconds,*a,**kw):
        if seconds==.05:raise Retry
    e.update(settings={'family':'Blood Awakening','move_shifted':'Straight'},state={'mission_t0':0},
             tv=lambda f,k: 0,_raid_templates={},time=SimpleNamespace(time=lambda:0),
             log=lambda s:None,show=lambda *a:None,set_step=lambda _:None,
             spam_key_for=lambda *a:None,wait=wait,tap=lambda k:calls.append(('tap',k)),mission_timeout=lambda:120,
             pydirectinput=SimpleNamespace(keyDown=lambda k:calls.append(('down',k)),keyUp=lambda k:calls.append(('up',k))))
    load_nodes([function('shift_sequence')],e)
    assert 'Straight' in e['MOVE_SHIFTED_OPTIONS']
    with pytest.raises(Retry):e['shift_sequence']()
    assert calls==[('down','w'),('tap','5'),('up','w')]


def test_female_buff_mode_defaults_off_and_persists(config_env,tmp_path):
    e=config_env;tv=e['tv']
    assert tv('Female Raid','buff_before_shift') is False
    fields=e['edit_config_fields']('Female Raid','Female Raid')
    assert any(f[0]=='buff_before_shift' and f[1]=='Buff before Shift' for f in fields)
    assert all(f[0]!='buff_before_shift' for f in e['edit_config_fields']('Attack Titan Raid','Attack Titan Raid'))
    e['apply_timings']({'Female Raid':{'buff_before_shift':True}})
    path=tmp_path/'config.json'
    e.update(os=os,json=json,_save_lock=threading.Lock(),config_path=lambda:str(path),log=lambda s:pytest.fail(s),CONFIG_FILE='config.json')
    load_nodes([function('save_timings'),function('load_timings')],e)
    e['save_timings']();e['settings']['timings']={};e['load_timings']()
    assert tv('Female Raid','buff_before_shift') is True


def test_attack_blood_opening_config_defaults_and_persistence(config_env,tmp_path):
    e=config_env; fam=e['ATTACK_BLOOD_KEY']; tv=e['tv']
    e['settings']['family']=fam
    defaults={'raid_entry_wait':3.,'flash_to_chaos_delay':0.}
    fields={f[0] for f in e['edit_config_fields'](fam,fam)}
    assert set(defaults)<=fields
    obsolete={'right_dash_spam_time','after_flash_bang','right_dash_cooldown','flash_to_camera_delay','camera_down_time','camera_down_pixels','camera_down_settle','after_back_dash'}
    assert not (obsolete | {'skill1_interval'}) & fields
    movement_fields={f[0] for f in e['edit_config_fields'](fam,'Movement')}
    assert 'tap_gap' in movement_fields and not {'dash_hold','dash_gap'} & movement_fields
    e['apply_timings']({fam:{k:4. for k in obsolete}})
    assert {k:tv(fam,k) for k in defaults}==defaults
    updated={'raid_entry_wait':2.4,'flash_to_chaos_delay':.2}
    e['apply_timings']({fam:{**updated,'_movement':{'dash_hold':[.06,.08],'dash_gap':[.04,.06],'tap_gap':[.07,.09]}}})
    path=tmp_path/'config.json'
    e.update(os=os,json=json,_save_lock=threading.Lock(),config_path=lambda:str(path),log=lambda s:pytest.fail(s),CONFIG_FILE='config.json')
    load_nodes([function('save_timings'),function('load_timings')],e)
    e['save_timings']();e['settings']['timings']={};e['load_timings']()
    assert {k:tv(fam,k) for k in updated}==updated
    assert tv('Movement','tap_gap')==(.07,.09)
    e['settings']['family']=e['ATTACK_FRITZ_KEY']
    assert tv('Movement','dash_gap')==e['UNIVERSAL_DASH_PRESS_GAP']
    assert tv(e['ATTACK_FRITZ_KEY'],'right_dash_cooldown')==1.3
