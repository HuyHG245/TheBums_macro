"""Read-only performance tools. No input, screen capture or settings mutation."""
import math
import re
from time import perf_counter
from pathlib import Path

STAGES={'capture':'Screen capture','tick':'Safety checks','skip':'Cutscene detection',
        'hud':'In-game screen recognition','ack_hud':'Skill confirmation',
        'ack_skip':'Cutscene confirmation','chest':'Chest detection','input':'Key input',
        'movement':'Movement','acoustic':'Acoustic Shells recognition','buff_hud':'Buff recognition'}


def summarize(samples):
    values=sorted(float(v) for v in samples)
    if not values or any(not math.isfinite(v) or v<0 for v in values):raise ValueError('Invalid timing samples')
    return dict(count=len(values),mean_ms=sum(values)/len(values),p50_ms=values[math.ceil(len(values)*.5)-1],p95_ms=values[math.ceil(len(values)*.95)-1],max_ms=values[-1])


def recent_stage_timings(lines):
    """Extract known numeric stages only. No raw log content or user strings returned."""
    found={}
    for line in lines:
        line=str(line)[:4096]
        if not line.startswith(('Female Raid scan stage timing: ','Female Raid buff scan timing: ')):continue
        for m in re.finditer(r'\b([a-z_]+): n=(\d{1,8}) mean=(\d{1,8}(?:\.\d{1,3})?)ms max=(\d{1,8}(?:\.\d{1,3})?)ms',line):
            key=m[1];n=int(m[2]);mean=float(m[3]);peak=float(m[4])
            if key in STAGES and n>0 and 0<=mean<=peak:
                found[key]={'count':n,'mean_ms':mean,'max_ms':peak}
    return found


def advice(report):
    """Conservative geometry guidance, never a recommendation based only on CPU."""
    if not report.get('client_size') or not report.get('suggested_monitor'):
        return ['Open Roblox on a visible monitor and run the compatibility check again.']
    notes=[];size=report['client_size'];w,h=size
    if (w,h)!=(1920,1080):notes.append('This is not the original 1920 × 1080 game size. Test Adaptive Resolution before relying on unattended runs.')
    if report.get('window_dpi') not in (None,96):notes.append('Display scaling differs from 100%. Verify image recognition and click alignment.')
    if report.get('monitor_count',0)>1:notes.append('Check that Roblox is fully on the intended monitor and do not move it during a run.')
    if not notes:notes.append('Geometry matches the original game size. Keep your working settings; this is not a gameplay validation.')
    return notes


def benchmark_picture(screenshot,template,*,repeats=9,cancel=lambda:False):
    """Same-frame OpenCV matching latency; decode outside the measured loop.
    No production detector decisions, scaling or capture measured.
    """
    if type(repeats) is not int or not 3<=repeats<=25:raise ValueError('Choose 3–25 samples')
    import cv2
    import numpy as np
    from thebums_studio_preview import read_picture
    frame=read_picture(screenshot);tpl=read_picture(template)
    h,w=frame.shape[:2];th,tw=tpl.shape[:2]
    if th>h or tw>w or min(th,tw)<2:raise ValueError('Picture does not fit screenshot')
    if np.max(np.std(tpl.astype(np.float32),axis=(0,1)))<1e-4:raise ValueError('Picture has no distinctive detail')
    if cancel():return None
    cv2.matchTemplate(frame,tpl,cv2.TM_CCOEFF_NORMED) # warm up, not counted
    samples=[];scores=[];locations=[]
    for _ in range(repeats):
        if cancel():return None
        start=perf_counter();result=cv2.matchTemplate(frame,tpl,cv2.TM_CCOEFF_NORMED);_,score,_,loc=cv2.minMaxLoc(result);samples.append((perf_counter()-start)*1000.)
        scores.append(float(score));locations.append(loc)
    return {'schema':1,'workload':'saved_image_exact_size_template_match','screen_size':[w,h],'picture_size':[tw,th],
            'timing':summarize(samples),'match_score':scores[0],
            'stable_result':len(set(locations))==1 and max(scores)-min(scores)<1e-6,
            'limits':'One saved screenshot; excludes screen capture, input, scheduling, runtime scaling and full detector pipeline.'}
