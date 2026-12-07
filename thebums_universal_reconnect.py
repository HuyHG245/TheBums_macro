"""Additive, local-only disconnect fallback; legacy routes have priority.
Never treat an OCR word alone as a button. No AI/model changes.
"""
from __future__ import annotations
import csv, hashlib, io, json, os, shutil, subprocess, threading, time, weakref
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import cv2
import numpy as np
import thebums_reconnect as legacy

RECOVER=('reconnect','retry')
EXIT=('leave','cancel')
ACTIONS=RECOVER+EXIT
CLICK_SETTLE_SECONDS=.5

class UnsafeDisconnect(RuntimeError):
    """No verified recovery action: stop without blind input."""

@dataclass(frozen=True)
class Dialog:
    title: legacy.Match
    buttons: tuple[legacy.Match,...]
    def preferred_action(self):
        # Connection Failed is a failed join, not a fresh in-game disconnect.
        # Only the verified Cancel/Retry pair authorizes the immediate exit.
        if self.title.name=='connection_failed':
            return self.choose(('cancel',)) if {b.name for b in self.buttons}=={'cancel','retry'} else None
        return self.choose(RECOVER) or self.choose(EXIT)
    def signature(self):
        return (self.title.name,tuple(sorted(b.name for b in self.buttons)))
    def choose(self,names):
        for name in names:
            hits=[b for b in self.buttons if b.name==name]
            if len(hits)==1:return hits[0]
        return None


@lru_cache(maxsize=64)
def _title_pair(tw,th):
    template=legacy._ui_template('disconnect_title')
    t=cv2.resize(template,(tw,th),interpolation=cv2.INTER_AREA if tw<template.shape[1] else cv2.INTER_LINEAR)
    return t,cv2.resize(t,(max(4,round(tw*.5)),max(4,round(th*.5))),interpolation=cv2.INTER_AREA)


def _template_title_anchor(frame):
    if not isinstance(frame,np.ndarray) or frame.ndim!=3 or min(frame.shape[:2])<480:return None
    h,w=frame.shape[:2]
    x0,x1=int(.36*w),int(.64*w);y0,y1=int(.28*h),int(.55*h)
    gray=cv2.cvtColor(frame[y0:y1,x0:x1,:3],cv2.COLOR_BGR2GRAY)
    template=legacy._ui_template('disconnect_title')
    # Use native projected size first; grayscale matching preserves anti-aliasing.
    scales=tuple(dict.fromkeys(round(s,3) for s in (h/1080,h/1080*.95,h/1080*1.05,1.,.9,1.1,.8,1.2,.7,.65,1.3,1.4,1.5) if .5<=s<=1.8))
    if cv2.meanStdDev(gray)[1][0,0]<5:return None
    # Coarse screen first; run the full-resolution correlation only on plausible scales.
    small=cv2.resize(gray,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
    best=None
    sizes=list(dict.fromkeys((round(template.shape[1]*s),round(template.shape[0]*s)) for s in scales))
    # Pixel rounding at compact resolutions can move correlation by >0.1.
    # Try two adjacent widths at the native projected height only after the
    # legacy scale list. Keep the original confidence and structure gates.
    native_w,native_h=round(template.shape[1]*h/1080),round(template.shape[0]*h/1080)
    sizes.extend((native_w+d,native_h) for d in (-1,1) if (native_w+d,native_h) not in sizes)
    for tw,th in sizes:
        if tw>gray.shape[1] or th>gray.shape[0]:continue
        t,st=_title_pair(tw,th)
        _,coarse,_,_=cv2.minMaxLoc(cv2.matchTemplate(small,st,cv2.TM_CCOEFF_NORMED))
        if coarse<.62:continue
        _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(gray,t,cv2.TM_CCOEFF_NORMED))
        if score<.87:continue
        cx,cy=x0+x+tw//2,y0+y+th//2
        if abs(cx-w/2)>.075*w:continue
        patch=frame[y0+y+th+2:y0+y+th+2+max(3,th//3),x0+x:x0+x+tw,:3]
        if not patch.size or np.mean(np.max(patch,axis=2)<155)<.75:continue
        hit=legacy.Match('disconnect_title',cx,cy,float(score),tw,th,'universal_title')
        if best is None or hit.confidence>best.confidence:best=hit
        if score>.96:return hit
    return best



@lru_cache(maxsize=1)
def _connection_heading_bank():
    import base64,zlib
    from thebums_disconnect_wordbank import CONNECTION_FAILED_HEADINGS
    return np.stack([np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(item)),np.uint8)).astype(np.float32) for item in CONNECTION_FAILED_HEADINGS])


