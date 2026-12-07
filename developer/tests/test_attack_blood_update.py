import ast
from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
from thebums_attack_blood import AttackBloodHUD
ROOT=Path(__file__).resolve().parents[2]
TREE=ast.parse((ROOT/'main.py').read_text())
def load(name,env):
    node=next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)
    exec(compile(ast.Module(body=[node],type_ignores=[]),'main.py','exec'),env)
    return env[name]
def detector():
    return AttackBloodHUD(*[cv2.imread(str(ROOT/'image'/f'{n}.png')) for n in ('flash_bang','attack_blood_anchor3','attack_blood_chaos','attack_blood_chaos_dark')])
def frame(h, dark=False, scale=1.):
    f=np.zeros((1080,1920,3),np.uint8)
    for n,dx in [('flash',-84),('anchor',0),('dark' if dark else 'chaos',84)]:
        t=h.template(n,scale);y=900;x=920+round(dx*scale);f[y:y+t.shape[0],x:x+t.shape[1]]=t
    return f
@pytest.mark.parametrize('scale',[.75,1.,1.15])
def test_hud_ready_dark_missing_and_global_dimming(scale):
    h=detector();f=frame(h,scale=scale);d=frame(h,True,scale)
    assert h.entry_ready(f) and h.chaos_state(f)=='ready'
    assert not h.entry_ready(d) and h.chaos_state(d)=='cooldown'
    assert h.chaos_state((d*.35).astype(np.uint8)) is None
    assert h.chaos_state(np.zeros_like(f)) is None
    d[:,900:1005]=0
    assert h.chaos_state(d) is None

@pytest.mark.parametrize('duration,flash_delay', [(3.,0.), (2.4,.25), (0.,0.)])
def test_opening_order_and_fresh_post_cast_cooldown(duration,flash_delay):
    calls=[];frames=iter(['entry','preexisting','ready','unknown','dark','unknown','dark','dark']);clock=[0.]
    def mono():clock[0]+=.1;return clock[0]
    config={'raid_entry_wait':duration,'flash_to_chaos_delay':flash_delay}
    hud=SimpleNamespace(locate=lambda f:True, flash_ready=lambda f:f=='entry',chaos_state=lambda f: {'preexisting':'cooldown','ready':'ready','dark':'cooldown'}.get(f))
    env=dict(ATTACK_BLOOD_KEY='blood',tv=lambda f,k: config[k],attack_blood_hud=lambda:hud,
        tick=lambda **kw:None,grab_screen=lambda:next(frames),check_colossal_chest=lambda *a,**kw:None,attack_titan_skip_visible=lambda f,**kw:False,
        time=SimpleNamespace(monotonic=mono,sleep=lambda _:None),raid_phase=lambda *a:None,
        attack_titan_directional_dash=lambda k,n:calls.append(k),attack_titan_wait=lambda t:calls.append(t),
        tap=lambda k:calls.append(k),KEY_STRAFE_D='D',KEY_ABILITY_1ST='2',KEY_ABILITY_3RD='4',log=lambda x:calls.append('verified') if 'CONFIRMED' in x else None)
    load('attack_blood_opening',env)()
    expected=([duration] if duration else [])+['D','2']
    if flash_delay:expected.append(flash_delay)
    expected += ['4','verified']
    assert calls==expected


def test_locked_start_never_launches_worker():
    from contextlib import nullcontext
    events=[]
    env=dict(_update_install_guard=nullcontext(),running=lambda:False,settings={'family':'Female Raid'},
        LOCKED_BLOOD_FAMILIES={'Female Raid','Blood Awakening'},log=lambda _:None,ev=SimpleNamespace(put=events.append))
    start=load('start_macro',env)
    for fam in ['Female Raid','Blood Awakening']:
        env['settings']['family']=fam;start()
    assert len(events)==2 and all(e[1]=='Locked Until Update' for e in events)

from thebums_buff import BuffHUD
from thebums_skill_scheduler import BloodSkillScheduler

def stable_detector():
    h=detector()
    h.stable_hud=BuffHUD.load(ROOT/'image')
    return h

def real_alternate_hud():
    f=np.zeros((1079,1919,3),np.uint8)
    path=ROOT/'developer/tests/fixtures/attack_blood/alternate_skill3_hud.png'
    if not path.exists():pytest.skip('Private HUD fixture overlay not installed')
    f[900:997,745:1177]=cv2.imread(str(path))
    return f

