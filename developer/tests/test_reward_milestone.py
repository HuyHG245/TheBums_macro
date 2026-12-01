"""Reward v1.5.0 lifecycle and profile integration tests, no Windows inputs."""
import ast
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pytest
from grid114.reward_preview import Evidence, RewardObserver, preview_field
from grid114.profile_analytics import session_profile, profile_signature, comparisons, format_comparisons
from grid114.session_rates import reward_sessions, format_session_rewards
from grid114.serum_quantity import SerumReader
from thebums_features import SessionHistory


@pytest.mark.parametrize('hashes, expected', [((None,None,None),{}), (('a','a','a'),{}), (('a','b','a'),{}), (('a','b','c'),{'gold':100})])
def test_static_crop_requires_distinct_full_frames(hashes, expected):
    e=Evidence()
    for t,h in zip((1.,1.3,1.6),hashes):e.add(t,{'gold':(100,'same')},h)
    assert e.estimates()==expected


def test_panel_lost_keeps_complete_streak_but_never_bridges():
    e=Evidence()
    for i,t in enumerate((1.,1.3,1.6)):e.add(t,{'gold':(100,'same')},str(i))
    assert e.estimates()=={'gold':100}
    e.panel_lost(1.9);e.panel_lost(2.2)
    assert e.estimates()=={'gold':100}
    e.add(2.5,{'gold':(100,'same')},'new')
    assert not e.estimates()
    e.add(2.8,{'gold':(101,'different')},'new2')
    e.add(3.1,{'gold':(100,'same')},'new3')
    assert not e.estimates()


def test_panel_lost_partial_streak_and_nonfinite_timestamps():
    e=Evidence()
    e.add(1.,{'gem':(154,'a')},'a');e.add(1.3,{'gem':(154,'b')},'b')
    e.add(float('nan'),{'gem':(999,'bad')},'x')
    e.panel_lost(1.6)
    e.add(1.9,{'gem':(154,'c')},'c');e.add(2.2,{'gem':(154,'d')},'d')
    assert not e.estimates()
    e.add(2.5,{'gem':(154,'e')},'e')
    assert e.estimates()=={'gem':154}


@pytest.mark.parametrize('family', ['Female Raid','Shiki','Universal','Blood Awakening','Outskirts Fritz','Attack Titan Raid','Attack Titan Raid Blood Awakening'])
def test_full_observer_to_journal_and_discord(tmp_path,family):
    j=SessionHistory(tmp_path); sid=j.begin(family)
    class Reader:
        def read(self,frame):
            assert not frame.flags.writeable
            if frame[0,0,0]==99:return None
            result={'gold':(100,'fixed'),'gem':(154,'fixed'),'epic_perk':(3,'slots')}
            if family=='Female Raid':result['female_serum']=(2,'serum_slots')
            return result
    o=RewardObserver(lambda _:None,Reader,on_finish=lambda m,v:j.record_reward_estimate(sid,family,m,v))
    try:
        for i,t in enumerate((10.,10.3,10.6)):o.submit(np.full((4,4,3),i,np.uint8),1,t,trusted_capture=True)
        o.submit(np.full((4,4,3),99,np.uint8),1,10.9,trusted_capture=True)
        assert o.request_finish(1);assert o.request_finish(1)
        current,totals,coverage=o.snapshot(1)
        expected={'gold':100,'gem':154,'epic_perk':3}
        if family=='Female Raid':expected['female_serum']=2
        assert current==totals==expected and coverage==1
        assert ('Female Serum' in preview_field((current,totals,coverage),family)['value'])==(family=='Female Raid')
        assert reward_sessions(j.events())[sid]['totals']==expected
        assert sum(e['kind']=='reward_estimate' for e in j.events())==1
        assert ('Female Serum' in format_session_rewards(reward_sessions(j.events())[sid]))==(family=='Female Raid')
    finally:o.close();o.thread.join(3)


