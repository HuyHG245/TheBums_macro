"""Read-only compatibility checks and conservative geometry helpers.
No input, capture, calibration writes or changes to the legacy path.
"""
from __future__ import annotations


def rect_tuple(rect):
    if not isinstance(rect, dict):
        return None
    try:
        values = tuple(rect[k] for k in ('left', 'top', 'width', 'height'))
    except KeyError:
        return None
    if any(type(x) is not int for x in values) or min(values[2:]) <= 0:
        return None
    return values


def overlap(a, b):
    a, b = rect_tuple(a), rect_tuple(b)
    if a is None or b is None:
        return 0
    x,y,w,h = a; X,Y,W,H = b
    return max(0,min(x+w,X+W)-max(x,X))*max(0,min(y+h,Y+H)-max(y,Y))


def monitor_for_client(client, monitors):
    """Preserve centre selection when possible; largest overlap if centre is offscreen."""
    r = rect_tuple(client)
    if r is None:
        return None
    x,y,w,h = r; cx,cy=x+w//2,y+h//2
    candidates=[]
    for i, mon in enumerate(monitors, 1):
        m=rect_tuple(mon)
        if m is None: continue
        X,Y,W,H=m
        if X<=cx<X+W and Y<=cy<Y+H:
            return i
        candidates.append((overlap(client,mon),-i))
    if not candidates: return None
    area,i=max(candidates)
    return -i if area else None


def compatibility_report(client, monitors, dpi=None, awareness=None):
    r=rect_tuple(client)
    selected=monitor_for_client(client,monitors)
    warnings=[]
    if r is None: warnings.append('Roblox client unavailable or minimized.')
    elif selected is None: warnings.append('Roblox client does not overlap a detected monitor.')
    else:
        m=rect_tuple(monitors[selected-1]); covered=overlap(client,monitors[selected-1])
        if covered<r[2]*r[3]: warnings.append('Client partly outside one monitor; move it fully onto one screen.')
        if m[0]!=0 or m[1]!=0: warnings.append('Secondary/offset monitor: verify input on Windows before unattended use.')
        if abs(r[3]-m[3])>m[3]*.03 or abs(r[2]-m[2])>m[2]*.03:
            warnings.append('Client size differs from monitor. Adaptive Resolution remains opt-in.')
        if r[2]<800 or r[3]<450: warnings.append('Small client may reduce recognition quality.')
    if dpi is not None and dpi!=96: warnings.append('Non-100% DPI scaling: verify HUD and click alignment.')
    if awareness is not None and awareness!=2: warnings.append('Process is not per-monitor DPI aware.')
    return {'client_size':list(r[2:]) if r else None,'monitor_count':len(monitors),
            'suggested_monitor':selected,'monitor_sizes':[list(m[2:]) for mon in monitors if (m:=rect_tuple(mon))],
            'window_dpi':dpi,'process_dpi_awareness':awareness,'warnings':warnings}


def geometry_current(captured, current):
    """An adaptive click cannot use a frame captured from a different client geometry."""
    return rect_tuple(captured) is not None and rect_tuple(captured)==rect_tuple(current)


def compact_capture(native_scale):
    """Normalized frame originating from a small desktop/client."""
    return isinstance(native_scale,(int,float)) and .45 <= native_scale <= .76


def compact_match(image, template, native_scale, *, threshold, sizes=(1., .9, 1.1, .8, 1.2, .7, 1.3, 1.4)):
    """Low-resolution template sampling, same threshold and ROI; normalized coordinates."""
    if not compact_capture(native_scale):return None
    import cv2
    if image is None or template is None or image.ndim!=template.ndim:return None
    if min(image.shape[:2])<4 or min(template.shape[:2])<4:return None
    # Gray coarse search is only a proposal. Verify each candidate with
    # the original color channels after modeling native sampling loss.
    # Tiny text keeps the full native grid to preserve individual glyphs.
    coarse_scale=native_scale if min(template.shape[:2])<22 else min(.50,native_scale)
    small=cv2.resize(image,None,fx=coarse_scale,fy=coarse_scale,interpolation=cv2.INTER_AREA)
    if small.ndim==3:small=cv2.cvtColor(small,cv2.COLOR_BGR2GRAY)
    if small.size==0:return None
    proposals=[]
    for size in sizes:
        w,h=max(3,round(template.shape[1]*size)),max(3,round(template.shape[0]*size))
        nw,nh=max(2,round(w*native_scale)),max(2,round(h*native_scale))
        t=cv2.resize(template,(nw,nh),interpolation=cv2.INTER_AREA)
        if float(t.std())<4:continue
        t=cv2.resize(t,(w,h),interpolation=cv2.INTER_CUBIC)
        cw,ch=max(2,round(w*coarse_scale)),max(2,round(h*coarse_scale))
        if cw>small.shape[1] or ch>small.shape[0]:continue
        q=cv2.resize(t,(cw,ch),interpolation=cv2.INTER_AREA)
        if q.ndim==3:q=cv2.cvtColor(q,cv2.COLOR_BGR2GRAY)
        if float(q.std())<3:continue
        _,score,_,point=cv2.minMaxLoc(cv2.matchTemplate(small,q,cv2.TM_CCOEFF_NORMED))
        if score>=max(.55,threshold-.23):proposals.append((score,point,t,w,h))
    best=None
    for _,(x,y),t,w,h in sorted(proposals,key=lambda a:a[0],reverse=True)[:4]:
        px,py=round(x/coarse_scale),round(y/coarse_scale)
        pad=max(5,round(4/coarse_scale)); xa,ya=max(0,px-pad),max(0,py-pad)
        area=image[ya:py+h+pad,xa:px+w+pad]
        if area.shape[0]<h or area.shape[1]<w:continue
        _,score,_,(dx,dy)=cv2.minMaxLoc(cv2.matchTemplate(area,t,cv2.TM_CCOEFF_NORMED))
        if score>=threshold and (best is None or score>best[2]):
            best=(xa+dx+w//2,ya+dy+h//2,float(score),w,h)
    return best
