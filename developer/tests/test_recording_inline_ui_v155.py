"""Tk widget integration, with a mock Settings owner and real parser; no real input."""
import ast
import re
import os
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from tkinter import font as tkfont
from pathlib import Path
from types import SimpleNamespace
import pytest
from test_studio_v154 import env, TREE
from test_recording_universal_v155 import sample

@pytest.fixture
def editor(env, monkeypatch, tmp_path):
    try:root=tk.Tk()
    except tk.TclError:pytest.skip('Tk display unavailable; use xvfb-run')
    root.geometry('610x540')
    class Page(tk.Frame):
        def __init__(self, owner):super().__init__(root)
        def title(self, text):pass
        def deiconify(self):self.pack(fill='both',expand=True)
        def lift(self):pass
    app=SimpleNamespace(BG='#111111',CARD='#222222',LOGBG='#181818',SUB='#999999',TEXT='#eeeeee',BORDER='#444444',ACCENT='#e0b55d',ACCENT_BG='#444444',ACCENT_TEXT='#ffffff',FIELD_HOVER='#333333',FONT='TkDefaultFont')
    def switch(parent,*a,**kw):
        row=tk.Frame(parent);row.pack(fill='x');return row
    env.update(tk=tk,ttk=ttk,tkfont=tkfont,filedialog=filedialog,messagebox=messagebox,simpledialog=simpledialog,os=os,App=app,APP_NAME='The Bums',SettingsSubpage=Page,switch_row=switch)
    cls=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='MacroEditorWindow')
    exec(compile(ast.Module(body=[cls],type_ignores=[]),'editor','exec'),env)
    klass=env['MacroEditorWindow'];klass.fill_syntax=lambda self:None;klass.highlight=lambda self:None
    owner=SimpleNamespace(flat_button=lambda p,t,c:ttk.Button(p,text=t,command=c),winfo_rootx=lambda:0,winfo_rooty=lambda:0)
    e=klass(owner);root.update()
    path=tmp_path/'example.rec';path.write_bytes(sample().raw())
    monkeypatch.setattr(filedialog,'askopenfilename',lambda **kw:str(path))
    monkeypatch.setattr(messagebox,'askyesno',lambda *a,**kw:True)
    monkeypatch.setattr(simpledialog,'askstring',lambda *a,**kw:pytest.fail('Unexpected recording option popup'))
    try:yield root,e,env,path
    finally:root.destroy()

def widgets(w):
    for child in w.winfo_children():
        yield child
        yield from widgets(child)

def btn(w, name):
    return next(x for x in widgets(w) if isinstance(x,ttk.Button) and x.cget('text')==name)

def test_inline_import_profile_and_save_draft(editor):
    root,e,env,path=editor
    e.import_tinytask();root.update()
    assert e._recording_view=='options'
    assert not e.text.winfo_ismapped()
    opts=e._recording_options
    assert opts['profile'].get()=='manual'
    assert opts['start'].get()=='manual'
    profile=next(x for x in widgets(e) if isinstance(x,ttk.Combobox) and str(x.cget('textvariable'))==str(e._recording_display['profile']))
    profile.set(e.RECORDING_CHOICES['profile']['attack']);profile.event_generate('<<ComboboxSelected>>');root.update()
    opts['start'].set('hud');opts['mode'].set('hybrid');opts['chest'].set('free');opts['reconnect'].set('on')
    assert e._commit_recording_options()
    meta,program,errors=env['parse_macro'](e.build_text()[1]);assert not errors
    assert meta['type']=='raid' and meta['native_profile']=='attack' and meta['recording_chest']=='free'
    assert meta['recording_reconnect']=='on' and env['recording'].decode(meta['recording']).raw()==path.read_bytes()
    opts['resolution'].set('bad');assert not e._commit_recording_options()
    assert env['parse_macro'](e.build_text()[1])[0]['recording_resolution']=='1366x768'
    opts['resolution'].set('1366x768');profile.set(e.RECORDING_CHOICES['profile']['mission']);profile.event_generate('<<ComboboxSelected>>');root.update()
    assert opts['chest'].get()=='off' and e._commit_recording_options()
    assert env['parse_macro'](e.build_text()[1])[0]['type']=='mission'
    profile.set(e.RECORDING_CHOICES['profile']['manual']);profile.event_generate('<<ComboboxSelected>>');root.update()
    assert opts['start'].get()=='manual' and opts['mode'].get()=='original' and opts['reconnect'].get()=='off'
    assert e._commit_recording_options()
    assert not any(isinstance(w,tk.Toplevel) for w in widgets(root))

