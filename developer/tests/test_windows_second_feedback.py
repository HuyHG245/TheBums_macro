import ast
from pathlib import Path
from types import SimpleNamespace
import pytest
import cv2
from thebums_reconnect import ImageReconnectFlow, Match, ReconnectError, NewDisconnect
from thebums_modifier_scroll import ScrollRestore
from grid114.reward_preview import RewardReader, RewardObserver
from grid114.serum_quantity import verified_serum_hit

ROOT=Path(__file__).resolve().parents[2]
FIXTURES=Path(__file__).parent/'fixtures/windows_feedback'
TREE=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))

def function(name):
    return next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)

def execute(name,env):
    exec(compile(ast.Module(body=[function(name)],type_ignores=[]),'main.py','exec'),env)
    return env[name]

@pytest.mark.parametrize('free,paid,expected',[(True,False,['left']),(False,False,[]),(False,True,['right']),(True,True,['left','right'])])
def test_female_chest_selection(free,paid,expected):
    # Execute the actual native chest routine, with the clock ending each
    # chest's observation window immediately; no desktop input.
    seen=[]; t=iter(range(0,10000,100))
    env=dict(state={},release_all_keys=lambda:None,chest_focus_game=lambda:None,
        tv=lambda f,k: {'open_free_chest':free,'open_chest2':paid}[k],
        raid_phase=lambda i,title,name:seen.append('left' if name=='Free chest' else 'right'),
        time=SimpleNamespace(monotonic=lambda:next(t)),CHEST_OPEN_TIMEOUT=1,
        CHEST_MAX_ATTEMPTS=5,log=lambda _:None,capture_error_snapshot=lambda _:None,
        chest_finish_and_retry=lambda _:seen.append('finish'),female_finish_button=lambda _:None)
    execute('female_chests',env)()
    assert seen==expected+['finish'] and not env['state']['raid_chest_active']

@pytest.mark.parametrize('free,paid,expected',[(False,False,[]),(False,True,['chest2']),(True,False,['chest1']),(True,True,['chest1','chest2'])])
def test_attack_chest_selection(free,paid,expected):
    seen=[]; t=iter(range(0,10000,100))
    env=dict(state={},settings={'family':'Attack Titan Raid'},release_all_keys=lambda:None,chest_focus_game=lambda:None,
        tv=lambda f,k: {'open_free_chest':free,'open_chest2':paid,'chest1':'chest1','chest2':'chest2','finish_wait':1,'chest_click_time':1,'chest_click_interval':1}[k],
        raid_phase=lambda *a:None, chest_wait_panel=lambda *a:True, log=lambda _:None,
        time=SimpleNamespace(monotonic=lambda:next(t)),chest_coordinate_burst=lambda spot,*a,**kw:seen.append(spot),
        chest_finish_and_retry=lambda _:seen.append('finish'))
    execute('attack_titan_chests',env)()
    assert seen==expected+['finish'] and not env['state']['raid_chest_active']

def test_blood_default_template_has_no_strafe_and_straight_key_released():
    source=ast.unparse(function('run_mission'))
    assert 'dash complete; going directly to Skill 5 Shift' in source
    assert 'strafe_left_time' not in source
    assert '"Straight"' in (ROOT/'main.py').read_text()
    shift=ast.unparse(function('shift_sequence'))
    assert "'Straight': 'w'" in shift and 'pydirectinput.keyUp(hold_key)' in shift
    assert "'w'" in ast.unparse(function('release_all_keys'))

@pytest.mark.parametrize('missed', [False,True])
def test_reconnect_retries_rejected_click(missed):
    target=Match('target',100,100,.99,40,40); next_hit=Match('next',150,100,.99,40,40)
    clicks=[]; progress=[]
    matcher=SimpleNamespace(find=lambda f,k:target if k=='target' else next_hit)
    def click(h):
        clicks.append(h)
        if len(clicks)==1 and missed:raise ReconnectError('input rejected')
    flow=ImageReconnectFlow(matcher,lambda:'frame',click,lambda:None,lambda _:False,lambda *v:progress.append(v),lambda _:None,lambda _:False)
    flow._sleep=lambda _:None
    flow._wait_for=lambda key,**kw:target if key=='target' else next_hit
    assert flow._step(1,2,'Step','target','next')
    assert len(clicks)==(2 if missed else 1)
    assert progress[-1][3]=='Confirmed'

def test_modifier_retries_unconfirmed_click_without_toggling_again():
    t=[0.]; calls=[]; page=['open']
    class V:
        mode='female'
        def control(self,f,k):
            return Match(k,100,100,.99,20,20) if k==page[0] else None
    def click(h):
        calls.append(h.name)
        if len(calls)==2:page[0]='scroll'
    def sleep(s):t[0]+=s
    r=ScrollRestore(V(),[],lambda:None,click,lambda *a:None,lambda:None,lambda _:False,sleep=sleep,clock=lambda:t[0])
    r.transition('open','scroll');r.transition('open','scroll')
    assert calls==['open','open']

def test_serum_guard_not_limited_to_female_raid():
    source=ast.unparse(function('scan_end_screen'))
    assert "if 'female_serum' in loot_tpls:" in source
    assert "loot_tpls['female_serum'] = []" in source

def test_all_detail_icons_decode():
    for k in ('body','defence','offence','support','attack_serum','armor_serum','female_serum','beast_serum','colossal_serum'):
        assert cv2.imread(str(ROOT/'image'/('loot_'+k+'.png'))) is not None


def test_reconnect_uses_legacy_navigation_click_but_keeps_exceptional_delays():
    source=(ROOT/'main.py').read_text(encoding='utf8')
    assert 'RECONNECT_MOVE_SETTLE_DELAY = 0.5' in source
    route=ast.unparse(function('image_reconnect_rejoin'))
    assert 'click_middle(px, py)' in route
    # v1.5.12 uses verified fast dispatch for stalled Leave; keep the non-foreground START exception.
    assert route.count('settle=RECONNECT_MOVE_SETTLE_DELAY') == 1
    calls=[]
    input_api=SimpleNamespace(moveTo=lambda x,y:calls.append(('move',x,y)),
        moveRel=lambda x,y:calls.append(('nudge',x,y)),click=lambda:calls.append(('click',)))
    execute('click_middle',dict(pydirectinput=input_api,time=SimpleNamespace(sleep=lambda s:calls.append(('sleep',s)))))(100,200)
    assert calls==[('move',100,200),('sleep',.08),('nudge',1,0),('sleep',.05),('click',)]


def test_mission84_terminal_sample_reads_gold_and_epic_perk():
    frame=cv2.imread(str(FIXTURES/'mission84.png'))
    assert frame is not None
    values=RewardReader().read(frame)
    assert values['gold'][0]==1058860 and values['epic_perk'][0]==3


def test_terminal_single_pass_gold_is_preserved_when_dimmed_reprocess_abstains():
    frame=cv2.imread(str(FIXTURES/'mission84.png'))
    assert frame is not None
    o=RewardObserver(lambda _:None,lambda:RewardReader())
    try:
        assert o.request_finish(1,terminal_frame=frame)
        assert o.snapshot(1)==({'gold':1058860,'epic_perk':3},{'gold':1058860,'epic_perk':3},1)
    finally:o.close();o.thread.join(5)
    assert o.diagnostics['terminal_single_pass_values']==1
