"""Female Raid optional human-HUD buff sequence. Unknown is never cooldown."""
from pathlib import Path
import cv2
import numpy as np

BUFF_TEMPLATE_NAMES = ('black_flare','founders_order','anchor3','anchor4','anchor5','key3','key4')

class BuffHUD:
    """Human HUD geometry is anchored to Shift and stable key labels, not
    skills 3/4 whose cooldowns can change together with the buffs."""
    scales = (1.,.95,1.05,.90,1.10,.85,1.15,.80,1.20,.75,1.25,.70,1.30,.65,1.40,.60,1.50)

    def __init__(self, templates):
        self.templates = templates
        self.geometry = None
        self.cache = {}
        self.mask_cache = {}
        self.coarse_cache = {}
        self.frame_shape = None

    @classmethod
    def load(cls, folder):
        templates = {}
        for name in BUFF_TEMPLATE_NAMES:
            path = Path(folder) / ('buff_'+name+'.png')
            image = cv2.imdecode(np.fromfile(path,np.uint8),cv2.IMREAD_COLOR)
            if image is None: raise ValueError('Missing buff HUD template: '+name)
            templates[name] = image
        return cls(templates)

    def template(self,name,s):
        key=(name,s)
        if key not in self.cache:
            self.cache[key]=cv2.resize(self.templates[name],None,fx=s,fy=s,interpolation=cv2.INTER_LINEAR)
        return self.cache[key]

    def masks(self,name,s,exclude_timer):
        key=(name,s,exclude_timer)
        if key not in self.mask_cache:
            t=self.template(name,s); h,w=t.shape[:2]
            mask=np.ones((h,w),np.uint8)*255
            if exclude_timer:
                # Real cooldown countdown overwrites the central icon pixels.
                mask[round(h*.32):round(h*.77),round(w*.17):round(w*.83)]=0
            gold=(t[:,:,2]>145)&(t[:,:,1]>90)&(t[:,:,2].astype('int16')-t[:,:,0]>30)&(mask>0)
            self.mask_cache[key]=(mask,gold,float(t[:,:,2][gold].mean()) if gold.any() else 0.)
        return self.mask_cache[key]

    def patch(self,frame,name,x,y,s,*,center=False,exclude_timer=False):
        t=self.template(name,s); h,w=t.shape[:2]; pad=max(3,round(5*s))
        a,b=max(0,round(x-w/2)-pad),max(0,round(y-h/2)-pad)
        crop=frame[b:round(y+h/2)+pad,a:round(x+w/2)+pad]
        empty=(None,0.,0.,None) if center else (None,0.,0.)
        if crop.shape[0]<h or crop.shape[1]<w:return empty
        mask,gold,baseline=self.masks(name,s,exclude_timer)
        if not baseline:return empty
        result=cv2.matchTemplate(crop,t,cv2.TM_CCOEFF_NORMED,mask=mask) if exclude_timer else cv2.matchTemplate(crop,t,cv2.TM_CCOEFF_NORMED)
        result=np.nan_to_num(result,nan=-1.,posinf=-1.,neginf=-1.) if exclude_timer else result
        _,score,_,(dx,dy)=cv2.minMaxLoc(result)
        patch=crop[dy:dy+h,dx:dx+w]
        ratio=float(patch[:,:,2][gold].mean()/baseline)
        return (patch,float(score),ratio,(a+dx+w/2,b+dy+h/2)) if center else (patch,float(score),ratio)

    def anchor_quality(self,frame,g):
        x,y,s=g; scores=[]
        for key,dx,dy in [('anchor5',168,0),('key3',0,40.5),('key4',84,40.5)]:
            _,score,ratio=self.patch(frame,key,x+dx*s,y+dy*s,s)
            if score<.77 or ratio<.70:return None
            scores.append(score)
        return min(scores), sum(scores)

    def anchors(self,frame,g):
        return self.anchor_quality(frame,g) is not None

    def locate(self,frame):
        if self.frame_shape!=frame.shape[:2]:
            self.geometry=None;self.frame_shape=frame.shape[:2]
        if self.geometry and self.anchors(frame,self.geometry):return self.geometry
        h,w=frame.shape[:2]; xa,ya=int(w*.48),int(h*.74)
        crop=frame[ya:int(h*.97),xa:int(w*.75)]
        if min(crop.shape[:2])<2:return None
        small=cv2.resize(cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY),None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
        best=None
        for s in self.scales:
            t=self.template('anchor5',s); th,tw=t.shape[:2]
            if s not in self.coarse_cache:
                self.coarse_cache[s]=cv2.resize(cv2.cvtColor(t,cv2.COLOR_BGR2GRAY),None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
            coarse=self.coarse_cache[s]
            if coarse.shape[0]>small.shape[0] or coarse.shape[1]>small.shape[1]:continue
            _,score,_,(cx,cy)=cv2.minMaxLoc(cv2.matchTemplate(small,coarse,cv2.TM_CCOEFF_NORMED))
            if score<.65:continue
            _,score,ratio,c5=self.patch(frame,'anchor5',xa+cx*2+tw/2,ya+cy*2+th/2,s,center=True)
            if score<.77 or ratio<.70 or not c5:continue
            x,y=c5[0]-168*s,c5[1]
            _,q3,r3,c3=self.patch(frame,'key3',x,y+40.5*s,s,center=True)
            _,q4,r4,c4=self.patch(frame,'key4',x+84*s,y+40.5*s,s,center=True)
            if min(q3,q4)<.77 or min(r3,r4)<.70 or not c3 or not c4:continue
            pitch=round((c5[0]-c3[0])/168,2)
            if not .55<=pitch<=1.55 or abs(pitch-s)>.12 or abs(c4[1]-c3[1])>5*s:continue
            g=(c3[0],c5[1],pitch)
            quality=self.anchor_quality(frame,g)
            if quality is None:continue
            if best is None or quality>best[0]:best=(quality,g)
            if quality[0]>=.96:break
        if best:
            self.geometry=best[1]
            return self.geometry
        # Keep last known geometry only as a search hint; never return it
        # without verifying fresh anchors on the current frame.
        return None

    def classify(self,frame,name,x,y,s):
        patch,score,ratio=self.patch(frame,name,x,y,s)
        if patch is None:return None
        if score>=.78 and ratio>=.73:return 'ready'
        # Timer text changes the full-template correlation; match the
        # unchanged peripheral icon pixels instead, still requiring darkness.
        _,outer_score,outer_ratio=self.patch(frame,name,x,y,s,exclude_timer=True)
        if outer_score>=.80 and .16<=outer_ratio<=.57:return 'cooldown'
        return None

    def observe(self,frame):
        g=self.locate(frame)
        if g is None:return None,None
        x,y,s=g
        return self.classify(frame,'black_flare',x-168*s,y,s),self.classify(frame,'founders_order',x-84*s,y,s)

    def entry_ready(self,frame):
        g=self.locate(frame)
        if g is None:return False
        x,y,s=g
        return self.classify(frame,'black_flare',x-168*s,y,s)=='ready'

class BuffSequence:
    """Only a post-press verified cooldown can advance a stage.

    The pre-Shift Female Raid opener should feel as responsive as the
    native after-Shift detector. One fresh cooldown observation is enough
    to advance, while an optional short grace period avoids same-frame
    false positives from the pre-cast HUD.
    """
    def __init__(self, retry_after=.45, confirm_cooldowns=1, min_confirm_delay=.04):
        self.stage=0;self.sent_at=None;self.dark=0;self.retry_after=retry_after;self.last_observed=None
        self.confirm_cooldowns=max(1,int(confirm_cooldowns));self.min_confirm_delay=float(min_confirm_delay)

    @property
    def done(self):return self.stage==2

    def observe(self,values,now):
        if self.done:return None
        if self.last_observed is not None:
            if now<=self.last_observed:return None
            if now-self.last_observed>1.5:self.dark=0
        self.last_observed=now
        value=values[self.stage]
        if value=='cooldown' and self.sent_at is not None and now-self.sent_at>=self.min_confirm_delay:
            self.dark+=1
            if self.dark>=self.confirm_cooldowns:
                self.stage+=1;self.sent_at=None;self.dark=0
                # Use the next slot's observation on this same fresh frame.
                if not self.done and values[self.stage]=='ready':return self.stage+1
            return None
        self.dark=0
        if value=='ready' and (self.sent_at is None or now-self.sent_at>=self.retry_after):return self.stage+1
        return None

    def sent(self,slot,now):
        if slot!=self.stage+1 or self.done:raise ValueError('Invalid buff stage')
        self.sent_at=now;self.dark=0
