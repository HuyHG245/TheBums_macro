"""Video-calibrated English modifier menu. Fail closed on unknown geometry/state.
Reference: user's 1918x1078 full-monitor recording; no gameplay changes.
"""
from pathlib import Path
import time
import cv2
import numpy as np
from thebums_modifiers import applicable, LABELS, close_to
from thebums_reconnect import Match, ReconnectError, NewDisconnect

W,H=1918,1078
X,Y=550,270
NAMES=('mission','attack','female','panel','open','close','start','oddball','injury_prone','chronic_injuries','fog','time_trial','check')

def gradient(a):
    g=cv2.cvtColor(a,cv2.COLOR_BGR2GRAY)
    return cv2.magnitude(cv2.Sobel(g,cv2.CV_32F,1,0,ksize=3),cv2.Sobel(g,cv2.CV_32F,0,1,ksize=3))

def gold(a):
    b,g,r=a.astype(np.float32).transpose(2,0,1)
    return (r>65)&(r>1.25*b)&(g>1.1*b)&(g>45)

class MenuVision:
    def __init__(self, folder, mode):
        self.mode=mode; applicable(mode)
        try:self.images={n:cv2.imdecode(np.fromfile(Path(folder)/(n+'.png'),np.uint8),cv2.IMREAD_COLOR) for n in NAMES}
        except (OSError,ValueError,cv2.error) as exc:raise ReconnectError('Modifiers: bundled menu assets missing') from exc
        if any(a is None for a in self.images.values()):raise ReconnectError('Modifiers: bundled menu assets missing')
        self.templates={n:gradient(a) for n,a in self.images.items() if n!='check'}
        self.alternates={}
        for name in ('female','panel','injury_prone','chronic_injuries'):
            path=Path(folder)/(name+'_win_alt.png')
            if path.is_file():
                alt=cv2.imdecode(np.fromfile(path,np.uint8),cv2.IMREAD_COLOR)
                if alt is not None and alt.shape==self.images[name].shape:
                    self.alternates[name]=gradient(alt)
        self.checkmark=gold(self.images['check'])
    def crop(self,frame):
        if not isinstance(frame,np.ndarray) or frame.ndim!=3 or frame.shape[2]!=3:return None
        h,w=frame.shape[:2]
        # Initial candidate is intentionally limited to the supplied full monitor geometry.
        if abs(w-W)>4 or abs(h-H)>4:return None
        a=cv2.resize(frame,(W,H),interpolation=cv2.INTER_LINEAR) if (w,h)!=(W,H) else frame
        return a[Y:900,X:1380], w/W,h/H
    def locate(self,a,name,region,threshold=.88):
        x,y,x1,y1=region; roi=gradient(a[y:y1,x:x1]);t=self.templates[name]
        if roi.shape[0]<t.shape[0] or roi.shape[1]<t.shape[1]:return None
        s=cv2.matchTemplate(roi,t,cv2.TM_CCOEFF_NORMED)
        if name in self.alternates:
            s=np.maximum(s,cv2.matchTemplate(roi,self.alternates[name],cv2.TM_CCOEFF_NORMED))
        _,v,_,(px,py)=cv2.minMaxLoc(s)
        if not np.isfinite(v) or v<threshold:return None
        # Reject competing vertical rows of the same label.
        s[max(0,py-12):py+13,max(0,px-6):px+7]=-1
        if float(s.max())>=v-.035:return None
        return x+px,y+py,float(v)
    def match(self,n,x,y,c,sx,sy,w=40,h=40):
        return Match(n,round((X+x)*sx),round((Y+y)*sy),c,round(w*sx),round(h*sy),'modifier_video')
    def title(self,a):return self.locate(a,self.mode,(230,24,590,85),.90)
    def panel(self,a):return self.locate(a,'panel',(57,147,251,193),.90)
    def control(self,frame,name):
        c=self.crop(frame)
        if c is None:return None
        a,sx,sy=c
        if not self.title(a):return None
        panel=self.panel(a)
        if name not in ('open','start','close','scroll'):return None
        if name in ('close','scroll'):
            if not panel:return None
            back=self.locate(a,'close',(324,542,497,591),.86)
            if not back or gold(a[550:580,332:488]).mean()<.45:return None
            if name=='scroll':return self.match(name,530,390,back[2],sx,sy)
            return self.match(name,410,566,back[2],sx,sy,158,34)
        if panel:return None
        # Both lobby buttons must be visible, not an unrelated START in the background.
        op=self.locate(a,'open',(324,542,497,591),.86)
        st=self.locate(a,'start',(501,542,674,591),.88)
        if not op or not st or gold(a[550:580,332:488]).mean()<.45 or gold(a[550:580,509:665]).mean()<.45:return None
        return self.match(name,410 if name=='open' else 587,566,min(op[2],st[2]),sx,sy,158,34)
    def state(self,frame,key):
        c=self.crop(frame)
        if c is None:return None
        a,sx,sy=c
        if not self.title(a) or not self.panel(a):return None
        return self._state_in_menu(a,sx,sy,key)
    def states(self,frame):
        c=self.crop(frame)
        if c is None:return {}
        a,sx,sy=c
        if not self.title(a) or not self.panel(a):return {}
        return {k:v for k in applicable(self.mode)
                if (v:=self._state_in_menu(a,sx,sy,k)) is not None}
    def _state_in_menu(self,a,sx,sy,key):
        v=self.locate(a,key,(137,195,420,535),.90)
        if v is None:return None
        x,y,conf=v;cy=y+22
        # A partially clipped checkbox must not be clicked.
        if abs(x-140)>4 or not 227<=cy<=503:return None
        sides=[gold(a[cy-31:cy+31,65:69]).mean(),gold(a[cy-31:cy+31,123:127]).mean()]
        if min(sides)<.40:return None
        z=gold(a[cy-23:cy+23,73:119]); density=float(z.mean())
        iou=float((z&self.checkmark).sum()/max(1,(z|self.checkmark).sum()))
        if density<=.025:state=False
        elif .12<=density<=.38 and iou>=.65:state=True
        else:return None
        return state,self.match(key,96,cy,conf,sx,sy,62,62)

