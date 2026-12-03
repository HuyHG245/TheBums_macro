"""User-facing offline tools for the existing script editor."""
import base64
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from thebums_studio import Workflow, ScriptDebugger, StudioError, action_name, walk

ACTIONS = [('Press a key','press ability1'),('Hold a key','hold w 1'),('Release a key','up w'),
           ('Wait','wait 1'),('Click','click'),('Move pointer','move 100 100'),
           ('Find and click picture','imgclick retry_text.png 5'),('Wait for picture','waitimage retry_text.png 30'),
           ('Repeat actions','repeat 2\n    wait 1\nend'),('If picture appears','if find retry_text.png\n    wait 1\nend'),
           ('Wait for next round','retry()'),('Track loot','trackloot()'),('Show status','status Waiting for game')]


def window(owner,title,size):
    w=tk.Toplevel(owner); w.title(title); w.geometry(size);w.transient(owner.winfo_toplevel());w.minsize(540,340)
    w.configure(bg='#18202c');w.grab_set();return w


def note(parent,text=''):
    label=tk.Label(parent,text=text,bg='#18202c',fg='#e5e7eb',wraplength=650,justify='left',anchor='w');label.pack(fill='x',padx=10,pady=6);return label


def button(bar,text,command):
    return ttk.Button(bar,text=text,command=command)


def workflow_editor(owner, source, parser, strip_comment, header_pattern, current, apply):
    model=Workflow(source,parser,strip_comment,header_pattern)
    w=window(owner,'Visual Workflow Builder','840x570');note(w,'Edit complete actions or nested blocks. Script text and comments are preserved. Changes apply to the editor only when you choose Apply.')
    pane=tk.PanedWindow(w,orient='horizontal',bg='#18202c',sashwidth=6);pane.pack(fill='both',expand=True,padx=10,pady=5)
    left=ttk.Frame(pane);right=ttk.Frame(pane);pane.add(left,minsize=240);pane.add(right,minsize=260)
    tree=ttk.Treeview(left,columns=('line','action'),show='headings',selectmode='browse');tree.heading('line',text='Line');tree.heading('action',text='Action');tree.column('line',width=48,stretch=False);tree.column('action',width=185)
    scroll=ttk.Scrollbar(left,command=tree.yview);tree.configure(yscrollcommand=scroll.set);scroll.pack(side='right',fill='y');tree.pack(fill='both',expand=True)
    ttk.Label(right,text='Selected action — edit commands and parameters').pack(anchor='w',pady=4)
    edit=tk.Text(right,wrap='none',undo=True,bg='#111827',fg='#e5e7eb',insertbackground='white',height=10);edit.pack(fill='both',expand=True)
    status=note(w);bar=ttk.Frame(w);bar.pack(fill='x',padx=10,pady=6)
    state={'index':None,'text':''}
    def selected():return state['index']
    def load(i):
        state['index']=i;state['text']=model.source(i) if i is not None else ''
        edit.delete('1.0','end');edit.insert('1.0',state['text']);edit.edit_modified(False)
    def refresh(i=None):
        tree.delete(*tree.get_children())
        for j,b in enumerate(model.blocks):tree.insert('','end',iid=str(j),values=(max(1,b.start-1),action_name(b.node)))
        if model.blocks:
            i=min(max(0,i or 0),len(model.blocks)-1);tree.selection_set(str(i));tree.see(str(i));load(i)
        else:load(None)
    def commit_edit():
        i=selected()
        if i is not None and edit.edit_modified():model.replace(i,edit.get('1.0','end-1c'));edit.edit_modified(False)
    def safe(fn):
        try:
            fn()
            if w.winfo_exists():status.configure(text='Ready. Changes are not saved to disk.')
        except (StudioError,ValueError) as exc:status.configure(text=str(exc))
    def select(_=None):
        sel=tree.selection()
        if not sel:return
        i=int(sel[0])
        if i==selected():return
        if edit.edit_modified():
            if not messagebox.askyesno('Discard action edit?','Discard the uncommitted edit to the previous action?',parent=w):
                if selected() is not None:tree.selection_set(str(selected()))
                return
        load(i)
    tree.bind('<<TreeviewSelect>>',select)
    def change(direction):
        i=selected()
        if i is None:return
        if edit.edit_modified():raise StudioError('Choose Update action before moving it.')
        if model.move(i,direction):refresh(i+direction)
    def remove():
        i=selected()
        if i is not None and messagebox.askyesno('Remove action','Remove this entire action block?',parent=w):model.delete(i);refresh(i)
    def update():
        i=selected();commit_edit();refresh(i)
    def add():
        if edit.edit_modified():raise StudioError('Choose Update action before adding another.')
        text=dict(ACTIONS)[choice.get()];model.add(text);refresh(len(model.blocks)-1)
    def finish():
        commit_edit()
        if current()!=source:raise StudioError('The script changed outside this window. Reopen the builder to avoid overwriting it.')
        apply(model.text);w.destroy()
    choice=tk.StringVar(value=ACTIONS[0][0]);ttk.Combobox(right,state='readonly',textvariable=choice,values=[x[0] for x in ACTIONS]).pack(fill='x',pady=4)
    for text,fn in [('Add action',add),('Update action',update),('Move up',lambda:change(-1)),('Move down',lambda:change(1)),('Remove',remove),('Apply',finish)]:button(bar,text,lambda f=fn:safe(f)).pack(side='left',padx=3)
    def cancel():
        if model.text==source and not edit.edit_modified() or messagebox.askyesno('Discard draft changes?','Close the builder without applying changes?',parent=w):w.destroy()
    button(bar,'Cancel',cancel).pack(side='right');w.protocol('WM_DELETE_WINDOW',cancel);refresh()
    return w


