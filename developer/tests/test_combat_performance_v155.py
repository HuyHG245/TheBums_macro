"""Deterministic runtime safety and priority regression; no desktop input."""
import ast
from pathlib import Path
from types import SimpleNamespace
import threading
import numpy as np
import pytest
import thebums_universal_reconnect as universal
from thebums_skill_scheduler import BloodSkillScheduler

ROOT=Path(__file__).resolve().parents[2]

def locked():
    s=BloodSkillScheduler({'3':.75,'5':0.},0.,female_strict=True,
        female_visual_three=True,female_heat_lock=40.,female_fast_visual=True,
        female_heat_priority=True,action_gap=.04,female_repeat_ack_frames=2,
        female_ack_ready_gap=3.,female_ack_window=6.)
    assert s.observe(0.,hud=True,heatwave=True,skill3=True,seismic=True)=='4'
    s.sent('4',0.)
    assert s.observe(.1,hud=True,heatwave=False,skill3=True,seismic=True)=='3'
    s.sent('3',.1)
    return s

def observe(s,t,three=None,five=True,hud=True,stamp=None,heat=False):
    return s.observe(t,hud=hud,heatwave=heat,skill3=three,seismic=five,observed_at=t if stamp is None else stamp)

def test_skip_unknown_then_three_before_five():
    s=locked();s.mark_cutscene();assert observe(s,.3,hud=False) is None
    assert observe(s,1.0) is None
    assert observe(s,1.1,True)=='3'
    assert observe(s,1.2) is None # failed input must not release the barrier
    assert observe(s,1.3,True)=='3';s.sent('3',1.3)
    assert observe(s,1.4,None)=='5'
    assert s.female_heat_unlock_at==pytest.approx(40.1)

def test_skip_respects_existing_anti_spam():
    s=locked();s.mark_cutscene()
    assert observe(s,.2,True) is None
    assert observe(s,.86,True)=='3'

def test_skip_requires_distinct_fresh_cooldown_frames():
    s=locked();s.mark_cutscene()
    assert observe(s,1.,False) is None
    assert observe(s,1.05,False,stamp=1.) is None
    assert observe(s,1.2,False)=='5'

@pytest.mark.parametrize('interrupt',[None,'nohud','stale','newcutscene','gap'])
def test_skip_cooldown_evidence_reset(interrupt):
    s=locked();s.mark_cutscene();assert observe(s,1.,False) is None
    if interrupt=='nohud':observe(s,1.1,hud=False)
    elif interrupt=='stale':observe(s,2.,False,stamp=1.)
    elif interrupt=='newcutscene':s.mark_cutscene()
    elif interrupt=='gap':pass
    else:observe(s,1.1,None)
    t=3.1 if interrupt in ('gap','stale') else 1.3
    assert observe(s,t,False) is None
    assert observe(s,t+.1,False)=='5'

def test_heatwave_priority_preserved_after_skip():
    s=locked();s.mark_cutscene()
    assert observe(s,40.2,True,heat=True)=='4'
    assert s.post_cutscene_pending

def test_other_raid_does_not_enable_barrier():
    s=BloodSkillScheduler({'1':1.,'3':1.,'5':1.},0.);s.mark_cutscene()
    assert not s.post_cutscene_pending

def test_cache_only_same_immutable_capture(monkeypatch):
    calls=[]
    monkeypatch.setattr(universal,'title_anchor',lambda frame:calls.append(id(frame)) or None)
    monkeypatch.setattr(universal,'_modal_cache',{})
    a=np.zeros((5,5,3),np.uint8);a.setflags(write=False)
    assert not universal.modal_present(a);assert not universal.modal_present(a)
    assert len(calls)==1
    b=a.copy();assert not universal.modal_present(b);assert not universal.modal_present(b)
    assert len(calls)==3
    b.setflags(write=False);assert not universal.modal_present(b);assert not universal.modal_present(b)
    assert len(calls)==4

def test_positive_cache_and_bound(monkeypatch):
    calls=[];monkeypatch.setattr(universal,'title_anchor',lambda f:calls.append(1) or object())
    monkeypatch.setattr(universal,'_modal_cache',{})
    frames=[np.zeros((4,4,3),np.uint8) for _ in range(12)]
    for frame in frames:
        frame.setflags(write=False);assert universal.modal_present(frame);assert universal.modal_present(frame)
    assert len(calls)==12 and len(universal._modal_cache)<=8

def runtime():
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    names={'fresh_negative_disconnect','publish_reconnect_observation','rearm_image_reconnect','tick'}
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    clock=[10.];frame=object();direct=object();scans=[]
    state={'mission_t0':1.,'quit':False,'paused':False,'rc_next':0.}
    env=dict(state=state,settings={'reconnect':{'method':'image'}},
        _rc_watch_lock=threading.Lock(),_rc_watch_hit=0.,_retry_watch_thread=SimpleNamespace(is_alive=lambda:True),
        time=SimpleNamespace(monotonic=lambda:clock[0],time=lambda:clock[0]),
        _latest_shared_scan=lambda **kw:(frame,{},1.),RECONNECT_CHECK_INTERVAL=1.,
        _disconnect_template={'normal':object()},check_macro_health=lambda:None,reconnect_watchdog_hit=lambda:False,
        cached_retry_hit=lambda:None,passive_scan_screen=lambda:direct,
        image_rc=SimpleNamespace(find_leave_disconnect=lambda f:None,find_scaled_reconnect=lambda *a:None),
        find_quality_template=lambda *a:None,RECONNECT_THRESHOLD=.9,
        universal_rc=SimpleNamespace(modal_present=lambda f:scans.append(f) or False),extra_failsafe_check=lambda:None)
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'main.py','exec'),env)
    env['publish_reconnect_observation'](None,9.9,negative_frame=frame)
    return env,clock,frame,scans

def test_tick_reuses_completed_background_negative():
    e,_,_,scans=runtime();assert e['fresh_negative_disconnect']()
    e['tick'](False);assert scans==[]

@pytest.mark.parametrize('case',['stale','future','dead','geometry','new_frame','positive','rearm','terminal','no_mission','paused','rescue','method'])
def test_negative_handoff_falls_back(case):
    e,c,f,scans=runtime();s=e['state']
    if case=='stale':c[0]=11.
    if case=='future':c[0]=9.8
    if case=='dead':e['_retry_watch_thread']=None
    if case=='geometry':e['_latest_shared_scan']=lambda **kw:None
    if case=='new_frame':e['_latest_shared_scan']=lambda **kw:(object(),{},1.)
    if case=='positive':e['publish_reconnect_observation']('universal',10.)
    if case=='rearm':e['rearm_image_reconnect']()
    if case=='terminal':s['raid_terminal_wait']=True
    if case=='no_mission':s['mission_t0']=None
    if case=='paused':s['paused']=True
    if case=='rescue':s['rescuing']=True
    if case=='method':e['settings']['reconnect']['method']='coordinate'
    assert not e['fresh_negative_disconnect']()
    if case not in ('paused','method'):
        s['rc_next']=0.;e['tick'](False);assert len(scans)==1

def test_late_observer_cannot_rearm_old_frame():
    e,c,f,_=runtime();e['rearm_image_reconnect']();e['publish_reconnect_observation'](None,9.9,negative_frame=f)
    assert not e['fresh_negative_disconnect']()