def test_timeline_debugger_inline_and_original_export(editor,monkeypatch,tmp_path):
    root,e,env,path=editor;e.import_tinytask();root.update();e.recording_timeline();root.update()
    frame=e._recording_views['timeline'];assert e._recording_view=='timeline'
    tree=next(w for w in widgets(frame) if isinstance(w,ttk.Treeview));assert len(tree.get_children())==len(sample().events)
    btn(frame,'Step debugger').invoke();root.update();assert e._recording_view=='debugger'
    debug=e._recording_views['debugger'];btn(debug,'Step').invoke();btn(debug,'Continue').invoke();root.update()
    btn(debug,'Back to Timeline').invoke();root.update();assert e._recording_views['timeline'] is frame
    assert not any(isinstance(w,tk.Toplevel) for w in widgets(root))
    e.show_recording_options();root.update()
    out=tmp_path/'export.rec';monkeypatch.setattr(filedialog,'asksaveasfilename',lambda **kw:str(out));e.export_recording_original();assert out.read_bytes()==path.read_bytes()
    # Native script restoration does not leave hidden recording controls behind.
    e._studio_apply('name: script\ntype: mission\npress a\n');root.update();assert e._recording_shell is None and e.text.winfo_ismapped()

def test_save_and_reopen_recording_keeps_options_and_events(editor,tmp_path):
    root,e,env,path=editor
    from thebums_studio import VersionHistory,StudioError
    target=tmp_path/'recording.tbmacro'
    saved=[];settings={'family':''}
    def selected(key):settings['family']=key;saved.append(key)
    env.update(running=lambda:False,safe_macro_filename=lambda name:target.name,custom_dir=lambda:str(tmp_path),
        data_dir=lambda:str(tmp_path),VersionHistory=VersionHistory,StudioError=StudioError,
        CUSTOM_PREFIX='custom:',settings=settings,log=lambda *a:None,
        custom_filename=lambda key:target.name,custom_path=lambda key:str(target))
    owner=e.sw;owner.macro_saved=selected;owner.say=lambda *a,**kw:None
    e.import_tinytask();root.update()
    opts=e._recording_options
    profile=next(x for x in widgets(e) if isinstance(x,ttk.Combobox) and str(x.cget('textvariable'))==str(e._recording_display['profile']))
    profile.set(e.RECORDING_CHOICES['profile']['female']);profile.event_generate('<<ComboboxSelected>>');root.update()
    opts['start'].set('cutscene');opts['mode'].set('hybrid');opts['chest'].set('finish');opts['reconnect'].set('on')
    e.save();root.update();assert saved and target.exists()
    saved_meta,_,errors=env['parse_macro'](target.read_text());assert not errors
    assert saved_meta['native_profile']=='female' and saved_meta['recording_start']=='cutscene'
    assert env['recording'].decode(saved_meta['recording']).raw()==path.read_bytes()
    reopened=env['MacroEditorWindow'](owner,saved[0]);root.update()
    assert reopened._recording_view=='options'
    assert {k:reopened._recording_options[k].get() for k in ('profile','start','mode','chest','reconnect')}==dict(profile='female',start='cutscene',mode='hybrid',chest='finish',reconnect='on')

def test_readable_choices_roundtrip_and_inline_guide(editor):
    root,e,env,path=editor;e.import_tinytask();root.update()
    def choose(key,code):
        f=e._recording_fields[key]
        assert str(f.cget('state'))=='readonly'
        label=e.RECORDING_CHOICES[key][code]
        assert label in f.cget('values')
        f.set(label);f.event_generate('<<ComboboxSelected>>');root.update()
        assert e._recording_options[key].get()==code and f.get()==label
    for key,code in [('profile','attack'),('start','result'),('mode','hybrid'),('rescue','attack_shift'),('reconnect','on'),('chest','finish')]:choose(key,code)
    assert e._commit_recording_options()
    meta,_,errors=env['parse_macro'](e.build_text()[1]);assert not errors
    assert meta['recording_rescue']=='attack_shift' and meta['recording_mode']=='hybrid'
    assert meta['recording_start']=='result' and meta['recording_chest']=='finish'
    assert env['recording'].decode(meta['recording']).raw()==path.read_bytes()
    e.recording_help_inline();root.update();assert e._recording_view=='help'
    assert any(isinstance(w,tk.Text) and 'Smart handoff' in w.get('1.0','end') for w in widgets(e._recording_views['help']))
    e.show_recording_options();root.update();assert e._recording_fields['rescue'].get()==e.RECORDING_CHOICES['rescue']['attack_shift']
    choose('profile','mission');assert str(e._recording_fields['rescue'].cget('state'))=='disabled'
    assert e._recording_options['rescue'].get()=='off' and e._recording_options['chest'].get()=='off'
    assert not any(isinstance(w,tk.Toplevel) for w in widgets(root))


def test_image_mode_ui_validates_and_preserves_source(editor):
    from test_image_attack_actions_v156 import sample as attack_sample
    root,e,env,path=editor
    path.write_bytes(attack_sample().raw());e.import_tinytask();root.update()
    opts=e._recording_options;opts['profile'].set('attack');opts['start'].set('result');opts['mode'].set('image');opts['heatwatch'].set('on');opts['chest'].set('finish');root.update()
    assert str(e._recording_fields['scale'].cget('state'))=='disabled'
    assert e._commit_recording_options(notify=True)
    m,_,errors=env['parse_macro'](e.build_text()[1]);assert not errors and m['recording_mode']=='image'
    assert env['recording'].decode(m['recording']).raw()==path.read_bytes()
    opts['profile'].set('female');root.update();assert opts['mode'].get()=='hybrid'
