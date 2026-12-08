"""Image-driven reconnect state machine; *only* the macro owner supplies UI input.

This module deliberately does not import tkinter or Roblox-specific APIs. Matching
is deterministic and testable with previously captured screenshots. Every action
has an independently observed gate before the next action is permitted.
"""
from __future__ import annotations

import dataclasses
import os
import time
from typing import Callable, Optional

import cv2
import numpy as np


class ReconnectError(RuntimeError):
    pass


class NewDisconnect(ReconnectError):
    pass


@dataclasses.dataclass(frozen=True)
class Match:
    name: str
    x: int
    y: int
    confidence: float
    width: int
    height: int
    source: str = "opencv"


# ROIs are fractions of the frame dimensions, not screen pixels. They are
# restricted by the full screenshots the user provided, to reject duplicate
# labels on different panels (e.g. Redeem vs VIP Servers or two START buttons).
REGIONS = {
    'slot_a': (.20,.20,.43,.45),
    'select': (.18,.52,.45,.72),
    'play_small': (.34,.46,.65,.65),
    'codes': (.32,.66,.67,.86),
    'lobby': (.30,.35,.70,.78),
    'ps_input': (.01,.76,.17,.98),
    'generate': (.01,.83,.17,.99),
    'play_large': (.72,.62,.99,.94),
    'missions': (.10,.24,.40,.86),
    'outskirts': (.58,.47,.78,.74),
    'outskirts_selected': (.28,.25,.60,.45),
    'create': (.40,.71,.66,.83),
    'start': (.46,.70,.69,.83),
}
# New Raid markers are deliberately separate from the original Mission assets.
RAID_REGIONS = {
    'raids': (.32,.27,.50,.44),
    'attack_selected': (.29,.26,.56,.37),
    'female_raid': (.60,.54,.76,.63),
}
RAID_ASSETS = tuple(RAID_REGIONS)
THRESHOLDS = {name:.82 for name in REGIONS}

THRESHOLDS.update({'reconnect':.90, 'slot_a':.86, 'select':.85,
                   'start':.88, 'generate':.85, 'ps_input':.87})


# The English Roblox disconnect/Home UI anchors below were extracted from the
# user-supplied recording (22 Nov 2026). They are compact binary glyph masks
# held inline so that all original recognition images stay byte-for-byte intact.
# OpenCV alone handles this navigation; there is no OCR, API or remote request.
# If Roblox changes these labels the route MUST fail closed (no blind click).
_CLIENT_UI_B64 = {
    'disconnect_title': 'iVBORw0KGgoAAAANSUhEUgAAAI8AAAAhCAAAAADFHqfRAAAA80lEQVRYw+1V7Q7DIAjsNb7/K9/SxSIofixZarJxP5ozICBfPY5A4B/AJ3w0TlIbAjInvvm4RWNnL2jsqUqyR5TM7AnIyQ92dm3yy4275FQNlVkhMPw6QBqxsOOtxjv5rU43GRTXkE9W4q1OXdghV7fYXGanGGl5LKCIDJ+yXHmhvgUxBCfcSf94W4jeSrCvg33ElQy6zysSrPaP+KCkCB+0O7uzwdnUnOPNDHhL9PH5gqaUkbNkkFYzqGuSwX52aFUtjqPxhoeOhNP81H1WxwZNJg2EmqGVLO1nWFo+lyEhgwSJSnVLS7b/CQKBQCAQ+F28ABtyVUI/bHCmAAAAAElFTkSuQmCC',
    'leave_button': 'iVBORw0KGgoAAAANSUhEUgAAAFMAAAAkCAAAAADQ/lmlAAAAfUlEQVRIx+2U3Q6AIAhG/Vrv/8qnmWKu1irsyuEFIIMz+Zki/X6WFMxgBjOY0uy1ry9ichMwpWwWWf0OpqVnLUFpMwfWUzuVTDMLyi6e2tUb4up3MGkIdmFtZGDuOsFtczWyS2r5uvGf4nl4Hv0uUYdNv2MfmPHXBTOYszE3syQgV0TkLe8AAAAASUVORK5CYII=',
    'home_game_title': 'iVBORw0KGgoAAAANSUhEUgAAAJoAAAAqCAAAAABuXh2+AAABbElEQVRYw+1X0ZKDIAxknf7/L+9ZQ4EEFLRwN3OTfUBLQ1hCAmsIDodjIcivhr+0sxBwPIu2mjCgwyg+xYyYQ20K8KGPMC9qu0fKsuWNMk0KQJotRy72iT2q+FonTbsTbPWC44qRfheN3iyZl8H+qxxqJyd2vailETgSJLbZHyrDdx/IkoDlpp2c2g3lWpW3NlIlSVnCSLVOqNBWQfLrY+SJk02N39FKF5j9Lnd0LCB4UK9b7YQqZfdGjk6kt8zt6OtMqpw8pYaSH2O7NzGUaLBAl5lx4nA4HP9cyQ7eobQHb0fgcvEh+qrl2l1J+yvUDoXDpCeJkEVqKR4L/cooXm9r2AfXe6lheKEvoLTufQ17+9sg3dhRu+YbnDa1QB3IK607J2qilZm/M0yEzhIOq8vAVCn/UslsLSFpj4teBs3MsOsySHoWTS3LDw2Gca07gRrkIKBKvVLLIm0z0lWAFcwcDodjgXBdKGEH8AOBXKgkUyC3lAAAAABJRU5ErkJggg==',
    'game_detail_title': 'iVBORw0KGgoAAAANSUhEUgAAAawAAAAvCAAAAACa8KGyAAACRElEQVR42u2Z63bjIAyEPT55/1eenr2cBoME4ua4u/P9aFOXKCOBJCDHIYQQQgghhBBCCCGEEOLRIH9A62EnnDHBQuCEOfqOrnSG8zGL8LK8IywVNynatwbwIDlDnP9RFeFPd+Blu/XBFAKbpfr5zeSWyeJTPOe6EODbNeJfyyy8Z4zfP3B5/Z5W5NOM6maFefhwsVltDswscsRU8c7MIDxXkg5lyKGtqk9Wb89iNMPI6++DzhutuboM4lhGFwLipox3Fkk9WmUs21xWs8Y2GPQf0B9lDOJgZOhPX8sUncRnzZVuWdMehsogkhaPJL/T179GIO0DSQWBWwSTmpF0D0T9qApom0o/HVlgkRkoVTbkrPGwL7MY3mkAeZFD+tzbIqCojBis56UA1xR/Y5VmVnYkgz1mnYe7zll0HqF5mbBwe4bQiEIFsm4zIW23h2UZ5PD8dA0g1i+Q6GQyPN0zKjecE16e/9XP+vhxjH2zxNvjeuMNRtfZ9eOH59ityLXj5zcm3CNvLefI4g1cL6CxB8J0YuGG6D4s484sAn9ZsIjy2UJkGezMQvoz8t4s1lS2TrfbPTxDq9gRYVwfsH3vwMmUcgT0GiHdUNdUsl59uHM1vuzSkhZ5Zhtc/Plv0RPyZo3s6hRJDGa+CrQExLuWKfVoq7Q/8lqP0zG4P7NQLXYwejYihRDDtcwTMFMI4fyFymm81eO2dLvzGJktFMdyIBA9dIfYjcXEvQBMGWipRGD1TnsohBBCCCGEEEIIIYQQQoh7+ALC6uwzbzcgDwAAAABJRU5ErkJggg==',
}
_CLIENT_UI_B64['leave_256'] = 'iVBORw0KGgoAAAANSUhEUgAAAEAAAAATCAAAAAAFGFRbAAABhUlEQVQ4EaXBP2gTYRjA4d+bDi2CyiE2WgK6CCaglkpBePk+aHuCglAdO3cSg3+GkqKuB4KISzo4tOLcHHapWIkgElxUvMMhQ5CUUKGCrYPWQbF653If3cI9jyj5iJKPKPmI4rAmoE+iOKwJ6JMoDmsC+iSKw5qA/ypT3nYr4si5E/u+PuteLtWBa5+eU5nytlsRDlEc1gSkRv1wY2Qm7Izvf/fLP/3g6Gz9C4evL2yO+uHGyEzYISOKw5qARKG20gbfWyZxYO5x9+bHJpOVeqG20gbfWyYjisOagESxSmp9kWOnSoeGGvHkmYfceN8qVkmtL5IRxWFNQKJYXeqSujj+pvNtrhF7tx7tXr3/vVhd6rKHKA5rAhID89EqiaHbTz8weLcRM9vbLT1hYD5aZQ9RHNYEpMam16JCuf3zztuX3qXjYcxZ8+d1DGPTa1Gh3P5BRhSHPU9ic4HyxPBOr7l18sLBzy+uvIoZrP299xsoTwzv9JpbZETJR5R8RMlHlHxEyecfbZR1dcUxfDkAAAAASUVORK5CYII='
_CLIENT_UI_B64["body_256"] = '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'
_CLIENT_UI_B64["title_256"] = 'iVBORw0KGgoAAAANSUhEUgAAAI8AAAAiCAAAAABDitV/AAAEvUlEQVRYCc3BbUxVZQDA8f9z5RKldhL0+k4fCrSc0/vBtfmUm+0kimtpKjo5XWcOPGSTjMydtqOmE1e+3MnVdGOW00yMPHChm/hSJ70uY86UofmSwBSV1QdnmNwDCnbRD/durm+2nd9PSFxFSFxFSFxFSFxFSFxFSFxFSFxFSFxFSP5D9rtN5fzPfBZGlGRCkuAPQc+dpmPfdwLrX2NBE09KcIJp8xifhRElmZAk+EM8dH3FVcgpaVrm8KR8mW3aPMZnYURJJiQJ/hCBa0NztJQbCzt4sr4bYto8xmdhREkmJAn+EIFmmLyW7Xt5so48bdo8Jr0GI0oyIUnwhwg0A+UvXShA0x0Vz6w3h3XWl7eBJ3d6Fo3bL5Mye1pmx297LoOmV+8rnJB2bkMraHr1vsIJaec2tALevGnD24+Xt4Mnd3oWjdsn5z0FOCrevGnD24+Xt8MzC9Xnruz6DCNKMiFJ8IcINANF+fcnP9B0R6UwQNztObGU0onENRalbh5P3L1Vx9H0W/1SgQsFoOm3+qUCFwogNTiOuKaCrpTSicQ1/vE2cY6aGhxHXFNBV9oX2TxkREkmJAn+EIFmYE4xU//RdEfF8u0vH/jWlUMsKKCyonNmXdvid3rK6gYZL9/N+1vTubj+5uLZ5F9F07m4/ubi2eRfpTBwe92ZwStHbalcUEBlRefMujafhWlDYeD2ujODV47aUlkYoLwqXX8VI0oyIUnwhwg0A3lLmdKh6Y7KV1m/bLkBiOqM+hLiPLXK0dUw4htP2bea3jU9xsh9lNSj6V3TY4zcR0m9qBmw9hBMKj31YXVGfQm9fBamjagZsPYQTCo9taxq0K8fgc/CiJJMSBL8IQLNwPvzul5H0x2VMZ8rXAnXdKfXEDxAXEaYjdWA5fuhVNMdFZQIpo2mOyooEUw7I8wjrUtqCB6gl8/CtMkI80jrosPs+Bp8FkaUZEKS4A8RaAZ2vdiwBE13VOj/Zs4LnF32bJjNFnEZYTZWAwcGH1yn6Y4KSgTTRtMdFZQIpp0R5pGWD8JstujlszBtMsI80lJUx/a94LMwoiQTkgR/iEAzTFnJpio03VHx3gN/MMU8Ful/cjlxnlrlyKcwrMKztULTHRWUCKaNpjsqKBFM21OrbKqilyfS/+RyeqXXsPoonlplUxW9xMF+tgkjKjCiJBOSBH+IwLWhU7U+LYu60HRH9e64srcte6t3zeHiOVTsj+Xet96b3xM8MtAYE5t7S9MdFZQIpo2mOyooEUybovxY2YnYaLmN4jlU7I/l3rc8dp/o2rRbRfmxshOx0XIbq97o2fDTkE9GYURJJiQJ/hAPXV1+EzTdUccHvcS1LurouzWLuLszHgTHEte95kc03VFBiWDaaLqjghLBtEkLjqVX8em+W7OIuzsjtlqFezme4Fh6FZ8etrM/0PkgzYiSTEgS/CHoudPyc00XoOmOyvPzX1H+bNj5F6TNU4d3Nuw+j3duzohYw57fQdMdFZQIpo2mOyooEUwbvLOmZnZfqjwGafPU4Z0Nu8/Tb+mk1Osr2ryzpmZ2X6o8BplF/pSzZR+PN6IkExJXERJXERJXERJXERJXERJXERJXERJXERJXERJXERJX+ReCW80IPIqoxQAAAABJRU5ErkJggg=='
_CLIENT_UI_CACHE = {}


