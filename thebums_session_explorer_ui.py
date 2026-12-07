"""Session browsing and selected-session comparison without modifying the journal."""
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
from thebums_studio_ui import window,note,button
from thebums_session_explorer import session_rows,filter_rows,aggregate,export_sessions
from grid114.reward_summary import LABELS


def fmt(value,precision=1):return 'Not recorded' if value is None else f'{value:,.{precision}f}'


def open_explorer(owner,events):
    w=window(owner,'Session Explorer','1050x700');note(w,'Browse your recorded sessions, filter by game mode or date, and summarize selected sessions. Incomplete history stays visible; estimates are not confirmed earnings.')
    allrows=session_rows(events);current=[]
    controls=ttk.Frame(w);controls.pack(fill='x',padx=10,pady=4)
    families=sorted({r['family'] for r in allrows if r['family']});family_choices=['All modes']+families
    mode=tk.StringVar(value='All modes');mode_box=ttk.Combobox(controls,state='readonly',values=family_choices,textvariable=mode,width=32);mode_box.pack(side='left')
    period=tk.StringVar(value='All dates');period_box=ttk.Combobox(controls,state='readonly',values=['All dates','Last 7 days','Last 30 days'],textvariable=period,width=16);period_box.pack(side='left',padx=6)
    complete=tk.BooleanVar(value=False);ttk.Checkbutton(controls,text='Complete history only',variable=complete,command=lambda:refresh()).pack(side='left')
    info=note(w);frame=ttk.Frame(w);frame.pack(fill='both',expand=True,padx=10,pady=5)
    tree=ttk.Treeview(frame,columns=('start','macro','duration','completed','failed','unknown','reconnects','history'),show='headings',selectmode='extended',height=12)
    for k,label,width in [('start','Started',145),('macro','Game mode',225),('duration','Duration',80),('completed','Completed',75),('failed','Failed',65),('unknown','Unknown',70),('reconnects','Reconnects',85),('history','Record quality',150)]:tree.heading(k,text=label);tree.column(k,width=width)
    scroll=ttk.Scrollbar(frame,command=tree.yview);tree.configure(yscrollcommand=scroll.set);scroll.pack(side='right',fill='y');tree.pack(fill='both',expand=True)
    summary=tk.Text(w,height=11,state='disabled',bg='#111827',fg='#e5e7eb',wrap='word');summary.pack(fill='both',expand=True,padx=10,pady=4)
    def selected():return [current[int(x)] for x in tree.selection()]
    def update_summary(_=None):
        chosen=selected();g=aggregate(chosen or current);counts=g['counts'];n=g['sessions'];s=[f'{n} session(s) — {g["closed"]} with valid start and end | {"Selected rows" if chosen else "All filtered rows"}',f'Recorded completed: {counts["completed"]}   Failed: {counts["failed"]}   Unknown: {counts["unknown"]}   Reconnects: {counts["reconnects"]}   Errors: {counts["errors"]}',f'Completion rate: {fmt(g["completion_rate"]*100)+"%" if g["completion_rate"] is not None else "Not recorded"} (recorded results only)',f'Completed per hour: {fmt(g["completed_per_hour"])} (complete sessions only)','Reward estimates — observed values only, not confirmed totals:']
        for k,label in LABELS.items():
            total=g['estimates'].get(k);rate=g['reward_per_hour'].get(k);s.append(f'{label}: {fmt(total,0)}  |  {fmt(rate)}/h  |  {g["coverage"].get(k,0)}/{g["reviewed"]} reviewed; hourly coverage {g["closed_coverage"].get(k,0)}/{g["closed_reviewed"]}')
        s.append('Hourly estimates use all complete selected session time, including pauses. Missing values remain unknown; low coverage is not evidence of low earnings.')
        summary.configure(state='normal');summary.delete('1.0','end');summary.insert('1.0','\n'.join(s));summary.configure(state='disabled')
    def refresh(_=None):
        nonlocal current
        mode_value=mode.get();days={'All dates':None,'Last 7 days':7,'Last 30 days':30}[period.get()]
        current=filter_rows(allrows,family=None if mode_value=='All modes' else mode_value,days=days,complete_only=complete.get())
        tree.delete(*tree.get_children());
        for i,r in enumerate(current):
            start=r['start'].astimezone().strftime('%d %b %Y %H:%M') if r['start'] else 'Not recorded';seconds=r['seconds'];duration=f'{int(seconds)//3600}h {int(seconds)%3600//60}m' if seconds is not None else 'Unknown'
            tree.insert('','end',iid=str(i),values=(start,r['family'] or 'Unknown',duration,r['completed'],r['failed'],r['unknown'],r['reconnects'],r['quality']))
        info.configure(text=f'{len(current)} of {len(allrows)} recorded sessions. Select multiple rows to summarize them together.');update_summary()
    def export():
        chosen=selected() or current
        path=filedialog.asksaveasfilename(parent=w,initialfile='TheBums_Session_Report.csv',defaultextension='.csv',filetypes=[('Spreadsheet CSV','*.csv')])
        if path:
            try:
                with open(path,'w',encoding='utf-8-sig',newline='') as f:export_sessions(f,chosen)
                messagebox.showinfo('Export complete',f'{len(chosen)} sessions exported. No session IDs, timestamps, custom macro filenames or raw logs included.',parent=w)
            except OSError:messagebox.showerror('Export failed','Could not write the report.',parent=w)
    mode_box.bind('<<ComboboxSelected>>',refresh);period_box.bind('<<ComboboxSelected>>',refresh);tree.bind('<<TreeviewSelect>>',update_summary)
    bar=ttk.Frame(w);bar.pack(fill='x',padx=10,pady=6);button(bar,'Export anonymized report',export).pack(side='left');button(bar,'Clear selection',lambda:(tree.selection_remove(*tree.selection()),update_summary())).pack(side='left',padx=6);button(bar,'Close',w.destroy).pack(side='right');refresh();return w
