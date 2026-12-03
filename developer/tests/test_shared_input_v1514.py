"""Offline validation of unified input and delayed second chest detection."""
import ast
from pathlib import Path
from types import SimpleNamespace
import pytest
from thebums_input import positioned_click, InputRejected
import thebums_reconnect as rc

ROOT=Path(__file__).resolve().parents[2]
TREE=ast.parse((ROOT/'main.py').read_text(encoding='utf-8'))
def load(name,env):
    node=next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)
    exec(compile(ast.Module(body=[node],type_ignores=[]),'main.py','exec'),env)
    return env[name]

def test_shared_timing_and_pointer_position(monkeypatch):
    events=[];pos=[0,0]
    def move(x,y):pos[:]=[x,y];events.append(('move',x,y))
    def nudge(x,y):pos[0]+=x;pos[1]+=y;events.append(('nudge',x,y))
    api=SimpleNamespace(moveTo=move,moveRel=nudge,click=lambda **kw:events.append(('click',kw.get('button','left'))))
    sleep=lambda s:events.append(('sleep',s))
    macro=load('_macro_click',dict(pydirectinput=api,wait=lambda s,scan:sleep(s)))
    macro(100,200,'left');expected=list(events);events.clear()
    monkeypatch.setattr(rc.time,'sleep',sleep)
    assert rc.click_navigation_fast(rc.Match('start',100,200,.99,20,20),to_screen=lambda x,y:(x,y),input_api=api,guard=lambda:None,pointer_safe=lambda x,y:pos==[x,y])
    assert events==expected==[('move',100,200),('sleep',.08),('nudge',1,0),('sleep',.05),('click','left')]

@pytest.mark.parametrize('phase',[1,2])
def test_focus_change_during_either_settle_stops_click(phase):
    events=[];count=[0]
    def sleep(s):count[0]+=1
    api=SimpleNamespace(moveTo=lambda *a:None,moveRel=lambda *a:None,click=lambda:events.append('click'))
    with pytest.raises(InputRejected):positioned_click(api,100,200,sleep=sleep,pointer_safe=lambda *a:count[0]<phase)
    assert events==[]

def test_uncertain_dispatch_marked_and_not_replayed():
    events=[]
    api=SimpleNamespace(moveTo=lambda *a:None,moveRel=lambda *a:None,click=lambda:events.append('click') or False)
    with pytest.raises(InputRejected) as e:positioned_click(api,100,200,sleep=lambda _:None)
    assert e.value.dispatched and events==['click']

@pytest.mark.parametrize('old_visible,expected',[ (True,[4.]),(False,[4.,36.]) ])
def test_navigation_wait_early_retry_only_if_old_menu_confirmed(old_visible,expected):
    match=rc.Match('codes',100,200,.99,20,20);waits=[]
    matcher=SimpleNamespace(find=lambda f,k:match if k=='codes' and old_visible else None)
    flow=rc.ImageReconnectFlow(matcher,lambda:None,lambda _:None,lambda:None,lambda _:False,lambda *a:None,lambda _:None,lambda _:False)
    flow._sleep=lambda _:None
    flow._wait_for=lambda key,timeout,**kw:waits.append(timeout)
    assert not flow._verify_navigation_transition('codes','generate',40)
    assert waits==expected

@pytest.mark.parametrize('target',['generate','start','create','ps_input'])
def test_expensive_transitions_keep_full_wait(target):
    waits=[]
    flow=rc.ImageReconnectFlow(None,lambda:pytest.fail('unexpected scan'),lambda _:None,lambda:None,lambda _:False,lambda *a:None,lambda _:None,lambda _:False)
    flow._wait_for=lambda key,timeout,**kw:waits.append(timeout)
    assert not flow._verify_navigation_transition(target,'next',40)
    assert waits==[40]

@pytest.mark.parametrize('delay,paid_accept,expected',[ (5,True,1),(35,True,0),(5,False,1) ])
def test_second_chest_can_appear_late_and_is_dispatched_at_most_once(delay,paid_accept,expected):
    clock=[0.];events=[];opened=set();logs=[]
    def sleep(s):clock[0]+=s
    def button(frame,side):
        if side in opened:return None
        if side=='right' and clock[0]<delay:return None
        return (100 if side=='left' else 200,200,.99,30,20)
    def click(locate,hit,deadline):
        side='left' if hit[0]==100 else 'right';events.append(side)
        if side=='left' or paid_accept:opened.add(side)
        return True # dispatched, not proof of acceptance
    env=dict(state={},release_all_keys=lambda:None,chest_focus_game=lambda:True,
        tv=lambda f,k:{'open_free_chest':True,'open_chest2':True,'finish_wait':6}[k],raid_phase=lambda *a:None,
        time=SimpleNamespace(monotonic=lambda:clock[0],sleep=sleep),CHEST_OPEN_TIMEOUT=30.,CHEST_MAX_ATTEMPTS=5,CHEST_RETRY_INTERVAL=2.5,
        chest_poll=lambda:None,grab_screen=lambda:None,female_finish_button=lambda f:True,female_open_button=button,
        chest_verified_click=click,log=logs.append,capture_error_snapshot=lambda _:None,chest_finish_and_retry=lambda _:events.append('finish'))
    load('female_chests',env)()
    assert events.count('left')==1 and events.count('right')==expected and events[-1]=='finish'
    assert not env['state']['raid_chest_active']
    if expected and not paid_accept:assert any('unconfirmed after input' in x for x in logs)