def test_real_screenshot_alternate_skill_three():
    f=real_alternate_hud()
    assert not detector().entry_ready(f)  # reproduces old production bug
    h=stable_detector()
    assert h.entry_ready(f) and h.chaos_state(f)=='ready'
    # Completely change Skill 3's interior, keeping its slot/key label.
    f[917:968,926:989]=0
    assert h.entry_ready(f)
    f[909:994,834:914]=0  # remove Flash only
    assert not h.entry_ready(f)
    assert h.chaos_state(f)=='ready'
    f[909:994,1086:1167]=0  # remove Shift anchor
    assert h.chaos_state(f) is None

def test_actual_hud_chaos_cooldown_without_skill3():
    f=real_alternate_hud();h=stable_detector()
    assert h.entry_ready(f)
    f[909:994,1002:1082]=h.templates['dark']
    assert h.chaos_state(f)=='cooldown'
    assert not h.entry_ready(f)
    f[909:994,1002:1082]=0
    assert h.chaos_state(f) is None

def test_attack_scheduler_has_no_skill_one_fallback():
    h=BloodSkillScheduler({'3':10.,'5':10.},0.,stable_for=0.,min_frames=1,enable_skill1=False)
    assert h.priority==('4','5','3') and '1' not in h.ready_at
    assert h.observe(0.,hud=True,heatwave=True)=='4';h.sent('4',0.)
    assert h.observe(.2,hud=True,heatwave=False)=='5';h.sent('5',.2)
    assert h.observe(.4,hud=True,heatwave=False)=='3';h.sent('3',.4)
    assert h.observe(.6,hud=True,heatwave=False) is None
    with pytest.raises(ValueError):h.sent('1',.7)
    assert BloodSkillScheduler({'3':1.,'5':1.,'1':1.},0.).priority==('4','5','3','1')

def test_video_real_cooldown_frame():
    path=ROOT/'developer/tests/fixtures/attack_blood/video_chaos_cooldown.png'
    if not path.exists():pytest.skip('Private HUD fixture overlay not installed')
    f=np.zeros((1078,1918,3),np.uint8)
    f[900:997,745:1177]=cv2.imread(str(path))
    h=stable_detector()
    assert h.chaos_state(f)=='cooldown'
    assert not h.entry_ready(f)

@pytest.mark.parametrize('scale',[.8,1.2])
def test_stable_hud_scaled_screenshot(scale):
    f=real_alternate_hud();h=stable_detector()
    crop=f[900:997,745:1177]
    c=cv2.resize(crop,None,fx=scale,fy=scale)
    f[:]=0
    y=995-c.shape[0];x=960-c.shape[1]//2
    f[y:y+c.shape[0],x:x+c.shape[1]]=c
    assert h.entry_ready(f)

def meteor_detector():
    stable=BuffHUD.load(ROOT/'image')
    return AttackBloodHUD(cv2.imread(str(ROOT/'image/flash_bang.png')), stable.templates['anchor5'],
        cv2.imread(str(ROOT/'image/attack_blood_meteoric_rain.png')), stable_hud=stable,
        alternate_flash=cv2.imread(str(ROOT/'image/attack_blood_flash_new.png')))

@pytest.mark.parametrize('scale',[.8,1.,1.2])
def test_updated_guide_layout_is_recognized(scale):
    layout=cv2.imread(str(ROOT/'guides/images/layout_attack_blood_before.png'))
    assert layout.shape==(130,616,3)
    layout=cv2.resize(layout,(415,87),interpolation=cv2.INTER_AREA)
    c=cv2.resize(layout,None,fx=scale,fy=scale)
    f=np.zeros((1079,1919,3),np.uint8)
    y=995-c.shape[0];x=960-c.shape[1]//2
    f[y:y+c.shape[0],x:x+c.shape[1]]=c
    h=meteor_detector()
    assert h.entry_ready(f) and h.chaos_state(f)=='ready'
    for x0,x1 in [(8,68),(176,236)]:
        f[y+round(8*scale):y+round(60*scale),x+round(x0*scale):x+round(x1*scale)]=0
    assert h.entry_ready(f)
    # Synthetic cooldown only: no real Meteoric Rain cooldown capture available.
    gx,gy,s=h.locate(f)
    _,patch=h.local(f,'chaos',gx+84*s,gy,s)
    region=patch[round(6*s):round(62*s),round(8*s):round(71*s)]
    region[:]=(region*.42).astype(np.uint8)
    assert h.chaos_state(f) is None  # dim alone is insufficient
    cv2.putText(patch,'12',(round(20*s),round(47*s)),cv2.FONT_HERSHEY_SIMPLEX,.65*s,(110,190,245),max(1,round(2*s)),cv2.LINE_AA)
    assert h.chaos_state(f)=='cooldown'
    patch[:]=0
    assert h.chaos_state(f) is None


