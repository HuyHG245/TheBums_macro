from types import SimpleNamespace
import pytest
import thebums_reconnect as rc


class Clock:
    def __init__(self): self.t = 0.
    def monotonic(self): return self.t
    def sleep(self, seconds): self.t += seconds


@pytest.fixture
def harness(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(rc, 'time', clock)
    hit = rc.Match('leave', 100, 200, .99, 30, 12, 'opencv_stalled_reconnect')
    monkeypatch.setattr(rc, 'find_reconnect_dialog_leave', lambda f: hit if f == 'modal' else None)
    monkeypatch.setattr(rc, 'find_leave_disconnect', lambda f: hit if f == 'leave_only' else None)
    monkeypatch.setattr(rc, 'find_roblox_home_game', lambda f: hit if f == 'home' else None)
    monkeypatch.setattr(rc, 'find_roblox_game_play', lambda f: hit if f == 'detail' else None)
    monkeypatch.setattr(rc, 'find_roblox_home_shell', lambda f: None)
    def make(frame_at, check=lambda: None):
        nav = rc.RobloxLeaveNavigator(SimpleNamespace(slot_a_select=lambda f: f == 'slot'),
            lambda: frame_at(clock.t), lambda h: pytest.fail('Unexpected direct click'), check, lambda *a: None)
        calls = []
        def run(**kwargs): calls.append((clock.t, kwargs)); return True
        nav.run = run
        return nav, calls
    return clock, make, hit


def test_continuous_modal_waits_30_seconds(harness):
    clock, make, _ = harness
    nav, calls = make(lambda t: 'modal')
    assert nav.wait_after_reconnect()
    assert len(calls) == 1 and 30 <= calls[0][0] < 31
    assert calls[0][1]['reconnect_stalled'] is True


def test_disappearance_resets_timer(harness):
    _, make, _ = harness
    nav, calls = make(lambda t: 'unknown' if 15 <= t < 20 else 'modal')
    assert nav.wait_after_reconnect()
    assert 50 <= calls[0][0] < 51


def test_progress_before_deadline_never_clicks_leave(harness):
    _, make, _ = harness
    nav, calls = make(lambda t: 'modal' if t < 29 else 'slot')
    assert nav.wait_after_reconnect() and not calls


def test_unknown_never_authorizes_leave(harness):
    _, make, _ = harness
    nav, calls = make(lambda t: 'unknown')
    with pytest.raises(rc.ReconnectError): nav.wait_after_reconnect()
    assert not calls


def test_stop_interrupts_wait(harness):
    clock, make, _ = harness
    def check():
        if clock.t >= 10: raise SystemExit
    nav, calls = make(lambda t: 'modal', check)
    with pytest.raises(SystemExit): nav.wait_after_reconnect()
    assert not calls


def test_existing_leave_only_route_not_delayed(harness):
    _, make, _ = harness
    nav, calls = make(lambda t: 'leave_only')
    assert nav.wait_after_reconnect()
    assert calls == [(0., {'first_frame': 'leave_only'})]


def test_stalled_leave_disappears_before_click(harness):
    _, make, _ = harness
    nav, _ = make(lambda t: 'modal' if t < .2 else 'unknown')
    with pytest.raises(rc.ReconnectError):
        nav._click_verified('stalled_leave','Leave',('slot',),65)


def test_stalled_leave_progress_before_click(harness):
    _, make, _ = harness
    nav, _ = make(lambda t: 'modal' if t < .2 else 'slot')
    with pytest.raises(rc.ReconnectError, match='progressed'):
        nav._click_verified('stalled_leave','Leave',('slot',),65)
