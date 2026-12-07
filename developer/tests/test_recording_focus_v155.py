"""Recording foreground identity and bounded transient handling; no real input."""
from types import SimpleNamespace
import pytest
import thebums_recording as rec
from test_recording_retry_recovery import load, Clock, TREE
import ast


def api_identity(fg, root, fgpid, valid=True):
    cls=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='_StandardFocusAPI')
    method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='recording_focus_state')
    env={};exec(compile(ast.Module(body=[method],type_ignores=[]),'main.py','exec'),env)
    api=SimpleNamespace(valid=lambda t:valid,u=SimpleNamespace(GetForegroundWindow=lambda:fg,GetAncestor=lambda *a:root),_pid=lambda h:fgpid)
    return env['recording_focus_state'](api,(123,456))

@pytest.mark.parametrize('fg,root,pid,valid,want',[(123,123,456,True,'focused'),(124,123,456,True,'focused'),(124,124,456,True,'other'),(124,123,555,True,'other'),(0,0,0,True,'none'),(123,123,456,False,'invalid')])
def test_root_and_pid(fg,root,pid,valid,want):
    status,detail=api_identity(fg,root,pid,valid)
    assert status==want and 'HWND=123' in detail


def runtime(monkeypatch, focus, *, held=False, after_move=False, pointer=True, pause_at=None):
    clock=Clock();events=[];logs=[];state={};area={'left':0,'top':24,'width':1366,'height':704}
    rows=[(0x100,0x41,0x1e,100,0),(0x101,0x41,0x1e,300,0)] if held else [(0x200,200,300,100,0),(0x201,200,300,300,0),(0x202,200,300,320,0)]
    r=rec.parse(b''.join(rec.RECORD.pack(*row) for row in rows))
    def snapshot(t):
        if pause_at is not None and clock.t>=pause_at:state['paused']=True
        v=focus(clock.t,events)
        return v,'test HWND detail'
    u=SimpleNamespace(keybd_event=lambda vk,scan,flags,extra:events.append(('key',flags,clock.t)),SetCursorPos=lambda x,y:events.append(('move',clock.t)) or True,mouse_event=lambda flags,*a:events.append(('mouse',flags,clock.t)))
    api=SimpleNamespace(resolve=lambda:(123,456),recording_focus_state=snapshot,pointer_on_target=lambda t:pointer,u=u,backend=SimpleNamespace(geometry=lambda:dict(area)))
    api.recording_input=lambda size:SimpleNamespace(move=u.SetCursorPos,key=lambda vk,scan,flags:u.keybd_event(vk,scan,flags,0),button=lambda flags:u.mouse_event(flags,0,0,0,0))
    api.recording_pointer_at=lambda target,x,y:api.pointer_on_target(target)
    original=rec.playback
    monkeypatch.setattr(rec,'playback',lambda r,emit,check,release:original(r,emit,check,release,clock=clock.monotonic,sleep=clock.sleep))
    e=load(['recording_check_monitor','recording_runtime'],dict(recording=rec,IS_WIN=True,_background_run_enabled=False,_monitor={'left':0,'top':0,'width':1366,'height':768},_StandardFocusAPI=lambda:api,state=state,time=clock,_disconnect_template=None,log=logs.append))
    meta=dict(type='mission',native_profile='legacy',recording_start='manual',recording=r.encoded(),recording_resolution='1366x768')
    return lambda:e['recording_runtime'](meta),events,logs,state,clock

@pytest.mark.parametrize('kind',['none','other'])
def test_short_interruption_no_input_and_original_timing(monkeypatch,kind):
    run,events,logs,state,clock=runtime(monkeypatch,lambda t,e:kind if .05<=t<.08 else 'focused')
    run()
    assert any('transient foreground interruption cleared' in line for line in logs)
    assert [e[-1] for e in events if e[0]=='mouse']==pytest.approx([.2,.22])
    assert not state

@pytest.mark.parametrize('kind',['none','other','invalid'])
def test_persistent_loss_stops_before_next_event(monkeypatch,kind):
    run,events,logs,state,clock=runtime(monkeypatch,lambda t,e:kind if t>=.05 else 'focused')
    with pytest.raises(RuntimeError,match=r'next event 2/3; test HWND detail'):run()
    assert len(events)==1 and events[0][0]=='move' and not state
    assert clock.t<.14


def test_loss_with_held_key_releases_without_wait(monkeypatch):
    run,events,logs,state,clock=runtime(monkeypatch,lambda t,e:'other' if t>=.05 else 'focused',held=True)
    with pytest.raises(RuntimeError,match='other; playback wait'):run()
    assert [e[1] for e in events]==[0,2] and clock.t==pytest.approx(.05)
    assert not state


def test_focus_changes_after_cursor_move_blocks_button(monkeypatch):
    run,events,logs,state,clock=runtime(monkeypatch,lambda t,e:'other' if len(e)>=2 else 'focused')
    with pytest.raises(RuntimeError,match='after moving recorded pointer'):run()
    assert [e[0] for e in events]==['move','move'] and not state


def test_covered_pointer_still_stops(monkeypatch):
    run,events,logs,state,clock=runtime(monkeypatch,lambda t,e:'focused',pointer=False)
    with pytest.raises(RuntimeError,match='occluded'):run()
    assert [e[0] for e in events]==['move'] and not state


def test_pause_during_grace_no_input(monkeypatch):
    run,events,logs,state,clock=runtime(monkeypatch,lambda t,e:'none' if t>=.05 else 'focused',pause_at=.07)
    with pytest.raises(SystemExit):run()
    assert len(events)==1 and 'recording_input_active' not in state