def test_serum_quantities_exclusive_and_unknown(monkeypatch):
    from grid114 import serum_quantity as sq
    r=SerumReader({},number_reader=lambda tile,bank: int(tile[0,0,0]//50))
    monkeypatch.setattr(sq,'icon_score',lambda *args:.99)
    frame=np.zeros((70,140,3),np.uint8)
    frame[:,:70]=110;frame[:,70:]=60
    rows=[[(0,0,70,70),(70,0,70,70)]]
    assert r.read(frame,rows)[0]==3
    assert r.read(frame,rows,{(0,0)})[0]==1
    frame[:,70:]=0
    assert r.read(frame,rows) is None


def test_serum_brightness_disagreement_and_cache():
    calls=[]
    def number(tile,bank):
        calls.append(1);return 2 if tile[0,0,0]>=100 else 1
    r=SerumReader({},number_reader=number)
    tile=np.full((70,70,3),100,np.uint8)
    assert r.quantity(tile) is None and r.quantity(tile.copy()) is None
    assert len(calls)==2


def settings(family='Female Raid'):
    return {'family':family,'timings':{'wait':1},'reward_analytics':True,
            'reconnect':{'enabled':True,'ps_code':'PRIVATE','modifier_profiles':{
                'female':{'enabled':True,'selected':['fog','oddball','time_trial']},
                'mission':{'enabled':True,'selected':['oddball','fog']}}},
            'webhook':{'url':'SECRET'}}


def test_profile_identity_allowlist_and_preset_invalidation():
    s=settings();sig=profile_signature(s)
    p=session_profile(s,('Fast',sig))
    assert p['preset_name']=='Fast' and p['configured_modifiers']=='fog,time_trial'
    s['webhook']['url']='NEW_SECRET';s['reconnect']['ps_code']='NEW_PRIVATE'
    assert profile_signature(s)==sig and 'SECRET' not in repr(p) and 'PRIVATE' not in repr(p)
    s['timings']['wait']=2
    assert session_profile(s,('Fast',sig))['preset_name']==''
    assert profile_signature(s)!=sig
    assert session_profile(settings('Shiki'))['configured_modifiers']=='oddball,fog'
    assert session_profile(settings('Custom test'))=={}


def history(sid,family,hours,values,profile):
    return [dict(kind='session_started',session=sid,family=family,time='2026-11-30T10:00:00+00:00',**profile),
            dict(kind='reward_estimate',session=sid,family=family,mission=1,**values),
            dict(kind='session_finished',session=sid,family=family,time=f'2026-11-30T{10+hours:02d}:00:00+00:00')]


def test_weighted_profile_rates_no_cross_mode_or_unlabelled_history():
    a=settings(); p=session_profile(a,('Fast',profile_signature(a)))
    b=settings('Shiki'); q=session_profile(b,('Fast',profile_signature(b)))
    events=history('one','Female Raid',1,{'gold':100,'female_serum':1},p)+history('two','Female Raid',3,{'gold':300},p)+history('three','Shiki',1,{'gold':1000,'female_serum':99},q)
    events+=history('old','Female Raid',1,{'gold':99999},{})
    events+=history('disabled','Female Raid',1,{'gold':99999},dict(p,analytics_enabled=False))
    groups=comparisons(events)
    female=groups['presets'][('Female Raid','Fast',p['profile_signature'])]
    assert female['sessions']==2 and female['seconds']==14400
    assert female['rates']=={'gold':100,'female_serum':.25}
    assert female['coverage']=={'gold':2,'female_serum':1}
    assert groups['presets'][('Shiki','Fast',q['profile_signature'])]['rates']=={'gold':1000}
    assert 'not proof' in format_comparisons(groups)


def test_profile_journal_only_allowed_metadata_and_conflicting_start(tmp_path):
    s=settings();p=session_profile(s);j=SessionHistory(tmp_path);sid=j.begin('Female Raid',dict(p,token='SECRET',webhook='SECRET'))
    start=j.events()[0];assert start['session']==sid and start['profile_signature']==p['profile_signature']
    assert 'SECRET' not in j.path.read_text()
    events=history('one','Female Raid',1,{'gold':100},p)
    events.append(dict(events[0],preset_name='different'))
    assert not comparisons(events)['presets']


# Execute exactly the production helper definitions without importing Windows GUI/input libs.
def helpers():
    root=Path(__file__).resolve().parents[2]
    tree=ast.parse((root/'main.py').read_text(encoding='utf-8'))
    names={'reward_capture_context','submit_reward_capture','finish_reward_capture'}
    code=ast.Module(body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[])
    assert len(code.body)==3
    ns={'time':SimpleNamespace(monotonic=lambda:10.),'state':{'mission_t0':1,'grid_mission':1},'log':lambda _:None}
    class Review:
        def __init__(self):self.submissions=[];self.finishes=[]
        def submit(self,*args,**kwargs):self.submissions.append((args,kwargs))
        def request_finish(self,m):self.finishes.append(m);return True
    ns['_grid_review']=Review();exec(compile(code,'main.py','exec'),ns)
    return ns, Review


def test_production_capture_helpers_reject_stale_session_run_and_pause():
    n, Review=helpers();ctx=n['reward_capture_context']();frame=np.zeros((2,2,3),np.uint8)
    n['submit_reward_capture'](ctx,frame)
    assert len(n['_grid_review'].submissions)==1
    assert n['_grid_review'].submissions[0][1]=={'trusted_capture':True}
    for key in ('paused','reconnecting','quit'):
        n['state'][key]=True;n['submit_reward_capture'](ctx,frame);assert n['reward_capture_context']() is None;n['state'][key]=False
    n['state']['grid_mission']=2;n['submit_reward_capture'](ctx,frame)
    n['state']['grid_mission']=1;n['time'].monotonic=lambda:13.;n['submit_reward_capture'](ctx,frame)
    assert len(n['_grid_review'].submissions)==1
    old=n['_grid_review'];n['_grid_review']=Review();n['time'].monotonic=lambda:10.
    n['submit_reward_capture'](ctx,frame)
    assert not n['_grid_review'].submissions and len(old.submissions)==1


def test_production_capture_helpers_terminal_seal_once_and_no_initial_retry():
    n,_=helpers();n['state']['mission_t0']=None
    assert n['reward_capture_context']() is None
    n['finish_reward_capture']();assert not n['_grid_review'].finishes
    n['state']['reward_terminal_mission']=1
    assert n['reward_capture_context']() is not None
    n['finish_reward_capture']();n['finish_reward_capture']()
    assert n['_grid_review'].finishes==[1] and n['reward_capture_context']() is None
