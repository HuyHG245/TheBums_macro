"""Manual diagnostics panel, using a bounded worker for offline image matching."""
import json
import queue
import threading
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
from thebums_studio_ui import window,note,button
from thebums_performance import STAGES,advice,recent_stage_timings,benchmark_picture


def open_performance(owner,*,compatibility,logs,counts,running,resolve):
    w=window(owner,'Performance and Display Check','800x650')
    note(w,'Read-only checks. These tools do not change your settings or send keyboard or mouse actions.')
    details=tk.Text(w,height=11,bg='#111827',fg='#e5e7eb',wrap='word',state='disabled');details.pack(fill='both',expand=True,padx=10,pady=5)
    def refresh():
        try:
            report=compatibility();stages=recent_stage_timings(logs());published,reused=counts()
            size=report.get('client_size');dpi=report.get('window_dpi');s=[f'Game window: {size[0]} × {size[1]}' if size else 'Game window: not found',f'Display scaling: {round(dpi/96*100)}%' if dpi else 'Display scaling: unknown',f'Detected monitors: {report.get("monitor_count",0)}',f'Background image reuse: {reused} reuses / {published} published images','']
            s+=advice(report);s+=['','Recent measured game stages (if available):']
            s += [f"{STAGES[k]}: {v['mean_ms']:.1f} ms average, {v['max_ms']:.1f} ms peak ({v['count']} samples)" for k,v in stages.items()] or ['No recent timing measurements.']
        except Exception as e:s=['Check unavailable: '+type(e).__name__]
        details.configure(state='normal');details.delete('1.0','end');details.insert('1.0','\n'.join(s));details.configure(state='disabled')
    bar=ttk.Frame(w);bar.pack(fill='x',padx=10,pady=5);button(bar,'Refresh checks',refresh).pack(side='left')
    note(w,'Optional speed test: select a screenshot saved on your computer and a built-in picture. This measures one image recognition operation, not macro frame rate.')
    choices=['retry_text.png','result_completed.png','rc_reconnect.png','rc_slot_a.png','rc_start.png','mission_start.png'];selection=tk.StringVar(value=choices[0]);ttk.Combobox(bar,textvariable=selection,state='readonly',values=choices,width=25).pack(side='left',padx=8)
    status=note(w,'Choose a screenshot to benchmark.');output=note(w,'');result=[None];worker=[None];stop=threading.Event();q=queue.Queue();after=[None]
    def poll():
        after[0]=None
        try:r,error=q.get_nowait()
        except queue.Empty:
            if w.winfo_exists():after[0]=w.after(100,poll)
            return
        worker[0]=None;start_btn.configure(state='normal');cancel_btn.configure(state='disabled')
        if error:status.configure(text='Test unavailable: '+error);return
        if r is None:status.configure(text='Test cancelled.');return
        result[0]=r;t=r['timing'];status.configure(text='Completed '+str(t['count'])+' matching samples (after warm-up).')
        output.configure(text=f"Median {t['p50_ms']:.2f} ms • 95th percentile {t['p95_ms']:.2f} ms • slowest {t['max_ms']:.2f} ms\nMatch score {r['match_score']:.1%} • repeat result {'consistent' if r['stable_result'] else 'varied'}\nNot a gameplay or click-alignment test.")
    def start():
        if running():messagebox.showinfo('Stop macro first','Stop your macro before benchmarking to avoid competing for computer resources.',parent=w);return
        if worker[0] is not None:return
        path=filedialog.askopenfilename(parent=w,filetypes=[('Pictures','*.png *.jpg *.jpeg *.bmp')]);
        if not path:return
        if running():return
        try:tpl=resolve(selection.get())
        except Exception:status.configure(text='Picture not available');return
        result[0]=None;stop.clear();output.configure(text='');start_btn.configure(state='disabled');cancel_btn.configure(state='normal');status.configure(text='Measuring recognition time...')
        def work():
            try:q.put((benchmark_picture(path,tpl,cancel=lambda:stop.is_set() or running()),None))
            except Exception as e:q.put((None,type(e).__name__))
        worker[0]=threading.Thread(target=work,daemon=True);worker[0].start();after[0]=w.after(100,poll)
    def save():
        if result[0] is None:messagebox.showinfo('No result','Run a speed test first.',parent=w);return
        path=filedialog.asksaveasfilename(parent=w,defaultextension='.json',initialfile='TheBums_ImageSpeed.json',filetypes=[('Report','*.json')]);
        if path:
            try:
                with open(path,'w',encoding='utf-8') as f:json.dump(result[0],f,indent=2,allow_nan=False)
                status.configure(text='Saved numeric result only. No screenshot or file path included.')
            except (OSError,ValueError):status.configure(text='Could not save result')
    def close():
        stop.set()
        if after[0] is not None:w.after_cancel(after[0])
        w.destroy()
    controls=ttk.Frame(w);controls.pack(fill='x',padx=10,pady=8);start_btn=button(controls,'Test recognition speed',start);start_btn.pack(side='left');cancel_btn=button(controls,'Cancel test',stop.set);cancel_btn.pack(side='left',padx=5);cancel_btn.configure(state='disabled');button(controls,'Save numeric report',save).pack(side='left',padx=5);button(controls,'Close',close).pack(side='right');w.protocol('WM_DELETE_WINDOW',close);w.bind('<Destroy>',lambda event:stop.set() if event.widget is w else None,add='+');refresh();return w