def test_meteor_rejects_old_chaos_icon():
    h=meteor_detector(); old=detector()
    h.stable_hud=None
    # Legacy test geometry is anchored by slot 3, as in the historical tests.
    h.templates['anchor']=old.templates['anchor']
    for dark in (False,True):
        f=frame(old,dark)
        assert h.chaos_state(f) is None


def test_attack_three_visual_only_and_priority():
    h=BloodSkillScheduler({'3':6.,'5':10.},0.,stable_for=0.,min_frames=1,enable_skill1=False,visual_three=True)
    h.stage='first_visible';h.heat.value=False
    assert h.observe(0.,hud=True,heatwave=False,seismic=True,skill3=True)=='5'
    h.sent('5',0.)
    assert h.observe(.2,hud=True,heatwave=False,seismic=False,skill3=None) is None
    assert h.observe(.6,hud=True,heatwave=False,seismic=False,skill3=False) is None
    assert h.observe(.7,hud=True,heatwave=False,seismic=False,skill3=True)=='3'
    h.sent('3',.7)
    assert h.observe(1.0,hud=True,heatwave=False,seismic=False,skill3=True) is None
    assert h.observe(1.5,hud=True,heatwave=False,seismic=False,skill3=True)=='3'


def test_flash_entry_does_not_wait_for_chaos():
    h=detector(); f=frame(h,True)
    assert h.flash_ready(f) and not h.entry_ready(f)


def test_attack_three_available_during_five_input_guard():
    h=BloodSkillScheduler({'3':6.,'5':10.},0.,stable_for=0.,min_frames=1,enable_skill1=False,visual_three=True)
    h.stage='first_visible';h.heat.value=False
    assert h.observe(0.,hud=True,heatwave=False,seismic=True,skill3=True)=='5'
    h.sent('5',0.)
    assert h.observe(.2,hud=True,heatwave=False,seismic=True,skill3=True)=='3'
    h.stage='activation_pending';h.heat.value=True;h.attempted=False;h.retry_at=.2
    assert h.observe(.3,hud=True,heatwave=True,seismic=True,skill3=True)=='4'


def test_attack_ack_burst_has_no_heavy_work_between_positive_frames():
    calls=[]; seen=[None]; frames=iter(['entry','ready','dark1','dark2']); clock=[0.]
    def mono():clock[0]+=.01;return clock[0]
    def grab():
        seen[0]=next(frames);calls.append(('capture',seen[0]));return seen[0]
    cfg={'raid_entry_wait':3.,'flash_to_chaos_delay':0.}
    hud=SimpleNamespace(flash_ready=lambda f:f=='entry',chaos_state=lambda f:'ready' if f=='ready' else 'cooldown')
    env=dict(ATTACK_BLOOD_KEY='blood',tv=lambda f,k:cfg[k],attack_blood_hud=lambda:hud,
        tick=lambda **kw:calls.append(('tick',kw)),grab_screen=grab,check_colossal_chest=lambda *a,**kw:calls.append(('chest',seen[0],kw)),
        attack_titan_skip_visible=lambda *a,**kw:False,time=SimpleNamespace(monotonic=mono),raid_phase=lambda *a:None,
        attack_titan_directional_dash=lambda *a:None,attack_titan_wait=lambda *a:None,look_down=lambda *a,**kw:None,
        tap=lambda k:calls.append(('tap',k)),KEY_STRAFE_D='d',KEY_BACK='s',KEY_ABILITY_1ST='2',KEY_ABILITY_3RD='4',log=lambda s:None)
    load('attack_blood_opening',env)()
    after=calls[calls.index(('tap','4'))+1:]
    assert after==[('tick',{'scan_retry':False}),('capture','dark1'),('tick',{'scan_retry':False}),('capture','dark2')]

