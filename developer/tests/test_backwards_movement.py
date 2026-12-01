"""Run actual movement and cleanup routines with a simulated input sink."""
from types import SimpleNamespace
import pytest
from test_config_followup import config_env, function, load_nodes

@pytest.mark.parametrize('direction,key', [('Left','a'),('Right','d'),('Straight','w'),('Backwards','s'),('Stand',None)])
@pytest.mark.parametrize('interruption',[RuntimeError, KeyboardInterrupt, SystemExit])
def test_movement_releases_on_exit(config_env,direction,key,interruption):
    e=config_env; calls=[]
    def wait(seconds,*args,**kwargs):
        if seconds==.05: raise interruption('simulated interruption')
    e.update(settings={'family':'Blood Awakening','move_shifted':direction},state={'mission_t0':0},
             tv=lambda f,k:0,_raid_templates={},time=SimpleNamespace(time=lambda:0),
             log=lambda s:None,show=lambda *a:None,set_step=lambda _:None,
             spam_key_for=lambda *a:None,wait=wait,tap=lambda k:calls.append(('tap',k)),mission_timeout=lambda:120,
             pydirectinput=SimpleNamespace(keyDown=lambda k:calls.append(('down',k)),keyUp=lambda k:calls.append(('up',k))))
    load_nodes([function('shift_sequence')],e)
    assert direction in e['MOVE_SHIFTED_OPTIONS'] and direction in e['MOVE_SHIFTED_BADGES']
    with pytest.raises(interruption): e['shift_sequence']()
    assert calls==([('down',key),('tap','5'),('up',key)] if key else [('tap','5')])

def test_backwards_timeout(config_env):
    e=config_env;calls=[];clock=[0.]
    def wait(seconds,*a,**kw):
        if seconds==.05:
            if clock[0]>120: raise RuntimeError('end')
            clock[0]=121.
    e.update(settings={'family':'Blood Awakening','move_shifted':'Backwards'},state={'mission_t0':0},
             tv=lambda f,k:0,_raid_templates={},time=SimpleNamespace(time=lambda:clock[0]),
             log=lambda s:None,show=lambda *a:None,set_step=lambda _:None,
             spam_key_for=lambda *a:None,wait=wait,tap=lambda k:calls.append(('tap',k)),mission_timeout=lambda:120,
             pydirectinput=SimpleNamespace(keyDown=lambda k:calls.append(('down',k)),keyUp=lambda k:calls.append(('up',k))))
    load_nodes([function('shift_sequence')],e)
    with pytest.raises(RuntimeError): e['shift_sequence']()
    assert calls==[('down','s'),('tap','5'),('up','s'),('tap','5'),('up','s')]

def test_global_release_includes_literal_s(config_env):
    e=config_env;calls=[]
    e.update(KEY_BACK='b',pydirectinput=SimpleNamespace(keyUp=calls.append))
    load_nodes([function('release_all_keys')],e)
    e['release_all_keys']()
    assert {'a','d','w','s','b'}<=set(calls)
