from types import SimpleNamespace
import pytest
from thebums_reconnect import ImageReconnectFlow, Match, NewDisconnect


def make_flow(frames):
    old=Match('old',100,100,.99,40,40)
    new=Match('new',200,100,.99,40,40)
    matcher=SimpleNamespace(find=lambda frame,key: {'old':old,'new':new}.get(key) if key in frame else None)
    calls=[]; progress=[]
    flow=ImageReconnectFlow(matcher,lambda:next(frames),lambda hit:calls.append(hit),lambda:None,
                            lambda f:'disconnect' in f,lambda *a:progress.append(a),lambda _:None,lambda _:False)
    flow._sleep=lambda _:None
    return flow,old,new,calls,progress


def test_late_transition_completes_without_duplicate_click():
    flow,old,new,calls,progress=make_flow(iter([{'old'},{'new'},{'new'}]))
    waits=iter([old,None])
    flow._wait_for=lambda *a,**kw:next(waits)
    assert flow._step(1,2,'Select','old','new') is True
    assert calls==[old]
    assert progress[-1][3]=='Confirmed'


@pytest.mark.parametrize('frames', [[{'old','new'}],[{'new'},set()],[set()]])
def test_late_transition_rejects_ambiguous_evidence(frames):
    flow,*_=make_flow(iter(frames))
    assert flow._late_transition('old','new') is False


def test_late_transition_still_checks_disconnect():
    flow,*_=make_flow(iter([{'new'},{'disconnect'}]))
    with pytest.raises(NewDisconnect):flow._late_transition('old','new')