@pytest.mark.parametrize('template,minimum',[('raid_skip_text',.89),('skip',.84)])
@pytest.mark.parametrize('scale',[.7,1.,1.3])
def test_prepared_skip_exact_parity_and_no_stale_hit(template,minimum,scale):
    from raid_vision import AttackBloodSkipScanner, locate_raid_fast
    scanner=AttackBloodSkipScanner();t=cv2.imread(str(ROOT/'image'/f'{template}.png'));templates={'normal':t}
    f=np.zeros((1080,1920,3),np.uint8);p=cv2.resize(t,None,fx=scale,fy=scale);h,w=p.shape[:2];f[920:920+h,1600:1600+w]=p
    scanner.begin(f)
    try:
        a=scanner.match(f,templates,minimum)
        assert a is not None and a==locate_raid_fast(f,templates,(.65,.68,1.,1.),minimum)
    finally:scanner.end()
    f[:]=0  # even same ndarray object must be freshly preprocessed
    scanner.begin(f)
    try:assert scanner.match(f,templates,minimum) is None
    finally:scanner.end()


def test_fritz_and_attack_blood_dash_reuse_one_double_tap():
    calls=[]
    env=dict(settings={'family':'blood'},ATTACK_BLOOD_KEY='blood',tick=lambda **kw:calls.append(('tick',kw)),
        grab_screen=lambda:'frame',attack_blood_hud=lambda:SimpleNamespace(locate=lambda _:True),
        check_colossal_chest=lambda *a,**kw:calls.append(('chest',kw)),attack_titan_picture=lambda *a:None,
        log=lambda _:None,show=lambda *a:None,double_tap=lambda k:calls.append(('dash',k)))
    dash=load('attack_titan_directional_dash',env)
    dash('d','Right Dash 1/2');assert calls[-1]==('dash','d') and calls[-2]==('chest',{'fast':True,'quick_only':True})
    calls.clear();env['settings']['family']='fritz';dash('s','Back Dash 1/1')
    assert calls==[('tick',{'scan_retry':False}),('dash','s')]


def test_meteor_actual_raid_icon_pixels_preserved():
    icon=cv2.imread(str(ROOT/'guides/images/attack_blood_meteoric_rain.png'))
    full=cv2.imread(str(ROOT/'image/attack_blood_meteoric_rain.png'))
    assert icon.shape==(55,64,3)
    assert full.shape==(85,80,3)
    assert np.array_equal(full[5:60,9:73],icon)


@pytest.mark.parametrize('scale',[.8,1.,1.2])
def test_actual_meteor_icon_in_hud_and_synthetic_cooldown(scale):
    h=meteor_detector()
    layout=cv2.imread(str(ROOT/'guides/images/layout_attack_blood_before.png'))
    c=cv2.resize(layout,(415,87),interpolation=cv2.INTER_AREA)
    f=np.zeros((1079,1919,3),np.uint8)
    f[908:995,752:1167]=c
    x,y,s=h.locate(f)
    _,patch=h.local(f,'chaos',x+84*s,y,s)
    assert patch is not None
    # Insert exact in-raid pixels at the aligned slot, retaining the guide HUD.
    patch[:]=h.templates['chaos'] if patch.shape==h.templates['chaos'].shape else cv2.resize(h.templates['chaos'],(patch.shape[1],patch.shape[0]))
    crop=cv2.resize(f[908:995,752:1167],None,fx=scale,fy=scale)
    f[:]=0
    y=995-crop.shape[0]; x=960-crop.shape[1]//2
    f[y:y+crop.shape[0],x:x+crop.shape[1]]=crop
    h=meteor_detector()
    assert h.flash_ready(f) and h.chaos_state(f)=='ready'
    gx,gy,s=h.locate(f)
    _,patch=h.local(f,'chaos',gx+84*s,gy,s)
    region=patch[round(6*s):round(62*s),round(8*s):round(71*s)]
    region[:]=(region*.42).astype(np.uint8)
    assert h.chaos_state(f) is None
    cv2.putText(patch,'12',(round(20*s),round(47*s)),cv2.FONT_HERSHEY_SIMPLEX,.65*s,(110,190,245),max(1,round(2*s)),cv2.LINE_AA)
    assert h.chaos_state(f)=='cooldown'
    patch[:]=0
    assert h.chaos_state(f) is None
