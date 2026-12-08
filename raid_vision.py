"""Button matching on normalized Roblox frames, with a restricted search per control."""
import cv2


def locate(frame, templates, bounds, minimum, scales=(1.0, .85, 1.15, .70, 1.30)):
    h, w = frame.shape[:2]
    left, top, right, bottom = bounds
    x, y = int(w*left), int(h*top)
    area = frame[y:int(h*bottom), x:int(w*right)]
    for template in templates.values():
        for scale in scales:
            tpl = template if scale == 1 else cv2.resize(template, None, fx=scale, fy=scale)
            th, tw = tpl.shape[:2]
            if th > area.shape[0] or tw > area.shape[1]:
                continue
            _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(area, tpl, cv2.TM_CCOEFF_NORMED))
            if score >= minimum:
                return (x+pos[0]+tw//2, y+pos[1]+th//2, score, tw, th)
    return None


def locate_skip(frame, templates, bounds, minimum, scales=(1., .85, 1.15, .70, 1.30, .55, 1.50)):
    """Coarse half-resolution search; accept only a refined full-color match.

    Avoid a large multi-scale full-resolution scan on every combat tick.
    """
    if not templates:
        return None
    h,w=frame.shape[:2]
    left,top,right,bottom=bounds
    x,y=int(w*left),int(h*top)
    area=frame[y:int(h*bottom),x:int(w*right)]
    if min(area.shape[:2])<2:
        return None
    small=cv2.resize(area,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
    for template in templates.values():
        for scale in scales:
            tpl=template if scale==1 else cv2.resize(template,None,fx=scale,fy=scale)
            th,tw=tpl.shape[:2]
            coarse=cv2.resize(tpl,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
            if coarse.shape[0]>small.shape[0] or coarse.shape[1]>small.shape[1]:
                continue
            _,score,_,(cx,cy)=cv2.minMaxLoc(cv2.matchTemplate(small,coarse,cv2.TM_CCOEFF_NORMED))
            if score<.62:
                continue
            x0,y0=max(0,cx*2-4),max(0,cy*2-4)
            local=area[y0:min(area.shape[0],cy*2+th+5),x0:min(area.shape[1],cx*2+tw+5)]
            if local.shape[0]<th or local.shape[1]<tw:
                continue
            _,score,_,(dx,dy)=cv2.minMaxLoc(cv2.matchTemplate(local,tpl,cv2.TM_CCOEFF_NORMED))
            if score>=minimum:
                return (x+x0+dx+tw//2,y+y0+dy+th//2,score,tw,th)
    return None



def locate_raid_fast(frame, templates, bounds, minimum,
                     scales=(1., .85, 1.15, .70, 1.30, .55, 1.50), *, acoustic=False):
    """Half-size single-channel search, native BGR confirmation in a small ROI.

    Only the screening stage is approximate. The final threshold and all scale
    candidates are retained. Nearly flat and tiny templates use native color matching.
    Coarse screening can miss matches; use the legacy full detector for
    final chest verification and on HUD loss. No match is cached as a state.
    """
    if not templates:
        return None
    h,w=frame.shape[:2]
    l,t,r,b=bounds
    x,y=int(w*l),int(h*t)
    area=frame[y:int(h*b),x:int(w*r)]
    if min(area.shape[:2])<2:
        return None
    grey=cv2.cvtColor(area,cv2.COLOR_BGR2GRAY)
    small=cv2.resize(grey,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
    for template in templates.values():
        for scale in scales:
            interp=(cv2.INTER_AREA if scale<1 else cv2.INTER_CUBIC) if acoustic else cv2.INTER_LINEAR
            tpl=template if scale==1 else cv2.resize(template,None,fx=scale,fy=scale,interpolation=interp)
            th,tw=tpl.shape[:2]
            if th>area.shape[0] or tw>area.shape[1]:
                continue
            coarse=cv2.resize(cv2.cvtColor(tpl,cv2.COLOR_BGR2GRAY),None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
            if coarse.shape[0]>small.shape[0] or coarse.shape[1]>small.shape[1]:
                continue
            if min(coarse.shape[:2])<4 or float(coarse.std())<3:
                # A nearly flat grayscale template is not a meaningful screen.
                _,score,_,pos=cv2.minMaxLoc(cv2.matchTemplate(area,tpl,cv2.TM_CCOEFF_NORMED))
                if score>=minimum:
                    return (x+pos[0]+tw//2,y+pos[1]+th//2,score,tw,th)
                continue
            result=cv2.matchTemplate(small,coarse,cv2.TM_CCOEFF_NORMED)
            # Check two separated coarse peaks, including the native-color score.
            for _ in range(2):
                _,score,_,(cx,cy)=cv2.minMaxLoc(result)
                if score<.50:
                    break
                x0,y0=max(0,cx*2-6),max(0,cy*2-6)
                local=area[y0:min(area.shape[0],cy*2+th+7),x0:min(area.shape[1],cx*2+tw+7)]
                if local.shape[0]>=th and local.shape[1]>=tw:
                    _,score,_,(dx,dy)=cv2.minMaxLoc(cv2.matchTemplate(local,tpl,cv2.TM_CCOEFF_NORMED))
                    if score>=minimum:
                        return (x+x0+dx+tw//2,y+y0+dy+th//2,score,tw,th)
                result[max(0,cy-6):cy+7,max(0,cx-6):cx+7]=-1.
    return None


def locate_chest_button(frame, templates, bounds, minimum, headers, hover_minimum):
    """Normal yellow control or the same control with inverted hover contrast.

    Only authorize the inverted variant when a separate CHESTS heading is
    verified. No coordinate-only or lower-confidence fallback.
    """
    normal = locate(frame, templates, bounds, minimum)
    if normal is not None or not templates or not headers:
        return normal
    if locate_skip(frame, headers, (.30, .025, .70, .20), .88) is None:
        return None
    grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    inverse = {k: cv2.bitwise_not(cv2.cvtColor(v, cv2.COLOR_BGR2GRAY))
               for k, v in templates.items()}
    return locate(grey, inverse, bounds, hover_minimum)


def seismic_ready(frame, templates, minimum=.84):
    """Positive evidence of the bright Skill 5 icon in the lower HUD.

    False means the ready icon was not observed, not proof of cooldown.
    None means no template is available. Normalized correlation alone would
    accept a uniformly dimmed icon, so also check the gold foreground level.
    The photometric gate is a candidate heuristic, not calibrated in-game.
    """
    if not templates:
        return None
    h, w = frame.shape[:2]
    area = frame[int(h*.67):, int(w*.31):int(w*.82)]
    small = cv2.resize(area, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    for template in templates.values():
        for scale in (1., .55, .65, .75, .85, 1.15, 1.30, .45):
            tpl = template if scale == 1 else cv2.resize(template, None, fx=scale, fy=scale,
                interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
            th, tw = tpl.shape[:2]
            if th > area.shape[0] or tw > area.shape[1]:
                continue
            coarse = cv2.resize(tpl, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
            if coarse.shape[0] > small.shape[0] or coarse.shape[1] > small.shape[1]:
                continue
            _, approximate, _, (cx, cy) = cv2.minMaxLoc(cv2.matchTemplate(small, coarse, cv2.TM_CCOEFF_NORMED))
            if approximate < .63:
                continue
            # Refine at native resolution; account for the half-pixel grid.
            left, top = max(0, cx*2-4), max(0, cy*2-4)
            local = area[top:min(area.shape[0], cy*2+th+5), left:min(area.shape[1], cx*2+tw+5)]
            if local.shape[0] < th or local.shape[1] < tw:
                continue
            _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(local, tpl, cv2.TM_CCOEFF_NORMED))
            x, y = left+dx, top+dy
            if score < minimum:
                continue
            gold = (tpl[:,:,2] > 130) & (tpl[:,:,1] > 90) & (tpl[:,:,2].astype('int16') - tpl[:,:,0] > 35)
            if not gold.any():
                continue
            patch = area[y:y+th, x:x+tw]
            # Brightness and hue evidence at the actual matching pixels.
            if (patch[:,:,2][gold].mean() >= .72 * tpl[:,:,2][gold].mean()
                    and patch[:,:,1][gold].mean() >= .72 * tpl[:,:,1][gold].mean()
                    and (patch[:,:,2].astype('int16') - patch[:,:,0])[gold].mean() >= 30):
                return True
    return False


class ColossalHUD:
    """Slot-local HUD observer. Slot 2/3 identifies form, not Heatwave readiness.

    Geometry is learned from the supplied 1080p playtest: slots are 84.5px
    apart, at a common scale. No evidence is represented by None, not cooldown.
    Cached geometry is validated on every observation; no full-screen search.
    """
    scales = tuple(sorted((i / 100 for i in range(45, 151, 5)), key=lambda s: abs(s-1.)))

    def __init__(self, templates, heat_threshold=.80):
        self.templates = {k: next(iter(templates.get(k, {}).values()), None)
                          for k in ('form2', 'form3', 'heat_ready', 'seismic_local')}
        self.geometry = None
        self.scaled = {}
        self.coarse_scaled = {}  # fixed instance templates, same interpolation as find()
        self.heat_threshold = float(heat_threshold)

    def template(self, key, scale):
        cache_key = (key, scale)
        if cache_key not in self.scaled:
            tpl = self.templates[key]
            self.scaled[cache_key] = (None if tpl is None else cv2.resize(
                tpl, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR))
        return self.scaled[cache_key]

    def coarse_template(self, key, scale):
        cache_key = (key, scale)
        if cache_key not in self.coarse_scaled:
            tpl = self.template(key, scale)
            self.coarse_scaled[cache_key] = (None if tpl is None else cv2.resize(
                tpl, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA))
        return self.coarse_scaled[cache_key]

    def patch(self, frame, key, x, y, scale):
        tpl = self.template(key, scale)
        if tpl is None:
            return None, None, 0.
        h,w = tpl.shape[:2]
        left, top = int(round(x-w/2)), int(round(y-h/2))
        pad = max(4, int(8*scale))
        x0,y0 = max(0,left-pad),max(0,top-pad)
        area = frame[y0:min(frame.shape[0],top+h+pad),x0:min(frame.shape[1],left+w+pad)]
        if area.shape[0]<h or area.shape[1]<w:
            return None,tpl,0.
        _,score,_,(dx,dy)=cv2.minMaxLoc(cv2.matchTemplate(area,tpl,cv2.TM_CCOEFF_NORMED))
        return area[dy:dy+h,dx:dx+w],tpl,score

    @staticmethod
    def brightness(patch,tpl):
        if patch is None or tpl is None:
            return None
        gold=(tpl[:,:,2]>140)&(tpl[:,:,1]>90)&(tpl[:,:,2].astype('int16')-tpl[:,:,0]>35)
        if not gold.any():
            return None
        return float(patch[:,:,2][gold].mean()/tpl[:,:,2][gold].mean())

    def validate(self, frame, geom):
        x,y,s=geom
        a,t,sa=self.patch(frame,'form2',x,y,s)
        b,u,sb=self.patch(frame,'form3',x+84*s,y,s)
        # A permanently unused slot 2 is a strong form anchor. Slot 3 or
        # slot 4 corroborates weaker matches; slot 3 can be on cooldown.
        h,v,sh=self.patch(frame,'heat_ready',x+169*s,y,s)
        if sa>=.88 or (sa>=.73 and max(sb,sh)>=.76):
            return True
        return sb>=.88 and sh>=.76

    def find(self, frame):
        if self.geometry and self.validate(frame,self.geometry):
            return self.geometry
        self.geometry=None
        h,w=frame.shape[:2]
        # Slots 2/3 straddle the center of the screen. Restrict the vertical
        # search to the lower HUD, including window/taskbar variation.
        x0,y0=int(w*.34),int(h*.76)
        area=frame[y0:int(h*.96),x0:int(w*.58)]
        if not area.size:
            return None
        small=cv2.resize(area,None,fx=.5,fy=.5,interpolation=cv2.INTER_AREA)
        candidates=[]
        for key, offset in (('form2',0),('form3',84)):
            for scale in self.scales:
                tpl=self.template(key,scale)
                if tpl is None:
                    continue
                coarse=self.coarse_template(key,scale)
                th,tw=coarse.shape[:2]
                if th>small.shape[0] or tw>small.shape[1]:
                    continue
                _,score,_,(dx,dy)=cv2.minMaxLoc(cv2.matchTemplate(small,coarse,cv2.TM_CCOEFF_NORMED))
                if score>=.64:
                    candidates.append((score,(x0+2*dx+tpl.shape[1]/2-offset*scale,
                                               y0+2*dy+tpl.shape[0]/2,scale)))
        best = None
        for _,geom in sorted(candidates,reverse=True)[:12]:
            if self.validate(frame,geom):
                x,y,s=geom
                scores=[self.patch(frame,key,x+offset*s,y,s)[2]
                        for key,offset in (('form2',0),('form3',84),('heat_ready',169))]
                # Use both form anchors to refine scale rather than accepting
                # the first coarse hit. The heat score is only a tie-breaker.
                score=max(scores[:2])+.65*min(scores[:2])+.10*scores[2]
                if best is None or score>best[0]:
                    best=(score,geom)
        if best:
            self.geometry=best[1]
            return self.geometry
        return None

    def state(self,frame,key,x,y,s):
        return self.patch_state(key, self.patch(frame,key,x,y,s))

    def patch_state(self, key, observation):
        patch,tpl,score=observation
        ratio=self.brightness(patch,tpl)
        if ratio is None:
            return None
        minimum = self.heat_threshold if key == 'heat_ready' else .76
        if score>=minimum and ratio>=.72:
            return True
        # A dimmed slot in a verified Colossal HUD, not generic absence.
        if ratio<=.55 and score>=.25:
            return False
        return None

    def observe(self,frame):
        geom=self.find(frame)
        if geom is None:
            return False,None,None
        x,y,s=geom
        return (True,self.state(frame,'heat_ready',x+169*s,y,s),
                self.state(frame,'seismic_local',x+253*s,y,s))

    def female_heat_state(self, anchor, observation, *, key="heat_ready"):
        """Strong dark evidence: a dim Heatwave icon with visible gold timer
        text, next to a bright, verified form-2 anchor. An overlay dimming the
        HUD or a poorly matched slot is UNKNOWN, not an activation ACK.
        The optional key is used only by the Optimized Seismic ACK. The
        default Heatwave behavior and thresholds remain unchanged.
        """
        value = self.patch_state(key, observation)
        if value is not False:
            return value
        patch, tpl, score = observation
        anchor_patch, anchor_tpl, anchor_score = anchor
        ratio = self.brightness(patch, tpl)
        anchor_ratio = self.brightness(anchor_patch, anchor_tpl)
        if (score < .35 or ratio is None or ratio > .42 or
                anchor_score < .80 or anchor_ratio is None or anchor_ratio < .65):
            return None
        h,w = patch.shape[:2]
        text = patch[int(h*.32):int(h*.82), int(w*.08):int(w*.92)].astype('int16')
        if not text.size:
            return None
        b,g,r = text[:,:,0],text[:,:,1],text[:,:,2]
        gold = (r>=145)&(g>=105)&(r-b>=40)&(g-b>=25)
        if float(gold.mean()) < .015:
            return None
        return False

    def observe_skills(self, frame, *, strict_heat=True):
        """Female combat: reuse slot patches for form validation and readiness.

        Same form criteria, thresholds and geometry fallback as observe().
        Skill 3 uses the existing bright form3 template. Unknown is not ready.
        """
        def patches(geom):
            x,y,s=geom
            return [self.patch(frame,key,x+offset*s,y,s) for key,offset in
                    (('form2',0),('form3',84),('heat_ready',169))]
        geom = self.geometry
        obs = patches(geom) if geom is not None else None
        if obs is not None:
            sa,sb,sh=(o[2] for o in obs)
            valid = sa>=.88 or (sa>=.73 and max(sb,sh)>=.76) or (sb>=.88 and sh>=.76)
        else:
            valid = False
        if not valid:
            self.geometry = None
            geom = self.find(frame)
            if geom is None:
                return False,None,None,None
            obs = patches(geom)
        x,y,s=geom
        return (True,self.female_heat_state(obs[0],obs[2]) if strict_heat else self.patch_state('heat_ready',obs[2]),
                self.state(frame,'seismic_local',x+253*s,y,s),
                self.patch_state('form3',obs[1]))


    def observe_optimized_seismic(self, frame):
        """Optimized-only strict ACK: actual dim Skill 5 and visible timer.

        A missing icon or globally dimmed HUD is unknown, never confirmation.
        Reuse the existing timer/brightness guard without changing other modes.
        """
        hud, _, _, _ = self.observe_skills(frame)
        if not hud:
            return False, None
        x,y,s = self.geometry
        anchor = self.patch(frame,'form2',x,y,s)
        patch = self.patch(frame,'seismic_local',x+253*s,y,s)
        # Require a bright form anchor for both ready and cooldown decisions.
        a,t,score = anchor
        ratio = self.brightness(a,t)
        if score < .80 or ratio is None or ratio < .65:
            return True, None
        return True, self.female_heat_state(anchor, patch, key='seismic_local')


class AttackBloodSkipScanner:
    """Reuse only preprocessing for Attack Blood Skip, never a prior decision.

    Same scale order, coarse peaks, native BGR thresholds and coordinates as
    locate_raid_fast. Thread-local scope prevents a different capture or an
    override reload from reusing pixels or prepared templates incorrectly.
    """
    scales = (1., .85, 1.15, .70, 1.30, .55, 1.50)

    def __init__(self):
        from threading import local
        self._local = local()

    @staticmethod
    def _prepare(frame):
        h, w = frame.shape[:2]
        x, y = int(w*.65), int(h*.68)
        area = frame[y:, x:]
        if min(area.shape[:2]) < 2:
            return None
        small = cv2.resize(cv2.cvtColor(area, cv2.COLOR_BGR2GRAY), None,
                           fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
        return x, y, area, small

    def begin(self, frame):
        self._local.frame = frame
        self._local.roi = self._prepare(frame)

    def end(self):
        self._local.frame = None
        self._local.roi = None

    def _templates(self, templates):
        refs = tuple(templates.values())
        key = tuple(id(t) for t in refs)
        cache = getattr(self._local, 'cache', None)
        if cache is None:
            self._local.cache = cache = {}
        if key not in cache:
            if len(cache) >= 8:
                cache.clear()
            prepared = []
            for template in refs:
                for scale in self.scales:
                    tpl = template if scale == 1 else cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
                    coarse = cv2.resize(cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY), None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
                    prepared.append((tpl, coarse, min(coarse.shape[:2]) < 4 or float(coarse.std()) < 3))
            # Retain references so array IDs cannot be recycled while cached.
            cache[key] = refs, prepared
        return cache[key][1]

    def match(self, frame, templates, minimum):
        if not templates:
            return None
        roi = (self._local.roi if getattr(self._local, 'frame', None) is frame else self._prepare(frame))
        if roi is None:
            return None
        x, y, area, small = roi
        for tpl, coarse, flat in self._templates(templates):
            th, tw = tpl.shape[:2]
            if th > area.shape[0] or tw > area.shape[1] or coarse.shape[0] > small.shape[0] or coarse.shape[1] > small.shape[1]:
                continue
            if flat:
                _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(area, tpl, cv2.TM_CCOEFF_NORMED))
                if score >= minimum:
                    return x+pos[0]+tw//2, y+pos[1]+th//2, score, tw, th
                continue
            result = cv2.matchTemplate(small, coarse, cv2.TM_CCOEFF_NORMED)
            for _ in range(2):
                _, score, _, (cx, cy) = cv2.minMaxLoc(result)
                if score < .50:
                    break
                x0, y0 = max(0, cx*2-6), max(0, cy*2-6)
                local = area[y0:min(area.shape[0], cy*2+th+7), x0:min(area.shape[1], cx*2+tw+7)]
                if local.shape[0] >= th and local.shape[1] >= tw:
                    _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(local, tpl, cv2.TM_CCOEFF_NORMED))
                    if score >= minimum:
                        return x+x0+dx+tw//2, y+y0+dy+th//2, score, tw, th
                result[max(0,cy-6):cy+7,max(0,cx-6):cx+7] = -1.
        return None
