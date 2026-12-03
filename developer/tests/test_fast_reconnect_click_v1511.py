"""Offline input-boundary checks: no real mouse or keyboard events."""
import ast
from pathlib import Path
from types import SimpleNamespace
import pytest
import thebums_reconnect as rc

ROOT=Path(__file__).resolve().parents[2]


def harness(case='ok',name='codes'):
    calls=[]; hit=rc.Match(name,100,200,.99,117,35)
    def move(x,y):
        calls.append(('move',x,y))
        return False if case=='move_rejected' else None
    def click(**kwargs):
        calls.append(('click',))
        return False if case=='click_rejected' else None
    def guard():
        if case=='paused' and any(c[0]=='move' for c in calls):
            raise rc.ReconnectError('paused')
        if case=='quit' and any(c[0]=='move' for c in calls):
            raise SystemExit
    def capture():
        assert not any(c[0]=='move' for c in calls), 'no hover screenshot'
        calls.append(('capture',));return 'fresh'
    def find(f,key):
        calls.append(('find',key))
        if key=='generate':return hit if case=='opened' else None
        if case=='missing':return None
        if case=='moved':return rc.Match(name,125,200,.99,117,35)
        return hit
    def to_screen(x,y):
        return (x+20,y) if case=='geometry' and any(c[0]=='move' for c in calls) else (x,y)
    opts=dict(to_screen=to_screen,input_api=SimpleNamespace(moveTo=move,moveRel=lambda x,y:calls.append(('nudge',x,y)),click=click),
              guard=guard,pointer_safe=lambda x,y:case!='focus')
    if name=='codes':
        opts.update(matcher=SimpleNamespace(find=find),capture=capture,
                    disconnect=lambda _:case=='disconnect')
        return calls,lambda:rc.click_codes_fast(hit,**opts)
    return calls,lambda:rc.click_navigation_fast(hit,**opts)


@pytest.mark.parametrize('name',['slot_select','play_small','lobby','ps_input','generate','play_large','missions','raids','create','start','raid_start','reconnect'])
def test_navigation_uses_settled_macro_nudge(name):
    calls,run=harness(name=name)
    assert run() is True
    assert calls==[('move',100,200),('nudge',1,0),('click',)]


def test_codes_recognition_finishes_before_mouse_moves():
    calls,run=harness();assert run() is True
    assert calls==[('capture',),('find','generate'),('find','codes'),('move',100,200),('nudge',1,0),('click',)]


@pytest.mark.parametrize('case',['missing','moved','disconnect'])
def test_codes_blocks_stale_target_before_move(case):
    calls,run=harness(case)
    with pytest.raises(rc.ReconnectError):run()
    assert not any(c[0] in ('move','click') for c in calls)


def test_codes_panel_already_open_never_moves_or_clicks():
    calls,run=harness('opened');assert run() is False
    assert calls==[('capture',),('find','generate')]


@pytest.mark.parametrize('name',['codes','start'])
@pytest.mark.parametrize('case',['paused','focus','geometry','move_rejected','quit'])
def test_input_boundary_rejects_unsafe_actions(name,case):
    calls,run=harness(case,name)
    with pytest.raises(SystemExit if case=='quit' else rc.ReconnectError):run()
    assert ('click',) not in calls


@pytest.mark.parametrize('name',['codes','start'])
def test_click_rejection_never_looks_like_success(name):
    calls,run=harness('click_rejected',name)
    with pytest.raises(rc.ReconnectError,match='click rejected'):run()
    assert calls.count(('click',))==1


def test_foreground_route_wires_fast_helpers_and_keeps_legacy_path():
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    route=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='image_reconnect_rejoin')
    click=next(n for n in route.body if isinstance(n,ast.FunctionDef) and n.name=='click')
    code=ast.unparse(click)
    assert 'image_rc.click_codes_fast(' in code
    assert 'image_rc.click_navigation_fast(' in code
    assert 'image_rc.click_codes_verified(' not in code
    assert 'click_middle(px, py)' in code
    assert 'chest_pointer_safe' in code
    assert 'universal_rc.UnsafeDisconnect' in code
    assert 'opencv_stalled_reconnect' in code
    assert 'guard_navigation' in code


@pytest.mark.parametrize('case',['ok','focus','paused','quit','timeout','move_rejected','geometry','click_rejected'])
def test_stalled_leave_fast_dispatch(case):
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    route=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='image_reconnect_rejoin')
    node=next(n for n in route.body if isinstance(n,ast.FunctionDef) and n.name=='click')
    calls=[];state={}
    def move(x,y):
        calls.append(('move',x,y))
        if case=='paused':state['paused']=True
        if case=='quit':state['quit']=True
        return case!='move_rejected'
    def click(**kwargs):
        calls.append(('click',));return case!='click_rejected'
    env=dict(frame_to_screen=lambda x,y:(x+20,y) if case=='geometry' and calls else (x,y),
        state=state,IS_WIN=True,_background_run_enabled=False,image_rc=rc,
        pydirectinput=SimpleNamespace(moveTo=move,moveRel=lambda x,y:calls.append(('nudge',x,y)),click=click),
        chest_pointer_safe=lambda x,y:case!='focus',route_deadline=10,
        time=SimpleNamespace(monotonic=lambda:11 if case=='timeout' else 0),log=lambda _:None)
    exec(compile(ast.Module(body=[node],type_ignores=[]),'main.py','exec'),env)
    match=rc.Match('leave',100,200,.99,117,35,'opencv_stalled_reconnect')
    if case=='ok':
        env['click'](match);assert calls==[('move',100,200),('nudge',1,0),('click',)]
    else:
        with pytest.raises(SystemExit if case=='quit' else rc.ReconnectError):env['click'](match)
        assert calls.count(('click',))==(1 if case=='click_rejected' else 0)
        if case=='timeout':assert not calls
