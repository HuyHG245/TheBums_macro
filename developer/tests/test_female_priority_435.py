import pytest
from thebums_skill_scheduler import BloodSkillScheduler


def female(lock=40.):
    return BloodSkillScheduler({'3': .75, '5': 0.}, 0.,
        female_strict=True, female_visual_three=True, female_heat_lock=lock,
        female_fast_visual=True, female_heat_priority=True, action_gap=.04,
        female_repeat_ack_frames=2, female_ack_ready_gap=3., female_ack_window=6.)


def observe(s, now, heat=True, three=True, five=True, hud=True):
    return s.observe(now, hud=hud, heatwave=heat, seismic=five, skill3=three, observed_at=now)


def locked():
    s = female()
    assert s.priority == ('4', '3', '5')
    assert observe(s, 0.) == '4'
    s.sent('4', 0.)
    assert observe(s, .1, heat=False) == '3'
    assert s.female_heat_unlock_at == pytest.approx(40.1)
    return s


@pytest.mark.parametrize('three,five,expected', [(True,True,'3'), (True,False,'3'), (False,True,'5'), (None,True,'5'), (False,False,None), (None,None,None)])
def test_priority_during_lock(three,five,expected):
    s=locked()
    assert observe(s, 1., three=three, five=five) == expected


def test_skill_three_rearms_and_five_can_run_during_retry_interval():
    s=locked();s.sent('3',.1)
    assert observe(s,.15) == '5'
    s.sent('5',.15)
    assert observe(s,.3,three=False,five=False) is None
    assert observe(s,.4) == '3'


def test_heatwave_first_and_after_lock():
    s=female();assert observe(s,0.)=='4';s.sent('4',0.)
    assert observe(s,.1) is None # no lower skill before initial ACK
    assert observe(s,.2,heat=False)=='3'
    assert observe(s,40.19)=='3'
    assert observe(s,40.21)=='4'


def test_hud_loss_never_casts():
    s=locked();assert observe(s,1.,hud=False) is None


def test_legacy_female_branch_prioritizes_three():
    s=female(0.);s.stage='first_visible'
    assert observe(s,1.,heat=False)=='3'
    assert observe(s,2.,heat=False,three=False)=='5'


def test_other_raid_priority_unchanged():
    s=BloodSkillScheduler({'1':1.,'3':1.,'5':1.},0.)
    assert s.priority==('4','5','3','1')
    assert s.observe(0.,hud=True,heatwave=True)=='4'
    s.sent('4',0.)
    assert s.observe(.2,hud=True,heatwave=True) is None
    assert s.observe(.4,hud=True,heatwave=False) is None
    assert s.observe(.6,hud=True,heatwave=False) is None
    assert s.observe(.9,hud=True,heatwave=False)=='5'
