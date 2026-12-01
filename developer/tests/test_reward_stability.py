"""Queue pressure, coverage and retained journal boundaries; no gameplay input."""
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from grid114.reward_preview import RewardObserver
from grid114.session_rates import reward_sessions, live_reward_view, format_session_rewards
from grid114.profile_analytics import comparisons, session_profile
from thebums_features import SessionHistory


def test_reserved_finish_capacity_order_and_drain():
    gate=threading.Event(); entered=threading.Event(); done=[]
    class Reader:
        def read(self, frame):
            entered.set(); assert gate.wait(5)
            return {'gold': (100, str(frame[0,0,0]))}
    o=RewardObserver(lambda _:None, Reader, on_finish=lambda m,v:done.append((m,v)))
    try:
        for i in range(6):
            o.submit(np.full((4,4,3),i,np.uint8),1,10+i*.3)
            if i==0: assert entered.wait(1)
        o.submit(np.zeros((4,4,3),np.uint8),1,12)
        assert o.request_finish(1)
        for i in range(2,9):assert o.request_finish(i)
        assert o.request_finish(1) # duplicate is harmless even at capacity
        assert not o.request_finish(9)
        assert o.queue.qsize()==13
        o.close();gate.set();o.thread.join(4)
        assert not o.thread.is_alive()
        assert done==[(1,{'gold':100})]+[(i,{}) for i in range(2,9)]
        assert o.pending_frames==o.pending_finishes==0
        d=o.diagnostics
        assert d['peak_pending_frames']==5 and d['peak_pending_finishes']==8
        assert d['queue_rejected']==d['finish_rejected']==1
        assert d['max_queue_ms']>=d['mean_queue_ms']>=0
    finally:gate.set();o.close();o.thread.join(5)


def test_stale_mission_and_invalid_image_rejected():
    class Reader:
        def read(self,frame):return {'gold':(100,str(frame[0,0,0]))}
    o=RewardObserver(lambda _:None,Reader)
    try:
        o.submit(np.zeros((4,4,4),np.uint8),2,9)
        o.submit(np.zeros((4,4,3),np.float32),2,9.5)
        for i in range(3):o.submit(np.full((4,4,3),i,np.uint8),2,10+i*.3)
        o.submit(np.zeros((4,4,3),np.uint8),1,12)
        assert o.request_finish(1) and o.request_finish(2)
        assert o.snapshot(1)[0]=={} and o.snapshot(2)[0]=={'gold':100}
    finally:o.close();o.thread.join(4)
    assert o.diagnostics['invalid_frame']==2 and o.diagnostics['stale_mission']==1


def ev(kind, **kw):
    return dict(kind=kind,session='s',family='Female Raid',**kw)


def test_coverage_counts_outcomes_separately():
    events=[ev('session_started',time='2026-11-30T10:00:00+00:00'),
            ev('mission_completed'),ev('mission_failed'),ev('mission_completed'),
            ev('reward_estimate',mission=1,gold=100),ev('reward_estimate',mission=2),
            ev('session_finished',time='2026-11-30T11:00:00+00:00')]
    row=reward_sessions(events)['s']
    assert row['outcomes']==3 and row['reviewed']==2 and row['coverage']=={'gold':1}
    assert row['totals']=={'gold':100} and row['rates']=={'gold':100}
    assert 'Recorded outcomes: 3' in format_session_rewards(row)
    assert 'Observer reviewed: 2' in format_session_rewards(row)
    assert 'Gem: ?' in format_session_rewards(row)


def test_no_observer_results_still_reports_outcomes():
    row=reward_sessions([ev('mission_failed'),ev('mission_completed')])['s']
    assert row['outcomes']==2 and row['reviewed']==0 and not row['totals']
    assert 'Recorded outcomes: 2' in format_session_rewards(row)


def test_conflicting_times_do_not_publish_hourly_rates():
    start=ev('session_started',time='2026-11-30T10:00:00+00:00')
    end=ev('session_finished',time='2026-11-30T12:00:00+00:00')
    value=ev('reward_estimate',mission=1,gold=100)
    assert reward_sessions([start,start,value,end,end])['s']['rates']=={'gold':50}
    for events in ([start,dict(start,time='2026-11-30T11:00:00+00:00'),value,end],
                   [start,value,end,dict(end,time='2026-11-30T13:00:00+00:00')],
                   [start,dict(start,time='2026-11-30T11:00:00+00:00'),value]):
        r=reward_sessions(events)['s'];assert r['time_conflict'] and not r['rates'] and r['totals']=={'gold':100}
        assert live_reward_view(r,active=True,now=datetime(2026,11,30,14,tzinfo=timezone.utc))==r


def test_profile_coverage_and_conflicting_end():
    p=session_profile({'family':'Female Raid','reward_analytics':True})
    events=[ev('session_started',time='2026-11-30T10:00:00+00:00',**p),ev('mission_completed'),ev('mission_failed'),
            ev('reward_estimate',mission=1,gold=100),ev('session_finished',time='2026-11-30T11:00:00+00:00')]
    r=next(iter(comparisons(events)['presets'].values()))
    assert r['reviewed']==1 and r['outcomes']==2 and r['rates']=={'gold':100}
    assert not comparisons(events+[dict(events[-1],time='2026-11-30T12:00:00+00:00')])['presets']


def test_retained_rotation_and_bounded_read(tmp_path):
    j=SessionHistory(tmp_path);sid=j.begin('Female Raid')
    j.record_reward_estimate(sid,'Female Raid',1,{'gold':100})
    old=j.path.with_suffix('.old.jsonl');j.path.replace(old)
    with old.open('a') as f:f.write('broken JSON\n')
    j.record('mission_completed');j.record_reward_estimate(sid,'Female Raid',2,{'gold':200});j.end('user_stopped')
    before={p:p.read_bytes() for p in (old,j.path)}
    events=j.events();assert len(events)==5
    r=reward_sessions(events)[sid];assert r['totals']=={'gold':300} and r['outcomes']==1
    assert j.events(2)==events[-2:] and j.events(0)==[]
    assert all(p.read_bytes()==b for p,b in before.items())


def test_snapshot_timeout_preserves_previous_totals_and_excludes_future():
    gate=threading.Event();entered=threading.Event()
    class Reader:
        def read(self,frame):
            if frame[0,0,0]>=10:
                entered.set();assert gate.wait(3)
            return {'gold':(100,str(frame[0,0,0]))}
    o=RewardObserver(lambda _:None,Reader)
    try:
        for i in range(3):o.submit(np.full((4,4,3),i,np.uint8),1,10+i*.3)
        assert o.request_finish(1);assert o.snapshot(1)==({'gold':100},{'gold':100},1)
        for i in range(3):o.submit(np.full((4,4,3),10+i,np.uint8),2,20+i*.3)
        assert entered.wait(1);assert o.request_finish(2)
        o.SNAPSHOT_WAIT=.02
        assert o.snapshot(2)==({},{'gold':100},1)
        gate.set();o.close();o.thread.join(4)
        assert o.snapshot(2)==({'gold':100},{'gold':200},2)
        assert o.snapshot(1)==({'gold':100},{'gold':100},1)
    finally:gate.set();o.close();o.thread.join(4)
