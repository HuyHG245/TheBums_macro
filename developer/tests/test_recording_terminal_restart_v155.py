"""Terminal failures must stop the old timeline and return to the normal start gate.
Private screenshot optional; simulated runtime never sends real Windows input.
"""
from pathlib import Path
from types import SimpleNamespace
import cv2
import pytest
import thebums_recording as rec
from test_recording_retry_recovery import Clock, HIT, RetryFound, load, gate
from test_recording_start_hotfix import env as vision_env
from thebums_raid_result import RaidResultDetector, FILES


@pytest.mark.parametrize('scenario', ['candidate', 'focus_loss', 'late_result'])
def test_failed_result_closes_hybrid_without_heatwatch(monkeypatch, scenario):
    r=rec.parse(b''.join(rec.RECORD.pack(*row) for row in [
        (0x200,820,550,0,0),(0x201,820,550,100,0),(0x202,820,550,200,0),
        (0x100,0x34,5,5000,0),(0x101,0x34,5,5050,0),
        (0x100,0x33,4,15000,0),(0x101,0x33,4,15050,0)]))
    clock=Clock();s={};actions=[];logs=[];cnt={'retries':0}
    area=dict(left=0,top=24,width=1366,height=704)
    def focus(_):return ('other','other PID') if scenario!='candidate' and clock.t>=6 else ('focused','ok')
    def screen():return 'failed' if clock.t>=(8 if scenario=='late_result' else 6) else 'combat'
    class Sender:
        def move(self,x,y):actions.append(('move',clock.t))
        def button(self,f):
            actions.append(('button',f,clock.t))
            if f==4:s['recording_watch']['departed']=True
        def key(self,vk,scan,flags):
            assert focus(None)[0]=='focused' or flags&2
            actions.append(('key',vk,flags,clock.t))
    api=SimpleNamespace(resolve=lambda:(1,2),u=None,recording_input=lambda size:Sender(),recording_focus_state=focus,
        backend=SimpleNamespace(geometry=lambda:area),pointer_on_target=lambda _:True,recording_pointer_at=lambda *a:True)
    playback=rec.playback
    def run_playback(r,emit,check,release):
        def observe():
            if scenario=='candidate' and screen()=='failed':s['recording_watch']['terminal_candidate']=clock.t
            return check()
        return playback(r,emit,observe,release,clock=clock.monotonic,sleep=clock.sleep)
    monkeypatch.setattr(rec,'playback',run_playback)
    e=load(['recording_check_monitor','recording_runtime','recording_handoff_ready'],dict(recording=rec,IS_WIN=True,
        _background_run_enabled=False,_monitor=dict(left=0,top=0,width=1366,height=768),_StandardFocusAPI=lambda:api,
        state=s,time=clock,_disconnect_template=None,log=logs.append,show=lambda *a:None,
        recording_guarded_result=lambda f:HIT if f=='failed' else None,recording_result_heading=lambda f:'failed' if f=='failed' else None,
        female_finish_button=lambda f:False,recording_start_retry_click=lambda *a,**k:pytest.fail('unexpected native retry'),
        counters=lambda:(cnt,),push_stats=lambda:None,mission_timeout=lambda:30,tick=lambda **kw:None,grab_screen=screen,
        RETRY_CONFIRM_DELAY=.1,RetryFound=RetryFound,recording_attack_shift_rescue=lambda *a:pytest.fail('terminal before native combat')))
    m=dict(type='raid',native_profile='attack',recording_start='result',recording_mode='hybrid',recording_heatwatch='off',
        recording=r.encoded(),recording_resolution='1366x768',recording_rescue='attack_shift')
    with pytest.raises(RetryFound):e['recording_runtime'](m)
    assert [a[1] for a in actions if a[0]=='key']==[52,52]
    assert cnt['retries']==1 and 'recording_input_active' not in s and 'recording_watch' not in s
    assert any('terminal restart enabled; Heatwave monitoring OFF' in x for x in logs)
    assert clock.t<10
    # The next result-owned cycle must wait for focus; no extra Retry click.
    nxt,st,events,cnt2=gate(['failed']*20,recovery=False)
    c=nxt['time'];nxt['recording']=rec;nxt['recording_check_monitor']=lambda size:None
    nxt['recording_foreground_ready']=lambda:c.t>=.5
    nxt['recording_wait_start'](m)
    assert c.t>=.5 and not events and cnt2['retries']==0 and not st['recording_cycle_departed']


def test_first_result_candidate_published_without_double_matching():
    watch=dict(started=1.,departed=True,clear=0,chest_streak=0,result_streak=0,result_ready=False,chest_ready=False,hybrid=True)
    e=load(['recording_result_observer','recording_handoff_ready'],dict(state={'recording_watch':watch},
        recording_result_heading=lambda f:pytest.fail('already verified by recording_guarded_result'),
        female_finish_button=lambda f:False,_retry_inside_panel=lambda *a:True))
    obs=e['recording_result_observer'];obs('failed',HIT,True,1.1,guarded=True)
    assert watch['terminal_candidate']==1.1 and not e['recording_handoff_ready'](watch,{},1.1)
    obs('failed',HIT,True,1.2,guarded=True);assert e['recording_handoff_ready'](watch,{},1.2)
    obs('combat',None,True,1.3,guarded=True);assert watch['terminal_candidate'] is None and watch['handoff'] is None


def test_original_result_screen_is_not_terminal_candidate():
    watch=dict(started=1.,departed=False,clear=0,chest_streak=0,result_streak=0,result_ready=False,chest_ready=False,hybrid=True)
    e=load(['recording_result_observer'],dict(state={'recording_watch':watch},recording_result_heading=lambda f:'failed',female_finish_button=lambda f:False))
    e['recording_result_observer']('failed',HIT,True,1.1,guarded=True)
    assert not watch.get('departed') and not watch.get('terminal_candidate')


def test_hybrid_scans_every_frame_but_native_guard_unchanged():
    state={'mission_t0':1.,'recording_watch':{'hybrid':True}}
    e=load(['_watchdog_scan_retry'],dict(state=state,time=Clock(),settings={'family':'custom:recording'}))
    scan=e['_watchdog_scan_retry'];assert scan(1) and scan(2)
    state['retry_processing']=True;assert not scan(1)
    state['retry_processing']=False;state.pop('recording_watch');assert not scan(1) and scan(2)


def test_real_retreat_failed_screen_is_verified():
    p=Path('/mnt/data/screen(2).webp')
    if not p.exists():pytest.skip('private screenshot not bundled')
    f=cv2.imread(str(p));assert f is not None
    root=Path(__file__).resolve().parents[2];e=vision_env()
    e['_raid_result_detector']=RaidResultDetector({k:cv2.imread(str(root/'image'/v)) for k,v in FILES.items()})
    assert e['recording_result_heading'](f)=='failed'
    assert e['recording_guarded_result'](f)[0][2]>=.92
