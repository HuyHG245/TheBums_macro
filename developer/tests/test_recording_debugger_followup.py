"""Recording debugger, timing and safe Hybrid handoff; no Windows input."""
import ast
from pathlib import Path
import pytest
import thebums_recording as rec
from thebums_recording_debugger import RecordingDebugger
from test_recording_retry_recovery import gate, load, HIT

ROOT=Path(__file__).resolve().parents[2]

def make():
    return rec.parse(b''.join(rec.RECORD.pack(*r) for r in [(0x200,100,200,100,7),(0x100,0x1245,18,110,7),(0x201,100,200,120,7),(0x202,100,200,130,7),(0x101,0x1245,18,140,7)]))

def test_debugger_step_breakpoint_reset():
    r=make();d=RecordingDebugger(r)
    assert d.toggle_breakpoint(2)
    assert d.advance()=='breakpoint' and d.index==2
    assert d.snapshot()['held_keys']==((69,18),) and d.snapshot()['pointer']==(100,200)
    assert d.step()==r.events[2] and d.snapshot()['held_buttons']==('left',)
    assert d.advance()=='finished' and not d.snapshot()['held_keys'] and not d.snapshot()['held_buttons']
    assert d.step() is None and d.elapsed_ms==40
    d.reset();assert d.index==0 and d.breakpoints=={2} and d.pointer is None
    assert d.advance(1)=='budget';assert d.toggle_breakpoint(2) is False
    assert d.advance()=='finished' and r.raw()==make().raw()

@pytest.mark.parametrize('index',[-1,5,True,1.5])
def test_invalid_breakpoint(index):
    with pytest.raises(rec.RecordingError):RecordingDebugger(make()).toggle_breakpoint(index)

@pytest.mark.parametrize('limit',[0,-1,10001,False])
def test_invalid_step_budget(limit):
    with pytest.raises(rec.RecordingError):RecordingDebugger(make()).advance(limit)

def test_real_sample_debugger_exact():
    p=Path('/mnt/data/fem raid(2).rec')
    if not p.exists():pytest.skip('Maintainer private sample not distributed')
    raw=p.read_bytes();r=rec.parse(raw);d=RecordingDebugger(r)
    observed=[]
    while not d.done:observed.append(d.step())
    assert observed==list(r.events) and d.elapsed_ms==90187 and len(observed)==372
    assert d.snapshot()['held_keys']==d.snapshot()['held_buttons']==()
    assert r.raw()==raw and rec.decode(r.encoded()).raw()==raw

def test_slow_final_dispatch_aborts_and_releases():
    r=rec.parse(rec.RECORD.pack(0x200,1,2,0,0));t=[0.];released=[]
    with pytest.raises(rec.RecordingError,match='dispatch completed'):
        rec.playback(r,lambda e:t.__setitem__(0,.2),lambda:True,lambda:released.append(True),clock=lambda:t[0])
    assert released==[True]

@pytest.mark.parametrize('value',[float('nan'),float('inf'),-1])
def test_invalid_timing_budget(value):
    with pytest.raises(rec.RecordingError):rec.playback(make(),lambda e:None,lambda:True,lambda:None,max_late=value)

@pytest.mark.parametrize('size',[(0,768),(1920,1080.0),(99999,1080),(1920,), (320,240)])
def test_invalid_converter_target(size):
    with pytest.raises(rec.RecordingError):rec.convert(make(),(1366,768),size)

def watch_env():
    watch=dict(started=1.,departed=True,clear=0,chest_streak=0,result_streak=0,chest_ready=False,result_ready=False,hybrid=True)
    e=load(['recording_result_observer','recording_handoff_ready'],dict(state={'recording_watch':watch},_retry_inside_panel=lambda *a:True,
        recording_result_heading=lambda f:f=='result',female_finish_button=lambda f:f=='chest'))
    return e,watch