def _connection_failed_heading(panel,bg,pw,ph):
    """Only after the shared modal geometry and divider are verified."""
    top=panel[round(.025*ph):round(.13*ph),round(.15*pw):round(.85*pw)]
    best=None
    for threshold in (75,100,125):
        ink=(top>bg+threshold).astype(np.uint8);ix,iy,iw,ih=cv2.boundingRect(ink)
        if not (.35*pw<=iw<=.45*pw and .035*ph<=ih<=.085*ph and 8<=iw/ih<=14):continue
        if abs(ix+iw/2-top.shape[1]/2)>.035*pw:continue
        norm=(cv2.resize(ink[iy:iy+ih,ix:ix+iw].astype(np.float32),(160,20),interpolation=cv2.INTER_AREA)>.5).astype(np.float32).ravel()
        bank=_connection_heading_bank()
        score=float(np.max(2*np.einsum('ij,j->i',bank,norm)/np.maximum(1,bank.sum(axis=1)+norm.sum())))
        if score>=.85 and (best is None or score>best):best=score
    return best


def _structural_title_anchor(frame):
    """Fallback for the compact outlined Roblox modal, including real 277.

    Neutral rectangular panel + centered heading glyph + horizontal divider
    must agree. This only identifies a modal; button labels still require
    independent geometry/word verification. No inference from a black screen.
    """
    if not isinstance(frame,np.ndarray) or frame.ndim!=3 or min(frame.shape[:2])<480:return None
    h,w=frame.shape[:2]; xa,xb=round(.30*w),round(.70*w);ya,yb=round(.25*h),round(.75*h)
    g=cv2.cvtColor(frame[ya:yb,xa:xb,:3],cv2.COLOR_BGR2GRAY)
    mask=cv2.inRange(g,40,95)
    _,_,stats,_=cv2.connectedComponentsWithStats(mask,8)
    template=legacy._ui_template('disconnect_title')
    tm=(template>150).astype(np.uint8);tx,ty,tw,th=cv2.boundingRect(tm);tm=tm[ty:ty+th,tx:tx+tw].astype(bool)
    for x,y,pw,ph,area in sorted(stats[1:],key=lambda a:a[4],reverse=True)[:8]:
        x,y,pw,ph,area=map(int,(x,y,pw,ph,area))
        if not (.16*w<=pw<=.29*w and .17*h<=ph<=.30*h and 1.35<=pw/ph<=2.4 and area/(pw*ph)>.70):continue
        if abs(xa+x+pw/2-w/2)>.045*w or abs(ya+y+ph/2-h/2)>.10*h:continue
        panel=g[y:y+ph,x:x+pw];bg=float(np.median(panel));
        # Divider must be a thin near-full-width horizontal line below title.
        div=panel[round(.13*ph):round(.27*ph),round(.06*pw):round(.94*pw)]
        if not div.size or np.max(np.mean(div>bg+35,axis=1))<.82:continue
        top=panel[round(.025*ph):round(.13*ph),round(.22*pw):round(.78*pw)]
        best=None
        for threshold in (round(bg+75),round(bg+100),round(bg+125)):
            ink=(top>threshold).astype(np.uint8);ix,iy,iw,ih=cv2.boundingRect(ink)
            if not (.23*pw<=iw<=.40*pw and .035*ph<=ih<=.085*ph and 5<=iw/ih<=10):continue
            if abs(ix+iw/2-top.shape[1]/2)>.035*pw:continue
            norm=cv2.resize(ink[iy:iy+ih,ix:ix+iw].astype(np.float32),(tw,th),interpolation=cv2.INTER_AREA)>.5
            score=2*np.count_nonzero(norm&tm)/max(1,np.count_nonzero(norm)+np.count_nonzero(tm))
            if score>=.74 and (best is None or score>best.confidence):
                best=legacy.Match('disconnect_title',xa+x+round(.22*pw)+ix+iw//2,ya+y+round(.025*ph)+iy+ih//2,float(score),round(pw*.34),max(1,round(ph*.105)),'universal_structural_title')
        if best is not None:return best
        score=_connection_failed_heading(panel,bg,pw,ph)
        if score is not None:
            # Width remains the canonical Disconnect anchor, not the wider
            # heading text: the existing geometry detector expects this scale.
            return legacy.Match('connection_failed',xa+x+pw//2,ya+y+round(.10*ph),score,round(pw*.34),max(1,round(ph*.105)),'universal_connection_failed_title')
    return None


def title_anchor(frame):
    return _template_title_anchor(frame) or _structural_title_anchor(frame)

# Only watchdog-owned immutable frames are shared. Cache identity, not pixel
# similarity or elapsed time: a new capture always needs its own recognition.
_modal_cache_lock = threading.Lock()
_modal_cache = {}  # id -> (weak reference, bool); bounded, no image retention


def modal_present(frame):
    if not isinstance(frame, np.ndarray) or frame.flags.writeable:
        return title_anchor(frame) is not None
    key = id(frame)
    with _modal_cache_lock:
        saved = _modal_cache.get(key)
        if saved is not None and saved[0]() is frame:
            return saved[1]
    # Never hold the cache lock during OpenCV, or block combat behind a scan.
    result = title_anchor(frame) is not None
    with _modal_cache_lock:
        if len(_modal_cache) >= 8:
            _modal_cache.pop(next(iter(_modal_cache)))
        _modal_cache[key] = (weakref.ref(frame), result)
    return result


def _ocr_executable():
    p=shutil.which('tesseract')
    if p:return p
    if os.name=='nt':
        for root in (os.environ.get('ProgramFiles'),os.environ.get('LOCALAPPDATA')):
            if root:
                for suffix in ('Tesseract-OCR/tesseract.exe','Programs/Tesseract-OCR/tesseract.exe'):
                    p=Path(root)/suffix
                    if p.is_file():return str(p)
    return None


def _words(image,psm=11):
    exe=_ocr_executable()
    if not exe:return []
    try:
        ok,data=cv2.imencode('.png',image)
        if not ok:return []
        p=subprocess.run([exe,'stdin','stdout','-l','eng','--psm',str(psm),'tsv'],input=data.tobytes(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=1.5,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        return [(r['text'].strip().casefold(),float(r['conf']),int(r['left']),int(r['top']),int(r['width']),int(r['height'])) for r in csv.DictReader(io.StringIO(p.stdout.decode('utf8',errors='replace')),delimiter='\t') if r.get('level')=='5' and r.get('text')]
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):return []


def _surface(gray,x,y,w,h):
    H,W=gray.shape
    if min(w,h)<5:return None
    pad=max(3,round(h*.35));sy=y-pad
    if sy<0 or y+h+pad>=H or x<0 or x+w>=W:return None
    inner=gray[sy:y-1,x:x+w]
    if not inner.size:return None
    bg=float(np.median(inner))
    if np.mean(np.abs(inner.astype(float)-bg)<18)<.8:return None
    if np.mean(np.abs(gray[y:y+h,x:x+w].astype(float)-bg)>65)<.035:return None
    xa,xb=max(0,x-9*h),min(W,x+w+9*h);ya,yb=max(0,y-3*h),min(H,y+4*h)
    roi=gray[ya:yb,xa:xb]
    mask=(np.abs(roi.astype(np.int16)-round(bg))<=18).astype(np.uint8)
    mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    _,labels,stats,_=cv2.connectedComponentsWithStats(mask,8)
    lab=int(labels[sy-ya,x+w//2-xa])
    if not lab:return None
    bx,by,bw,bh,area=map(int,stats[lab]);bx+=xa;by+=ya
    if not (w+max(4,h*.5)<=bw<=24*h and 1.45*h<=bh<=4.8*h):return None
    if not (bx<=x and bx+bw>=x+w and by<=y and by+bh>=y+h):return None
    if area/(bw*bh)<.62:return None
    if abs(bx+bw/2-x-w/2)>max(h,.18*bw) or abs(by+bh/2-y-h/2)>max(h,.25*bh):return None
    if bx<=xa or by<=ya or bx+bw>=xb or by+bh>=yb:return None
    return bx,by,bw,bh

# Geometry is only a candidate generator; colors never determine semantics.
from thebums_disconnect_wordbank import WORD_BANK

@lru_cache(maxsize=1)
def _word_bank():
    import base64,zlib
    rows=[]
    for name,items in WORD_BANK.items():
        ratios=np.array([r for r,_ in items],dtype=np.float32)
        masks=np.stack([np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(data)),np.uint8)).astype(np.float32) for _,data in items])
        rows.append((name,ratios,masks,masks.sum(axis=1)))
    return tuple(rows)


def _word_mask(crop):
    h,w=crop.shape
    if min(h,w)<12:return None
    # Estimate the button surface away from the central label and outer edges.
    side=crop[h//4:3*h//4,w//12:w//4]
    if not side.size:return None
    bg=float(np.median(side))
    inner=crop[round(.12*h):round(.88*h),round(.12*w):round(.88*w)]
    mask=(np.abs(inner.astype(np.float32)-bg)>max(45,.40*max(bg,255-bg))).astype(np.uint8)
    x,y,tw,th=cv2.boundingRect(mask)
    if not (.13*w<=tw<=.82*w and .20*h<=th<=.75*h):return None
    if abs(x+tw/2-inner.shape[1]/2)>.12*w or abs(y+th/2-inner.shape[0]/2)>.15*h:return None
    norm=cv2.resize(mask[y:y+th,x:x+tw].astype(np.float32),(100,28),interpolation=cv2.INTER_AREA)
    return tw/th,(norm>.5).astype(np.float32)


def _classify_word(crop):
    v=_word_mask(crop)
    if v is None:return None
    ratio,mask=v
    scores={}
    flat=mask.ravel(); total=flat.sum()
    for name,ratios,protos,areas in _word_bank():
        valid=(ratio/ratios>=.78)&(ratio/ratios<=1.28)
        if not valid.any():continue
        # Vectorized comparison, no threaded BLAS overhead for tiny glyphs.
        similarity=2*np.einsum('ij,j->i',protos,flat)/(total+areas)
        scores[name]=float(similarity[valid].max())
    ranked=sorted(scores.items(),key=lambda p:p[1],reverse=True)
    if not ranked or ranked[0][1]<.87:return None
    if len(ranked)>1 and ranked[0][1]-ranked[1][1]<.12:return None
    return ranked[0]


def _geometry_rects(gray,title,xa,ya):
    """Find a single centered button or two aligned, symmetric buttons.
    All surfaces must be classified; partial rows cannot authorize input.
    """
    t=title.width;H,W=gray.shape; found=[]
    # Separate light and darker neutral button faces; reject the modal background.
    for low,high in ((185,255),(45,105),(106,184)):
        mask=cv2.inRange(gray,low,high)
        mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
        _,_,stats,_=cv2.connectedComponentsWithStats(mask,8)
        for x,y,w,h,area in stats[1:]:
            x,y,w,h,area=map(int,(x,y,w,h,area));cx=xa+x+w/2;cy=ya+y+h/2
            if not (.50*t<=w<=3.6*t and .20*t<=h<=.66*t and area/(w*h)>=.65 and 2.3<=w/h<=11):continue
            if not .85*t<=cy-title.y<=2.8*t or abs(cx-title.x)>1.85*t:continue
            if x<=0 or y<=0 or x+w>=W or y+h>=H:continue
            if any(abs(cx-(xa+u+uw/2))<.15*t and abs(cy-(ya+v+vh/2))<.15*t for u,v,uw,vh in found):continue
            found.append((x,y,w,h))
    found.sort(key=lambda r:r[0])
    if len(found) not in (1,2):return None
    if len(found)==1:
        x,y,w,h=found[0]
        if abs(xa+x+w/2-title.x)>.20*t:return None
    else:
        x,y,w,h=found[0];u,v,uw,vh=found[1]
        if abs(y+h/2-v-vh/2)>.10*t or not .8<=w/uw<=1.25 or not .8<=h/vh<=1.25:return None
        if not 0<=u-x-w<=.45*t or abs(xa+(x+u+uw)/2-title.x)>.22*t:return None
    return tuple(found)


def _outline_rects(gray,title,xa,ya):
    """Additional outline-only geometry path; never infer a label from color."""
    t=title.width;H,W=gray.shape
    edges=cv2.Canny(gray,25,65)
    closed=cv2.morphologyEx(edges,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    contours,_=cv2.findContours(closed,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    found=[]
    for c in sorted(contours,key=cv2.contourArea,reverse=True):
        x,y,w,h=cv2.boundingRect(c);cx=xa+x+w/2;cy=ya+y+h/2
        if not (.50*t<=w<=3.6*t and .20*t<=h<=.66*t and 2.3<=w/h<=11):continue
        if not .85*t<=cy-title.y<=2.8*t or abs(cx-title.x)>1.85*t:continue
        if x<=0 or y<=0 or x+w>=W or y+h>=H or cv2.contourArea(c)/(w*h)<.72:continue
        # A closed rectangular outline and uniform interior are both required.
        pad=max(2,round(.12*h));e=closed[y:y+h,x:x+w]
        if min(np.mean(np.any(e[:pad,pad:-pad],axis=0)),np.mean(np.any(e[-pad:,pad:-pad],axis=0)))<.65:continue
        if min(np.mean(np.any(e[pad:-pad,:pad],axis=1)),np.mean(np.any(e[pad:-pad,-pad:],axis=1)))<.45:continue
        inner=gray[y+pad:y+h-pad,x+pad:x+w-pad];bg=float(np.median(inner))
        if np.mean(np.abs(inner.astype(np.int16)-bg)<=20)<.72:continue
        if any(abs(x+w/2-u-uw/2)<.15*t and abs(y+h/2-v-vh/2)<.15*t for u,v,uw,vh in found):continue
        found.append((x,y,w,h))
    found.sort(key=lambda r:r[0])
    if len(found)==1:
        x,y,w,h=found[0]
        if abs(xa+x+w/2-title.x)>.20*t:return None
    elif len(found)==2:
        x,y,w,h=found[0];u,v,uw,vh=found[1]
        if abs(y+h/2-v-vh/2)>.10*t or not .8<=w/uw<=1.25 or not .8<=h/vh<=1.25:return None
        if not 0<=u-x-w<=.45*t or abs(xa+(x+u+uw)/2-title.x)>.22*t:return None
    else:return None
    return tuple(found)


def _outline_label(crop):
    """Strip the thin border before local word recognition; reject unknowns."""
    h,w=crop.shape
    py=max(3,round(.18*h));px=max(4,round(.08*w))
    inner=crop[py:h-py,px:w-px]
    if not inner.size:return None
    bg=float(np.median(inner))
    delta=np.abs(inner.astype(np.float32)-bg).astype(np.uint8)
    _,ink=cv2.threshold(delta,0,255,cv2.THRESH_BINARY|cv2.THRESH_OTSU)
    x,y,tw,th=cv2.boundingRect(ink)
    if not (.10*w<=tw<=.82*w and .18*h<=th<=.70*h):return None
    if abs(x+tw/2-inner.shape[1]/2)>.12*w or abs(y+th/2-inner.shape[0]/2)>.15*h:return None
    if float(delta.max())<40 or not .03<=np.mean(ink>0)<=.30:return None
    # Keep anti-aliased original glyphs for OCR, rather than thresholded edges.
    glyph=255-np.uint8(np.clip(delta[y:y+th,x:x+tw].astype(float)*255/max(1,float(delta.max())),0,255))
    zoom=max(2,round(48/th))
    glyph=cv2.resize(glyph,None,fx=zoom,fy=zoom,interpolation=cv2.INTER_CUBIC)
    words=_words(cv2.copyMakeBorder(glyph,16,16,16,16,cv2.BORDER_CONSTANT,value=255),7)
    if len(words)==1 and words[0][0] in ACTIONS and words[0][1]>=85:return words[0][0],words[0][1]/100
    return None


def _outline_buttons(gray,title,xa,ya,rects):
    hits=[]
    for x,y,w,h in rects:
        crop=gray[y:y+h,x:x+w]
        match=_classify_word(crop)
        source='universal_geometry'
        if match is None:
            match=_outline_label(crop);source='universal_ocr'
        if match is None:return ()
        name,score=match
        hits.append(legacy.Match(name,xa+x+w//2,ya+y+h//2,min(title.confidence,score),w,h,source))
    return tuple(hits) if len({b.name for b in hits})==len(hits) else ()


def _geometry(gray,title,xa,ya,rects):
    out=[]
    for x,y,w,h in rects:
        crop=gray[y:y+h,x:x+w]
        match=_classify_word(crop)
        source='universal_geometry'
        if match is None:
            # OCR only the unresolved button, never the surrounding error text.
            bg=np.median(crop[h//4:3*h//4,w//12:w//4])
            # Normalize the label polarity and remove the gray button fill.
            # OCR sees only dark glyphs on white, not a surrounding rectangle.
            ink=(np.abs(crop.astype(np.float32)-bg)>max(45,.40*max(bg,255-bg))).astype(np.uint8)*255
            ix,iy,iw,ih=cv2.boundingRect(ink)
            if not (.10*w<=iw<=.86*w and .18*h<=ih<=.80*h):return ()
            normalized=255-ink[iy:iy+ih,ix:ix+iw]
            zoom=max(2,round(48/ih))
            normalized=cv2.resize(normalized,None,fx=zoom,fy=zoom,interpolation=cv2.INTER_CUBIC)
            words=_words(cv2.copyMakeBorder(normalized,16,16,16,16,cv2.BORDER_CONSTANT,value=255),7)
            if len(words)!=1 or words[0][0] not in ACTIONS or words[0][1]<85:return ()
            match=(words[0][0],words[0][1]/100);source='universal_ocr'
        word,score=match
        out.append(legacy.Match(word,xa+x+w//2,ya+y+h//2,min(title.confidence,score),w,h,source))
    if len(set(b.name for b in out))!=len(out):return ()
    return tuple(out)


_cache_lock=threading.Lock()
_cache_key=None
_cache_buttons=()
_cache_at=0.


def detect(frame,*,reader=None,fresh=False):
    title=title_anchor(frame)
    if title is None:return None
    h,w=frame.shape[:2];s=title.width/143.
    xa,xb=max(0,round(title.x-2.1*title.width)),min(w,round(title.x+2.1*title.width))
    ya,yb=max(0,round(title.y+max(3*title.height,80*s))),min(h,round(title.y+3*title.width))
    if xb<=xa or yb<=ya:return Dialog(title,())
    gray=cv2.cvtColor(frame[ya:yb,xa:xb,:3],cv2.COLOR_BGR2GRAY)
    key=(title.name,xa,ya,gray.shape,hashlib.blake2b(gray.tobytes(),digest_size=16).digest())
    global _cache_key,_cache_buttons,_cache_at
    with _cache_lock:
        if reader is None and not fresh and key==_cache_key and time.monotonic()-_cache_at<3:return Dialog(title,_cache_buttons)
        if reader is None:
            rects=_geometry_rects(gray,title,xa,ya)
            if rects:
                geometry=_geometry(gray,title,xa,ya,rects)
                _cache_key,_cache_buttons,_cache_at=key,geometry,time.monotonic()
                return Dialog(title,geometry)
            outlines=_outline_rects(gray,title,xa,ya)
            if outlines:
                geometry=_outline_buttons(gray,title,xa,ya,outlines)
                _cache_key,_cache_buttons,_cache_at=key,geometry,time.monotonic()
                return Dialog(title,geometry)
        # White-on-dark and black-on-white text normalized to one polarity.
        k=max(15,min(51,round(title.height)|1))
        normalized=255-cv2.threshold(cv2.absdiff(gray,cv2.medianBlur(gray,k)),45,255,cv2.THRESH_BINARY)[1]
        zoom=max(2,round(2/s))
        words=(reader or _words)(cv2.resize(normalized,None,fx=zoom,fy=zoom,interpolation=cv2.INTER_CUBIC))
        buttons=[]
        for word,conf,x,y,bw,bh in words:
            if word not in ACTIONS or conf<85:continue
            x,y,bw,bh=(round(v/zoom) for v in (x,y,bw,bh))
            surface=_surface(gray,x,y,bw,bh)
            if surface is None:continue
            bx,by,sw,sh=surface;cx,cy=xa+bx+sw//2,ya+by+sh//2
            if not .85*title.width<=cy-title.y<=2.8*title.width or abs(cx-title.x)>1.85*title.width:continue
            buttons.append(legacy.Match(word,cx,cy,min(title.confidence,conf/100),sw,sh,'universal_ocr'))
        if reader is None and not any(b.name in RECOVER for b in buttons):
            # A pale Retry can be missed in mixed-polarity OCR. Search only
            # rectangular light surfaces in the action row and OCR them separately.
            bright=(gray>=185).astype(np.uint8)
            bright=cv2.morphologyEx(bright,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
            _,_,stats,_=cv2.connectedComponentsWithStats(bright,8)
            candidates=[]
            for bx,by,sw,sh,area in stats[1:]:
                cx,cy=xa+bx+sw//2,ya+by+sh//2
                if not (.45*title.width<=sw<=2.7*title.width and .20*title.width<=sh<=.65*title.width and area/(sw*sh)>.62):continue
                if not .85*title.width<=cy-title.y<=2.8*title.width or abs(cx-title.x)>1.85*title.width:continue
                if bx==0 or by==0 or bx+sw>=gray.shape[1] or by+sh>=gray.shape[0]:continue
                if any(abs(b.x-cx)<sw/2 and abs(b.y-cy)<sh/2 for b in buttons):continue
                candidates.append((int(bx),int(by),int(sw),int(sh),int(cx),int(cy)))
            # Unknown companion surface: do not choose Cancel/Leave just because OCR missed Retry.
            unverified=False
            for bx,by,sw,sh,cx,cy in candidates[:4]:
                crop=gray[by:by+sh,bx:bx+sw]
                crop=cv2.resize(crop,None,fx=zoom,fy=zoom,interpolation=cv2.INTER_CUBIC)
                words2=_words(cv2.copyMakeBorder(crop,12,12,12,12,cv2.BORDER_CONSTANT,value=255),7)
                matches=[(word,conf) for word,conf,*_ in words2 if word in ACTIONS and conf>=85]
                if len(matches)==1:
                    word,conf=matches[0];buttons.append(legacy.Match(word,cx,cy,min(title.confidence,conf/100),sw,sh,'universal_ocr'))
                else:unverified=True
            if unverified:buttons=[]
        if len({b.name for b in buttons})!=len(buttons) or any(abs(a.x-b.x)<(a.width+b.width)/2 and abs(a.y-b.y)<(a.height+b.height)/2 for i,a in enumerate(buttons) for b in buttons[i+1:]):buttons=[]
        # A missed companion must not turn a two-button row into a single
        # actionable button. Single buttons are centered; pairs share a row.
        if len(buttons)==1 and abs(buttons[0].x-title.x)>.23*title.width:buttons=[]
        elif len(buttons)==2:
            a,b=sorted(buttons,key=lambda hit:hit.x)
            if (abs(a.y-b.y)>.13*title.width or abs((a.x+b.x)/2-title.x)>.25*title.width
                    or not .7<=a.width/b.width<=1.43 or not .7<=a.height/b.height<=1.43):buttons=[]
        elif len(buttons)>2:buttons=[]
        result=tuple(buttons)
        if reader is None:_cache_key,_cache_buttons,_cache_at=key,result,time.monotonic()
        return Dialog(title,result)


def same(a,b):
    return bool(a and b and a.name==b.name and abs(a.x-b.x)<=12 and abs(a.y-b.y)<=12 and abs(a.width-b.width)<=max(5,a.width*.12) and abs(a.height-b.height)<=max(5,a.height*.12))


def collect(frame,dialog,folder,reason):
    """Local, bounded modal crops; never upload or save the whole desktop."""
    if dialog is None:return
    try:
        dest=Path(folder);dest.mkdir(parents=True,exist_ok=True)
        h,w=frame.shape[:2];t=dialog.title
        x0,x1=max(0,round(t.x-2.1*t.width)),min(w,round(t.x+2.1*t.width));y0,y1=max(0,t.y-t.height),min(h,round(t.y+3*t.width))
        ok,encoded=cv2.imencode('.png',frame[y0:y1,x0:x1,:3])
        if not ok:return
        stem='disconnect_'+hashlib.sha256(encoded.tobytes()).hexdigest()[:16]
        (dest/(stem+'.png')).write_bytes(encoded.tobytes())
        (dest/(stem+'.json')).write_text(json.dumps({'reason':reason,'buttons':[b.name for b in dialog.buttons],'confidence':[b.confidence for b in dialog.buttons]},indent=2),encoding='utf8')
        for old in sorted(dest.glob('disconnect_*.png'),key=lambda p:p.stat().st_mtime,reverse=True)[20:]:old.unlink(missing_ok=True);old.with_suffix('.json').unlink(missing_ok=True)
    except OSError:pass


class Navigator:
    """New fallback only; existing Home/Game/Slot navigation is injected."""
    def __init__(self,capture,click,check,observe_entry,enter,*,detector=detect,report=lambda *a:None,clock=time,stall=30.,timeout=85.,legacy_transition=None):
        self.capture,self.click,self.check=capture,click,check
        self.observe_entry,self.enter=observe_entry,enter
        self.detector,self.report,self.clock=detector,report,clock
        self.stall,self.timeout=stall,timeout
        self.legacy_transition=legacy_transition
    def _verified_click(self,hit,expected_dialog=None):
        self.check();self.clock.sleep(.25);self.check();frame=self.capture()
        if self.observe_entry(frame):return False
        d=self.detector(frame,fresh=True);new=d.choose((hit.name,)) if d else None
        if (expected_dialog is not None and (d is None or d.signature()!=expected_dialog.signature())) or not same(hit,new):raise UnsafeDisconnect('Universal target changed; no click')
        self.click(new);return True
    def run(self,frame,dialog):
        self.report(frame,dialog,'new_disconnect')
        hit=dialog.preferred_action()
        if hit is None:
            # During a dialog transition the title may load before its buttons.
            # Give it a short bounded opportunity to settle, without any input.
            settle_end=self.clock.monotonic()+4.
            while self.clock.monotonic()<settle_end:
                self.check();self.clock.sleep(.45);self.check();frame=self.capture()
                if self.observe_entry(frame):return self.enter(frame)
                if self.legacy_transition is not None:self.legacy_transition(frame)
                fresh=self.detector(frame)
                hit=fresh.preferred_action() if fresh else None
                if hit is not None:
                    dialog=fresh;break
            if hit is None:raise UnsafeDisconnect('No verified disconnect action; check OCR installation and local screenshot')
        if not self._verified_click(hit,dialog):return self.enter(self.capture())
        recovering=hit.name in RECOVER;deadline=self.clock.monotonic()+self.timeout
        total_deadline=self.clock.monotonic()+3*self.timeout+65.
        signature=dialog.signature();transitions=0
        next_signature=None;next_at=None
        single_retry_used=False
        since=previous=last_at=None
        while self.clock.monotonic()<deadline:
            self.check();frame=self.capture()
            if self.observe_entry(frame):return self.enter(frame)
            d=self.detector(frame)
            now=self.clock.monotonic()
            current=d.signature() if d and d.buttons else ()
            # A genuinely different dialog starts a new recovery phase.
            if current and current!=signature:
                since=previous=last_at=None
                if next_signature!=current or next_at is None or now-next_at>5.:
                    next_signature,next_at=current,now
                else:
                    if self.legacy_transition is not None:self.legacy_transition(frame)
                    new=d.preferred_action()
                    if new is None:raise UnsafeDisconnect('No verified action for changed dialog')
                    transitions+=1
                    if transitions>2:raise UnsafeDisconnect('Disconnect dialog transition budget exhausted')
                    self.report(frame,d,'changed_disconnect_dialog')
                    if not self._verified_click(new,d):return self.enter(self.capture())
                    signature=current;recovering=new.name in RECOVER
                    single_retry_used=False
                    deadline=min(total_deadline,self.clock.monotonic()+self.timeout)
                    next_signature=next_at=None
                self.clock.sleep(.45);continue
            next_signature=next_at=None
            fallback=d.choose(EXIT) if d and recovering else None
            # A recovery-only modal has no safe exit button. Permit just one
            # additional click after continuous verification of the same button.
            # No restart or guess on unknown/loading screens.
            single=(d.choose(RECOVER) if d and recovering and len(d.buttons)==1
                    and not single_retry_used else None)
            target=fallback or single
            if target:
                if not same(previous,target) or last_at is None or now-last_at>5.:since=now
                previous,last_at=target,now
                if now-since>=self.stall:
                    self.report(frame,d,'recover_stalled_exit' if fallback else 'recover_only_retry')
                    if not self._verified_click(target):return self.enter(self.capture())
                    if fallback:
                        recovering=False;deadline=min(total_deadline,self.clock.monotonic()+65.)
                    else:
                        single_retry_used=True;deadline=min(total_deadline,self.clock.monotonic()+self.timeout)
                    since=previous=last_at=None
            else:since=previous=last_at=None
            self.clock.sleep(.45)
        self.report(frame,self.detector(frame),'entry_not_verified')
        raise UnsafeDisconnect('Universal reconnect timed out; no blind clicks or game restart')
