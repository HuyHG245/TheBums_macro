from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
from grid114.reward_preview import RewardReader, RewardObserver
from grid114.serum_quantity import verified_serum_hit
from thebums_features import SessionHistory
from thebums_modifier_scroll import MenuVision, ScrollRestore
from thebums_reconnect import Match, ReconnectError

FIXTURES=Path(__file__).parent/'fixtures/windows_feedback'
ROOT=Path(__file__).resolve().parents[2]

@pytest.fixture(scope='module')
def reader():
    return RewardReader(family='Female Raid')

def image(name):
    a=cv2.imread(str(FIXTURES/(name+'.png')))
    assert a is not None
    return a

@pytest.mark.parametrize('name,quantity',[('raid363',None),('raid364',None),('serum1',1),('serum2',2)])
def test_serum_grid_on_windows_samples(reader,name,quantity):
    frame=image(name)
    assert (verified_serum_hit(frame,reader.serum.reference,reader.panel) is not None)==(quantity is not None)
    assert reader.read(frame).get('female_serum',(None,))[0]==quantity

@pytest.mark.parametrize('name,expected',[('raid363',{'gold':811250,'epic_perk':1,'legendary_perk':1}),('raid364',{'gold':811250})])
def test_verified_terminal_frame_to_observer(reader,name,expected):
    o=RewardObserver(lambda _:None,lambda:reader)
    try:
        frame=image(name)
        assert o.request_finish(1,terminal_frame=frame)
        frame.fill(0) # caller cannot mutate queued evidence
        assert o.request_finish(1)
        assert o.snapshot(1)==(expected,expected,1)
    finally:o.close();o.thread.join(5)
    assert o.diagnostics['terminal_frames_reviewed']==1


def test_terminal_fallback_rejects_preprocessing_conflict():
    class Reader:
        def read(self,f):return {'gold':(100 if f[0,0,0]==100 else 200,'crop')}
    o=RewardObserver(lambda _:None,Reader)
    try:
        for i in range(3):o.submit(np.full((4,4,3),100,np.uint8),1,10+i*.3, trusted_capture=True)
        assert o.request_finish(1,terminal_frame=np.full((4,4,3),100,np.uint8))
        assert o.snapshot(1)[0]=={}
    finally:o.close();o.thread.join(5)
    assert o.diagnostics['terminal_conflicts']==1


def test_terminal_fallback_rejects_prior_conflict():
    class Reader:
        def read(self,f):return {'gold':(200 if f[0,0,0]==20 else 100,'crop')}
    o=RewardObserver(lambda _:None,Reader)
    try:
        o.submit(np.full((4,4,3),20,np.uint8),1,10)
        assert o.request_finish(1,terminal_frame=np.full((4,4,3),100,np.uint8))
        assert o.snapshot(1)[0]=={}
    finally:o.close();o.thread.join(5)


def test_reset_view_preserves_journal_and_excludes_late_old_result(tmp_path):
    j=SessionHistory(tmp_path);old=j.begin('Female Raid');j.record('mission_completed');j.end('done')
    original=j.path.read_bytes();j.reset_analytics_view()
    assert j.path.read_bytes()==original and j.analytics_events()==[]
    reopened=SessionHistory(tmp_path);new=reopened.begin('Female Raid')
    reopened.record_reward_estimate(old,'Female Raid',1,{'gold':1})
    reopened.record_reward_estimate(new,'Female Raid',1,{'gold':2})
    assert {e['session'] for e in reopened.analytics_events()}=={new}
    assert {e['session'] for e in reopened.events()}=={old,new}


def test_actual_modifier_menu_can_scroll_and_verify_checked_rows():
    v=MenuVision(ROOT/'image/modifiers_video','female');frame=image('modifier')
    states=v.states(frame)
    assert states['injury_prone'][0] and states['chronic_injuries'][0]
    assert 'fog' not in states and v.control(frame,'scroll') is not None


def test_modifier_seek_keeps_scrolling_when_visible_rows_unchanged():
    step=[0]; directions=[]
    def m(key):return Match(key,100,100,.99,40,40,'test')
    class Vision:
        mode='female'
        def states(self,frame):
            return {'fog':(False,m('fog'))} if step[0]>=5 else {'chronic_injuries':(True,m('chronic_injuries'))}
        def state(self,frame,key):return self.states(frame).get(key)
        def control(self,frame,key):return m(key)
    def scroll(hit,direction):step[0]+=1;directions.append(direction)
    t=[0.]
    def sleep(x):t[0]+=x
    r=ScrollRestore(Vision(),{'fog'},lambda:None,lambda _:None,scroll,lambda:None,lambda _:False,sleep=sleep,clock=lambda:t[0])
    _,value=r.seek('fog')
    assert value[0] is False and directions==[-1]*5


def test_modifier_search_is_bounded_when_fog_never_visible():
    step=[]
    hit=Match('chronic_injuries',100,100,.99,40,40,'test')
    class Vision:
        mode='female'
        def states(self,frame):return {'chronic_injuries':(True,hit)}
        def state(self,frame,key):return self.states(frame).get(key)
        def control(self,frame,key):return hit
    t=[0.]
    def sleep(x):t[0]+=x
    r=ScrollRestore(Vision(),{'fog'},lambda:None,lambda _:None,lambda h,d:step.append(d),lambda:None,lambda _:False,sleep=sleep,clock=lambda:t[0])
    with pytest.raises(ReconnectError):r.seek('fog')
    assert step==[-1]*12+[1]*12


def test_run_diagnostic_distinguishes_missing_consensus_and_terminal_fallback():
    logs=[]
    class Reader:
        def read(self,f):
            return None if not f.any() else {'gold':(100,'crop')}
    o=RewardObserver(logs.append,Reader)
    try:
        o.submit(np.zeros((4,4,3),np.uint8),1,10)
        o.submit(np.full((4,4,3),100,np.uint8),1,10.3)
        assert o.request_finish(1,terminal_frame=np.full((4,4,3),100,np.uint8))
        assert o.snapshot(1)[0]=={'gold':100}
        line=next(s for s in logs if s.startswith('Reward Analytics run 1:'))
        assert 'panel=1, with_values=1, rejected_panels=1' in line
        assert 'consensus=[]' in line and "fallback=['gold']" in line
        assert "saved=['gold']" in line
    finally:o.close();o.thread.join(5)
