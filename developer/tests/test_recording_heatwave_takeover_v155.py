"""Recording-only watchdog and terminal ownership, with fake clock/input.
No Windows or Roblox interaction; private recording/screenshot not distributed.
"""
from types import SimpleNamespace
from pathlib import Path
import cv2
import pytest
import thebums_recording as rec
from test_recording_retry_recovery import load, Clock, HIT, RetryFound, gate
from test_recording_start_hotfix import env as vision_env
from thebums_skill_scheduler import BloodSkillScheduler


def test_lock_requires_visual_ack_and_spam_does_not_extend():
    w=rec.HeatwaveWatch(40,2)
    w.note_skill('4',1)
    assert not w.observe(1.2,True,False)
    assert w.unlock==0
    assert not w.observe(1.4,True,False)
    assert w.ack_count==1 and w.unlock==pytest.approx(41.4)
    for t in (2,3,4,5,6):w.note_skill('4',t)
    for t in range(7,41):assert not w.observe(t,True,True)
    assert w.unlock==pytest.approx(41.4)
    assert not w.observe(42,True,True)
    assert not w.observe(43,True,True)
    assert w.observe(44,True,True) and w.ready(44)


def test_missed_ack_does_not_claim_activation_and_stale_ready_is_not_eligible():
    w=rec.HeatwaveWatch(40,1)
    w.note_skill('4',1)
    for t in (1.5,2,3):assert not w.observe(t,True,True)
    assert w.ack_count==0 and w.unlock==0
    assert w.observe(4,True,True)
    assert not w.ready(6)
    assert not w.observe(6.5,False,None)
    assert not w.ready(6.5)


def test_cooldown_observed_after_shift_without_recorded_ack():
    w=rec.HeatwaveWatch(40,1)
    w.observe(1,True,False);w.observe(2,True,False)
    assert w.unlock==42 and w.ack_count==0
    for t in (3,4,5):assert not w.observe(t,True,True)


def test_metadata_validation_keeps_legacy_and_rejects_invalid_watchdog():
    r=rec.parse(rec.RECORD.pack(0x100,0x34,5,0,0)+rec.RECORD.pack(0x101,0x34,5,50,0))
    m=dict(type='raid',native_profile='attack',recording=r.encoded(),recording_resolution='1366x768',recording_start='result',recording_mode='hybrid')
    assert rec.metadata(m,[])[0].raw()==r.raw()
    assert rec.metadata(dict(m,recording_heatwatch='on'),[])[0].raw()==r.raw()
    for change in (dict(recording_mode='original'),dict(native_profile='female'),dict(recording_heatlock='nan'),dict(recording_heatgrace='0')):
        with pytest.raises(rec.RecordingError):rec.metadata(dict(m,recording_heatwatch='on')|change,[])


def make_runtime(monkeypatch, *, focus_loss=False, terminal_early=False):
    # A recorded Skill 4 at t=5, another skill at 15. The watchdog must not
    # hijack first ready before t=5, must respect lock, and must release
    # before fallback. A focus error must never continue the old timeline.
    rows=[(0x200,820,550,0,0),(0x201,820,550,100,0),(0x202,820,550,200,0),
          (0x100,0x34,5,5000,0),(0x101,0x34,5,5050,0),
          (0x100,0x33,4,15000,0),(0x101,0x33,4,15050,0)]
    r=rec.parse(b''.join(rec.RECORD.pack(*row) for row in rows));clock=Clock();s={};actions=[];logs=[];cnt={'retries':0}
    area=dict(left=0,top=24,width=1366,height=704)
    def focus(_):
        if focus_loss and 6<=clock.t<7:return 'other','different process'
        return 'focused','ok'
    class Sender:
        def move(self,x,y):actions.append(('move',clock.t))
        def key(self,vk,scan,flags):
            assert focus(None)[0]=='focused' or flags&2
            actions.append(('key',vk,flags,clock.t))
        def button(self,f):
            actions.append(('button',f,clock.t))
            if f==4:s['recording_watch']['departed']=True
    api=SimpleNamespace(resolve=lambda:(1,2),u=None,recording_input=lambda size:Sender(),recording_focus_state=focus,
        backend=SimpleNamespace(geometry=lambda:area),pointer_on_target=lambda _:True,recording_pointer_at=lambda *a:True)
    original=rec.playback
    def playback(r,emit,check,release):
        def observe_and_check():
            w=s['recording_watch']
            if w.get('departed'):
                # Captures at 250ms intervals. Cooldown is seen after first cast.
                stamp=round(int(clock.t*4)/4,2)
                heat=not 5.1<=stamp<6.1
                if stamp>=1:w['heat_sample']=(stamp,True,heat)
                if terminal_early and stamp>=7:w['handoff']=(stamp,'result')
            return check()
        return original(r,emit,observe_and_check,release,clock=clock.monotonic,sleep=clock.sleep)
    monkeypatch.setattr(rec,'playback',playback)
    def rescue(m,reason,guard):
        guard();assert 'recording_watch' not in s
        actions.append(('native',reason,clock.t));raise RetryFound()
    e=load(['recording_check_monitor','recording_runtime','recording_handoff_ready'],dict(recording=rec,IS_WIN=True,_background_run_enabled=False,_monitor={'left':0,'top':0,'width':1366,'height':768},_StandardFocusAPI=lambda:api,state=s,time=clock,_disconnect_template=None,log=logs.append,show=lambda *a:None,recording_guarded_result=lambda f:HIT if terminal_early and clock.t>=7 else None,recording_result_heading=lambda f:None,female_finish_button=lambda f:False,recording_start_retry_click=lambda *a,**k:pytest.fail('unexpected Retry'),counters=lambda:(cnt,),push_stats=lambda:None,mission_timeout=lambda:30,tick=lambda **kw:None,grab_screen=lambda:None,RETRY_CONFIRM_DELAY=.1,RetryFound=RetryFound,ColossalHUD=lambda *a:object(),_raid_templates={},tv=lambda *a:.8,ATTACK_BLOOD_KEY='Attack Blood',recording_attack_shift_rescue=rescue))
    meta=dict(type='raid',native_profile='attack',recording_start='result',recording_mode='hybrid',recording_heatwatch='on',recording_heatlock='3',recording_heatgrace='1',recording=r.encoded(),recording_resolution='1366x768')
    return lambda:e['recording_runtime'](meta),actions,logs,s,cnt


