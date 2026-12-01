"""Offline tests for additive raid detection and strict recording integration."""
from pathlib import Path
import ast
import io
import struct
import zipfile
import cv2
import numpy as np
import pytest
from thebums_multires_raid import SupplementalRaidControls, SCALES
import thebums_recording as rec
import thebums_emoji_cache as emoji
from raid_vision import locate_raid_fast, locate_skip

ROOT=Path(__file__).resolve().parents[2]
TREE=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
def fn(name):return next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)
def run_fns(names,env):
    exec(compile(ast.Module(body=[fn(x) for x in names],type_ignores=[]),'main.py','exec'),env)
    return env

def assets(name):return str(ROOT/'image'/name)

def test_original_strong_never_consults_fallback():
    hit=(1720,980,.98,100,30)
    env=run_fns(['raid_skip_observation'],dict(raid_skip_text=lambda _:hit,legacy_raid_skip=lambda _:pytest.fail('weak'),supplemental_raid_match=lambda *_:pytest.fail('fallback')))
    assert env['raid_skip_observation'](None)==(hit,False)

def test_original_weak_keeps_debounce():
    env=run_fns(['raid_skip_observation'],dict(raid_skip_text=lambda _:None,legacy_raid_skip=lambda _:True,supplemental_raid_match=lambda *_:pytest.fail('fallback')))
    assert env['raid_skip_observation'](None)==(None,True)

def test_native_resolution_no_fallback():
    env=run_fns(['supplemental_raid_enabled','supplemental_raid_match'],dict(_adaptive_run_enabled=False,_scale=1.,override_path=lambda _:pytest.fail('fallback')))
    assert env['supplemental_raid_match'](None,'skip') is None

def test_weak_override_authoritative():
    import os
    env=run_fns(['supplemental_raid_enabled','supplemental_raid_match'],dict(_adaptive_run_enabled=True,_scale=.71,override_path=lambda name:name=='skip.png',RAID_SKIP_FILE='skip.png',LOW_FOLDER='low quality fix',os=os))
    assert env['supplemental_raid_match'](None,'skip') is None

