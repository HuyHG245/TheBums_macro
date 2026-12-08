"""Built-in Optimized Raid: exact input parity, image gate and scheduler safety."""
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
import thebums_recording as rec
from thebums_attack_optimized import OPENING, SEISMIC, SHIFT_GAP_MS, action_record, OptimizedHumanHUD
from thebums_buff import BUFF_TEMPLATE_NAMES
from thebums_skill_scheduler import BloodSkillScheduler
from test_recording_retry_recovery import Clock, RetryFound, load

ROOT = Path(__file__).resolve().parents[2]
FAMILY = 'Attack Titan Raid Blood Awakening Optimized'


def test_embedded_cadence_and_private_record_parity():
    assert len(OPENING)==32 and len(SEISMIC)==24
    assert Counter(key for _,key,_,down in OPENING+SEISMIC if down)=={'d':2,'1':3,'2':3,'5':20}
    assert OPENING[-1][0]+SHIFT_GAP_MS+SEISMIC[-1][0]==30406
    assert all(e.hwnd==0 for e in action_record(OPENING+tuple((t+OPENING[-1][0]+SHIFT_GAP_MS,k,s,d) for t,k,s,d in SEISMIC)).events)
    source=Path('/mnt/data/attack_raid.rec')
    if not source.is_file():pytest.skip('Private recording not distributed')
    rows=rec.parse(source.read_bytes()).events
    actual=[(ms,k,s,d) for ms,k,s,d in OPENING]+[(ms+OPENING[-1][0]+SHIFT_GAP_MS,k,s,d) for ms,k,s,d in SEISMIC]
    expected=[(e.elapsed_ms-rows[78].elapsed_ms,chr(e.key()[0]).lower(),e.key()[1],e.message==0x100) for e in rows[78:134]]
    assert actual==expected


def synthetic_hud(scale, name, *, slot=2, dim=False):
    templates={k:cv2.imread(str(ROOT/'image'/f'buff_{k}.png')) for k in BUFF_TEMPLATE_NAMES}
    templates.update({k:cv2.imread(str(ROOT/'image'/f'optimized_{k}.png')) for k in ('chaos_slot2','chaos_guide')})
    det=OptimizedHumanHUD(templates)
    f=np.zeros((1080,1920,3),np.uint8);x,y=960,940
    for k,dx,dy in [('anchor5',168,0),('key3',0,40.5),('key4',84,40.5),(name,(slot-3)*84,0)]:
        im=det.template(k,scale); h,w=im.shape[:2]; xx=round(x+dx*scale-w/2); yy=round(y+dy*scale-h/2)
        f[yy:yy+h,xx:xx+w]=(im*.45).astype(np.uint8) if dim and k==name else im
    return det,f


@pytest.mark.parametrize('scale',[.75,1.,1.15])
@pytest.mark.parametrize('name',['chaos_slot2','chaos_guide'])
def test_chaos_slot2_at_scales(scale,name):
    det,frame=synthetic_hud(scale,name)
    assert det.entry_ready(frame)


@pytest.mark.parametrize('slot,dim',[(4,False),(2,True)])
def test_wrong_slot_and_dark_not_entry(slot,dim):
    det,frame=synthetic_hud(1.,'chaos_slot2',slot=slot,dim=dim)
    assert not det.entry_ready(frame)


def test_heatwave_ack_lock_priority_and_other_female_unchanged():
    args=dict(female_strict=True,female_visual_three=True,female_heat_lock=40.,female_fast_visual=True,female_heat_priority=True,female_repeat_ack_frames=2,enable_skill1=False)
    s=BloodSkillScheduler({'5':0.,'3':.75},0.,female_five_first=True,**args)
    assert s.priority==('4','5','3') and '1' not in s.ready_at
    def observe(t,h=True,five=True,three=True,hud=True):
        return s.observe(t,hud=hud,heatwave=h,seismic=five,skill3=three,observed_at=t)
    assert observe(0.)=='4';s.sent('4',0.)
    assert observe(.15) is None
    assert observe(.2,False)=='5'; assert s.female_heat_unlock_at==pytest.approx(40.2)
    s.sent('5',.2)
    assert observe(.4,False,False)=='3'
    assert observe(40.21)=='4'
    s.sent('4',40.21)
    assert observe(40.3,False) is None
    assert observe(40.4,False)=='5';assert s.female_heat_unlock_at==pytest.approx(80.4)
    assert BloodSkillScheduler({'5':0.,'3':.75},0.,**args).priority==('4','3','5')


