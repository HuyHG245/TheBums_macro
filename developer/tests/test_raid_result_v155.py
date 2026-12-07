"""Offline classification and accounting; no live game input."""
import ast
from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
from thebums_raid_result import FILES, RaidResultDetector
from thebums_session_explorer import session_rows, aggregate

ROOT=Path(__file__).resolve().parents[2]
TREE=ast.parse((ROOT/'main.py').read_text())

def load(name, env):
    node=next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)
    exec(compile(ast.Module(body=[node],type_ignores=[]),'main.py','exec'),env)
    return env[name]

@pytest.fixture(scope='module')
def images():
    return {k:cv2.imread(str(ROOT/'image'/v)) for k,v in FILES.items()}

@pytest.fixture(scope='module')
def detector(images):return RaidResultDetector(images)


def title_frame(img, scale=1, dx=0):
    img=cv2.resize(img,None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
    h,w=img.shape[:2];f=np.full((1080,1920,3),50,np.uint8)
    x=960-w//2+dx;f[220:220+h,x:x+w]=img
    return f

@pytest.mark.parametrize('kind',['completed','failed','retreat_failed'])
@pytest.mark.parametrize('scale',[.65,.8,.95,1.,1.15,1.3,1.5])
def test_full_title_and_scale(detector,images,kind,scale):
    assert detector.classify(title_frame(images[kind],scale))[0]==('failed' if kind=='retreat_failed' else kind)

@pytest.mark.parametrize('kind',['completed','failed'])
def test_common_suffix_alone_never_counts_as_win(detector,images,kind):
    im=images[kind].copy();im[:,:round(im.shape[1]*(.28 if kind=='completed' else .42))]=0
    assert detector.classify(title_frame(im)) is None

def test_blank_and_missing_assets(detector,images):
    assert detector.classify(np.zeros((1080,1920,3),np.uint8)) is None
    assert RaidResultDetector({'completed':images['completed']}).classify(title_frame(images['completed'])) is None

def test_legacy_mission_titles_are_not_raid_evidence(detector):
    for k in ('completed','failed'):
        im=cv2.imread(str(ROOT/'image'/f'result_{k}.png'))
        assert detector.classify(title_frame(im)) is None

def test_ambiguous_classification_abstains(detector,images):
    f=title_frame(images['completed']);im=images['failed'];h,w=im.shape[:2]
    f[300:300+h,960-w//2:960-w//2+w]=im
    assert detector.classify(f) is None

def test_real_retreat_screenshot(detector):
    p=Path('/mnt/data/image(2).webp')
    if not p.exists():pytest.skip('private full screenshot not bundled')
    f=cv2.imread(str(p));assert detector.classify(f)[0]=='failed'


def account_env(raid=True):
    events=[];logs=[];counts={'completed':0,'failed':0};loot=[]
    e=dict(raid_counting=lambda:raid,state={'grid_mission':1},counters=lambda:({},counts,{}),log=logs.append,
           push_stats=lambda:None,session_history=lambda:SimpleNamespace(record=lambda k,**kw:events.append((k,kw))),record_loot=lambda d:loot.append(d))
    for n in ('record_result','macro_add_result','record_retry_loot'):load(n,e)
    return e,counts,events,loot


def test_result_accounting_dedup_and_new_run():
    e,c,events,_=account_env();r=e['record_result']
    assert r(('failed',None))[0]=='failed'
    assert r(('completed',None))[0]=='failed'
    assert c=={'completed':0,'failed':1}
    e['state']['grid_mission']=2;r(('completed',None));r(('completed',None))
    e['state']['grid_mission']=3;r(None);r(None)
    assert c=={'completed':1,'failed':1}
    assert [k for k,_ in events]==['mission_failed','mission_completed','mission_unknown']
    assert [kw['mission'] for _,kw in events]==[1,2,3]


def test_script_declaration_cannot_override_raid_result():
    e,c,_,_=account_env();e['macro_add_result']('completed');e['record_result'](('failed',None),counted=True)
    assert c=={'completed':0,'failed':1}


def test_mission_manual_count_preserved():
    e,c,_,_=account_env(False);e['macro_add_result']('completed');e['record_result'](('completed',None),counted=True)
    assert c=={'completed':1,'failed':0}


def test_loot_is_not_blocked_by_retreat_and_deduped():
    e,c,_,loot=account_env();e['record_result'](('failed',None))
    e['record_retry_loot']({'body':1});e['record_retry_loot']({'body':1,'scroll':1})
    assert loot==[{'body':1},{'scroll':1}]
    e['state']['grid_mission']=2;e['record_retry_loot']({'body':1});assert loot[-1]=={'body':1}


def test_unknown_not_a_win_or_loss_in_analytics():
    events=[dict(session='s',family='Attack Titan Raid Blood Awakening',kind=k) for k in ('mission_completed','mission_failed','mission_unknown')]
    rows=session_rows(events);g=aggregate(rows)
    assert g['counts']['unknown']==1 and g['completion_rate']==.5
    e={};load('session_analytics_dataset',e);d=e['session_analytics_dataset'](events)
    assert d['total']['unknown']==1 and d['recorded_results']==2


def scan_env(detector, raid, frames):
    e=dict(raid_counting=lambda:raid, _raid_result_detector=detector,
           _result_templates={'completed':np.ones((5,5),np.uint8)}, settings={},
           LOOT_SAFE_THRESHOLD=.8, LOOT_THRESHOLD=.8, LOOT_FIX_RELAX=.1,
           LOOT_SAFE_SINGLE_THRESHOLD=.9, RESULT_THRESHOLD=.7, relax=lambda x:x,
           active_loot_kinds=lambda:[], LOOT_SCAN_TIME=2.3, LOOT_SCAN_STEP=.25,
           state={}, reward_capture_context=lambda:None, submit_reward_capture=lambda *a:None,
           time=SimpleNamespace(time=iter([0.,1.,3.]).__next__),
           grab_screen=iter(frames).__next__,wait=lambda *a,**kw:None,
           cv2=cv2, gold_mask=lambda f:pytest.fail('Legacy mask must not classify Raid'))
    return load('scan_end_screen',e),e


def test_single_saved_fast_frame_and_normal_frames_share_strict_detector(detector,images):
    failed=title_frame(images['failed']); completed=title_frame(images['completed'])
    scan,_=scan_env(detector,True,[])
    assert scan(want_loot=False,frame=failed)[1][0]=='failed'
    scan,_=scan_env(detector,True,[failed,failed])
    assert scan(want_loot=False)[1][0]=='failed'
    scan,_=scan_env(detector,True,[completed,failed])
    assert scan(want_loot=False)[1]==('unknown',None)


def test_fast_path_does_not_fall_back_to_completed_suffix(detector):
    scan,_=scan_env(detector,True,[])
    assert scan(want_loot=False,frame=title_frame(cv2.imread(str(ROOT/'image/result_completed.png'))))[1] is None


def test_webhook_once_per_raid_and_new_run():
    calls=[];e=dict(raid_counting=lambda:True, state={'grid_mission':1}, webhook_url=lambda:'mock',
         settings={'family':'Attack Titan Raid','webhook':{'notify_mission':True}},
         mission_embed=lambda result,found,seconds:calls.append(result) or {},_grid_review=None,
         threading=SimpleNamespace(Thread=lambda **kw:SimpleNamespace(start=lambda:None)))
    f=load('notify_mission_async',e)
    f(('failed',None),{},1);f(('completed',None),{},1)
    e['state']['grid_mission']=2;f(('completed',None),{},1)
    assert calls==[('failed',None),('completed',None)]


def test_real_retreat_failed_screenshot(detector):
    p=Path('/mnt/data/stats-2.png')
    if not p.exists():pytest.skip('Private screenshot not bundled')
    assert detector.classify(cv2.imread(str(p)))[0]=='failed'


def test_two_losing_titles_are_same_outcome(detector, images):
    f=title_frame(images['failed']); im=images['retreat_failed'];h,w=im.shape[:2]
    f[300:300+h,960-w//2:960-w//2+w]=im
    assert detector.classify(f)[0]=='failed'


@pytest.mark.parametrize('size',[(1536,864),(1920,1080)])
def test_retreat_failed_native_terminal_gate(detector,size):
    p=Path('/mnt/data/stats-2.png')
    if not p.exists():pytest.skip('Private screenshot not bundled')
    f=cv2.resize(cv2.imread(str(p)),size)
    from thebums_raid_result import gold
    e=dict(cv2=cv2,_raid_result_detector=detector,_result_templates={k:gold(cv2.imread(str(ROOT/'image'/f'result_{k}.png'))) for k in ('completed','failed')})
    gate=load('raid_terminal_heading',e)
    assert gate(f)=='failed'
    assert gate(np.zeros_like(f)) is None
