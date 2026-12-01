import ast
import time
from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
from thebums_buff import BuffHUD, BuffSequence
from thebums_vn_popup import locate
from thebums_compatibility import compact_match,compact_capture
from thebums_reconnect import ImageMatcher, REGIONS, Match, ImageReconnectFlow
ROOT=Path(__file__).resolve().parents[2]
IM=ROOT/'image'; FIX=Path(__file__).parent/'fixtures'/'buff_compact'
TREE=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
def func(name):return next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)
def load(name,env):
    exec(compile(ast.Module(body=[func(name)],type_ignores=[]),'main.py','exec'),env);return env[name]
def normalize(f,w=1366,h=768):
    return cv2.resize(cv2.resize(f,(w,h),interpolation=cv2.INTER_AREA),(round(w*1080/h),1080),interpolation=cv2.INTER_CUBIC)

def hud_frame():return cv2.imread(str(FIX/'human_hud.png'))

def darken(frame,slot):
    f=frame.copy();x={1:759,2:843}[slot];f[913:970,x:x+65]=(f[913:970,x:x+65]*.35).astype(np.uint8);return f

@pytest.mark.parametrize('size',[(1919,1079),(1366,768),(1280,720)])
def test_human_hud_real_ready_and_simulated_cooldowns(size):
    b=BuffHUD.load(IM);f=hud_frame()
    assert b.observe(normalize(f,*size))==('ready','ready')
    assert b.observe(normalize(darken(f,1),*size))==('cooldown','ready')
    assert b.observe(normalize(darken(darken(f,1),2),*size))==('cooldown','cooldown')
    assert b.observe(normalize((f*.35).astype(np.uint8),*size))==(None,None)
    assert b.observe(np.zeros((1080,1920,3),np.uint8))==(None,None)

def test_crop_client_area_human_hud():
    b=BuffHUD.load(IM);f=hud_frame()[23:1032,:]
    q=cv2.resize(f,None,fx=1080/f.shape[0],fy=1080/f.shape[0]);assert b.observe(q)==('ready','ready')

def test_buff_sequence_advances_on_first_verified_post_press_cooldown():
    b=BuffSequence(); assert b.observe(('cooldown','ready'),0) is None
    assert b.observe(('ready','ready'),1)==1; b.sent(1,1)
    assert b.observe(('ready','ready'),1.02) is None
    assert b.observe(('cooldown','ready'),1.06)==2
    b.sent(2,1.06)
    assert b.observe(('cooldown','cooldown'),1.08) is None and not b.done
    assert b.observe(('cooldown','cooldown'),1.12) is None and b.done

def test_buff_retry_only_when_ready():
    b=BuffSequence();assert b.observe(('ready','ready'),0)==1;b.sent(1,0)
    assert b.observe((None,'ready'),2) is None
    assert b.observe(('ready','ready'),2.1)==1
    assert b.stage==0

def test_native_buff_loop_emits_one_then_two_no_extra_skill():
    frames=iter([('ready','ready'),('cooldown','ready'),('cooldown','cooldown')]);pressed=[];n=[0]
    def clock():n[0]+=.1;return n[0]
    env=dict(BuffSequence=BuffSequence,_female_buff_hud=SimpleNamespace(geometry=None,observe=lambda f:f),
        KEY_GRAB='1',KEY_ABILITY_1ST='2',time=SimpleNamespace(monotonic=clock,sleep=lambda _:None),
        tick=lambda **_:None,grab_screen=lambda:next(frames),attack_titan_skip_visible=lambda *a,**kw:False,
        check_colossal_chest=lambda *a,**kw:None,raid_phase=lambda *a:None,log=lambda _:None,tap=lambda k:pressed.append(k))
    load('female_buff_before_shift',env)(); assert pressed==['1','2']

@pytest.mark.parametrize('enabled',[False,True])
def test_native_raid_dispatch_preserves_old_route_and_shift_after_buff(enabled):
    order=[]; detector=object(); buff=object()
    env=dict(settings={'family':'Female Raid'},tv=lambda *a:0,FAMILY_LABELS={'Female Raid':'Female Raid'},_raid={},
        log=lambda _:None,raid_phase=lambda *a:None,female_buff_enabled=lambda:enabled,
        female_buff_before_shift=lambda:order.append('buff'),ColossalHUD=lambda *a:detector,_raid_templates={},
        _female_buff_hud=buff,blood_shift_until_confirmed=lambda *a:(order.append(('shift',a)) or 'frame'),
        blood_colossal_priority=lambda *a:order.append(('combat',a)),AttackTitanChestFound=RuntimeError)
    load('attack_titan_blood_routine',env)()
    assert order==(['buff',('shift',(detector,buff)),('combat',(detector,'frame'))] if enabled else [('shift',(detector,)),('combat',(detector,'frame'))])

@pytest.mark.parametrize('size',[(1919,1079),(1366,768),(1280,720)])
def test_vn_popup_and_window_close_negative(size):
    f=cv2.imread(str(FIX/'vn_modal.png'));g=normalize(f,*size)
    h=locate(g,IM);assert h and 680<h[0]<700 and 45<h[1]<65
    # Missing local close; add identical X at the window corner. No click.
    f[40:76,670:710]=f[80,680];t=cv2.imread(str(IM/'rc_vn_close.png'));a,b=t.shape[:2];f[0:a,-b:]=t
    assert locate(normalize(f,*size),IM) is None

def test_popup_does_not_match_gameplay_or_unanchored_x():
    assert locate(hud_frame(),IM) is None
    f=np.zeros((1080,1920,3),np.uint8);t=cv2.imread(str(IM/'rc_vn_close.png'));h,w=t.shape[:2];f[0:h,1920-w:]=t
    assert locate(f,IM) is None