@pytest.mark.parametrize('interrupt',[None,'focus','terminal','geometry'])
def test_stage_exact_dispatch_and_interrupt_releases(monkeypatch,interrupt):
    clock=Clock();sent=[];s={};area={'width':1920,'height':1080}
    original=rec.playback
    monkeypatch.setattr(rec,'playback',lambda r,e,c,release:original(r,e,c,release,clock=clock.monotonic,sleep=clock.sleep))
    api=SimpleNamespace(recording_focus_state=lambda _ : ('other','lost') if interrupt=='focus' and clock.t>=.04 else ('focused','ok'),backend=SimpleNamespace(geometry=lambda: {'width':1600} if interrupt=='geometry' and clock.t>=.04 else area))
    sender=SimpleNamespace(key=lambda vk,sc,flags:sent.append((clock.t,vk,sc,flags)))
    def hit():return ((0,0,.99,10,10),'normal','result',clock.t) if interrupt=='terminal' and clock.t>=.04 else None
    e=load(['optimized_play_stage'],dict(recording=rec,state=s,time=clock,cached_retry_hit=hit,_disconnect_template=None,tick=lambda **kw:None,grab_screen=lambda:'human',optimized_terminal_check=lambda f:None,attack_titan_skip_visible=lambda f:False,log=lambda s:None,RetryFound=RetryFound))
    if interrupt:
        with pytest.raises((RetryFound,rec.RecordingFocusLost)):e['optimized_play_stage'](OPENING,api,(1,2),area,sender)
        assert len(sent)==2 and sent[0][3]==0 and sent[-1][3]==2
    else:
        e['optimized_play_stage'](OPENING,api,(1,2),area,sender)
        assert len(sent)==len(OPENING)
        for actual,(ms,k,sc,down) in zip(sent,OPENING):
            assert actual[0]==pytest.approx(ms/1000,abs=.001) and actual[1:]==(ord(k.upper()),sc,0 if down else 2)


@pytest.mark.parametrize('frames,human,earliest,wanted',[(['skip','loading','human'],True,0.,'human'),(['human','colossal','human','colossal','colossal'],False,0.,'colossal'),(['colossal']*50,False,.2,'colossal')])
def test_image_gate(frames,human,earliest,wanted):
    clock=Clock();it=iter(frames);skip=[]
    def is_skip(f,auto_skip=False):
        if f=='skip':skip.append(auto_skip);return True
        return False
    det=SimpleNamespace(observe_skills=lambda f,**kw:(f=='colossal',None,None,None))
    e=load(['optimized_wait_marker'],dict(time=clock,tick=lambda **kw:None,grab_screen=lambda:next(it,'loading'),optimized_terminal_check=lambda f:None,attack_titan_skip_visible=is_skip,optimized_human_hud=lambda:SimpleNamespace(entry_ready=lambda f:f=='human')))
    assert e['optimized_wait_marker'](det,human=human,earliest=earliest,deadline=1.)==wanted
    assert clock.t>=earliest
    if 'skip' in frames:assert skip==[True]


