from datetime import datetime,timezone
from io import StringIO
import csv
import pytest
from thebums_session_explorer import session_rows,filter_rows,aggregate,export_sessions


def event(kind,s='s',family='Female Raid',**kw):return dict(kind=kind,session=s,family=family,**kw)
def session(s='s',family='Female Raid',start='2026-11-30T10:00:00+00:00',end='2026-11-30T12:00:00+00:00'):
    return [event('session_started',s,family,time=start),event('session_finished',s,family,time=end,status='user_stopped')]


def test_valid_duration_and_counts():
    rows=session_rows(session()+[event('mission_completed'),event('mission_failed'),event('reconnect_completed'),event('error')]);r=rows[0]
    assert r['seconds']==7200 and r['quality']=='Complete'
    assert (r['completed'],r['failed'],r['reconnects'],r['errors'])==(1,1,1,1)
    g=aggregate(rows);assert g['completion_rate']==.5 and g['completed_per_hour']==.5


def test_incomplete_never_invent_duration():
    r=session_rows([event('mission_completed'),event('reward_estimate',mission=1,gold=100)])[0];assert r['seconds'] is None and r['quality']=='Incomplete history'
    g=aggregate([r]);assert g['estimates']['gold']==100 and g['completed_per_hour'] is None and not g['reward_per_hour']

@pytest.mark.parametrize('events',[session(end='2026-11-30T08:00:00+00:00'),session(start='bad'),session(start='2026-11-30T10:00:00'),session()+[event('session_started',time='2026-11-30T11:00:00+00:00')],session()+[event('mission_completed',family='Universal')],session()+[event('session_finished',time='2026-11-30T12:00:00+00:00',status='unexpected_end')]])
def test_conflict_excludes_rates(events):
    r=session_rows(events+[event('reward_estimate',mission=1,gold=100)])[0];assert r['quality']=='Conflicting records' and r['seconds'] is None and not r['estimates']


def test_unknown_zero_and_conflicting_run():
    events=session()+[event('reward_estimate',mission=1,gold=0),event('reward_estimate',mission=2,gold=30),event('reward_estimate',mission=2,gold=31),event('reward_estimate',mission=3)]
    r=session_rows(events)[0];assert r['estimates']=={'gold':0} and r['reviewed']==3 and r['conflicts']==1 and r['coverage']=={'gold':1}
    g=aggregate([r]);assert g['reward_per_hour']=={'gold':0} and 'gem' not in g['estimates']


def test_weighted_hours_complete_only():
    events=session('a')+session('b',start='2026-11-30T11:00:00+00:00')+[event('reward_estimate','a',mission=1,gold=100),event('reward_estimate','b',mission=1,gold=200),event('reward_estimate','c',mission=1,gold=900),event('mission_completed','c')]
    g=aggregate(session_rows(events));assert g['seconds']==10800 and g['estimates']['gold']==1200 and g['reward_per_hour']['gold']==100 and g['closed_coverage']['gold']==2 and g['closed_reviewed']==2 and g['completed_per_hour']==0


def test_filter_dates_and_mode():
    r=session_rows(session('a')+session('b','Universal',start='2026-10-01T10:00:00+00:00',end='2026-10-01T12:00:00+00:00')+[event('mission_completed','c')]);now=datetime(2026,12,2,tzinfo=timezone.utc)
    assert [x['id'] for x in filter_rows(r,days=7,now=now)]==['a'];assert [x['id'] for x in filter_rows(r,family='Universal')]==['b'];assert len(filter_rows(r,complete_only=True))==2


def test_export_anonymized_and_unknown():
    family='custom:=secret_macro';events=session('private_session',family)+[event('reward_estimate','private_session',family,profile_family='Universal',mission=1,gold=0,webhook='secret')];r=session_rows(events);f=StringIO();export_sessions(f,r);raw=f.getvalue();assert 'private_session' not in raw and 'secret' not in raw and '2026-' not in raw
    row=list(csv.DictReader(StringIO(raw)))[0];assert row['mode']=='Custom macro' and row['gold_estimate']=='0' and row['gem_estimate']=='' and row['gem_observed_runs']=='0'


def test_empty_malformed_and_preserve_source():
    data=[None,{},dict(session=[]),dict(session='a',kind='other')];old=repr(data);assert session_rows(data)==[] and repr(data)==old
    assert aggregate([])['completion_rate'] is None