class ScrollRestore:
    def __init__(self,vision,selected,capture,click,scroll,check,disconnect,progress=lambda _:None,sleep=time.sleep,clock=time.monotonic):
        self.v=vision;self.selected=set(selected);self.capture=capture;self.click=click;self.scroll=scroll;self.check=check;self.disconnect=disconnect;self.progress=progress;self.sleep=sleep;self.clock=clock
        self.verified=False
        if not self.selected.issubset(applicable(vision.mode)):raise ReconnectError('Invalid modifier profile')
    def frame(self):
        self.check();f=self.capture()
        if self.disconnect(f):raise NewDisconnect('Disconnected during modifier restoration')
        return f
    def control(self,name):
        h=self.v.control(self.frame(),name);return (name,h) if h else None
    def stable(self,reader,timeout=3):
        end=self.clock()+timeout;prev=None;attempts=0
        # Slow disconnect matching can consume a short timeout on the first
        # capture. Always allow two observations, never accept a single frame.
        while attempts<2 or self.clock()<end:
            now=reader();attempts+=1
            if now is not None and prev is not None and now[0]==prev[0] and close_to(now[1],prev[1]):return now
            prev=now
            if attempts<2 or self.clock()<end:self.sleep(.20)
        return None
    def verified_click(self,reader,expected):
        fresh=reader()
        if not expected or not fresh or fresh[0]!=expected[0] or not close_to(fresh[1],expected[1]):raise ReconnectError('Modifiers: control not verified before click')
        self.check();self.click(fresh[1])
    def step_scroll(self,direction):
        r=lambda:self.control('scroll');v=self.stable(r)
        fresh=r()
        if not v or not fresh or not close_to(v[1],fresh[1]):raise ReconnectError('Modifiers: menu not verified before scroll')
        self.check();self.scroll(fresh[1],direction);self.sleep(.35)
    def visible(self,frame):
        states=getattr(self.v,'states',None)
        if states is not None:return states(frame)
        return {k:v for k in applicable(self.v.mode) if (v:=self.v.state(frame,k)) is not None}
    def seek(self,key,preferred=-1):
        reader=lambda:self.v.state(self.frame(),key)
        order=applicable(self.v.mode);target=order.index(key)
        # Observe the current page before scrolling, and search in the direction
        # indicated by visible rows. Do not wait repeatedly for an absent row.
        for sweep in range(2):
            previous_signature=None;unchanged=0
            for step in range(13):
                page=self.visible(self.frame())
                if key in page:
                    # Current frame plus a fresh matching observation. The click
                    # path still performs its own independent immediate guard.
                    self.sleep(.20);fresh=reader();old=page[key]
                    if fresh and fresh[0]==old[0] and close_to(fresh[1],old[1]):return reader,fresh
                    value=self.stable(reader,2.5)
                    if value is not None:return reader,value
                    # A visible but unstable row is not a reason to scroll past it.
                    raise ReconnectError('Modifiers: unstable '+LABELS[key])
                elif not page:
                    value=self.stable(reader,1.1)
                    if value is not None:return reader,value
                signature=tuple((k,v[0],v[1].x,v[1].y) for k,v in sorted(page.items()))
                unchanged=unchanged+1 if signature and signature==previous_signature else 0
                previous_signature=signature
                if step==12:break
                visible=[order.index(k) for k in page]
                if step==0 and sweep==0:
                    direction=1 if visible and target<min(visible) else -1 if visible and target>max(visible) else preferred
                elif step==0:direction=-direction
                if unchanged==2:self.progress('Still searching '+LABELS[key]+'; continuing verified scroll')
                self.step_scroll(direction)
        raise ReconnectError('Modifiers: cannot locate verified '+LABELS[key])
    def verify_profile(self):
        # Verify all visible rows together from two separate captures. No
        # checkbox is clicked in this phase, so previously verified rows stay
        # valid as we scroll back through the menu.
        pending=set(applicable(self.v.mode));direction=1
        for sweep in range(2):
            previous_signature=None;unchanged=0
            for step in range(13):
                first=self.visible(self.frame());self.sleep(.20)
                second=self.visible(self.frame())
                for key in applicable(self.v.mode):
                    a,b=first.get(key),second.get(key)
                    if a is None or b is None or a[0]!=b[0] or not close_to(a[1],b[1]):continue
                    if b[0]!=(key in self.selected):raise ReconnectError('Modifiers: final state mismatch '+LABELS[key])
                    if key in pending:
                        pending.remove(key)
                        self.progress('Verified '+LABELS[key]+(' ON' if b[0] else ' OFF'))
                if not pending:return
                signature=tuple((k,v[0],v[1].x,v[1].y) for k,v in sorted(second.items()))
                unchanged=unchanged+1 if signature and signature==previous_signature else 0
                previous_signature=signature
                if step==12:break
                self.step_scroll(direction)
            direction=-direction
        raise ReconnectError('Modifiers: final verification missing '+', '.join(LABELS[k] for k in applicable(self.v.mode) if k in pending))

    def transition(self, source, target, attempts=3):
        """Retry only while the source is freshly confirmed."""
        r=lambda:self.control(source)
        for attempt in range(attempts):
            if self.stable(lambda:self.control(target),1.0):return
            expected=self.stable(r,5)
            if expected is None:continue
            try:self.verified_click(r,expected)
            except NewDisconnect:raise
            except ReconnectError:
                self.progress('Retrying verified '+source);continue
            if self.stable(lambda:self.control(target),5):return
            self.progress('Retrying verified '+source)
        raise ReconnectError('Modifiers: '+target+' not confirmed')
    def run(self):
        self.verified=False
        self.progress('Verifying room and opening modifiers')
        self.transition('open','scroll')
        for key in applicable(self.v.mode):
            desired=key in self.selected
            for attempt in range(3):
                reader,value=self.seek(key)
                if value[0]==desired:break
                self.progress('Applying '+LABELS[key]+f' ({attempt+1}/3)')
                try:self.verified_click(reader,value)
                except NewDisconnect:raise
                except ReconnectError:
                    self.progress('Rechecking '+LABELS[key]);continue
                def correct():
                    v=reader();return v if v is not None and v[0]==desired else None
                if self.stable(correct,5) is not None:break
                self.progress('Rechecking '+LABELS[key]+' before retry')
            else:
                _,value=self.seek(key)
                if value[0]!=desired:raise ReconnectError('Modifiers: state not confirmed after click: '+LABELS[key])
        self.progress('Verifying modifier profile')
        self.verify_profile()
        self.progress('Returning to verified lobby')
        self.transition('close','start')
        self.verified=True
        self.progress('Modifiers verified; lobby START may proceed');return True
    def start(self):
        if not self.verified:raise ReconnectError('Modifiers: START requires successful restoration')
        self.verified=False
        r=lambda:self.control('start');self.verified_click(r,self.stable(r,5))