@pytest.mark.parametrize('scale',SCALES[:2])
def test_compact_templates_require_chest_header(scale):
    obj=SupplementalRaidControls();frame=np.zeros((1080,1920,3),np.uint8)
    def place(name,x,y):
        img=cv2.resize(cv2.imread(assets('compat1366_'+name+'.png')),None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
        h,w=img.shape[:2];frame[y:y+h,x:x+w]=img
    place('finish',885,974)
    assert obj.find(frame,'finish',assets) is None
    place('header',890,80)
    assert obj.find(frame,'finish',assets)
    assert obj.find(frame,'attack_finish',assets)
    place('open',440,730)
    assert obj.find(frame,'open',assets,side='left')
    assert obj.find(frame,'open',assets,side='right') is None

def make_rec():
    t=0xfffffff0
    return rec.parse(b''.join(rec.RECORD.pack(m,l,h,(t+ms)&0xffffffff,123) for m,l,h,ms in [(0x200,820,575,0),(0x201,820,575,10),(0x202,820,575,20),(0x100,0x1245,0x12,40),(0x101,0x1245,0x12,90)]))

def test_rec_roundtrip_and_absolute_timing():
    r=make_rec();assert rec.decode(r.encoded())==r
    class Clock:
        t=0.
        def now(self):return self.t
        def sleep(self,dt):self.t+=dt
    c=Clock();log=[];released=[]
    def emit(e):log.append((e,c.t));c.t+=.001
    assert rec.playback(r,emit,lambda:True,lambda:released.append(1),clock=c.now,sleep=c.sleep)[0]==len(r.events)
    assert [e for e,t in log]==list(r.events)
    assert [t for e,t in log]==pytest.approx([e.elapsed_ms/1000 for e in r.events])
    assert released==[1]

def test_rec_hybrid_interrupt_releases_without_reorder():
    r=make_rec();clock=[0.];out=[];released=[]
    n,_,handoff=rec.playback(r,out.append,lambda:len(out)<2,lambda:released.append(1),clock=lambda:clock[0],sleep=lambda d:clock.__setitem__(0,clock[0]+d))
    assert (n,handoff,out,released)==(2,True,list(r.events[:2]),[1])

def test_rec_late_is_explicit_failure():
    r=make_rec();out=[];released=[];clock=[0.]
    def emit(e):out.append(e);clock[0]+=.2
    with pytest.raises(rec.RecordingError,match='late'):
        rec.playback(r,emit,lambda:True,lambda:released.append(1),clock=lambda:clock[0],sleep=lambda d:clock.__setitem__(0,clock[0]+d))
    assert len(out)==1 and released==[1]

@pytest.mark.parametrize('raw',[b'',b'abc',rec.RECORD.pack(0x20a,0,0,0,1),rec.RECORD.pack(0x100,0x1245,18,0,1)])
def test_rec_invalid_never_silently_dropped(raw):
    with pytest.raises(rec.RecordingError):rec.parse(raw)

def test_convert_copy_only():
    r=make_rec();before=r.raw();copy=rec.convert(r,(1366,768),(1920,1080))
    assert r.raw()==before and r.sha256!=copy.sha256
    assert [e.timestamp for e in copy.events]==[e.timestamp for e in r.events]
    assert copy.events[-2:]==r.events[-2:]

def test_pack_integrity():
    script='type: raid\npress 1\n'
    assert rec.read_pack(rec.make_pack(script))==script
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w') as z:z.writestr('../bad','bad')
    with pytest.raises(rec.RecordingError):rec.read_pack(out.getvalue())

def test_emoji_cache_no_second_network_call(tmp_path):
    ident=emoji.emoji_id('<:body:1566849647677407352>');assert ident=='1566849647677407352'
    ok,buf=cv2.imencode('.png',np.full((32,32,4),255,np.uint8));assert ok
    calls=[]
    def opener(req,timeout):calls.append(req.full_url);return io.BytesIO(buf.tobytes())
    p=emoji.fetch(tmp_path,ident,opener);assert p.is_file()
    assert emoji.fetch(tmp_path,ident,opener)==p and len(calls)==1
    assert emoji.fetch(tmp_path,'1566849590752186480',lambda *a,**k:io.BytesIO(b'<html>error')) is None

def test_native_image_reconnect_excludes_original_recording():
    e=run_fns(['image_reconnect_supported'],dict(settings={'family':'custom:test.tbmacro'},custom_native_meta=lambda:{'native_profile':'female'}))
    assert e['image_reconnect_supported']()
    e['custom_native_meta']=lambda:{'native_profile':'female','recording':'...'}
    assert not e['image_reconnect_supported']()

def test_result_recording_guard_waits_for_departure():
    watch={'started':0.,'departed':False,'clear':0,'chest_streak':0,'chest_ready':False,'result_streak':0,'result_ready':False,'hybrid':True}
    env=run_fns(['recording_result_observer'],dict(state={'recording_watch':watch},recording_result_heading=lambda frame:frame=='result',_retry_inside_panel=lambda *args:True,female_finish_button=lambda f:f=='chest'))
    obs=env['recording_result_observer'];obs('result',(1,2),True,1);assert not watch['departed']
    obs('loading',None,True,2);obs('loading',None,True,3);assert watch['departed']
    obs('chest',None,True,4);assert not watch['chest_ready'];obs('chest',None,True,5);assert watch['chest_ready']

def test_real_recording_if_available():
    path=Path('/mnt/data/fem raid(2).rec')
    if not path.exists():pytest.skip('Maintainer recording intentionally not bundled')
    raw=path.read_bytes();r=rec.parse(raw)
    assert len(r.events)==372 and r.duration_ms==90187 and r.raw()==raw
    assert rec.decode(r.encoded()).raw()==raw


def test_editable_copy_roundtrip_and_reject_unbalanced():
    r=make_rec();rows=rec.editable_rows(r)
    assert rec.edited_copy(rows,r.events[0].timestamp).raw()==r.raw()
    rows[3]=(rows[3][0],rows[3][1],rows[3][2],100,rows[3][4])
    assert rec.edited_copy(rows,r.events[0].timestamp).duration_ms>r.duration_ms
    rows.pop()
    with pytest.raises(rec.RecordingError):rec.edited_copy(rows)


def test_macro_pack_image_isolation_and_original_commands():
    import thebums_macro_pack as packs
    ok,buf=cv2.imencode('.png',np.zeros((20,20,3),np.uint8));assert ok
    raw=buf.tobytes();script='type: raid\nif find retry.png\n imgclick retry.png 1\nend\nlog find retry.png\n'
    restored,imgs=packs.read(packs.create(script,{'retry.png':raw}));assert restored==script
    mapping=packs.private_names(imgs);target=mapping['retry.png'];assert target!='retry.png'
    out=packs.remap_script(restored,mapping,lambda name:name)
    assert f'find {target}' in out and f'imgclick {target} 1' in out and 'log find retry.png' in out
    with pytest.raises(rec.RecordingError):packs.create(script,{'../retry.png':raw})
    assert packs.read(rec.make_pack(script))==(script,{})


def test_custom_benchmark_only_complete_versioned_sessions(tmp_path):
    from grid114.custom_benchmark import summarize
    from grid114.session_rates import reward_sessions
    from thebums_features import SessionHistory
    j=SessionHistory(tmp_path);family='custom:example.tbmacro';s=j.begin(family,{'macro_digest':'a'*64,'native_profile':'female'})
    j.record('mission_completed')
    j.record_reward_estimate(s,family,1,{'gold':100,'female_serum':1},profile_family='Female Raid')
    j.end('user_stopped')
    events=j.events();reward=reward_sessions(events)
    assert reward[s]['totals']=={'gold':100,'female_serum':1}
    groups=summarize(events,reward);assert groups[(family,'a'*64)]['completed']==1
    assert not summarize([e for e in events if e['kind']!='session_finished'])
    j.record_reward_estimate(s,family,2,{'gold':5})  # no explicit profile: rejected
    assert reward_sessions(j.events())[s]['totals']==reward[s]['totals']


def test_recording_guard_requires_result_and_retry():
    hit=((1000,800,.94,100,40),'normal')
    env=run_fns(['recording_guarded_result'],dict(recording_find_retry=lambda _:hit,recording_result_heading=lambda _:None))
    assert env['recording_guarded_result'](None) is None
    env['recording_result_heading']=lambda _:'completed';assert env['recording_guarded_result'](None)==hit
    env['recording_find_retry']=lambda _:None;assert env['recording_guarded_result'](None) is None


def test_compact_recording_title_only_positive():
    obj=SupplementalRaidControls();f=np.zeros((1080,1920,3),np.uint8)
    assert obj.result_heading(f,assets) is None
    tpl=cv2.resize(cv2.imread(assets('compat1366_result.png')),None,fx=SCALES[0],fy=SCALES[0],interpolation=cv2.INTER_CUBIC)
    h,w=tpl.shape[:2];f[210:210+h,750:750+w]=tpl
    assert obj.result_heading(f,assets)=='completed'


def test_real_recording_playback_clock_if_available():
    path=Path('/mnt/data/fem raid(2).rec')
    if not path.exists():pytest.skip('Maintainer recording intentionally not bundled')
    r=rec.parse(path.read_bytes());rows=[];clock=[0.];released=[]
    assert rec.playback(r,lambda e:rows.append((e,clock[0])),lambda:True,lambda:released.append(True),clock=lambda:clock[0],sleep=lambda d:clock.__setitem__(0,clock[0]+d))==(372,0.,False)
    assert [e for e,t in rows]==list(r.events)
    assert [t for e,t in rows]==pytest.approx([e.elapsed_ms/1000 for e in r.events])
    assert released==[True]