def test_recording_handoff_waits_for_planned_cast_then_lock(monkeypatch):
    run,actions,logs,s,cnt=make_runtime(monkeypatch)
    with pytest.raises(RetryFound):run()
    keys=[a for a in actions if a[0]=='key']; assert [a[1] for a in keys]==[52,52]
    assert keys[0][-1]==pytest.approx(5)
    assert actions[-1][0]=='native' and 'Heatwave Ready' in actions[-1][1]
    assert actions[-1][-1]>=9.5 and cnt['retries']==1
    assert 'recording_input_active' not in s and 'recording_watch' not in s
    assert any('cooldown confirmed' in l for l in logs)


def test_focus_interrupt_releases_and_rechecks_without_replaying(monkeypatch):
    run,actions,logs,s,cnt=make_runtime(monkeypatch,focus_loss=True)
    with pytest.raises(RetryFound):run()
    assert [a[1] for a in actions if a[0]=='key']==[52,52]
    assert actions[-1][0]=='native' and actions[-1][-1]>=7
    assert 'foreground restored' in actions[-1][1] and cnt['retries']==1


def test_terminal_preempts_watchdog(monkeypatch):
    run,actions,logs,s,cnt=make_runtime(monkeypatch,terminal_early=True)
    with pytest.raises(RetryFound):run()
    assert not any(a[0]=='native' for a in actions)
    assert cnt['retries']==1


def test_native_heatwave_first_then_453_and_finish():
    clock=Clock();actions=[]; logs=[];w=rec.HeatwaveWatch(40,1)
    def screen():return 'chest' if clock.t>2 else 'hud'
    class HUD:
        def observe_skills(self,frame,**kw):return True,True,True,True
    def finish(free,guard):guard();actions.append('finish');raise RetryFound()
    e=load(['recording_attack_shift_rescue'],dict(time=clock,log=logs.append,show=lambda *a:None,ColossalHUD=lambda *a:HUD(),_raid_templates={},tv=lambda *a:.1,ATTACK_BLOOD_KEY='Attack Blood',BloodSkillScheduler=BloodSkillScheduler,tick=lambda **k:None,grab_screen=screen,recording_guarded_result=lambda f:None,recording_result_heading=lambda f:None,female_finish_button=lambda f:f=='chest',recording_finish_verified=finish,mission_timeout=lambda:30,tap=lambda k:actions.append(k) or True,KEY_ABILITY_3RD='4',KEY_ABILITY_LAST='5',KEY_ABILITY_2ND='3',RetryFound=RetryFound,RETRY_CONFIRM_DELAY=.1))
    m=dict(type='raid',native_profile='attack',recording_start='result',recording_rescue='attack_shift',recording_chest='finish',_heatwave_monitor=w)
    with pytest.raises(RetryFound):e['recording_attack_shift_rescue'](m,'Heatwave Ready after lock; recording missed cast',lambda:None)
    assert actions[0]=='4' and actions[-1]=='finish' and set(actions[:-1])<=set('453')


def test_finish_waits_for_verified_retry_and_new_recording_gate(monkeypatch):
    import thebums_input
    clock=Clock();actions=[];s={};stage=['chest'];match=(960,930,.99,100,30)
    def click(*a,**kw):kw['guard']();actions.append('finish');stage[0]='failed';return True
    monkeypatch.setattr(thebums_input,'positioned_click',click)
    e=load(['recording_finish_verified'],dict(time=clock,state=s,show=lambda *a:None,tick=lambda **kw:None,grab_screen=lambda:stage[0],recording_guarded_result=lambda f:HIT if f=='failed' else None,recording_result_heading=lambda f:'failed' if f=='failed' else None,female_finish_button=lambda f:match if f=='chest' else None,frame_to_screen=lambda x,y:(x,y),pydirectinput=SimpleNamespace(original=object()),chest_pointer_safe=lambda *a:True,RetryFound=RetryFound,RETRY_CONFIRM_DELAY=.1,log=lambda *a:None))
    with pytest.raises(RetryFound):e['recording_finish_verified'](False,lambda:None)
    assert actions==['finish'] and not s['raid_chest_active']
    e,s,events,cnt=gate(['failed','failed'],recovery=False)
    e['recording_wait_start']({'recording_start':'result'})
    assert not events and not s['recording_cycle_departed']


def test_latest_private_retreat_result_and_retry():
    path=Path('/mnt/data/screen(1).webp')
    if not path.exists():pytest.skip('private screenshot not distributed')
    from thebums_raid_result import RaidResultDetector, FILES
    f=cv2.imread(str(path));assert f is not None
    f=cv2.resize(f,(1920,1080));e=vision_env()
    assert e['recording_guarded_result'](f)[0][2]>=.92
    root=Path(__file__).resolve().parents[2]
    assert RaidResultDetector({k:cv2.imread(str(root/'image'/v)) for k,v in FILES.items()}).classify(f)[0]=='failed'
