import threading
import time
import numpy as np
import pytest
from grid114.session_rates import reward_sessions, format_session_rewards
from grid114.reward_preview import RewardObserver
from thebums_features import SessionHistory


def event(kind, session='s', **kw):
    return dict(kind=kind,session=session,family='Female Raid',**kw)


def session_events():
    return [event('session_started',time='2026-11-30T10:00:00+00:00'),
            event('session_finished',time='2026-11-30T12:00:00+00:00')]


def test_rates_coverage_and_unknown():
    r=reward_sessions(session_events()+[event('reward_estimate',mission=1,gold=800000,epic_perk=2),event('reward_estimate',mission=2,gold=400000),event('reward_estimate',mission=3)])['s']
    assert r['totals']=={'gold':1200000,'epic_perk':2}
    assert r['rates']=={'gold':600000,'epic_perk':1}
    assert r['coverage']=={'gold':2,'epic_perk':1}
    assert r['reviewed']==3 and 'Gem: ?' in format_session_rewards(r)


def test_dedup_conflict_and_invalid():
    a=event('reward_estimate',mission=1,gold=5)
    r=reward_sessions(session_events()+[a,a,event('reward_estimate',mission=2,gold=8),event('reward_estimate',mission=2,gold=9),event('reward_estimate',mission=3,gold=True,gem=-1,other=9),event('reward_estimate',mission=True,gold=10)])['s']
    assert r['totals']=={'gold':5} and r['reviewed']==3 and r['conflicts']==1

@pytest.mark.parametrize('times', [[],[event('session_started',time='2026-11-30T10:00:00+00:00')], [event('session_started',time='2026-11-30T10:00:00'),event('session_finished',time='2026-11-30T12:00:00+00:00')],[event('session_started',time='2026-11-30T12:00:00+00:00'),event('session_finished',time='2026-11-30T10:00:00+00:00')]])
def test_no_rate_without_valid_duration(times):
    r=reward_sessions(times+[event('reward_estimate',mission=1,gold=8)])['s']
    assert not r['rates'] and r['totals']=={'gold':8}


def test_journal_late_result_explicit_session(tmp_path):
    j=SessionHistory(tmp_path); old=j.begin('Female Raid');j.end('user_stopped');new=j.begin('Female Raid')
    j.record_reward_estimate(old,'Female Raid',1,{'gold':12,'webhook':'secret','gem':False})
    events=j.events();assert events[-1]['session']==old and old!=new
    assert 'webhook' not in events[-1] and 'gem' not in events[-1]
    assert reward_sessions(events)[old]['totals']=={'gold':12}
    assert not reward_sessions(events)[new]['totals']


class FakeReader:
    def read(self, frame):
        assert not frame.flags.writeable
        return {'gold':(100,str(frame[0,0,0]))}


def test_observer_no_discord_dedup_immutable():
    done=[]; o=RewardObserver(lambda _:None,FakeReader,on_finish=lambda m,v:done.append((m,v)))
    try:
        for t in range(3):
            frame=np.full((3,3,3),t,dtype=np.uint8)
            o.submit(frame,1,10+t*.3);frame.fill(99)
        assert o.request_finish(1);assert o.request_finish(1)
        assert o.snapshot(1)==({'gold':100},{'gold':100},1)
        assert done==[(1,{'gold':100})]
        o.submit(np.zeros((3,3,3),dtype=np.uint8),1,12)
        assert o.request_finish(2)
        assert o.snapshot(2)==({},{'gold':100},1)
        assert done[-1]==(2,{})
    finally:o.close();o.thread.join(2)


def test_close_drains_queued_finish():
    gate=threading.Event();done=[]
    class Reader(FakeReader):
        def read(self,frame):
            assert gate.wait(2)
            return super().read(frame)
    o=RewardObserver(lambda _:None,Reader,on_finish=lambda m,v:done.append((m,v)))
    try:
        for t in range(3):o.submit(np.full((3,3,3),t,dtype=np.uint8),1,10+t*.3)
        assert o.request_finish(1);o.close();gate.set()
        assert o.snapshot(1)[0]=={'gold':100}
        assert done==[(1,{'gold':100})]
    finally:gate.set();o.close();o.thread.join(2)


def test_observer_full_queue_rejects_without_wait():
    gate=threading.Event(); entered=threading.Event()
    class Reader(FakeReader):
        def read(self,frame):
            entered.set();gate.wait(2);return super().read(frame)
    o=RewardObserver(lambda _:None,Reader)
    try:
        o.submit(np.zeros((3,3,3),dtype=np.uint8),1,10);assert entered.wait(1)
        for t in range(5):o.submit(np.zeros((3,3,3),dtype=np.uint8),1,11+t)
        assert o.request_finish(1)
        for m in range(2, o.FINISH_CAPACITY+1):assert o.request_finish(m)
        assert not o.request_finish(o.FINISH_CAPACITY+1)
        assert o.FINISH_CAPACITY+1 not in o.requested
        assert o.pending_frames==o.FRAME_CAPACITY
        assert o.pending_finishes==o.FINISH_CAPACITY
    finally:gate.set();o.close();o.thread.join(2)


def test_shadow_ocr_skips_second_decode_when_first_rejected(monkeypatch):
    from developer import reward_shadow_review as shadow
    calls=[]
    def reject(crop,bank):
        calls.append(1);return None,[]
    monkeypatch.setattr(shadow,'review',reject)
    assert shadow.read_quantity(np.zeros((60,60,3),dtype=np.uint8),'gold',{}) is None
    assert len(calls)==1


def test_shadow_ocr_still_requires_agreement(monkeypatch):
    from developer import reward_shadow_review as shadow
    seq=iter([(123,[]),(124,[])])
    monkeypatch.setattr(shadow,'review',lambda *args:next(seq))
    assert shadow.read_quantity(np.zeros((60,60,3),dtype=np.uint8),'gold',{}) is None
