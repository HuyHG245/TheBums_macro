"""Recording start/Retry ownership and recovery; fake screens/clock/input, no game."""
from pathlib import Path
import ast
from types import SimpleNamespace
import pytest
import cv2
import numpy as np
import thebums_recording as rec

ROOT=Path(__file__).resolve().parents[2]
TREE=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
def fn(name):return next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)
def load(names, env):
    exec(compile(ast.Module(body=[fn(x) for x in names],type_ignores=[]),'main.py','exec'),env)
    return env
class Clock:
    t=0.
    def monotonic(self):return self.t
    def sleep(self,seconds):self.t+=seconds
class RetryFound(Exception):pass
HIT=((1100,800,.99,100,35),'normal')

def gate(frames,*,recovery=True,limit=3,click=True):
    clock=Clock();events=[];cnt={'retries':0};it=iter(frames);s={}
    if recovery:s.update(recording_recovery_pending=True,recording_recovery_deadline=limit)
    def next_frame():return next(it,'combat')
    def tick(**kw):assert s['recording_input_active'] and kw=={'scan_retry':False}
    def retry(hit,deadline):events.append('native_retry');return click
    def finish(free):events.append(('finish',free));raise RetryFound()
    e=dict(state=s,IS_WIN=True,_background_run_enabled=False,time=clock,tick=tick,grab_screen=next_frame,
        recording_guarded_result=lambda f:HIT if f in ('failed','completed') else None,
        recording_result_heading=lambda f:f if f in ('failed','completed') else None,
        female_finish_button=lambda f:f=='chest',recording_finish_chest=finish,RetryFound=RetryFound,
        female_human_ready=lambda f:f=='hud',raid_skip_observation=lambda f:(HIT if f=='cutscene' else None,False),
        legacy_raid_skip=lambda f:False,recording_start_retry_click=retry,counters=lambda:(cnt,),push_stats=lambda:None,
        set_status=lambda *a:None,set_step=lambda *a:None,show=lambda *a:None,log=lambda *a:None,
        session_history=lambda:SimpleNamespace(record=lambda *a,**k:events.append(a[0])))
    load(['recording_wait_start'],e)
    return e,s,events,cnt

@pytest.mark.parametrize('outcome',['failed','completed'])
def test_result_recording_recovery_waits_and_never_clicks_retry(outcome):
    e,s,events,cnt=gate(['hud','cutscene','combat',outcome,'combat',outcome,outcome])
    e['recording_wait_start']({'recording_start':'result'})
    assert events==['recording_recovery_ready'] and cnt['retries']==0
    assert s=={'recording_cycle_departed':False}

@pytest.mark.parametrize('origin,marker',[('cutscene','cutscene'),('hud','hud')])
def test_no_retry_recording_native_retry_owns_start(origin,marker):
    e,s,events,cnt=gate(['completed','completed','loading',marker],recovery=False)
    e['recording_wait_start']({'recording_start':origin})
    assert events==['native_retry'] and cnt['retries']==1 and s=={'recording_cycle_departed':True}

@pytest.mark.parametrize('origin,marker',[('cutscene','cutscene'),('hud','hud')])
def test_rejoin_already_at_declared_marker_no_native_retry(origin,marker):
    e,s,events,cnt=gate([marker]);e['recording_wait_start']({'recording_start':origin})
    assert events==['recording_recovery_ready'] and cnt['retries']==0

def test_recovery_chest_finish_only_then_verified_result():
    e,s,events,cnt=gate(['chest','completed','completed']);e['recording_wait_start']({'recording_start':'result'})
    assert events==[('finish',False),'recording_recovery_ready'] and cnt['retries']==0

def test_recovery_timeout_does_not_dispatch_recording():
    e,s,events,cnt=gate(['combat'],limit=.3)
    with pytest.raises(RuntimeError,match='timed out'):e['recording_wait_start']({'recording_start':'result'})
    assert not events and 'recording_input_active' not in s and s['recording_recovery_pending']

def test_nonresult_retries_failed_native_click_only_after_new_confirmation():
    e,s,events,cnt=gate(['completed']*26+['cutscene'],recovery=False,click=False)
    e['recording_wait_start']({'recording_start':'cutscene'})
    assert events==['native_retry','native_retry'] and cnt['retries']==0

