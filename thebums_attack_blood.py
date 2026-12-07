"""Slot-local Attack Blood human HUD. Missing/dim unrelated HUD is UNKNOWN."""
import cv2
import numpy as np

class AttackBloodHUD:
    scales = (1., .95, 1.05, .9, 1.1, .85, 1.15, .8, 1.2, .75, 1.25, .7, 1.3, .65, 1.4, .6, 1.5)

    def __init__(self, flash, anchor, chaos, dark=None, *, stable_hud=None, alternate_flash=None):
        if any(t is None or t.size == 0 for t in (flash, anchor, chaos)):
            raise ValueError('Attack Blood HUD templates missing')
        self.templates = dict(flash=flash, anchor=anchor, chaos=chaos, dark=dark)
        if alternate_flash is not None and alternate_flash.size:
            self.templates["alternate_flash"] = alternate_flash
        self.cache = {}
        self.chaos_masks = {}
        self.geometry = None
        self.shape = None
        self.stable_hud = stable_hud
        self.entry_detail = "HUD not observed"

    def template(self, name, scale):
        key = name, scale
        if key not in self.cache:
            self.cache[key] = cv2.resize(self.templates[name], None, fx=scale, fy=scale)
        return self.cache[key]

    def local(self, frame, name, x, y, scale):
        tpl = self.template(name, scale)
        h,w = tpl.shape[:2]
        pad = max(3, round(5*scale))
        x0,y0 = max(0,round(x)-pad),max(0,round(y)-pad)
        area = frame[y0:round(y)+h+pad,x0:round(x)+w+pad]
        if area.shape[0]<h or area.shape[1]<w:
            return -1., None
        _,score,_,(dx,dy)=cv2.minMaxLoc(cv2.matchTemplate(area,tpl,cv2.TM_CCOEFF_NORMED))
        return score, area[dy:dy+h,dx:dx+w]

    def brightness(self, name, patch, scale):
        if patch is None:return 0.
        tpl=self.template(name,scale)
        gold=(tpl[:,:,2]>150)&(tpl[:,:,1]>90)&(tpl[:,:,2].astype(int)-tpl[:,:,0]>30)
        return float(patch[:,:,2][gold].mean()/tpl[:,:,2][gold].mean()) if gold.any() else 0.

    def locate(self, frame):
        if self.stable_hud is not None:
            # Female HUD anchors: Shift and key labels, not equipped skill 3.
            g = self.stable_hud.locate(frame)
            if g is None:
                return None
            cx, cy, scale = g
            return cx - 41.5*scale, cy - 32*scale, scale
        if self.shape != frame.shape[:2]:
            self.geometry = None
            self.shape = frame.shape[:2]
        if self.geometry:
            x,y,s = self.geometry
            score,patch=self.local(frame,'anchor',x,y,s)
            if score>=.83 and self.brightness('anchor',patch,s)>=.73:
                return self.geometry
        h,w=frame.shape[:2]
        x0,y0=int(w*.40),int(h*.65)
        roi=frame[y0:int(h*.98),x0:int(w*.66)]
        best=None
        for scale in self.scales:
            t=self.template('anchor',scale)
            if roi.shape[0]<t.shape[0] or roi.shape[1]<t.shape[1]:continue
            _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(roi,t,cv2.TM_CCOEFF_NORMED))
            patch=roi[y:y+t.shape[0],x:x+t.shape[1]]
            if score>=.83 and self.brightness('anchor',patch,scale)>=.73 and (best is None or score>best[0]):
                best=score,(x+x0,y+y0,scale)
                if score>=.97:break
        self.geometry=best[1] if best else None
        return self.geometry

    def flash_ready(self, frame):
        g=self.locate(frame)
        if not g:
            self.entry_detail = 'Human HUD: Shift/key labels not verified'
            return False
        x,y,s=g
        score,patch=self.local(frame,'flash',x-84*s,y,s)
        ratio=self.brightness('flash',patch,s)
        if (score<.84 or ratio<.73) and 'alternate_flash' in self.templates:
            score,patch=self.local(frame,'alternate_flash',x-84*s,y,s)
            ratio=self.brightness('alternate_flash',patch,s)
        if score<.84 or ratio<.73:
            self.entry_detail=f'Flash Bang not ready (match={score:.2f}, brightness={ratio:.2f})'
            return False
        self.entry_detail='Flash Bang verified'
        return True

    def entry_ready(self, frame):
        return self.flash_ready(frame) and self.chaos_state(frame)=='ready'

    def chaos_state(self,frame):
        g=self.locate(frame)
        if not g:return None
        return self._chaos_state(frame,g)

    def _chaos_state(self,frame,g):
        x,y,s=g
        ready,patch=self.local(frame,'chaos',x+84*s,y,s)
        dark = self.local(frame,'dark',x+84*s,y,s)[0] if self.templates['dark'] is not None else -1.
        if patch is None:return None
        tpl=self.template('chaos',s)
        # Interior gold pixels only, excluding shared border/key label and timer centre.
        h,w=tpl.shape[:2]
        if s not in self.chaos_masks:
            yy,xx=np.indices((h,w))
            outer=(xx>w*.14)&(xx<w*.86)&(yy>h*.08)&(yy<h*.68)
            timer=(xx>w*.20)&(xx<w*.80)&(yy>h*.29)&(yy<h*.64)
            outer &= ~timer
            gold=(tpl[:,:,2]>70)&(tpl[:,:,1]>40)&(tpl[:,:,2].astype(int)-tpl[:,:,0]>20)
            gold &= outer
            self.chaos_masks[s]=(gold,outer,timer)
        gold,outer,timer=self.chaos_masks[s]
        if gold.sum()<8:return None
        ratio=float(patch[:,:,2][gold].mean()/tpl[:,:,2][gold].mean())
        if ready>=.82 and ratio>=.73:return 'ready'
        if ready<.96 and .10<=ratio<=.62:
            if dark>=.81:return 'cooldown'
            # Changing timer digits must not dominate icon matching. Require
            # the peripheral equipped skill pattern AND newly bright timer pixels.
            a=tpl[outer].astype(np.float32).ravel(); b=patch[outer].astype(np.float32).ravel()
            a-=a.mean(); b-=b.mean()
            denom=float(np.linalg.norm(a)*np.linalg.norm(b))
            corr=float(np.dot(a,b)/denom) if denom else 0.
            pp=patch.astype(np.int16); tt=tpl.astype(np.int16)
            countdown=timer & (pp[:,:,2]>=145) & (pp[:,:,1]>=100) & (pp[:,:,2]-pp[:,:,0]>=30) & (pp[:,:,2]-tt[:,:,2]>=45)
            if corr>=.80 and countdown.sum()>=max(3,round(timer.sum()*.015)):
                return 'cooldown'
        return None
