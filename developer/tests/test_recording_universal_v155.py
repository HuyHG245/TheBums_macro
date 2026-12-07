"""Offline compatibility tests; synthetic EVENTMSG fixtures, no Windows input."""
from pathlib import Path
from types import SimpleNamespace
import pytest
import thebums_recording as rec
from thebums_recording_debugger import RecordingDebugger
from test_recording_retry_recovery import load, gate, Clock

ROOT=Path(__file__).resolve().parents[2]

def sample():
    rows=[(0x200,200,300,100,17),(0x100,0x4b25,0x4b,110,17),(0x101,0x4b25,0x4b,120,17),
          (0x104,0x38a5,0x38,130,17),(0x105,0x38a5,0x38,140,17),
          (0x100,0x5260,0x52,150,17),(0x101,0x5260,0x52,160,17),
          (0x100,0x27ba,0x27,170,17),(0x101,0x27ba,0x27,180,17),
          (0x201,200,300,190,17),(0x202,200,300,200,17),(0x203,200,300,220,17),(0x202,200,300,230,17)]
    return rec.parse(b''.join(rec.RECORD.pack(*row) for row in rows))

@pytest.mark.parametrize('kind,profile,start',[('raid','female','result'),('raid','attack','result'),('raid','attack','hud'),('raid','attack','cutscene'),('mission','mission','result'),('mission','mission','hud'),('mission','legacy','manual'),('raid','legacy','manual')])
def test_profiles_and_lossless_roundtrip(kind,profile,start):
    r=sample();meta=dict(type=kind,native_profile=profile,recording_start=start,recording=r.encoded(),recording_resolution='1366x768')
    assert rec.metadata(meta,[])[0].raw()==r.raw()
    assert rec.edited_copy(rec.editable_rows(r),r.events[0].timestamp).raw()==r.raw()
    d=RecordingDebugger(r);assert d.advance()=='finished';assert not d.keys and not d.buttons

@pytest.mark.parametrize('patch',[{'recording_mode':'hybrid'},{'recording_chest':'free'},{'recording_reconnect':'on'}])
def test_manual_cannot_enable_native_actions(patch):
    meta=dict(type='mission',native_profile='legacy',recording_start='manual',recording=sample().encoded(),recording_resolution='1366x768',**patch)
    with pytest.raises(rec.RecordingError,match='Manual playback'):rec.metadata(meta,[])

@pytest.mark.parametrize('patch',[{'native_profile':'attack'},{'recording_start':'cutscene'},{'recording_chest':'free'},{'native_profile':'legacy'}])
def test_invalid_mission_combinations(patch):
    meta=dict(type='mission',native_profile='mission',recording_start='result',recording=sample().encoded(),recording_resolution='1366x768');meta.update(patch)
    with pytest.raises(rec.RecordingError):rec.metadata(meta,[])

@pytest.mark.parametrize('profile,kind',[('attack','raid'),('mission','mission')])
def test_hud_gate_routes_by_recording_profile(profile,kind):
    e,s,events,cnt=gate(['combat','hud'],recovery=False)
    e['female_human_ready']=lambda f:pytest.fail('Female HUD used for another profile')
    e['recording_profile_ready']=lambda f,p:p==profile and f=='hud'
    e['recording_wait_start'](dict(native_profile=profile,type=kind,recording_start='hud'))
    assert not events and cnt['retries']==0

@pytest.mark.parametrize('vk,expected',[(0x25,1),(0xa5,1),(0x6f,1),(0x60,0),(0xba,0),(0x41,0)])
def test_windows_key_flags(vk,expected):
    assert rec.key_flags(vk,True)==expected and rec.key_flags(vk,False)==expected|2


def test_manual_wait_focus_grace_and_stop():
    clock=Clock();s={};logs=[]
    e=load(['recording_wait_manual'],dict(time=clock,state=s,log=logs.append,set_status=lambda *a:None,set_step=lambda *a:None,show=lambda *a:None,recording_foreground_ready=lambda:clock.t>=.5))
    e['recording_wait_manual']();assert clock.t>=2.5 and 'recording_input_active' not in s
    s['quit']=True
    with pytest.raises(SystemExit):e['recording_wait_manual']()
    assert 'recording_input_active' not in s


def test_manual_runtime_dispatch_and_cleanup(monkeypatch):
    clock=Clock();events=[];s={};r=sample();area={'left':0,'top':24,'width':1366,'height':704}
    u=SimpleNamespace(keybd_event=lambda vk,scan,flags,extra:events.append(('key',vk,scan,flags)),SetCursorPos=lambda x,y:events.append(('move',x,y)) or True,mouse_event=lambda flags,*a:events.append(('mouse',flags)))
    api=SimpleNamespace(resolve=lambda:123,valid=lambda target:True,focused=lambda target:True,pointer_on_target=lambda target:True,u=u,backend=SimpleNamespace(geometry=lambda:dict(area)))
    api.recording_input=lambda size:SimpleNamespace(move=u.SetCursorPos,key=lambda vk,scan,flags:u.keybd_event(vk,scan,flags,0),button=lambda flags:u.mouse_event(flags,0,0,0,0))
    api.recording_pointer_at=lambda target,x,y:api.pointer_on_target(target)
    original=rec.playback
    monkeypatch.setattr(rec,'playback',lambda r,emit,check,release:original(r,emit,check,release,clock=clock.monotonic,sleep=clock.sleep))
    e=load(['recording_check_monitor','recording_runtime'],dict(recording=rec,IS_WIN=True,_background_run_enabled=False,_monitor={'left':0,'top':0,'width':1366,'height':768},_StandardFocusAPI=lambda:api,state=s,time=clock,_disconnect_template=None,log=lambda *a:None,counters=lambda:pytest.fail('Manual counts Raid/Mission'),tick=lambda **kw:pytest.fail('Manual runs native actions')))
    meta=dict(type='mission',native_profile='legacy',recording_start='manual',recording=r.encoded(),recording_resolution='1366x768')
    e['recording_runtime'](meta)
    assert ('key',0x25,0x4b,1) in events and ('key',0x25,0x4b,3) in events
    assert [v for v in events if v[0]=='mouse']==[('mouse',2),('mouse',4),('mouse',2),('mouse',4)]
    assert not s


def test_unknown_mouse_encoding_is_not_silently_discarded():
    with pytest.raises(rec.RecordingError,match='unsupported message 0x20a'):rec.parse(rec.RECORD.pack(0x20a,0,0,100,0))


def test_attack_profile_both_hud_routes():
    import cv2
    import numpy as np
    from thebums_buff import BuffHUD
    def image(name):return cv2.imread(str(ROOT/'image'/name))
    seen=[]
    e=load(['recording_profile_ready'],dict(_recording_attack_hud_cache=(None,None),_attack_start_template={},BuffHUD=BuffHUD,
        load_template=image,ATTACK_BLOOD_START_FILE='flash_bang.png',custom_profile_ready=lambda f,p:seen.append(p) or bool(f[0,0,0])))
    c=cv2.resize(cv2.imread(str(ROOT/'guides/images/layout_attack_blood_before.png')),(415,87),interpolation=cv2.INTER_AREA)
    f=np.zeros((1080,1920,3),np.uint8);f[909:996,752:1167]=c
    assert e['recording_profile_ready'](f,'attack') and not seen
    blank=np.zeros_like(f)
    assert not e['recording_profile_ready'](blank,'attack') and seen==['attack']
    blank[0,0,0]=1;assert e['recording_profile_ready'](blank,'attack') and seen==['attack','attack']
    assert e['recording_profile_ready'](blank,'mission') and seen[-1]=='mission'