def _ui_template(name):
    if name not in _CLIENT_UI_CACHE:
        from base64 import b64decode
        encoded = np.frombuffer(b64decode(_CLIENT_UI_B64[name]), dtype=np.uint8)
        decoded = cv2.imdecode(encoded, cv2.IMREAD_GRAYSCALE)
        if decoded is None or decoded.std() < 5:
            raise ReconnectError('Embedded Roblox UI anchor could not be decoded')
        _CLIENT_UI_CACHE[name] = decoded
    return _CLIENT_UI_CACHE[name]


def _find_ui_text(frame, name, roi, threshold=.82, scales=(1.0, .9, 1.1, .8, 1.2)):
    """Match an anchored, locally embedded UI label with bounded scaling."""
    if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return None
    h, w = frame.shape[:2]
    if h < 480 or w < 800:
        return None
    x0,y0,x1,y1 = roi
    xa,ya,xb,yb = max(0,int(w*x0)),max(0,int(h*y0)),min(w,int(w*x1)),min(h,int(h*y1))
    if xb<=xa or yb<=ya:
        return None
    image = cv2.cvtColor(frame[ya:yb,xa:xb,:3], cv2.COLOR_BGR2GRAY)
    image = cv2.threshold(image, 185, 255, cv2.THRESH_BINARY)[1]
    original = _ui_template(name)
    best=None
    for scale in scales:
        tw=max(8,round(original.shape[1]*scale)); th=max(8,round(original.shape[0]*scale))
        if image.shape[0]<th or image.shape[1]<tw:
            continue
        tpl = original if scale==1.0 else cv2.resize(
            original,(tw,th),interpolation=cv2.INTER_NEAREST)
        # A nearly uniform patch must never be taken as a positive match.
        if tpl.std()<5:
            continue
        _,score,_,at = cv2.minMaxLoc(cv2.matchTemplate(
            image,tpl,cv2.TM_CCOEFF_NORMED))
        if best is None or score>best.confidence:
            best=Match(name,xa+at[0]+tw//2,ya+at[1]+th//2,
                       float(score),tw,th)
    return best if best is not None and best.confidence>=threshold else None


