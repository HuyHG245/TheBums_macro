import ast
from pathlib import Path
import cv2
import numpy as np
import pytest
from scan_stage_timings import ScanStageTimings
from raid_vision import ColossalHUD

ROOT = Path(__file__).resolve().parents[2]


def test_stage_diagnostics_preserve_args_return_and_exception():
    now = [0.]
    meter = ScanStageTimings(clock=lambda: now[0])
    def action(a, *, b):
        now[0] += .125
        return a+b
    assert meter.call('capture', action, 1, b=2) == 3
    assert meter.call('capture', action, 3, b=4) == 7
    def fail():
        now[0] += .25
        raise RuntimeError('stop')
    with pytest.raises(RuntimeError):meter.call('tick', fail)
    assert meter.report(reset=True) == 'capture: n=2 mean=125.0ms max=125.0ms; tick: n=1 mean=250.0ms max=250.0ms'
    assert meter.report() == 'no samples'
    meter.call('capture',action,1,b=2)
    now[0]+=31
    meter.expire_if_old()
    assert not meter.stats


def test_disabled_diagnostics_do_not_read_clock():
    def fail():raise AssertionError('clock called')
    meter=ScanStageTimings(enabled=False,clock=fail)
    assert meter.call('test',lambda x:x+1,1)==2
    meter.expire_if_old()
    assert not meter.stats


def test_cached_coarse_templates_identical_and_bounded():
    templates={k:{'normal':cv2.imread(str(ROOT/'image'/file))} for k,file in (
        ('form2','colossal_form2.png'),('form3','colossal_form3.png'),
        ('heat_ready','colossal_heat_ready.png'),('seismic_local','colossal_seismic_ready.png'))}
    r=ColossalHUD(templates)
    for k in ('form2','form3'):
        for scale in r.scales:
            a=r.coarse_template(k,scale)
            b=cv2.resize(r.template(k,scale),None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
            assert np.array_equal(a,b) and a is r.coarse_template(k,scale)
    assert len(r.coarse_scaled)==2*len(r.scales)


def test_low_quality_seals_before_discord_notification():
    # Check the actual source branch without importing Windows input hooks.
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    branches=[]
    for n in ast.walk(tree):
        if isinstance(n,ast.If) and isinstance(n.test,ast.Name) and n.test.id=='low':
            calls=[v.value.func.id for v in n.body if isinstance(v,ast.Expr) and isinstance(v.value,ast.Call) and isinstance(v.value.func,ast.Name)]
            if 'notify_mission_async' in calls:branches.append(calls)
    assert len(branches)==1
    assert branches[0].index('finish_reward_capture')<branches[0].index('notify_mission_async')


def test_shift_does_not_rescan_acoustic_on_same_capture():
    # Execute only the native Shift function, never import platform input hooks.
    import time
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='blood_shift_until_confirmed')
    frames=iter((object(),object(),object())); seen=[]; presses=[]
    class Detector:
        calls=0
        def observe(self,frame):
            self.calls+=1
            return (self.calls>=2,None,None)
    def acoustic(frame):
        seen.append(frame)
        return False
    env=dict(time=time,settings={'family':'Female Raid'},tv=lambda *args:.2,
             log=lambda *args:None,tick=lambda **kwargs:None,grab_screen=lambda:next(frames),
             attack_titan_skip_visible=lambda *args,**kwargs:False,
             attack_titan_start_icon_visible=acoustic,check_colossal_chest=lambda *args,**kwargs:None,
             tap=presses.append,KEY_ABILITY_LAST='5')
    exec(compile(ast.Module(body=[node],type_ignores=[]),'main.py','exec'),env)
    env['blood_shift_until_confirmed'](Detector())
    assert len(seen)==3 and len(set(seen))==3 and not presses


def test_two_windows_raids_keep_journal_and_discord_totals(tmp_path):
    from grid114.reward_preview import RewardReader,RewardObserver
    from thebums_features import SessionHistory
    from grid114.session_rates import reward_sessions
    j=SessionHistory(tmp_path);session=j.begin('Female Raid')
    o=RewardObserver(lambda _:None,lambda:RewardReader(family='Female Raid'),
                     on_finish=lambda m,v:j.record_reward_estimate(session,'Female Raid',m,v))
    try:
        for i in (1,2):
            frame=cv2.imread(str(ROOT/'developer/tests/fixtures/windows_feedback'/f'raid{362+i}.png'))
            assert frame is not None
            assert o.request_finish(i,terminal_frame=frame)
            current,totals,coverage=o.snapshot(i)
            assert current['gold']==811250 and 'female_serum' not in current
            assert totals['gold']==811250*i and coverage==i
        assert reward_sessions(j.events())[session]['totals']=={'gold':1622500,'epic_perk':1,'legendary_perk':1}
    finally:o.close();o.thread.join(5)


def test_notification_uses_verified_image_without_new_capture():
    import threading
    from types import SimpleNamespace
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='notify_mission_async')
    sent=[]
    class Thread:
        def __init__(self,target,daemon):self.target=target
        def start(self):self.target()
    env=dict(webhook_url=lambda:'enabled',settings={'webhook':{'notify_mission':True},'family':'Female Raid'},
             mission_embed=lambda *args:{'fields':[]},_grid_review=None,state={'grid_mission':1},cv2=cv2,raid_counting=lambda:True,
             post_webhook=lambda *args,**kw:(sent.append(kw) or (True,'')),
             threading=SimpleNamespace(Thread=Thread),log=lambda _:None)
    exec(compile(ast.Module(body=[node],type_ignores=[]),'main.py','exec'),env)
    frame=np.full((50,80,3),127,np.uint8)
    env['notify_mission_async'](None,{},1,shot=frame)
    assert np.array_equal(cv2.imdecode(np.frombuffer(sent[0]['png'],np.uint8),cv2.IMREAD_COLOR),frame)
    env['state']['grid_mission']=2  # a new raid may send a new report
    env['notify_mission_async'](None,{},1)
    assert sent[1]['png'] is None


def test_all_verified_retry_notifications_use_fresh_capture():
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='notify_mission_async']
    assert len(calls)==5
    verified=[n for n in calls if any(k.arg=='shot' and isinstance(k.value,ast.Name) and k.value.id=='fresh' for k in n.keywords)]
    assert len(verified)==4  # normal, fast, low, recording-owned; cancelled Retry has no attachment


def test_serum_reference_loads_unicode_path(tmp_path,monkeypatch):
    from grid114.serum_quantity import SerumReader
    ref=ROOT/'image'/'loot_female_serum_result_alt.png'
    target=tmp_path/'Tiếng Việt'/'ảnh.png';target.parent.mkdir();target.write_bytes(ref.read_bytes())
    expected=cv2.imdecode(np.frombuffer(ref.read_bytes(),np.uint8),cv2.IMREAD_COLOR)
    monkeypatch.setattr(cv2,'imread',lambda *a,**k:None)
    assert np.array_equal(SerumReader({},path=target).reference,expected)
    target.write_bytes(b'')
    assert SerumReader({},path=target).reference is None
