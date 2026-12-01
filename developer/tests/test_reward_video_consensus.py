from developer.reward_video_consensus import ReplayConsensus

def test_static_crop_comparison_only():
    e=ReplayConsensus()
    for i,t in enumerate((1.,1.5,2.)):
        assert e.add(i,t,{'gold':(120000,'same')})
    assert e.compare()==({}, {'gold':120000})

def test_duplicate_frame_and_nonmonotonic_time_rejected():
    e=ReplayConsensus()
    assert e.add(1,1.,{'gem':(154,'a')})
    assert not e.add(1,1.5,{'gem':(154,'a')})
    assert not e.add(2,.9,{'gem':(154,'b')})
    assert e.add(2,2.,{'gem':(154,'b')})
    assert e.compare()==({}, {})

def test_disagreement_and_gaps_abstain():
    e=ReplayConsensus()
    for i,(t,v) in enumerate(((1.,154),(1.5,155),(2.,154))):
        e.add(i,t,{'gem':(v,str(i))})
    assert e.compare()==({}, {})
    e=ReplayConsensus()
    for i,t in enumerate((1.,1.5,4.)):
        e.add(i,t,{'gold':(120000,str(i))})
    assert e.compare()==({}, {})

def test_perk_policy_unchanged():
    e=ReplayConsensus()
    for i,t in enumerate((1.,1.5,2.)):
        e.add(i,t,{'epic_perk':(3,'stable')})
    assert e.compare()==({'epic_perk':3},{'epic_perk':3})