def test_recovery_resets_interrupted_run_and_never_counts_warmup():
    events=[];s={'recording_recovery_enabled':True,'mission_t0':123,'fs2_started':2,'recording_watch':{},'recording_input_active':True,'reward_terminal_mission':3,'grid_mission':3}
    def rejoin(reason):
        assert s['mission_t0'] is None and s['fs2_started'] is None and not s['recording_cycle_departed']
        assert 'recording_watch' not in s and 'recording_input_active' not in s and 'reward_terminal_mission' not in s
        events.append(('rejoin',reason));return True
    e=load(['recording_reconnect_allowed','recording_recover'],dict(state=s,settings={'reconnect':{'enabled':True,'method':'image'}},IS_WIN=True,_background_run_enabled=False,
        time=Clock(),mission_timeout=lambda:180,release_all_keys=lambda:events.append('release'),reconnect_rejoin=rejoin,log=lambda _:None,
        session_history=lambda:SimpleNamespace(record=lambda kind,**kw:events.append((kind,kw['origin'])))))
    e['recording_recover']({'recording_start':'result','recording_reconnect':'on'},'disconnect')
    assert events==['release',('rejoin','disconnect'),('recording_recovery_started','result')]
    assert s['grid_mission']==3 and s['recording_recovery_pending'] and s['recording_recovery_deadline']==300

@pytest.mark.parametrize('meta,enabled,method,background',[({},True,'image',False),({'recording_reconnect':'on'},False,'image',False),({'recording_reconnect':'on'},True,'coordinates',False),({'recording_reconnect':'on'},True,'image',True)])
def test_reconnect_opt_in_and_standard_only(meta,enabled,method,background):
    e=load(['recording_reconnect_allowed'],dict(settings={'reconnect':{'enabled':enabled,'method':method}},IS_WIN=True,_background_run_enabled=background))
    assert not e['recording_reconnect_allowed'](meta)

@pytest.mark.parametrize('fresh,focus,expected',[(None,True,False),(HIT,False,False),(HIT,True,True)])
def test_start_retry_fresh_focus_gate(fresh,focus,expected):
    events=[];e=load(['recording_start_retry_click'],dict(state={},time=Clock(),tick=lambda **kw:None,chest_focus_game=lambda:True,
        frame_to_screen=lambda x,y:(x,y),pydirectinput=SimpleNamespace(moveTo=lambda *a:None,moveRel=lambda *a:None,click=lambda:events.append('click')),
        grab_screen=lambda:None,recording_guarded_result=lambda _:fresh,chest_pointer_safe=lambda *a:focus,log=lambda _:None))
    assert e['recording_start_retry_click'](HIT,3)==expected
    assert events==(['click'] if expected else [])

def test_recording_image_reconnect_explicit_policy():
    e=load(['image_reconnect_supported'],dict(settings={'family':'custom:rec'},custom_native_meta=lambda:{'native_profile':'female','recording':'raw','recording_reconnect':'on'}))
    assert e['image_reconnect_supported']()
    e['custom_native_meta']=lambda:{'native_profile':'female','recording':'raw'}
    assert not e['image_reconnect_supported']()

def test_invalid_reconnect_policy_rejected_and_bytes_preserved():
    raw=rec.RECORD.pack(0x200,820,575,12345,0)
    r=rec.parse(raw);meta={'recording':r.encoded(),'recording_resolution':'1366x768','type':'raid','native_profile':'female','recording_reconnect':'on'}
    for start in ('result','cutscene','hud'):
        meta['recording_start']=start
        assert rec.metadata(meta,[])[0].raw()==raw
    meta['recording_reconnect']='maybe'
    with pytest.raises(rec.RecordingError,match='policy'):rec.metadata(meta,[])

@pytest.mark.parametrize('scale',[.75,1.,1.15])
def test_existing_failed_title_gate_accepts_simulated_result(scale):
    def read(name):return cv2.imread(str(ROOT/'image'/name))
    e=load(['gold_mask','raid_terminal_heading'],dict(cv2=cv2))
    templates={k:e['gold_mask'](read('result_'+k+'.png')) for k in ('failed','completed')};e['_result_templates']=templates
    frame=np.zeros((1080,1920,3),np.uint8);tpl=cv2.resize(read('result_failed.png'),None,fx=scale,fy=scale)
    h,w=tpl.shape[:2];frame[220:220+h,850:850+w]=tpl
    assert e['raid_terminal_heading'](frame)=='failed'