def find_scaled_reconnect(frame, template):
    """Conservative fallback for resized Reconnect dialogs, irrespective of body text.

    Requires the Disconnected title and the white Reconnect label at the
    expected offset. Does not change the original exact-template path or
    use the Leave-only route. No click is performed here.
    """
    if template is None or frame is None or frame.ndim != 3:
        return None
    scales = (1.0, .975, 1.025, .95, 1.05, .925, 1.075, .90, 1.10,
              .875, 1.125, .85, 1.15, .80, 1.20)
    title = _find_ui_text(frame, 'disconnect_title', (.35,.30,.65,.53), .78, scales)
    if title is None:
        return None
    h,w = frame.shape[:2]
    tw = title.width
    xa = max(0, int(title.x + .18 * tw))
    xb = min(w, int(title.x + 1.08 * tw))
    ya = max(0, int(title.y + .95 * tw))
    yb = min(h, int(title.y + 1.65 * tw))
    crop = frame[ya:yb,xa:xb,:3]
    if not crop.size:
        return None
    # Include the expected scale inferred from the title and nearby scales.
    base = tw / _ui_template('disconnect_title').shape[1]
    best = None
    for scale in (base, base-.025, base+.025, base-.05, base+.05):
        t = cv2.resize(template, None, fx=scale, fy=scale,
                       interpolation=cv2.INTER_CUBIC if scale>1 else cv2.INTER_AREA)
        bh,bw = t.shape[:2]
        if bh > crop.shape[0] or bw > crop.shape[1]:
            continue
        _,score,_,(x,y) = cv2.minMaxLoc(cv2.matchTemplate(crop,t,cv2.TM_CCOEFF_NORMED))
        cx,cy=xa+x+bw//2,ya+y+bh//2
        if not (.42*tw <= cx-title.x <= .85*tw and
                1.05*tw <= cy-title.y <= 1.55*tw):
            continue
        patch = frame[cy-bh//2:cy+bh//2,cx-bw//2:cx+bw//2,:3]
        if not patch.size or np.mean(np.all(patch>185,axis=2)) < .60:
            continue
        if score >= .85 and (best is None or score>best.confidence):
            best = Match('reconnect',cx,cy,float(score),bw,bh,'opencv_scaled_dialog')
    return best


def find_error_256_leave(frame):
    """Recognize the specific two-button Error 256 modal, not generic errors."""
    scales = tuple(x / 100 for x in range(65, 151, 2))
    if frame is None or frame.ndim != 3:
        return None
    h,w=frame.shape[:2]
    gray=cv2.cvtColor(frame[:,:,:3],cv2.COLOR_BGR2GRAY)
    xa,ya,xb,yb=int(w*.40),int(h*.32),int(w*.60),int(h*.48)
    crop=gray[ya:yb,xa:xb]
    title=None
    for scale in scales:
        t=cv2.resize(_ui_template('title_256'),None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
        th,tw=t.shape
        if crop.shape[0]<th or crop.shape[1]<tw: continue
        _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(crop,t,cv2.TM_CCOEFF_NORMED))
        if title is None or score>title.confidence:
            title=Match('title',xa+x+tw//2,ya+y+th//2,float(score),tw,th)
    if title is None or title.confidence<.78:
        return None
    base=title.width/143
    def local(name, dx, dy):
        tpl=_ui_template(name)
        best=None
        for scale in (base,base*.95,base*1.05,base*.90,base*1.10):
            t=cv2.resize(tpl,None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
            th,tw=t.shape
            cx=title.x+dx*scale; cy=title.y+dy*scale
            xa=max(0,int(cx-tw/2-12*scale)); xb=min(w,int(cx+tw/2+12*scale))
            ya=max(0,int(cy-th/2-12*scale)); yb=min(h,int(cy+th/2+12*scale))
            crop=gray[ya:yb,xa:xb]
            if crop.shape[0]<th or crop.shape[1]<tw: continue
            _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(crop,t,cv2.TM_CCOEFF_NORMED))
            if best is None or score>best.confidence:
                best=Match(name,xa+x+tw//2,ya+y+th//2,float(score),tw,th)
        return best
    code=local('body_256',0,94)
    leave=local('leave_256',-94,185)
    if code is None or leave is None or code.confidence<.80 or leave.confidence<.86:
        return None
    return Match('leave',leave.x,leave.y,min(title.confidence,code.confidence,leave.confidence),leave.width,leave.height,'opencv_error_256')



def find_reconnect_dialog_leave(frame):
    """Find the left Leave button on a two-button Disconnect modal.

    Only use after a verified Reconnect click, never as a global disconnect
    trigger. The code/body can vary. Require the real title and the dark
    Leave label at its title-relative offset (not a fixed screen coordinate).
    Reconnect may disappear/disable while a stalled request is pending.
    """
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3:
        return None
    h,w=frame.shape[:2]
    if h<480 or w<800:
        return None
    gray=cv2.cvtColor(frame[:,:,:3],cv2.COLOR_BGR2GRAY)
    xa,ya,xb,yb=int(w*.40),int(h*.30),int(w*.60),int(h*.53)
    area=gray[ya:yb,xa:xb]
    title=None
    for scale in (1., *tuple(i/100 for i in range(65,151,2))):
        t=cv2.resize(_ui_template('title_256'),None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
        th,tw=t.shape
        if area.shape[0]<th or area.shape[1]<tw:continue
        _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(area,t,cv2.TM_CCOEFF_NORMED))
        if title is None or score>title.confidence:
            title=Match('disconnect_title',xa+x+tw//2,ya+y+th//2,float(score),tw,th)
        if score>.98:break
    if title is None or title.confidence<.82:return None
    base=title.width/143.
    best=None
    for scale in (base,base*.95,base*1.05,base*.90,base*1.10):
        t=cv2.resize(_ui_template('leave_256'),None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
        th,tw=t.shape
        cx=title.x-94*base;cy=title.y+185*base
        # Small vertical variation in modal layout for different error bodies.
        x0=max(0,int(cx-tw/2-18*base));x1=min(w,int(cx+tw/2+18*base))
        y0=max(0,int(cy-th/2-45*base));y1=min(h,int(cy+th/2+45*base))
        crop=gray[y0:y1,x0:x1]
        if crop.shape[0]<th or crop.shape[1]<tw:continue
        _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(crop,t,cv2.TM_CCOEFF_NORMED))
        px,py=x0+x+tw//2,y0+y+th//2
        # Require a dark button surface (unlike the white Reconnect button).
        patch=gray[max(0,py-th//2):py+th//2+1,max(0,px-tw//2):px+tw//2+1]
        if not patch.size or np.median(patch)>120:continue
        if score>=.86 and (best is None or score>best.confidence):
            best=Match('leave',px,py,float(score),tw,th,'opencv_stalled_reconnect')
    if best is None:return None
    return dataclasses.replace(best,confidence=min(title.confidence,best.confidence))


def find_leave_disconnect(frame):
    """Distinct Roblox Leave-only disconnect dialog; require *both* text labels.

    Also recognizes the verified Error 256 two-button dialog.
    Other errors retain the existing Leave-only recognition.
    """
    special=find_error_256_leave(frame)
    if special is not None:
        return special
    title=_find_ui_text(frame,'disconnect_title',(.33,.30,.68,.53),.85)
    if title is None:
        return None
    leave=_find_ui_text(frame,'leave_button',(.32,.49,.69,.73),.86)
    if leave is None:
        return None
    h,w=frame.shape[:2]
    dy=leave.y-title.y
    if not (.12*h < dy < .23*h) or abs(leave.x-title.x)>.055*w:
        return None
    # Confirm the target really lies within a pale Leave-button surface.
    y,x=leave.y,leave.x
    patch=frame[max(0,y-6):y+7,max(0,x-35):x+36,:3]
    if patch.size==0 or np.mean(np.all(patch>185,axis=2))<.60:
        return None
    return Match('leave',leave.x,leave.y,min(title.confidence,leave.confidence),
                 leave.width,leave.height,'opencv')


_CLIENT_UI_B64['home_sidebar'] = 'iVBORw0KGgoAAAANSUhEUgAAACkAAAAsCAAAAADdxs6ZAAACbUlEQVQ4EY3BTUiTcRzA8e/PTAKb5Y+kCEJ6goEhIdihKNYLBoEy6RLUYdAhGeE6FIIRVIeCtFkhvdALhAdvkqcOvaygUhoIBUYsYkGHv2aDylLi0Wltj/7VNZDn8xHFJ1F8EsUnUf4X6ljR/pwiohQqbY8K3L80xX9EKbD51jbyPpz4RCFRljp8sZw5f873UkCURYGOZhY9ahtnCVEW1N/cxFIjrUkWiTKvJHaqlEKz3VdnsESZU3V7J8WGWsaYJ8qcaPtKik1f7WaeKHNK1g5TrD4zwzxRLEMxx8USxTIUc1wsUSxDMcfFEsUyeI69A7b24nFcLFEsg8dxyTF4HBdLFMvgcVxyDB7HxRLFMngclxyDx3GxRLEMHsclx+BxXCxRrPQq8momZpGyz+RlnRksUazoyTV4spTi+XXzBgtEWbS+ekNlZXnZSqanJn9+H/vylSVE8UkUn0TxSRSfRPFJFJ9E8UkUn0TxSRR4c3oAGs7uYzmigIkkIBwPshxRwEQSEI4HWdNaO/pgWC9eP17RPRutvDNARax29G6KHFHAXEjC3tZg6dPJ/tpDjePJl8/31Iz179hV7z753be9MTQCiAKGvMlgY9f2Ce7+uZLc/7F6sHmo8v3BTdcO/JC+x12AKGBaXkDjpWCsoRlawtFkXSaQCqUxTbvbyXkYA0QBE0lAOB48GtsJ57acTdZlAqlQGtNU07YjC39nAVHARBIQjgc3vO7uqb1/fjBZlwmkQmlM0+irngerj3T9BkQBE0lAOB6koXP91L3LG5N1mUAqlMY0vd3XuTH77Mw3QJQCVT+yFFo3Pk2eKD79A/CPwEWgZvlbAAAAAElFTkSuQmCC'
_CLIENT_UI_B64['charts_sidebar'] = 'iVBORw0KGgoAAAANSUhEUgAAACkAAAAsCAAAAADdxs6ZAAACsUlEQVQ4EY3BUWiWVRjA8f+zZKY1ZM/G2iQWlHhVEXQRdIgWwizhzYR2cCaCFVkMPGViF33dBKNYhRwhqu0itFJ38I0KIboKggPBaOyioprRhWKU7cVhoZHf6iw8xPt18/5+ojQkSkOiNCRKpy4B2nQSpW74jY0k5w+cpU6Uun17TpCMH52mTpQ6Zw1JDJ46UeqcNSQxeOpEqXPWkMTgqROlzllDEoOnTpSsa8fNwF2bDUkMnjpRskef41+GJAZPnSiZswZw1pDE4KkTJXPWAM4akhg8daJkzhrAWUMSg6dOlMxZAzhrSGLw1ImSOWsAZw1JZNW5g2fJRMmcNYCzhiT+sADYY++QiZI5awBnDUkMHojBk4mSOWsAZw1JDB6IwZOJkjlrAGcNSQweiMGTiZI5awBnDUkMHojBk4mSOWsAZw1JDB6IwZOJko09y/8cPkUmSrZmx0Y6nP+wTSZKQ6I0JEpDojQkSkOiNCRKQ6I0JAr377ztl7m3tSwqOt16+WeuEWXXvpPz/eO/TpVFRaepxRmuER2YPfwJ3ND/Z/nY9lvmZle4Y+vwT8eWNhyYHv/9utFLP56eu/eRv+dPtUVHD42ukAyWC/PXj71+esPJz889eHH/YPnN999e3XMhzl+efX+pmDwjunfLblYNlk98x6uXJll/Zf3dLz8wUD7/JUwtzrDp3We+BkS3ua2sGiyLiomhVvdL913tWjvSVxYVTC3OwMGHf/v4+F+iwx+8+AWs6VlbFhUTQ63tjz95YdPRkb6yqGDqzDTQe4878qkobttbX/XvlcmyqJgYao3tfqq9f8tIX1lU0Lqp1R54KPDmR8dF6dq1s/fK3CvryqJiYqjVc2Tz8omnR/rKooI7X7vxvc9euF0WDv0hStK7vMJ/9OIKWXfPEqzrXgZRGvoHIy7iRVhV7akAAAAASUVORK5CYII='
_CLIENT_UI_B64['continue_heading'] = 'iVBORw0KGgoAAAANSUhEUgAAAGIAAAAWCAAAAAAefRYFAAADsElEQVRIDbXBf0yUZQDA8e8DVyjTwjfBH8+WWZtQN6fFxctN0T9OV/5Itx5auEHOiWfq5jHKC5cNN1qznLg9W5lJCdpcbSc65i28Jq1kUzIG8Y8vDanmi5eUUgGBIF53x0Ft6fKf+3yEQbIJg2QTBskmDMY5CvIy+7vO/sb/0wUs6+e+CYO4hdVPETVWs3+Ie9rtuBwA6laQ0899EwYxhQccjGsuHuVeutOCXuC9JTw3wH0TBlFzv5rGhSPWLHPbw+0b/iTKkTLCJJE+SEx3WtDLv4n0Qe7CwW3+IQyialfyaUUEmLf79QEQmwpzUrtCB0egahWundunhw/XRD7Im8NwH99ur1qFi6pVuHZunx4+XBPhcG7vauDEgisvAxuLnqQzUBMhQRjAjI6UG0v6meA4tpwYS/2OVlSXE7Xn6GcFxJwv0gqJVlSXE7XnKAF32AWEnJaHlE9WEtO4mQRhAMtP8EUpk7bsxa4bLlzEsd1oxdDJjmVr6clbmnXQ0f4xvc1aIdGKoZMdy9bSk0fAHXYBIafloWQfgVq2vsDmRsYJA1Ca999hUscjfxTcwHE2586im1pR0gQNuWQP0J0W9AJaIdGKkiZoyCV7IOAOu4CQ0/LQltW6PkJ6i/HNBsYJA1jzEccrmJDVRu2bwKa3URe1QgKVXkyb7rSgF9AKiVZIoNKLaQfcYRcQclqemd9zvQd4PKMnj3HCABYHaXmRCbkNVH0IrKyl/HOtkIDfh2nTnRb0Aloh0QoJ+H2YdsAddgEhp+XJbSAh8ugd4oQBpHZkRNa3EiN7mHuJI3uB4ncpOq8VEvD7MG2604JeQCskWiEBvw/TDrhvLgRCTssz5zuCjcSdihAnDKK27OWnbR2QWrajtInOab8sHYJ6k2eua4UE/D5Mm66presArZBohQT8Pky7bgVP9zLnyxmWh8sPta27A+ljt0gQBlEpp3O53fJD5rOzGM7/9Y2dtB+6VfQ8Z7aiFRLw+zBtzuVw4OLseq2QaIUE/D5Mu9JL86HHSudjeSjbRWPtkHPHpR0kCIMYqfOJG3mtnqlncojpXXMNrZCA34dpU7YLGFygFRKtkIDfh2k/0eQAvs6ebXl44PRi4rxBxgmDOFHy6jz4K1R9BZhS8VIGg6G3+kArJOD3Ydo4Kl9xcDVfKyRaIQG/D9Nm9f4MLmw85bQ84CgrzmSsc985EoTBhFmZ/ddGSZj74M8R/mvKvL5e7iJl/shVJs00fhxlkjBINmGQbMIg2f4G5rdJsnLPXjIAAAAASUVORK5CYII='

def _find_home_anchor(frame, name, roi, threshold, scales):
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3:
        return None
    h,w=frame.shape[:2]
    if h<480 or w<800:return None
    x,y,X,Y=(int(roi[0]*w),int(roi[1]*h),int(roi[2]*w),int(roi[3]*h))
    area=cv2.cvtColor(frame[y:Y,x:X,:3],cv2.COLOR_BGR2GRAY)
    tpl=_ui_template(name)
    best=None
    for scale in scales:
        tw,th=round(tpl.shape[1]*scale),round(tpl.shape[0]*scale)
        if tw>area.shape[1] or th>area.shape[0]:continue
        resized=cv2.resize(tpl,(tw,th),interpolation=cv2.INTER_AREA if scale<1 else cv2.INTER_LINEAR)
        _,score,_,loc=cv2.minMaxLoc(cv2.matchTemplate(area,resized,cv2.TM_CCOEFF_NORMED))
        if score>=threshold and (best is None or score>best.confidence):
            best=Match(name,x+loc[0]+tw//2,y+loc[1]+th//2,float(score),tw,th,'opencv_home_anchor')
    return best


def find_roblox_home_shell(frame):
    """Home/Continue visible, but not permission to click any game.

    The three independent anchors are from the reported clipped-card screen.
    A scroll target is the visible Continue heading, never the clipped card.
    """
    scales=tuple(i/40 for i in range(24,57))
    home=_find_home_anchor(frame,'home_sidebar',(0.,.055,.075,.24),.85,scales)
    if not home:return None
    charts=_find_home_anchor(frame,'charts_sidebar',(0.,.12,.075,.34),.83,scales)
    if not charts or abs(home.x-charts.x)>max(home.width,charts.width)*.5:
        return None
    if not 1.1*home.height < charts.y-home.y < 2.3*home.height:
        return None
    heading=_find_home_anchor(frame,'continue_heading',(.045,.12,.30,.96),.86,scales)
    if not heading:return None
    return Match('home_shell',heading.x,heading.y,min(home.confidence,charts.confidence,heading.confidence),heading.width,heading.height,'opencv_home_shell')


def find_roblox_home_game(frame):
    """Locate the AOT:R card text within Roblox Home / Continue."""
    # Home navigation must start from a verified Home sidebar, not a title
    # appearing on a details page, a modal or in the game itself.
    if not _find_home_anchor(frame, 'home_sidebar', (0.,.055,.075,.24), .85,
                             tuple(i/40 for i in range(24,57))):
        return None
    label=_find_ui_text(frame,'home_game_title',(.02,.20,.97,.97),.84)
    if not label and isinstance(frame, np.ndarray) and frame.ndim == 3:
        # Adaptive capture rescales thin antialiased text. Preserve the original
        # title, ROI and threshold; use a soft white foreground representation.
        from thebums_extra_failsafe import white_mask
        h, w = frame.shape[:2]
        if h >= 480 and w >= 800 and frame.shape[2] == 3:
            xa, ya, xb, yb = int(.02*w), int(.20*h), int(.97*w), int(.97*h)
            roi = white_mask(frame[ya:yb, xa:xb])
            original = _ui_template('home_game_title')
            best = None
            for scale in (1.05, 1.06, 1.07, 1.08, 1.09, 1.10):
                tpl = cv2.resize(original, None, fx=scale, fy=scale,
                                 interpolation=cv2.INTER_LINEAR)
                th, tw = tpl.shape
                if th > roi.shape[0] or tw > roi.shape[1]:
                    continue
                _, score, _, (x, y) = cv2.minMaxLoc(
                    cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED))
                if score >= .84 and (best is None or score > best.confidence):
                    best = Match('home_game_title', xa+x+tw//2, ya+y+th//2,
                                 float(score), tw, th, 'opencv_soft_home')
            label = best
    if not label:
        return None
    # Move upwards from the text into the matching game's thumbnail.
    cy=label.y-round(95*label.height/42)
    if cy < 20:
        return None
    return Match('home_game',label.x,cy,label.confidence,label.width,label.height)


def find_roblox_game_play(frame):
    """Find the BLUE Play button with the WHITE right-pointing triangle.

    This is the button on the Attack on Titan Revolution detail page in the
    user's recording, *not* a generic PLAY text/icon elsewhere in Roblox.
    A verified game title, a blue button, AND its white triangle are required.
    """
    title = _find_ui_text(frame, 'game_detail_title', (.12, .07, .90, .70), .82)
    if title is None:
        return None

    h, w = frame.shape[:2]
    expected_x = round(title.x - .21 * title.width)
    expected_y = round(title.y + 2.05 * title.height)
    xa = max(0, expected_x - round(.42 * title.width))
    xb = min(w, expected_x + round(.42 * title.width))
    ya = max(0, expected_y - round(.90 * title.height))
    yb = min(h, expected_y + round(.90 * title.height))
    if xa >= xb or ya >= yb:
        return None

    crop = frame[ya:yb, xa:xb, :3]
    # Roblox's bright blue Play button: HSV blue, not gray loading skeletons.
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    blue = cv2.inRange(hsv, (100, 110, 115), (130, 255, 255))
    blue = cv2.morphologyEx(blue, cv2.MORPH_CLOSE,
                            np.ones((3, 3), dtype=np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(blue, 8)
    options = sorted(range(1, count), key=lambda i: int(stats[i, cv2.CC_STAT_AREA]),
                     reverse=True)
    for i in options:
        x, y, bw, bh, area = map(int, stats[i])
        px, py = xa + x + bw // 2, ya + y + bh // 2
        if not (.35 * title.width <= bw <= .85 * title.width):
            continue
        if not (.65 * title.height <= bh <= 1.65 * title.height):
            continue
        if abs(px - expected_x) > .23 * title.width:
            continue
        if abs(py - expected_y) > .65 * title.height:
            continue
        if area / max(bw * bh, 1) < .65:
            continue

        button = crop[y:y + bh, x:x + bw]
        white = cv2.inRange(button, (210, 210, 210), (255, 255, 255))
        contours, _ = cv2.findContours(white, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            tx, ty, tw, th = cv2.boundingRect(contour)
            if not (.045 * bw <= tw <= .19 * bw):
                continue
            if not (.25 * bh <= th <= .78 * bh):
                continue
            if abs((tx + tw / 2) - bw / 2) > .16 * bw:
                continue
            if abs((ty + th / 2) - bh / 2) > .20 * bh:
                continue
            perimeter = cv2.arcLength(contour, True)
            points = cv2.approxPolyDP(contour, .04 * perimeter, True).reshape(-1, 2)
            if len(points) != 3:
                continue
            # The apex must point RIGHT, with a near-vertical left edge.
            vertices = sorted(points.tolist(), key=lambda p: p[0])
            left_a, left_b, apex = vertices
            if abs(left_a[0] - left_b[0]) > .35 * tw:
                continue
            if apex[0] - max(left_a[0], left_b[0]) < .50 * tw:
                continue
            if abs(left_a[1] - left_b[1]) < .60 * th:
                continue
            if abs(apex[1] - (left_a[1] + left_b[1]) / 2) > .30 * th:
                continue
            return Match('game_play', px, py, title.confidence, bw, bh,
                         'opencv_blue_play_triangle')
    return None


RECONNECT_STALL_SECONDS = 30.0


class RobloxLeaveNavigator:
    """Leave -> Roblox Home game card -> game Play -> Slot A verification.

    Deliberately never guesses a fixed Home card position. Every click needs
    two successive OpenCV detections and a fresh pre-click verification.
    """
    def __init__(self, matcher, capture, click, check, progress, scroll_home=None):
        self.matcher=matcher
        self.capture=capture
        self.click=click
        self.check=check
        self.progress=progress
        self.scroll_home=scroll_home

    def _find(self, frame, state):
        if state in ('home_game','home_shell','game_play','slot'):
            guard=getattr(self,'interrupt_disconnect',None)
            if guard is not None and guard(frame):return None
        if state=='leave':return find_leave_disconnect(frame)
        if state=='stalled_leave':return find_reconnect_dialog_leave(frame)
        if state=='home_game':return find_roblox_home_game(frame)
        if state=='home_shell':return find_roblox_home_shell(frame) if self.scroll_home is not None else None
        if state=='game_play':return find_roblox_game_play(frame)
        if state=='slot':return self.matcher.slot_a_select(frame)
        raise ValueError('Unknown navigation state')

    def _wait(self, state, timeout, stable=2):
        end=time.monotonic()+timeout
        count=0
        last=None
        while time.monotonic()<end:
            self.check()
            hit=self._find(self.capture(),state)
            if hit and last and abs(hit.x-last.x)<20 and abs(hit.y-last.y)<20:
                count+=1
            else:
                count=1 if hit else 0
            last=hit
            if hit and count>=stable:
                return hit
            time.sleep(.3)
        return None

    def _wait_any(self, states, timeout, stable=2):
        """Observe one screenshot at a time and accept any stable next screen.

        Leave may open Roblox Home OR AOT:R detail directly. Never assume
        which one and never click based on a transitional frame.
        """
        states = tuple(states)
        end = time.monotonic() + timeout
        history = {state: (0, None) for state in states}
        modal_since=None
        while time.monotonic() < end:
            self.check()
            frame = self.capture()
            guard=getattr(self,'interrupt_disconnect',None)
            if guard is not None and guard(frame):
                now=time.monotonic()
                if modal_since is None:modal_since=now
                if now-modal_since>=2.:raise NewDisconnect('Disconnect appeared during entry navigation')
                history={state:(0,None) for state in states}
                time.sleep(.3);continue
            modal_since=None
            # A visible AOT:R card always wins over the scroll-only shell,
            # even while the card is accumulating its second confirmation.
            card_seen = False
            for state in states:
                hit = self._find(frame, state)
                if state == 'home_game':
                    card_seen = bool(hit)
                if state == 'home_shell' and card_seen:
                    hit = None
                count, last = history[state]
                if hit and last and abs(hit.x-last.x) < 20 and abs(hit.y-last.y) < 20:
                    count += 1
                else:
                    count = 1 if hit else 0
                history[state] = (count, hit)
                if hit and count >= stable:
                    return state, hit
            time.sleep(.3)
        return None, None

    def _click_verified(self, state, title, next_state, timeout):
        self.progress(0,10,title,'Detecting',1)
        if state == 'stalled_leave':
            # The 30-second observation has already been established. Do not
            # wait for a new modal here: disappearance invalidates that evidence.
            self.check()
            hit = self._find(self.capture(), state)
            if hit:
                time.sleep(.3)
        else:
            hit=self._wait(state,timeout)
        if not hit:
            raise ReconnectError(f'{title}: {state} not found; no blind click')
        self.check()
        frame=self.capture()
        if state=='stalled_leave':
            for target in ('slot','game_play','home_game','home_shell'):
                if self._find(frame,target):
                    raise ReconnectError('Reconnect progressed before fallback Leave; no click')
        fresh=self._find(frame,state)
        if not fresh or abs(fresh.x-hit.x)>20 or abs(fresh.y-hit.y)>20:
            raise ReconnectError(f'{title}: target moved before clicking')
        self.progress(0,10,title,'Clicking',1)
        self.click(fresh)
        self.progress(0,10,title,'Verifying',1)
        if isinstance(next_state, str):
            next_states = (next_state,)
        else:
            next_states = tuple(next_state)
        observed, next_hit = self._wait_any(next_states, timeout)
        if not next_hit:
            raise ReconnectError(f'{title}: {" / ".join(next_states)} not confirmed')
        self.progress(0,10,title,'Confirmed',1)
        return observed, next_hit

    def _reveal_home_game(self):
        """Bounded scroll, only on stable verified Home; never click a partial tile."""
        if self.scroll_home is None:
            raise ReconnectError('Home scrolling unavailable')
        for attempt in range(1, 6):
            state, hit = self._wait_any(('slot','game_play','home_game','home_shell'), 6)
            if state in ('slot','game_play','home_game'):
                return state
            if state != 'home_shell' or hit is None:
                raise ReconnectError('Roblox Home no longer verified; no scroll')
            self.check()
            frame = self.capture()
            # A new full target or page wins over scrolling.
            for target in ('slot','game_play','home_game'):
                if self._find(frame,target):
                    verified=self._wait(target,6)
                    if verified:return target
                    raise ReconnectError('Home target changed; no scroll')
            fresh=self._find(frame,'home_shell')
            if (not fresh or abs(fresh.x-hit.x)>20 or abs(fresh.y-hit.y)>20
                    or self._find(frame,'leave')):
                raise ReconnectError('Home changed before scrolling')
            self.progress(0,10,'Reveal AOT:R Continue card','Scrolling',attempt)
            self.scroll_home(fresh)
            time.sleep(.6)
        state, hit=self._wait_any(('slot','game_play','home_game'),6)
        if hit:return state
        raise ReconnectError('AOT:R card not visible after 5 verified scrolls; no blind click')

    def run(self, first_frame=None, reconnect_stalled=False):
        """Handle both Leave outcomes (Home/detail) plus already-open screens.

        The game detail page is never treated as Roblox Home. Every target is
        confirmed over multiple captures, then rechecked immediately before
        input. Slot A is the hand-off to the existing Image Reconnect steps.
        """
        frame = first_frame if first_frame is not None else self.capture()
        if self._find(frame,'slot'):
            return True
        if find_leave_disconnect(frame):
            next_state, _ = self._click_verified(
                'leave', 'Leave disconnected game',
                ('slot', 'game_play', 'home_game', 'home_shell'), timeout=65)
        elif self._find(frame,'game_play'):
            next_state = 'game_play'
        elif self._find(frame,'home_game'):
            next_state = 'home_game'
        elif self._find(frame,'home_shell'):
            next_state = 'home_shell'
        elif reconnect_stalled and find_reconnect_dialog_leave(frame):
            next_state, _ = self._click_verified(
                'stalled_leave', 'Leave stalled Reconnect',
                ('slot', 'game_play', 'home_game', 'home_shell'), timeout=65)
        else:
            next_state, _ = self._wait_any(
                ('slot', 'game_play', 'home_game', 'home_shell'), timeout=25)
        if next_state == 'home_shell':
            next_state = self._reveal_home_game()
        if next_state == 'slot':
            return True
        if next_state == 'home_game':
            next_state, _ = self._click_verified(
                'home_game', 'Select Attack on Titan Revolution',
                ('game_play', 'slot'), timeout=50)
            if next_state == 'slot':
                return True
        if next_state == 'game_play':
            self._click_verified('game_play', 'Play Attack on Titan Revolution',
                                 'slot', timeout=100)
            return True
        raise ReconnectError('Roblox Home / AOT:R game page / Slot A not verified')

    def wait_after_reconnect(self, timeout=85., stuck_for=RECONNECT_STALL_SECONDS):
        """Wait for genuine progress; leave only a persistently verified modal.

        Unknown/loading frames never authorize Leave. A Home, game detail
        or Slot A observation takes precedence over the watchdog. A modal
        which disappears resets the continuous observation interval. The default
        is 30 seconds of continuous verified title/Leave evidence after Reconnect.
        """
        end=time.monotonic()+timeout
        since=last_at=None
        last=None
        while time.monotonic()<end:
            self.check()
            frame=self.capture()
            if self._find(frame,'slot'):
                return True
            if find_leave_disconnect(frame):
                return self.run(first_frame=frame)
            # A new verified Home/detail screen is progress, even without Slot A.
            if (self._find(frame,'home_game') or self._find(frame,'game_play') or self._find(frame,'home_shell')):
                return self.run(first_frame=frame)
            hit=find_reconnect_dialog_leave(frame)
            now=time.monotonic()
            if hit:
                if (last is None or now-last_at>5. or
                        abs(hit.x-last.x)>20 or abs(hit.y-last.y)>20):
                    since=now
                if now-since>=stuck_for:
                    self.progress(0,10,f'Reconnect stalled for {stuck_for:g}s: verified Leave fallback','Retrying',1)
                    return self.run(first_frame=frame,reconnect_stalled=True)
                last,last_at=hit,now
            else:
                since=last_at=last=None
                # Opt-in fallback; no change to legacy routes without a callback.
                fallback=getattr(self, "unknown_disconnect", None)
                if fallback is not None and fallback(frame):
                    return True
            time.sleep(.45)
        raise ReconnectError('Slot A/Home not verified after Reconnect; no blind Leave')



def read_shared_template(folder, name):
    """Decode a packaged PNG even in a Windows path containing Vietnamese/Unicode."""
    path = os.path.join(folder, 'rc_'+name+'.png')
    try:
        tpl = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    except (OSError, ValueError, cv2.error):
        tpl = None
    if tpl is None or tpl.size == 0:
        raise FileNotFoundError(path)
    return tpl


def missing_shared_templates(folder, *, raid=False):
    names = (*REGIONS, 'reconnect', 'vn_title', 'vn_logo', 'vn_close')
    if raid:
        names += RAID_ASSETS
    missing = []
    for name in names:
        try:
            read_shared_template(folder, name)
        except FileNotFoundError:
            missing.append('rc_'+name+'.png')
    return missing


class ImageMatcher:
    def __init__(self, image_dir: str, advisor=None):
        self.advisor = advisor
        self.native_scale = lambda: 1.0
        self.templates = {name: read_shared_template(image_dir, name) for name in (*REGIONS, 'reconnect')}
        # Optional real hover appearance; old installations remain compatible.
        try:
            self.templates['codes_hover'] = read_shared_template(image_dir, 'codes_hover')
        except FileNotFoundError:
            pass
        for name in ('female_detail_title', 'female_create_button'):
            try:
                self.templates[name] = read_shared_template(image_dir, name)
            except FileNotFoundError:
                pass  # additive UI-only fallback; older asset packs still work
        for name in RAID_ASSETS:
            try:
                self.templates[name] = read_shared_template(image_dir, name)
            except FileNotFoundError:
                pass  # optional in non-Raid routes; Raid preflight checks them

    def _raid_find(self, frame, name, region=None, threshold=.86):
        # Raid-specific bounded scale search; keep original Mission matching untouched.
        tpl = self.templates.get(name)
        if tpl is None or frame is None or frame.ndim != 3:
            return None
        h,w = frame.shape[:2]
        x0,y0,x1,y1 = region or RAID_REGIONS.get(name, REGIONS.get(name))
        xa,ya,xb,yb = int(x0*w),int(y0*h),int(x1*w),int(y1*h)
        crop=frame[ya:yb,xa:xb,:3]
        best=None
        for scale in (1., .975, 1.025, .95, 1.05, .925, 1.075, .90, 1.10, .875, 1.125, .85, 1.15, .825, 1.175, .80, 1.20):
            t = tpl if scale==1. else cv2.resize(tpl,None,fx=scale,fy=scale,
                interpolation=cv2.INTER_AREA if scale<1 else cv2.INTER_CUBIC)
            th,tw=t.shape[:2]
            if crop.shape[0]<th or crop.shape[1]<tw:continue
            _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(crop,t,cv2.TM_CCOEFF_NORMED))
            if score>=threshold and (best is None or score>best.confidence):
                best=Match(name,xa+x+tw//2,ya+y+th//2,float(score),tw,th)
            if scale==1. and score>=.97:break
        if best is None:
            from thebums_compatibility import compact_match
            hit=compact_match(crop,tpl,self.native_scale(),threshold=threshold)
            if hit:
                x,y,score,tw,th=hit
                best=Match(name,xa+x,ya+y,score,tw,th,'opencv_compact')
        return best

    @staticmethod
    def _female_border(frame, label):
        # The supplied Attack card has a solid gold outline only when selected.
        # Check both horizontal edges of the Female card, relative to its label.
        h,w=frame.shape[:2]
        scale=label.width/183.
        x0=max(0,round(label.x-115*scale)); x1=min(w,round(label.x+115*scale))
        if x1-x0<100:return False
        def edge(offset):
            y=round(label.y+offset*scale)
            pad=max(4,round(7*scale))
            strip=frame[max(0,y-pad):min(h,y+pad+1),x0:x1,:3].astype(float)
            if not strip.size:return False
            b,g,r=strip[:,:,0],strip[:,:,1],strip[:,:,2]
            gold=(r>140)&(g>90)&(r>b*1.5)&(g>b*1.3)
            return bool(np.max(gold.mean(axis=1))>=.85)
        return edge(-16) and edge(102)

    def _female_detail_create(self, frame):
        """Verify the selected Female detail panel AND its own CREATE button.

        Card glow/outline can change during animation. Match the large gold
        heading in the left panel and the actual button below, never the
        small list label on the right. No new click owner or threshold change.
        """
        if not all(k in self.templates for k in ('female_detail_title', 'female_create_button')):
            return None
        # The heading is a large gold glyph mask; ignore animated artwork.
        def gold(image):
            b,g,r=cv2.split(image[:,:,:3].astype(np.int16))
            return ((r>145)&(g>110)&(r-b>30)&(g-b>20)).astype(np.uint8)*255
        h,w=frame.shape[:2]
        xa,ya,xb,yb=int(.29*w),int(.25*h),int(.56*w),int(.37*h)
        area=gold(frame[ya:yb,xa:xb]); tpl=gold(self.templates['female_detail_title'])
        best=None
        for scale in (1.,.975,1.025,.95,1.05,.90,1.10,.85,1.15,.80,1.20,.71,.67):
            t=cv2.resize(tpl,None,fx=scale,fy=scale,interpolation=cv2.INTER_NEAREST)
            th,tw=t.shape
            if area.shape[0]<th or area.shape[1]<tw:continue
            _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(area,t,cv2.TM_CCOEFF_NORMED))
            if score>=.86 and (best is None or score>best.confidence):
                best=Match('female_detail_title',xa+x+tw//2,ya+y+th//2,float(score),tw,th,'opencv_female_detail')
            if score>=.97:break
        if best is None:return None
        button=self._raid_find(frame,'female_create_button',region=(.40,.71,.56,.84),threshold=.88)
        if button is None:return None
        # Both anchors must have the relative geometry of the left panel.
        if not (.35*h<button.y-best.y<.55*h and .015*w<button.x-best.x<.085*w):return None
        return dataclasses.replace(button,name='raid_create_female',confidence=min(best.confidence,button.confidence),source='opencv_female_detail')

    def find(self, frame: np.ndarray, name: str,
             region: Optional[tuple[float,float,float,float]]=None,
             threshold: Optional[float]=None) -> Optional[Match]:
        if frame is None or frame.ndim != 3:
            return None
        if name in RAID_REGIONS:
            return self._raid_find(frame,name,region,threshold if threshold is not None else .86)
        if name=='female_selected':
            detail=self._female_detail_create(frame)
            if detail:return dataclasses.replace(detail,name=name)
            label=self._raid_find(frame,'female_raid')
            if label and not self._raid_find(frame,'attack_selected') and self._female_border(frame,label):
                return dataclasses.replace(label,name=name)
            return None
        if name in ('raid_create_attack','raid_create_female'):
            if name=='raid_create_female':
                detail=self._female_detail_create(frame)
                if detail:return detail
            gate='attack_selected' if name.endswith('attack') else 'female_selected'
            if self.find(frame,gate) is None:return None
            return self._raid_find(frame,'create')
        if name=='raid_start':
            return self._raid_find(frame,'start',threshold=.88)
        h,w=frame.shape[:2]
        x0,y0,x1,y1=region or REGIONS.get(name,(0,0,1,1))
        xa,ya=max(0,int(x0*w)),max(0,int(y0*h))
        xb,yb=min(w,int(x1*w)),min(h,int(y1*h))
        image=frame[ya:yb,xa:xb]
        tpl=self.templates[name]
        if image.shape[0]<tpl.shape[0] or image.shape[1]<tpl.shape[1]:
            return None
        # New input screenshots are resized to the same 1080p reference by
        # the macro's capture engine. Do not silently relax confidence.
        res=cv2.matchTemplate(image,tpl,cv2.TM_CCOEFF_NORMED)
        _lo,score,_loc,point=cv2.minMaxLoc(res)
        limit = threshold if threshold is not None else THRESHOLDS.get(name,.85)
        tw,th=tpl.shape[1],tpl.shape[0]
        result = Match(name,xa+point[0]+tw//2,ya+point[1]+th//2,score,tw,th)
        if score >= limit:
            return result  # authoritative original OpenCV path
        if name == 'reconnect' and region is None and threshold is None:
            scaled = find_scaled_reconnect(frame, tpl)
            if scaled is not None:
                return scaled
        from thebums_compatibility import compact_match
        hit=compact_match(image,tpl,self.native_scale(),threshold=limit)
        if hit:
            x,y,score,tw,th=hit
            return Match(name,xa+x,ya+y,score,tw,th,'opencv_compact')
        if self.advisor is None:
            return self._navigation_fallback(frame, name, region, threshold)
        # AI only assesses the original ROI-constrained candidate. The
        # reconnect state machine still requires stable repeat observations.
        candidate=(result.x,result.y,score,tw,th)
        decision=self.advisor.verify(frame,'rc_'+name,candidate,limit,
                                      roi=(xa,ya,xb,yb))
        if decision.accepted:return dataclasses.replace(result,source='hybrid_ai')
        return self._navigation_fallback(frame, name, region, threshold)

    def _navigation_fallback(self, frame, name, region, threshold):
        if region is not None or threshold is not None:
            return None
        if name == 'ps_input':
            return self._private_input_fallback(frame)
        if name == 'codes':
            return self._codes_hover_fallback(frame) or self._codes_real_hover_fallback(frame)
        return None

    def _codes_hover_fallback(self, frame):
        """Match CODES glyph edges independently of foreground/background color.

        Only the existing CODES region is searched. Require strong agreement
        and reject separated duplicates; do not lower legacy thresholds.
        """
        h,w=frame.shape[:2]
        x0,y0,x1,y1=REGIONS['codes']
        xa,ya,xb,yb=int(x0*w),int(y0*h),int(x1*w),int(y1*h)
        def edges(img):
            gray=cv2.cvtColor(img[:,:,:3],cv2.COLOR_BGR2GRAY).astype(np.float32)
            dx=cv2.Sobel(gray,cv2.CV_32F,1,0,ksize=3)
            dy=cv2.Sobel(gray,cv2.CV_32F,0,1,ksize=3)
            return cv2.magnitude(dx,dy)/1020.
        roi=edges(frame[ya:yb,xa:xb]);tpl=self.templates['codes']
        hits=[]
        for scale in (1.,.9,1.1,.8,1.2):
            t=edges(cv2.resize(tpl,None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR))[2:-2,2:-2].copy()
            th,tw=t.shape
            if roi.shape[0]<th or roi.shape[1]<tw:continue
            scores=cv2.matchTemplate(roi,t,cv2.TM_CCORR_NORMED)
            energy=cv2.matchTemplate(roi*roi,np.ones(t.shape,np.float32),cv2.TM_CCORR)
            scores[energy < .04*float(np.sum(t*t))]=-1
            _,score,_,(x,y)=cv2.minMaxLoc(scores)
            if score<.93:continue
            hit=Match('codes',xa+x+tw//2,ya+y+th//2,float(score),tw,th,'opencv_codes_edges')
            scores[max(0,y-th//2):y+th//2+1,max(0,x-tw//2):x+tw//2+1]=-1
            if cv2.minMaxLoc(scores)[1]>=.93:return None
            hits.append(hit)
        if not hits:return None
        best=max(hits,key=lambda a:a.confidence)
        if any(abs(a.x-best.x)>12 or abs(a.y-best.y)>8 for a in hits):return None
        return best

    def _codes_real_hover_fallback(self, frame):
        """Additional real hovered CODES appearance, scoped to the central menu.

        Preserve the old color and edge paths. Model the native sampling loss
        in the normalized capture space, without lowering the old thresholds.
        Reject competing locations. No input is sent by this detector.
        """
        tpl = self.templates.get('codes_hover')
        if tpl is None or frame is None or frame.ndim != 3:
            return None
        h,w = frame.shape[:2]
        if min(h,w) < 400 or abs(w/h - 1920/1080) > .12:
            return None
        normalized = frame if (w,h)==(1920,1080) else cv2.resize(frame,(1920,1080),interpolation=cv2.INTER_LINEAR)
        x0,y0,x1,y1=REGIONS['codes']
        xa,ya,xb,yb=int(x0*1920),int(y0*1080),int(x1*1920),int(y1*1080)
        roi=normalized[ya:yb,xa:xb,:3]
        native=min(1.,float(self.native_scale()),w/1920)
        if native <= 0:
            return None
        hits=[]
        for scale in (1., .95, 1.05, .90, 1.10):
            q=cv2.resize(tpl,None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
            th,tw=q.shape[:2]
            if native < .90:
                q=cv2.resize(cv2.resize(q,(max(2,round(tw*native)),max(2,round(th*native))),interpolation=cv2.INTER_AREA),(tw,th),interpolation=cv2.INTER_LINEAR)
            if roi.shape[0]<th or roi.shape[1]<tw:continue
            scores=cv2.matchTemplate(roi,q,cv2.TM_CCOEFF_NORMED)
            _,score,_,(x,y)=cv2.minMaxLoc(scores)
            if score<.92:continue
            scores[max(0,y-th//2):y+th//2+1,max(0,x-tw//2):x+tw//2+1]=-1
            if cv2.minMaxLoc(scores)[1]>=.92:return None
            hits.append((float(score),xa+x+tw//2,ya+y+th//2,tw,th))
        if not hits:return None
        score,x,y,tw,th=max(hits)
        if any(abs(px-x)>12 or abs(py-y)>8 for _,px,py,_,_ in hits):return None
        return Match('codes',round(x*w/1920),round(y*h/1080),score,round(tw*w/1920),round(th*h/1080),'opencv_codes_real_hover')

    def _private_input_fallback(self, frame):
        """Find the existing blank-code label near a verified GENERATE button.

        Additive path only: no guessed field coordinates, no filled-field
        inference, and no relaxed threshold for the legacy detector.
        """
        anchor = self.find(frame, 'generate')
        if (anchor is None or not anchor.source.startswith('opencv') or
                anchor.confidence < .90):
            return None
        h,w = frame.shape[:2]
        x0=max(0,anchor.x-round(.10*w)); x1=min(w,anchor.x+round(.10*w))
        y0=max(0,anchor.y-round(.18*h)); y1=max(0,anchor.y-round(.015*h))
        roi=frame[y0:y1,x0:x1,:3]
        tpl=self.templates['ps_input']
        hits=[]
        for scale in (1.,.95,1.05,.85,1.15,.75,1.25,.65,1.4,1.5):
            t=cv2.resize(tpl,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA if scale<1 else cv2.INTER_CUBIC)
            th,tw=t.shape[:2]
            if roi.shape[0]<th or roi.shape[1]<tw:continue
            scores=cv2.matchTemplate(roi,t,cv2.TM_CCOEFF_NORMED)
            _,score,_,(x,y)=cv2.minMaxLoc(scores)
            if score<.92:continue
            hit=Match('ps_input',x0+x+tw//2,y0+y+th//2,float(score),tw,th,'opencv_ps_anchor')
            if abs(hit.x-anchor.x)>.075*w:continue
            # A second spatially distinct high-confidence label is ambiguous.
            scores[max(0,y-th):y+th+1,max(0,x-tw//2):x+tw//2+1]=-1
            if cv2.minMaxLoc(scores)[1]>=.92:return None
            hits.append(hit)
        if not hits:return None
        best=max(hits,key=lambda hit:hit.confidence)
        if any(abs(hit.x-best.x)>max(12,best.width//3) or abs(hit.y-best.y)>12 for hit in hits):return None
        return best

    def slot_a_select(self,frame):
        """Return SELECT only if geometrically inside and below the SLOT A card."""
        anchor=self.find(frame,'slot_a')
        if anchor is None:
            return None
        h,w=frame.shape[:2]
        # SELECT in the same slot column, below anchor: never B/C.
        region=(max(0,(anchor.x-120)/w), min(1,(anchor.y+80)/h),
                min(1,(anchor.x+120)/w), min(1,(anchor.y+380)/h))
        selected=self.find(frame,'select',region=region)
        return selected if selected and abs(selected.x-anchor.x)<120 else None


def click_codes_verified(match, *, matcher, capture, disconnect, to_screen,
                         input_api, guard, pointer_safe, sleep):
    """Dedicated CODES click: allow hover animation, verify fresh target, never blind click."""
    guard()
    px,py=to_screen(match.x,match.y)
    if input_api.moveTo(px,py) is False:
        raise ReconnectError('CODES: pointer move rejected')
    sleep(.05);guard()
    if input_api.moveRel(1,0) is False:
        raise ReconnectError('CODES: pointer nudge rejected')
    sleep(.25);guard()
    if not pointer_safe(px,py):
        raise ReconnectError('CODES: cursor or Roblox focus changed')
    fresh=capture()
    if disconnect(fresh):raise NewDisconnect('Disconnected before opening private server panel')
    if matcher.find(fresh,'generate') is not None:
        return False  # Panel already opened; avoid a second/toggle click.
    current=matcher.find(fresh,'codes')
    if (current is None or abs(current.x-match.x)>8 or abs(current.y-match.y)>8
            or max(abs(a-b) for a,b in zip(to_screen(current.x,current.y),(px,py)))>3):
        raise ReconnectError('CODES: button changed after pointer move')
    guard()
    if to_screen(match.x,match.y)!=(px,py) or not pointer_safe(px,py):
        raise ReconnectError('CODES: window or cursor changed before click')
    if input_api.click() is False:
        raise ReconnectError('CODES: click rejected')
    return True


def click_navigation_fast(match, *, to_screen, input_api, guard, pointer_safe):
    """Compatibility name; use the same settled click as the native macro.

    No visual matching after moving. Validate the live pointer and geometry
    before the nudge and dispatch. A return is not a screen transition.
    """
    from thebums_input import positioned_click, InputRejected
    px, py = to_screen(match.x, match.y)
    try:
        return positioned_click(input_api, px, py, sleep=time.sleep, guard=guard,
            pointer_safe=pointer_safe,
            geometry_safe=lambda: to_screen(match.x, match.y)==(px,py))
    except InputRejected as exc:
        raise ReconnectError('Navigation: '+str(exc)) from exc


def click_codes_fast(match, *, matcher, capture, disconnect, to_screen,
                     input_api, guard, pointer_safe):
    """CODES toggle: verify panel/target BEFORE moving, then fast dispatch.

    Keep click_codes_verified as the legacy settling implementation. A late
    Generate marker prevents a duplicate CODES click, including on retries.
    """
    guard()
    point=to_screen(match.x,match.y)
    fresh=capture()
    if disconnect(fresh):
        raise NewDisconnect('Disconnected before opening private server panel')
    if matcher.find(fresh,'generate') is not None:
        return False
    current=matcher.find(fresh,'codes')
    if (current is None or abs(current.x-match.x)>8 or abs(current.y-match.y)>8
            or max(abs(a-b) for a,b in zip(to_screen(current.x,current.y),point))>3):
        raise ReconnectError('CODES: button changed before pointer move')
    return click_navigation_fast(current,to_screen=to_screen,input_api=input_api,
                                 guard=guard,pointer_safe=pointer_safe)


@dataclasses.dataclass(frozen=True)
class Action:
    name: str
    target: str
    next_marker: str
    timeout: float = 50


class ImageReconnectFlow:
    """Run a *verified* UI route. Only accepts advancement after next marker.

    capture: returns latest BGR screen frame in the application's 1080p space
    click: converts a Match into physical on-screen click (provided by main.py)
    check: throws on Stop; waits on Pause; must be called frequently
    disconnect: raises NewDisconnect if the disconnect page reappears mid-route
    progress: status message for user UI; must never include PS Code
    enter_code: types private PS code, without logging it
    mission_ready: checks the existing skill/HUD marker to confirm gameplay
    """
    def __init__(self, matcher, capture, click, check, disconnect, progress,
                 enter_code, mission_ready, server_mode='public', ps_code='', destination='mission', before_start=None, adaptive=False, adaptive_entry=None):
        self.matcher=matcher;self.capture=capture;self.click=click
        self.check=check;self.disconnect=disconnect;self.progress=progress
        self.enter_code=enter_code;self.mission_ready=mission_ready
        self.mode=server_mode;self.ps_code=ps_code
        if destination not in ('mission','attack','female'):
            raise ValueError('Unsupported reconnect destination')
        self.destination=destination
        self.before_start=before_start
        self.adaptive_enabled=adaptive;self.adaptive_entry=adaptive_entry;self.adaptive=None
        if self.mode not in ('public','ps_code','gamepass'):
            raise ValueError('Unsupported server mode')
        if self.mode=='ps_code' and (not ps_code or any(ord(c)<32 for c in ps_code) or len(ps_code)>128):
            raise ValueError('Valid PS Code required')

    def _sleep(self, seconds):
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            self.check()
            time.sleep(min(.12, max(0,until-time.monotonic())))

    def _wait_for(self,name,timeout=55,quiet=False,stable=2,allow_disconnect=False):
        expiry=time.monotonic()+timeout; count=0;last=None
        while time.monotonic()<expiry:
            self.check()
            frame=self.capture()
            if not allow_disconnect and self.disconnect(frame):
                raise NewDisconnect('Reconnect appeared again during navigation')
            match=(self.matcher.slot_a_select(frame) if name=='slot_select'
                   else self.matcher.find(frame,name))
            if match is not None and last is not None and abs(last.x-match.x)<16 and abs(last.y-match.y)<16:
                count+=1
            else:count=1 if match else 0
            last=match
            if match and count>=stable:
                if self.adaptive is not None:self.adaptive.seen_expected()
                return match
            if self.adaptive is not None:
                if match:self.adaptive.seen_expected()
                else:self.adaptive.miss(frame,name)
            self._sleep(.3)
        return None

    def _late_transition(self, target, next_marker):
        """Accept a delayed transition only on two fresh, consistent frames.

        The old control must be absent. This is used only after attempting a
        verified action; callers exclude PS Code entry, which has its own gate.
        """
        previous=None
        for i in range(2):
            self.check()
            frame=self.capture()
            if self.disconnect(frame):raise NewDisconnect('Reconnect appeared during late transition')
            old=(self.matcher.slot_a_select(frame) if target=='slot_select'
                 else self.matcher.find(frame,target))
            current=self.matcher.find(frame,next_marker)
            if old or not current:return False
            if previous and (abs(current.x-previous.x)>=16 or abs(current.y-previous.y)>=16):return False
            previous=current
            if i==0:self._sleep(.3)
        return True

    def _verify_navigation_transition(self, target, next_marker, timeout):
        """Shorten failed-click waits only when the old safe menu is stable.

        Never shorten GENERATE, START, CREATE or code entry; a loading screen
        or ambiguous screen retains the original timeout.
        """
        if target not in ('slot_select','play_small','lobby','play_large','missions','raids','outskirts','female_raid','codes'):
            return bool(self._wait_for(next_marker, timeout=timeout))
        if self._wait_for(next_marker, timeout=min(4.,timeout)):
            return True
        if timeout<=4.:return False
        old=None
        for i in range(2):
            self.check(); frame=self.capture()
            if self.disconnect(frame):raise NewDisconnect('Disconnected during click verification')
            current=(self.matcher.slot_a_select(frame) if target=='slot_select' else self.matcher.find(frame,target))
            if not current or self.matcher.find(frame,next_marker):break
            if old is not None and abs(old.x-current.x)<16 and abs(old.y-current.y)<16:
                return False
            old=current
            if i==0:self._sleep(.3)
        return bool(self._wait_for(next_marker,timeout=max(0.,timeout-4.)))

    def _female_create_already_visible(self):
        previous=None
        for i in range(2):
            self.check(); frame=self.capture()
            if self.disconnect(frame):raise NewDisconnect('Disconnected during Female Raid verification')
            hit=self.matcher.find(frame,'raid_create_female')
            if not hit or (previous and (abs(hit.x-previous.x)>=16 or abs(hit.y-previous.y)>=16)):
                return False
            previous=hit
            if i==0:self._sleep(.3)
        return True

    def _step(self,index,total,name,target,next_marker,timeout=50):
        """Retry one action only when the same target remains visible.
        A button being clicked is not success. Next-screen marker is success.
        """
        attempted=False
        for attempt in range(1,4):
            self.progress(index,total,name,'Detecting',attempt)
            if target=='female_raid' and self._female_create_already_visible():
                self.progress(index,total,'Female Titan selected — CREATE visible','Confirmed',attempt)
                return True
            if attempted and target=='codes' and next_marker=='generate' and self._wait_for('generate',timeout=2,stable=2):
                self.progress(index,total,name,'Confirmed',attempt)
                return True
            if attempted and name!='Enter PS Code' and self._late_transition(target,next_marker):
                self.progress(index,total,name,'Confirmed',attempt)
                return True
            hit=self._wait_for(target,timeout=min(timeout,12) if name=='Enter PS Code' and attempted else timeout)
            if hit is None:
                if attempted and name!='Enter PS Code' and self._late_transition(target,next_marker):
                    self.progress(index,total,name,'Confirmed',attempt)
                    return True
                self.progress(index,total,name,'Retrying',attempt)
                continue
            # Verify *fresh* screenshot immediately before interacting.
            fresh=self.capture()
            if self.disconnect(fresh):raise NewDisconnect('Reconnect returned')
            still=(self.matcher.slot_a_select(fresh) if target=='slot_select'
                   else self.matcher.find(fresh,target))
            if not still or abs(still.x-hit.x)>16 or abs(still.y-hit.y)>16:
                continue
            if name=='Enter PS Code' and not self.matcher.find(fresh,'generate'):
                self.progress(index,total,'Private server panel not confirmed','Retrying',attempt)
                continue
            self.progress(index,total,name,'Clicking',attempt)
            self.check()
            attempted=True
            try:self.click(still)
            except NewDisconnect:raise
            except ReconnectError:
                self.progress(index,total,name,'Retrying',attempt)
                self._sleep(.5)
                continue
            if self.adaptive is not None:self.adaptive.action(index-1)
            if name=='Enter PS Code':
                self.progress(index,total,'Enter private server code','Typing',attempt)
                self.check();self.enter_code(self.ps_code)
            self.progress(index,total,name,'Verifying',attempt)
            if name=='Enter PS Code':
                # GENERATE was already visible before typing the PS Code.
                # Its continued presence is NOT evidence the code was entered.
                # Verify the original three-dash placeholder disappeared,
                # and that Generate is still in the VIP Servers panel.
                expiry=time.monotonic()+min(15,timeout)
                verified=0
                while time.monotonic()<expiry:
                    self.check()
                    frame=self.capture()
                    if self.disconnect(frame):raise NewDisconnect('Reconnect returned')
                    if (self.matcher.find(frame,'ps_input') is None and
                            self.matcher.find(frame,'generate') is not None):
                        verified+=1
                    else:verified=0
                    if verified>=2:break
                    self._sleep(.3)
                next_confirmed=verified>=2
            else:
                next_confirmed=self._verify_navigation_transition(target,next_marker,timeout)
            if next_confirmed:
                self.progress(index,total,name,'Confirmed',attempt)
                return True
            self.progress(index,total,name,'Retrying',attempt)
        raise ReconnectError(f'{name}: next screen {next_marker} not confirmed')

    def _ensure_vip_servers(self,index,total):
        """Do not click CODES if VIP SERVERS is already open in the menu.

        The user's full screenshot shows a separate CODES/REDEEM panel and
        VIP SERVERS controls simultaneously. Their positions must not be
        mistaken for a screen transition caused by clicking CODES.
        """
        self.progress(index,total,'Locate VIP Servers','Detecting',1)
        if self._wait_for('generate',timeout=2,stable=2):
            self.progress(index,total,'Locate VIP Servers','Confirmed',1)
            return
        # If game UI changes and VIP Servers is hidden, a CODES click may
        # expose it; verify the VIP-only GENERATE control appears afterwards.
        self._step(index,total,'Open VIP Servers','codes','generate',timeout=15)

    def _route(self):
        route=[('Select Slot A','slot_select','play_small')]
        if self.mode=='public':
            route += [('Open Public Servers','play_small','lobby'),
                      ('Join Lobby','lobby','play_large')]
        elif self.mode=='ps_code':
            route += [('Ensure VIP Servers','codes','generate'),
                      ('Enter PS Code','ps_input','generate'),
                      # Generate returns to the LOBBY / TRADE choice screen.
                      # Do not wait for the large PLAY button until LOBBY is clicked.
                      ('Generate Private Server','generate','lobby'),
                      ('Join Lobby','lobby','play_large')]
        else:
            # Preserve the original Gamepass path until its post-Generate
            # screen has been verified; the reported bug concerns PS Code.
            route += [('Ensure VIP Servers','codes','generate'),
                      ('Generate Gamepass Server','generate','play_large')]
        raid=self.destination!='mission'
        start_marker='raid_start' if raid else 'start'
        if raid:
            route += [('Open Raid Menu','play_large','raids'),
                      ('Select Raids','raids','attack_selected')]
            if self.destination=='female':
                route += [('Select Female Titan','female_raid','female_selected')]
            route += [('Create Raid','raid_create_'+self.destination,start_marker)]
        else:
            route += [('Open Missions Menu','play_large','missions'),
                      ('Select Missions','missions','outskirts'),
                      # CREATE can already be visible with SHIGANSHINA selected.
                      ('Select Outskirts','outskirts','outskirts_selected'),
                      ('Create Mission','create','start')]
        return route

    def run(self, *, from_menu=False):
        route=self._route()
        # Caller has independently verified the main menu after AFK CLAIM.
        # Keep every server/code/lobby/create receipt, but Slot A is already selected.
        if from_menu:route=route[1:]
        if not self.adaptive_enabled:
            return self._run_legacy_route(route)
        from thebums_adaptive_reconnect import Controller, StateScanner, Redirect
        self.adaptive=Controller(StateScanner(self.matcher,route,self.mode,self.destination,self.adaptive_entry))
        total=len(route)+1
        i=0
        try:
            while True:
                self.check();self.adaptive.check();self.adaptive.begin(i)
                try:
                    if i==len(route):
                        return self._run_start(total)
                    label,target,gate=route[i]
                    if label=='Ensure VIP Servers':
                        self._ensure_vip_servers(i+1,total)
                    else:
                        self._step(i+1,total,label,target,gate,timeout=75 if (target=='generate' or gate=='play_large') else 40)
                    self.adaptive.complete(i);i+=1
                except Redirect as change:
                    if change.index<0:
                        raise NewDisconnect('Verified Roblox entry screen during navigation') from change
                    self.progress(change.index+1,total,'Adaptive resume: '+change.label,'Confirmed',1)
                    self.adaptive.redirect(change.index);i=change.index
                except NewDisconnect:
                    raise
                except ReconnectError:
                    # Do not throw away a partially verified route just because
                    # one step exhausted its own retries. Re-observe the actual
                    # screen while retaining the slot/server/code/create receipts.
                    self.check();first=self.capture()
                    if self.disconnect(first):raise NewDisconnect('Disconnect during screen recovery')
                    self._sleep(.45);second=self.capture()
                    if self.disconnect(second):raise NewDisconnect('Disconnect during screen recovery')
                    change=self.adaptive.recover(first,second)
                    if change is None:raise
                    if change.index<0:raise NewDisconnect('Verified Roblox entry screen during screen recovery')
                    self.progress(change.index+1,total,'Screen recovery: '+change.label,'Confirmed',1)
                    self.adaptive.redirect(change.index);i=change.index
        finally:
            self.adaptive=None

    def _run_legacy_route(self,route):
        total=len(route)+1
        for n,(label,target,gate) in enumerate(route,1):
            if label=='Ensure VIP Servers':
                self._ensure_vip_servers(n,total)
            else:
                self._step(n,total,label,target,gate,timeout=75 if (target=='generate' or gate=='play_large') else 40)
        return self._run_start(total)

    def _run_start(self,total):
        raid=self.destination!='mission'
        start_marker='raid_start' if raid else 'start'
        # START must be the modal's START, not the button behind the modal.
        kind='Raid' if raid else 'Mission'
        self.progress(total,total,'Start '+kind,'Detecting',1)
        button=self._wait_for(start_marker,timeout=35)
        if not button:raise ReconnectError(kind+' START is not visible in the room popup')
        if self.before_start is not None:
            if self.before_start() is not True:
                raise ReconnectError('Modifier restoration not confirmed; START blocked')
            button=self._wait_for(start_marker,timeout=35)
            if not button:raise ReconnectError('START missing after modifiers')
        if raid or self.before_start is not None or self.adaptive is not None:
            if self.before_start is not None or self.adaptive is not None:self.check()
            fresh=self.capture()
            if self.disconnect(fresh):raise NewDisconnect('Reconnect returned before START')
            still=self.matcher.find(fresh,start_marker)
            if not still or abs(still.x-button.x)>16 or abs(still.y-button.y)>16:
                raise ReconnectError('Raid START moved before clicking')
            button=still
        if self.before_start is None:self.check()
        if getattr(self,'stop_before_start',False):
            self.progress(total,total,kind+' room ready - test complete','Confirmed',1)
            return True
        for attempt in range(1,4):
            self.check()
            if attempt>1:
                button=self._wait_for(start_marker,timeout=5)
                if button is None:break
                fresh=self.capture()
                if self.disconnect(fresh):raise NewDisconnect('Disconnected before START retry')
                still=self.matcher.find(fresh,start_marker)
                if not still or abs(still.x-button.x)>16 or abs(still.y-button.y)>16:continue
                button=still
            try:self.click(button)
            except NewDisconnect:raise
            except ReconnectError:
                self.progress(total,total,'Start '+kind,'Retrying',attempt)
                self._sleep(.5);continue
            if self.adaptive is not None:self.adaptive.start_issued=True
            self.progress(total,total,'Waiting for '+kind+' HUD','Verifying',attempt)
            expiry=time.monotonic()+100
            visible_since=None
            while time.monotonic()<expiry:
                self.check();frame=self.capture()
                if self.disconnect(frame):raise NewDisconnect('Disconnected while mission was loading')
                if self.mission_ready(frame):
                    self.progress(total,total,kind+' Confirmed','Confirmed',attempt)
                    return True
                if self.matcher.find(frame,start_marker):
                    if visible_since is None:visible_since=time.monotonic()
                    elif time.monotonic()-visible_since>=5:break
                else:visible_since=None
                self._sleep(.4)
            self.progress(total,total,'Start '+kind,'Retrying',attempt)
        raise ReconnectError(kind+' HUD not confirmed after START')
