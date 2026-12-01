"""Fresh installation and shared template preflight, without Tk or Windows input."""
import ast
from pathlib import Path
import os
import shutil
from types import SimpleNamespace
import pytest
import thebums_reconnect as rc

ROOT=Path(__file__).resolve().parents[2]
TREE=ast.parse((ROOT/'main.py').read_text(encoding='utf8'))
RAIDS=('Attack Titan Raid','Attack Titan Raid Blood Awakening','Female Raid')

def fn(name):
    return next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name==name)

def env_for(family='Female Raid', mode='public', code='', folder=None):
    e=dict(settings={'family':family,'reconnect':{'method':'image','server_mode':mode,'ps_code':code,'spots':{}}},
        OUTSKIRTS_FRITZ_KEY='Outskirts Fritz',COLOSSAL_RAIDS=RAIDS, image_rc=rc, os=os,
        image_reconnect_folder=lambda:str(folder or ROOT/'image'),
        override_path=lambda _:pytest.fail('image mode must not read local calibration'),
        reconnect_macro_tab=lambda:pytest.fail('image mode must not request coordinates'))
    exec(compile(ast.Module(body=[fn('image_reconnect_supported'),fn('reconnect_missing')],type_ignores=[]),'main.py','exec'),e)
    return e

@pytest.mark.parametrize('family',['Universal','Blood Awakening','Outskirts Fritz',*RAIDS])
@pytest.mark.parametrize('mode',['public','gamepass','ps_code'])
def test_fresh_install_uses_shared_bank(family,mode):
    e=env_for(family,mode,'test-code' if mode=='ps_code' else '')
    assert e['reconnect_missing']()==[]


def test_ps_code_only_required_for_private_code():
    assert env_for(mode='ps_code')['reconnect_missing']()==['Private Server Code']


def test_unsupported_family_has_explicit_method_hint():
    m=env_for(family='Shiki')['reconnect_missing']()
    assert len(m)==1 and 'Coordinate Recognition' in m[0]


def test_missing_or_corrupt_bank_reports_packaged_assets(tmp_path):
    folder=tmp_path/'Người dùng'/'image';folder.mkdir(parents=True)
    for f in (ROOT/'image').glob('rc_*.png'):shutil.copyfile(f,folder/f.name)
    assert not rc.missing_shared_templates(folder,raid=True)
    m=rc.ImageMatcher(str(folder));assert all(name in m.templates for name in rc.RAID_ASSETS)
    (folder/'rc_codes.png').write_bytes(b'invalid')
    (folder/'rc_vn_title.png').unlink()
    assert set(env_for(folder=folder)['reconnect_missing']())=={'rc_codes.png','rc_vn_title.png'}

@pytest.mark.parametrize('saved,has_override,want',[
    ({},False,'image'),({'method':'coordinates','spots':{}},False,'image'),
    ({'method':'coordinates','spots':{'pick_slot':None}},False,'image'),
    ({'method':'coordinates','spots':{'pick_slot':[1,2]}},False,'coordinates'),
    ({'method':'coordinates','method_selected':True},False,'coordinates'),
    ({'method':'coordinates','enabled':True},False,'coordinates'),
    ({'method':'coordinates'},True,'coordinates'),({'method':'image'},True,'image')])
def test_migrate_only_unused_defaults(saved,has_override,want):
    e=dict(override_path=lambda _:has_override,RECONNECT_ALL_IMAGES={'disconnect':'disconnect.png'})
    exec(compile(ast.Module(body=[fn('restored_reconnect_method')],type_ignores=[]),'main.py','exec'),e)
    assert e['restored_reconnect_method'](saved)==want


def test_default_is_image_and_stays_opt_in():
    n=next(n for n in TREE.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='DEFAULT_RECONNECT' for t in n.targets))
    e=dict(RECONNECT_CLICK_DELAY=2.5,RECONNECT_PLAY_DELAY=.5)
    exec(compile(ast.Module(body=[n],type_ignores=[]),'main.py','exec'),e)
    assert e['DEFAULT_RECONNECT']['method']=='image' and not e['DEFAULT_RECONNECT']['enabled']


def test_ui_hides_legacy_calibration_in_image_mode():
    cls=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='ReconnectConfigWindow')
    n=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='_render_image_mode')
    e={};exec(compile(ast.Module(body=[n],type_ignores=[]),'main.py','exec'),e)
    actions=[]
    frame=lambda key:SimpleNamespace(pack=lambda **kw:actions.append((key,'show')),pack_forget=lambda:actions.append((key,'hide')))
    s=SimpleNamespace(rc_method=SimpleNamespace(get=lambda:'image'),rc_server=SimpleNamespace(get=lambda:'public'),rc_image_options=frame('image'),rc_legacy_options=frame('legacy'),rc_code_container=frame('ps'))
    e['_render_image_mode'](s);assert actions==[('legacy','hide'),('image','show'),('ps','hide')]
    actions.clear();s.rc_method.get=lambda:'coordinates';e['_render_image_mode'](s)
    assert actions==[('image','hide'),('legacy','show')]
