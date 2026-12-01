from grid114.session_rates import reward_sessions, REWARD_JOURNAL_FAMILIES
from thebums_features import SessionHistory
import pytest

@pytest.mark.parametrize('family', sorted(REWARD_JOURNAL_FAMILIES))
def test_replay_journal_reward_on_failure_and_success(tmp_path, family):
    j=SessionHistory(tmp_path); session=j.begin(family)
    j.record('mission_failed')
    j.record_reward_estimate(session,family,1,{'gold':471086,'gem':154,'epic_perk':3})
    j.record('mission_completed')
    j.record_reward_estimate(session,family,2,{'gold':1049664,'gem':154,'epic_perk':1})
    j.end('user_stopped')
    row=reward_sessions(j.events())[session]
    assert row['totals']=={'gold':1520750,'gem':308,'epic_perk':4}
    assert row['reviewed']==2 and row['conflicts']==0
    assert 'mythic_perk' not in row['totals']

def test_wrong_family_not_credited_even_if_value_matches():
    common=dict(session='s',mission=1,gold=5,kind='reward_estimate')
    start=dict(session='s',kind='session_started',family='Shiki',time='2026-11-30T10:00:00+00:00')
    for events in ([dict(common,family='Female Raid'),start], [start,dict(common,family='Shiki'),dict(common,family='Female Raid')]):
        r=reward_sessions(events)['s'];assert not r['totals'] and r['conflicts']==1

def test_custom_family_not_accepted(tmp_path):
    j=SessionHistory(tmp_path); session=j.begin('Custom test')
    j.record_reward_estimate(session,'Custom test',1,{'gold':10})
    assert not reward_sessions(j.events())[session]['totals']