def test_hybrid_distinct_frames_and_expired_evidence():
    e,w=watch_env();obs=e['recording_result_observer'];ready=e['recording_handoff_ready']
    obs('result',HIT,True,1.1);obs('result',HIT,True,1.1)
    assert not ready(w,{},1.1)
    obs('result',HIT,True,1.2);assert ready(w,{},1.3)
    assert not ready(w,{},3.3) and not ready(w,{},1.0)
    obs('result',HIT,True,4.0);assert not ready(w,{},4.0)
    obs('result',HIT,True,4.2);assert ready(w,{},4.2)
    obs('combat',None,True,4.3);assert not ready(w,{},4.3)

def test_chest_handoff_is_opt_in_and_never_original():
    e,w=watch_env();obs=e['recording_result_observer'];ready=e['recording_handoff_ready']
    obs('chest',None,True,1.1);obs('chest',None,True,1.2)
    assert not ready(w,{},1.2) and ready(w,{'recording_chest':'free'},1.2)
    w['hybrid']=False;assert not ready(w,{'recording_chest':'finish'},1.2)

@pytest.mark.parametrize('policy,expected',[('free',True),('finish',False)])
def test_initial_start_chest_policy(policy,expected):
    e,s,events,cnt=gate(['chest','completed','completed'],recovery=False)
    e['recording_wait_start']({'recording_start':'result','recording_chest':policy})
    assert events==[('finish',expected)] and cnt['retries']==0

def test_nonresult_recovery_chest_finishes_then_native_retry():
    e,s,events,cnt=gate(['chest','completed','completed','loading','hud'])
    e['recording_wait_start']({'recording_start':'hud','recording_chest':'free'})
    assert events==[('finish',False),'native_retry','recording_recovery_ready'] and cnt['retries']==1


def test_disabled_chest_policy_avoids_detection_work():
    e,w=watch_env();w['observe_chest']=False
    e['female_finish_button']=lambda f:pytest.fail('disabled chest should not match')
    e['recording_result_observer']('combat',None,True,1.1)
    assert not e['recording_handoff_ready'](w,{'recording_chest':'off'},1.1)


def test_pack_dependencies_and_collision_preflight(tmp_path):
    import thebums_macro_pack as packs
    images={'custom.png':b'custom','conflict.png':b'conflict'}
    assert packs.missing_dependencies(['custom.png','native.png','missing.png'],images,lambda n:n=='native.png')==['missing.png']
    mapping=packs.private_names(images)
    conflict=tmp_path/mapping['conflict.png'];conflict.write_bytes(b'other')
    with pytest.raises(rec.RecordingError,match='collision'):packs.install_images(tmp_path,images)
    assert conflict.read_bytes()==b'other' and not (tmp_path/mapping['custom.png']).exists()
    conflict.unlink();assert packs.install_images(tmp_path,images)==mapping
    assert packs.install_images(tmp_path,images)==mapping
    assert (tmp_path/mapping['custom.png']).read_bytes()==b'custom'


def test_pack_write_failure_rolls_back_new_only(tmp_path,monkeypatch):
    import thebums_macro_pack as packs
    images={'existing.png':b'a','new.png':b'b','fail.png':b'c'};mapping=packs.private_names(images)
    existing=tmp_path/mapping['existing.png'];existing.write_bytes(b'a')
    original=Path.open
    def fail(path,*args,**kw):
        if path.name==mapping['fail.png'] and args and args[0]=='xb':raise OSError('simulated disk failure')
        return original(path,*args,**kw)
    monkeypatch.setattr(Path,'open',fail)
    with pytest.raises(OSError):packs.install_images(tmp_path,images)
    assert existing.read_bytes()==b'a' and not (tmp_path/mapping['new.png']).exists()


def test_native_actions_use_bundled_retry_asset():
    tree=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='MacroEditorWindow')
    fn=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='native_actions')
    assert 'waitimage retry_text.png 30' in [n.value for n in ast.walk(fn) if isinstance(n,ast.Constant)]
    assert (ROOT/'image/retry_text.png').is_file()