def test_native_sampling_recovers_retry_on_real_mission_image():
    f=cv2.imread(str(Path(__file__).parent/'fixtures/windows_feedback/mission84.png'))
    q=normalize(f)[580:1040,670:1610];t=cv2.imread(str(IM/'retry_text.png'))
    raw=cv2.minMaxLoc(cv2.matchTemplate(q,t,cv2.TM_CCOEFF_NORMED))[1]
    assert raw<.92
    hit=compact_match(q,t,768/1080,threshold=.92)
    assert hit and hit[2]>=.92 and 1100<670+hit[0]<1175 and 780<580+hit[1]<850
    assert compact_match(q,t,1.,threshold=.92) is None
    assert compact_match(np.zeros_like(q),t,768/1080,threshold=.92) is None

@pytest.mark.parametrize('name',['codes','ps_input','generate','slot_a','select','play_small','lobby','play_large','missions','outskirts','create','start'])
def test_compact_reconnect_controls_roi(name):
    m=ImageMatcher(str(IM));m.native_scale=lambda:768/1080
    t=m.templates[name];h,w=t.shape[:2];l,top,r,b=REGIONS[name]
    x,y=round(1920*(l+r)/2),round(1080*(top+b)/2)
    f=np.full((1080,1920,3),35,np.uint8)
    if name=='ps_input':f[y-26:y+26,x-100:x+100]=255
    f[y-h//2:y-h//2+h,x-w//2:x-w//2+w]=t
    hit=m.find(normalize(f),name)
    assert hit and max(abs(hit.x-x),abs(hit.y-y))<=5

@pytest.mark.parametrize('scale',[768/1080,720/1080,1.])
def test_coordinate_transform_legacy_and_client(scale):
    e=dict(_capture_rect={'left':23,'top':45,'width':1366,'height':768},_monitor={'left':0,'top':0,'width':1366,'height':768},
           _adaptive_run_enabled=True,_scale=scale,IS_WIN=True,_background_run_enabled=False,
           compat=SimpleNamespace(geometry_current=lambda a,b:a==b),roblox_area=lambda:{'left':23,'top':45,'width':1366,'height':768})
    fn=load('frame_to_screen',e); assert fn(100,200)==(int(23+100*scale),int(45+200*scale))
    e['_adaptive_run_enabled']=False;assert fn(100,200)==(int(100*scale),int(200*scale))

def test_ps_entry_requires_disappearance_and_two_generate_frames():
    # Real state machine, simulated images. Generate is visible before typing.
    hit=Match('ps_input',100,950,.95,91,16);gen=Match('generate',100,1000,.99,136,25)
    frames=iter([{'ps_input','generate'},{'ps_input','generate'},{'generate'},{'generate'}]);events=[]
    m=SimpleNamespace(find=lambda frame,key:({'ps_input':hit,'generate':gen}[key] if key in frame else None))
    flow=ImageReconnectFlow(m,lambda:next(frames),lambda x:events.append(('click',x.name)),lambda:None,lambda _:False,lambda *a:None,lambda _:events.append(('type',)),lambda _:False,server_mode='ps_code',ps_code='test')
    flow._wait_for=lambda name,**_:hit;flow._sleep=lambda _:None
    assert flow._step(1,2,'Enter PS Code','ps_input','generate')
    assert events==[('click','ps_input'),('type',)]


def video_hud(name):
    f=np.zeros((1080,1920,3),np.uint8)
    f[900:1000,740:1175]=cv2.imread(str(FIX/f'video_{name}.png'))
    return f

@pytest.mark.parametrize('size',[(1920,1080),(1366,768),(1280,720)])
def test_actual_countdown_overlay_and_linked_skill_cooldowns(size):
    b=BuffHUD.load(IM)
    for name,expected in [('ready',('ready','ready')),('black_cd_skill3_cd',('cooldown','ready')),
                          ('founder_cd_skill4_cd',('ready','cooldown')),('founder_cd_later',('ready','cooldown'))]:
        f=normalize(video_hud(name),*size)
        assert b.observe(f)==expected
        assert b.entry_ready(f)==(expected[0]=='ready')
    assert b.observe(np.zeros_like(f))==(None,None)


def test_both_linked_skills_dark_does_not_invalidate_geometry():
    b=BuffHUD.load(IM); f=video_hud('black_cd_skill3_cd')
    other=video_hud('founder_cd_skill4_cd')
    # Composite is synthetic; actual linked cooldown crops come from video.
    f[910:972,830:920]=other[910:972,830:920]
    f[910:972,1000:1085]=other[910:972,1000:1085]
    assert b.observe(f)==('cooldown','cooldown')
    f[915:971,1096:1161]=0
    assert b.observe(f)==(None,None)


def test_female_entry_marker_independent_of_buff_option():
    b=BuffHUD.load(IM)
    fn=load('female_human_ready',{'_female_buff_hud':b})
    assert fn(video_hud('ready'))
    assert not fn(video_hud('black_cd_skill3_cd'))
    assert not fn(np.zeros((1080,1920,3),np.uint8))


def test_attack_raid_gate_still_uses_acoustic_marker():
    env=dict(settings={'family':'Attack Titan Raid'},find_retry=lambda _:None,
             raid_intro_clear=lambda _:True, female_human_ready=lambda _:False,
             attack_titan_start_icon_visible=lambda _:True,attack_titan_auto_skip=lambda _:None)
    assert load('raid_start_ready',env)(object())
