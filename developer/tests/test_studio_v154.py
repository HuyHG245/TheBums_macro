import ast
import re
from pathlib import Path
import pytest
import numpy as np
import cv2
import thebums_recording as recording
from thebums_studio import Workflow, ScriptDebugger, VersionHistory, StudioError, condition_value
from thebums_studio_preview import preview_match
from thebums_user_labels import screen_label

ROOT=Path(__file__).resolve().parents[2]
TREE=ast.parse((ROOT/'main.py').read_text())

@pytest.fixture
def env():
    names=set('MacroSyntaxError normalize_macro_type normalize_image_name _parse_condition _macro_num _macro_int _macro_key _strafe_key _macro_args _strip_macro_comment _parse_macro_command parse_macro macro_node_images'.split())
    constants=set('MACRO_HEADER_RE MACRO_TYPES MACRO_TYPE_ALIASES MACRO_FUNCS MACRO_CALL_RE DEFAULT_MACRO_TYPE MACRO_MAX_SECONDS MACRO_MAX_DEPTH MACRO_IMG_EXTS STRAFE_WORDS DASH_DIRECTION_BINDS'.split())
    code=[n for n in TREE.body if isinstance(n,(ast.FunctionDef,ast.ClassDef)) and n.name in names or isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in constants for t in n.targets)]
    e=dict(re=re,recording=recording,resolve_macro_key=lambda s:s.lower(),BUILTIN_NATIVE_ALL=())
    exec(compile(ast.Module(body=code,type_ignores=[]),'parser','exec'),e)
    return e

@pytest.fixture
def wf(env):
    return lambda t:Workflow(t,env['parse_macro'],env['_strip_macro_comment'],env['MACRO_HEADER_RE'])

TEXT='name: test\ntype: mission\n# preserve\npress ability1 # first\n\nrepeat 2\n    if find icon.png\n        hold w 1\n    else\n        wait 0.5-1\n    end\nend\nretry()\n'

def test_lossless_roundtrip(wf):
    w=wf(TEXT);assert w.text==TEXT and len(w.blocks)==3
    assert 'else' in w.source(1) and '# first' in w.source(0)
    assert w.move(1,-1) and w.blocks[0].node[0]=='repeat'
    assert w.move(0,1) and w.text==TEXT

def test_invalid_edit_atomic(wf):
    w=wf(TEXT)
    with pytest.raises(StudioError):w.replace(1,'repeat 2\npress a')
    assert w.text==TEXT

def test_add_delete(wf):
    w=wf(TEXT);w.add('click',1);assert w.blocks[1].node[0]=='click';w.delete(1);assert w.text==TEXT

def test_metadata_barrier(wf):
    w=wf('press a\nauthor: test\npress b\n')
    with pytest.raises(StudioError):w.move(0,1)

@pytest.mark.parametrize('s',['repeat 2\nname: inside\nwait 1\nend\n','if find a\nwait 2\n'])
def test_unsupported_safe(wf,s):
    with pytest.raises(StudioError):wf(s)

def test_debugger_real_parser(env):
    meta,ns,errors=env['parse_macro'](TEXT);assert not errors
    d=ScriptDebugger(ns);d.toggle(ns[1][-1]);assert d.advance()=='Pause point reached';assert d.steps==1
    assert d.step()=='stepped' and d.step()=='Choose condition result'
    d.step(False);d.step();assert (d.wait_min,d.wait_max)==(.5,1.)
    d.step(True);d.step();assert (d.wait_min,d.wait_max)==(1.5,2.)
    assert d.advance()=='Next round boundary';assert d.steps==7
    d.reset();assert d.steps==0 and d.breakpoints

@pytest.mark.parametrize('text,reason',[('repeat\nwait 1\nend\n','Open-ended repeat'),('repeat 100000\nwait 0\nend\n','Simulation limit'),('retry()\npress a\n','Next round boundary')])
def test_debugger_limits(env,text,reason):
    _,ns,errors=env['parse_macro'](text);assert not errors
    d=ScriptDebugger(ns,limit=5);assert reason in d.advance();assert d.steps<=5

def test_empty_loop_bounded(env):
    _,ns,_=env['parse_macro']('repeat 100000\nend\nwait 1\n');d=ScriptDebugger(ns);assert d.advance()=='finished' and d.steps==2

@pytest.mark.parametrize('op,a,b,expected',[('and',None,False,False),('and',True,None,None),('or',True,None,True),('or',False,None,None),('or',False,False,False)])
def test_unknown_condition(op,a,b,expected):
    assert condition_value((op,('find','a'),('find','b')),{'a':a,'b':b}) is expected

def test_history_integrity(tmp_path):
    src=tmp_path/'macro.tbmacro';src.write_text(TEXT);h=VersionHistory(tmp_path/'history',src.name);p=h.capture(src);assert h.capture(src)==p;assert h.read(p)==TEXT
    src.write_text('press a\n');q=h.capture(src);assert len(h.entries())==2;assert q!=p
    p.write_text('corrupt');assert src.read_text()=='press a\n'
    with pytest.raises(StudioError):h.read(p)
    with pytest.raises(StudioError):h.read(src)

def test_picture_preview_exact(tmp_path):
    rng=np.random.default_rng(4);tpl=rng.integers(0,255,(20,25,3),dtype=np.uint8);frame=np.zeros((100,120,3),dtype=np.uint8);frame[35:55,44:69]=tpl
    a=tmp_path/'a.png';b=tmp_path/'b.png';cv2.imwrite(str(a),frame);cv2.imwrite(str(b),tpl)
    _,r=preview_match(a,b);assert (r['x'],r['y'])==(44,35) and r['score']>.999
    with pytest.raises(ValueError):preview_match(b,a)

def test_screen_words():
    assert screen_label('Waiting for HUD / OCR')=='Waiting for in-game screen / text recognition';assert screen_label('hud retry_text.png')=='hud retry_text.png'

@pytest.mark.parametrize('text',['name: changed\npress a','type: raid','recording: data'])
def test_visual_edits_cannot_inject_metadata(wf,text):
    w=wf(TEXT)
    with pytest.raises(StudioError):w.replace(0,text)
    with pytest.raises(StudioError):w.add(text)
    assert w.text==TEXT
