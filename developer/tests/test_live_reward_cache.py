from datetime import datetime, timezone, timedelta
from collections import OrderedDict
import numpy as np
from grid114.session_rates import reward_sessions, live_reward_view, format_session_rewards
from grid114.reward_preview import RewardReader, Evidence

START=datetime(2026,11,30,10,tzinfo=timezone.utc)
def event(kind, **kw):
    return dict(kind=kind,session='s',family='Female Raid',**kw)
def row(end=None):
    events=[event('session_started',time=START.isoformat()),event('reward_estimate',mission=1,gold=1200,gem=30)]
    if end is not None:events.append(event('session_finished',time=end))
    return reward_sessions(events)['s']

def test_live_rate_only_explicit_active():
    r=row(); now=START+timedelta(minutes=10)
    assert live_reward_view(r,active=False,now=now)==r
    live=live_reward_view(r,active=True,now=now)
    assert live['rates']=={'gold':7200,'gem':180} and live['live']
    assert not r['rates'] and 'LIVE' in format_session_rewards(live)
    assert 'Mythic Perk: ?' in format_session_rewards(live)

def test_minute_and_invalid_time():
    r=row()
    assert not live_reward_view(r,active=True,now=START+timedelta(seconds=59))['rates']
    assert live_reward_view(r,active=True,now=START+timedelta(seconds=60))['rates']['gold']==72000
    assert live_reward_view(r,active=True,now=START-timedelta(seconds=1))==r
    assert live_reward_view(r,active=True,now=START.replace(tzinfo=None))==r

def test_finished_and_invalid_end_never_live():
    for end in ((START+timedelta(hours=1)).isoformat(),'invalid'):
        r=row(end);assert live_reward_view(r,active=True,now=START+timedelta(hours=5))==r

def test_cache_exact_rejected_and_eviction():
    r=RewardReader.__new__(RewardReader);r.perk_cache=OrderedDict();r.bank={};calls=[]
    def decode(tile,bank):
        calls.append(1);return None if tile[0,0,0]==0 else 1
    r.perk_number=decode
    a=np.zeros((4,4,3),np.uint8)
    assert r.perk_quantity(a) is None and r.perk_quantity(a.copy()) is None and len(calls)==1
    a[0,0,0]=1;assert r.perk_quantity(a)==1 and len(calls)==2
    for i in range(2,130):r.perk_quantity(np.full((4,4,3),i,np.uint8))
    assert len(r.perk_cache)==128
    before=len(calls);assert r.perk_quantity(np.zeros((4,4,3),np.uint8)) is None and len(calls)==before+1

def test_cache_does_not_relax_currency_evidence():
    ev=Evidence()
    for t in (1,1.3,1.6):ev.add(t,{'gem':(156,'same'),'mythic_perk':(1,'same')})
    assert ev.estimates()=={'mythic_perk':1}

def test_serum_shadow_abstains_on_conflict(monkeypatch):
    from developer import serum_quantity_shadow as s
    tile=np.zeros((70,70,3),np.uint8)
    monkeypatch.setattr(s,'icon_score',lambda *args:.99)
    seq=iter((2,1));monkeypatch.setattr(s,'number',lambda *args:next(seq))
    assert s.serum_quantity(tile,None,None) is None
    monkeypatch.setattr(s,'number',lambda *args:2)
    assert s.serum_quantity(tile,None,None)==2
    monkeypatch.setattr(s,'icon_score',lambda *args:.89)
    assert s.serum_quantity(tile,None,None) is None