def script_debugger(owner,nodes):
    d=ScriptDebugger(nodes);w=window(owner,'Test Macro Without Input','820x610')
    info=note(w,'Simulation only. No keys, mouse clicks, game capture, network or statistics changes. Live game actions are not executed.')
    tree=ttk.Treeview(w,columns=('line','action'),show='headings',height=9,selectmode='browse');tree.heading('line',text='Line');tree.heading('action',text='Action');tree.column('line',width=65,stretch=False);tree.pack(fill='both',expand=True,padx=10,pady=4)
    tree.tag_configure('pause',background='#80532d',foreground='white');tree.tag_configure('next',background='#204e75',foreground='white')
    for n,depth in walk(nodes):tree.insert('','end',iid=str(n[-1]),values=(max(1,n[-1]-2),'    '*depth+action_name(n)))
    out=tk.Text(w,height=9,bg='#111827',fg='#e5e7eb',wrap='word',state='disabled');out.pack(fill='both',expand=True,padx=10,pady=4)
    bar=ttk.Frame(w);bar.pack(fill='x',padx=10,pady=5)
    def refresh(reason):
        n=d.next_node();info.configure(text=f'{reason} | {d.steps} simulated actions | Explicit waits: {d.wait_min:.2f}–{d.wait_max:.2f}s (not full run time) | Held keys: {", ".join(sorted(d.held)) or "none"}')
        for row in tree.get_children():tree.item(row,tags=('pause',) if int(row) in d.breakpoints else ('next',) if n and int(row)==n[-1] else ())
        if n:tree.see(str(n[-1]))
        out.configure(state='normal');out.delete('1.0','end');out.insert('end','\n'.join(f'{i}. Line {max(1,line-2)}: {label} — {result}' for i,line,label,result in d.history));out.see('end');out.configure(state='disabled')
    def step():
        reason=d.step()
        if reason=='Choose condition result':
            v=messagebox.askyesnocancel('Picture condition','Assume the condition is true for this simulation?\nYes: true. No: false. Cancel: leave paused.',parent=w)
            if v is not None:reason=d.step(v)
        refresh(reason)
    def toggle():
        if tree.selection():d.toggle(int(tree.selection()[0]));refresh('Pause point updated')
    for label,fn in [('Step',step),('Continue',lambda:refresh(d.advance())),('Toggle pause point',toggle),('Reset',lambda:(d.reset(),refresh('Ready')))]:button(bar,label,fn).pack(side='left',padx=3)
    button(bar,'Close',w.destroy).pack(side='right');refresh('Ready');return w


def history_window(owner, history, apply):
    w=window(owner,'Macro Version History','760x450');note(w,'Local snapshots of previously saved scripts. Restoring a snapshot loads an editable draft, not the saved macro.')
    entries=history.entries();lb=tk.Listbox(w,bg='#111827',fg='white');lb.pack(fill='both',expand=True,padx=10,pady=4)
    import datetime
    for p in entries:lb.insert('end',datetime.datetime.fromtimestamp(int(p.stem.split('-',1)[0])/1e9).isoformat(sep=' ',timespec='seconds')+'  |  '+p.stem.split('-',1)[1][:12])
    def restore():
        if not lb.curselection():return
        try:
            raw=history.read(entries[lb.curselection()[0]])
            if messagebox.askyesno('Load previous version','Replace current editor draft? This does not save automatically.',parent=w):apply(raw);w.destroy()
        except (StudioError,OSError,UnicodeError,ValueError) as e:messagebox.showerror('Version history',str(e),parent=w)
    bar=ttk.Frame(w);bar.pack(fill='x',padx=10,pady=6);button(bar,'Load as draft',restore).pack(side='left');button(bar,'Close',w.destroy).pack(side='right');return w


def picture_preview(owner,names,resolve):
    """Manual offline screenshot only. No capture or use of production caches."""
    import cv2
    w=window(owner,'Picture Recognition Preview','820x650');note(w,'Choose a saved screenshot and a required picture. Preview uses the original picture size, not the full game detector. No input is sent.')
    bar=ttk.Frame(w);bar.pack(fill='x',padx=10,pady=6);value=tk.StringVar(value=names[0]);ttk.Combobox(bar,textvariable=value,values=names,state='readonly',width=32).pack(side='left')
    result=note(w);preview=tk.Label(w,bg='#111827');preview.pack(fill='both',expand=True,padx=10,pady=4)
    def load():
        file=filedialog.askopenfilename(parent=w,filetypes=[('Pictures','*.png *.jpg *.jpeg *.bmp')]);
        if not file:return
        try:
            from thebums_studio_preview import preview_match
            tpl=resolve(value.get());canvas,stats=preview_match(file,tpl)
            ok,buf=cv2.imencode('.png',canvas)
            if not ok:raise ValueError('Could not display preview')
            preview.image=tk.PhotoImage(data=base64.b64encode(buf.tobytes()).decode('ascii'));preview.configure(image=preview.image)
            result.configure(text=f"Image match score: {stats['score']:.1%} | {stats['elapsed_ms']:.1f} ms | {stats['width']}×{stats['height']} screenshot. Score is not a probability.")
        except (OSError,ValueError,cv2.error) as e:result.configure(text=str(e))
    button(bar,'Open screenshot',load).pack(side='left',padx=6);button(bar,'Close',w.destroy).pack(side='right');return w