@pytest.mark.parametrize("already_colossal",[False,True])
@pytest.mark.parametrize("entry_wait",[0.,2.5])
def test_built_in_handoff_and_chest_routing(already_colossal,entry_wait):
    clock=Clock();calls=[];s={};det=SimpleNamespace(observe_skills=lambda f:(f=="colossal",None,None,None));area={};target=(1,2)
    class Chest(Exception):pass
    api=SimpleNamespace(resolve=lambda:target,backend=SimpleNamespace(geometry=lambda:area),recording_input=lambda _:object())
    def gate(d,**kw):
        calls.append(('gate',kw));clock.t=max(clock.t,kw.get('earliest',0.));return 'colossal' if already_colossal or not kw.get('human') else 'human'
    def stage(rows,*a):calls.append(('stage',rows));clock.t+=rows[-1][0]/1000
    def combat(d,first):calls.append(('native',first));raise Chest
    e=load(['attack_optimized_routine'],dict(IS_WIN=True,_background_run_enabled=False,KEY_STRAFE_D='d',KEY_GRAB='1',KEY_ABILITY_1ST='2',KEY_ABILITY_2ND='3',KEY_ABILITY_3RD='4',KEY_ABILITY_LAST='5',KEY_RAID_SKIP='e',ColossalHUD=lambda *a:det,_raid_templates={},tv=lambda f,k:entry_wait if k=='raid_entry_wait' else .8,settings={'family':FAMILY},FAMILY_LABELS={FAMILY:FAMILY},_raid={},raid_phase=lambda *a:None,_guard_standard_input=lambda *a:None,_StandardFocusAPI=lambda:api,_monitor={'width':1920,'height':1080},optimized_wait_marker=gate,optimized_play_stage=stage,optimized_seismic_until_confirmed=lambda *a:calls.append(("seismic_ack",clock.t)),blood_colossal_priority=combat,AttackTitanChestFound=Chest,attack_titan_chests=lambda:calls.append('chest'),state=s,time=clock,recording=rec,log=lambda *a:None))
    e['attack_optimized_routine']()
    assert calls[0][1]['human'] is True
    assert calls[0][1]['allow_colossal'] is True
    if already_colossal:
        assert calls[1:]==[('seismic_ack',0.),('native',None),'chest']
    else:
        offset=1
        if entry_wait:
            assert calls[1]==('gate',{'human':True,'allow_colossal':True,'earliest':entry_wait})
            offset+=1
        assert calls[offset]==('stage',OPENING) and calls[offset+1]==('gate',{})
        assert calls[offset+2]==('seismic_ack',pytest.approx(8.484+entry_wait))
        assert calls[offset+3:]==[('native',None),'chest']


def test_builtin_family_and_config_and_guide_registration():
    from test_config_followup import TREE, assigned, function, load_nodes
    start=assigned('LOOT_SCAN_STEP').lineno;end=function('tv').lineno
    nodes=[assigned('RETRY_CLICK_TIME'),assigned('RETRY_CLICK_INTERVAL')]+[n for n in TREE.body if start<=n.lineno<=end]
    e={};load_nodes(nodes+[assigned('GUIDE_NAMES'),function('family_items'),function('family_valid'),function('family_is_raid')],e)
    e.update(settings={'family':FAMILY,'timings':{}},list_custom_macros=lambda:[])
    assert e['family_valid'](FAMILY) and e['family_is_raid'](FAMILY)
    assert FAMILY in e['ATTACK_FAMILIES'] and FAMILY not in e['LOCKED_BLOOD_FAMILIES']
    assert any(x[0]==FAMILY and x[1]==FAMILY for x in e['family_items']())
    assert e['tv'](FAMILY,'auto_skip_cutscene') is True
    assert e['tv'](FAMILY,'open_free_chest') is True and e['tv'](FAMILY,'open_chest2') is False
    path=ROOT/'guides'/('build_'+e['GUIDE_NAMES'][FAMILY]+'.txt')
    text=path.read_text()
    for item in ['Sparks of Black','Blood Awakening','Divine Decree','Shatterpoint','Quakestrike','Colossal Scars: Crit DMG%','Crystal Necklace: Crit DMG%']:
        assert item in text
    assert (ROOT/'guides/images/layout_attack_blood_optimized_before.png').is_file()


def test_optimized_entry_gate_skip_blocks_and_result_blocks():
    e=load(['raid_start_ready'],dict(settings={'family':FAMILY},ATTACK_BLOOD_KEY='Attack Blood',raid_skip_observation=lambda f:(f=='skip',False),attack_titan_start_icon_visible=lambda f:f in ('human','result'),female_retry_needs_exact=lambda f:False,find_retry=lambda f:None,attack_titan_auto_skip=lambda *a,**kw:None,recording_result_heading=lambda f:'failed' if f=='result' else None,_attack_skip={}))
    assert e['raid_start_ready']('human',continuous=True)
    assert not e['raid_start_ready']('skip',continuous=True)
    assert not e['raid_start_ready']('result',continuous=True)
    assert e['raid_start_ready']('human',reconnect=True)
