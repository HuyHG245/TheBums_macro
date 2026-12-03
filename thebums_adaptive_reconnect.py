"""Additive, observation-only resynchronization for the verified legacy route.

No mouse/keyboard access, no new image thresholds, no HUD callback before START.
The legacy step executor remains the sole owner of navigation input.
"""
from dataclasses import dataclass
import copy
import time


class Redirect(RuntimeError):
    def __init__(self, index, label):
        super().__init__(label)
        self.index, self.label = index, label


class Limit(RuntimeError):
    pass


@dataclass(frozen=True)
class Observation:
    index: int
    label: str
    hit: object
    rewind_evidence: bool = True


class StateScanner:
    """Scan only route-specific, existing OpenCV markers; never infer from color.

    Marker groups can coexist (map menu + selected map, VIP + CODES). Prefer
    the specific child within a group, but abstain when groups conflict.
    """
    def __init__(self, matcher, route, mode, destination, entry=None):
        self.matcher, self.route = copy.copy(matcher), tuple(route)
        if hasattr(self.matcher, "advisor"):self.matcher.advisor=None
        self.mode, self.destination, self.entry = mode, destination, entry
        self.indices = {label:i for i,(label,_,_) in enumerate(route)}

    def scan(self, frame):
        cache = {}
        def find(name):
            if name not in cache:
                hit = (self.matcher.slot_a_select(frame) if name == 'slot_select'
                       else self.matcher.find(frame, name))
                # Recovery never grants a new route based on an AI-only hit.
                cache[name] = hit if hit and getattr(hit,'source','opencv').startswith('opencv') else None
            return cache[name]
        candidates = []
        def add(label, hit, rewind_evidence=True):
            if hit is not None and label in self.indices:
                candidates.append(Observation(self.indices[label], label, hit, rewind_evidence))
        slot = find('slot_select')
        if slot:
            add('Select Slot A', slot)
        # A room overlay may leave the previous controls visible. Never use
        # that background as a navigation target; START has a separate receipt.
        start = find('start' if self.destination=='mission' else 'raid_start')
        if start:
            return None if slot else Observation(len(self.route), 'Room START', start)
        if self.mode == 'public':
            add('Open Public Servers', find('play_small'))
        else:
            generate = find('generate')
            if generate:
                if self.mode == 'ps_code':
                    field = find('ps_input')
                    if field: add('Enter PS Code', field)
                    else: add('Generate Private Server', generate)
                else: add('Generate Gamepass Server', generate)
            else:
                add('Ensure VIP Servers', find('codes'))
        add('Join Lobby', find('lobby'))
        # Menus: a selected destination and CREATE are stronger than just
        # the category label, which remains visible behind the selection.
        if self.destination == 'mission':
            create = find('create') if find('outskirts_selected') else None
            if create: add('Create Mission', create)
            elif find('outskirts'): add('Select Outskirts', find('outskirts'))
            elif find('missions'): add('Select Missions', find('missions'))
            else: add('Open Missions Menu', find('play_large'))
        else:
            create = find('raid_create_'+self.destination)
            if create: add('Create Raid', create)
            elif self.destination == 'female' and find('female_raid'):
                add('Select Female Titan', find('female_raid'), bool(find('attack_selected')))
            elif find('raids'): add('Select Raids', find('raids'))
            else: add('Open Raid Menu', find('play_large'))
        if len(candidates)==1: return candidates[0]
        if not candidates and self.entry:
            hit=self.entry(frame)
            if hit: return Observation(-1,'Roblox Home / Game Page',hit)
        return None


class Controller:
    """Bounded redirects; require two distinct fresh observations of a state.

    Receipts are session-local, discarded on rewind/disconnect. Never skip a
    private-server setup, lobby handoff, room creation or modifier gate merely
    because a later-looking button appears. Existing route owns all clicks.
    """
    def __init__(self, scanner, *, clock=time.monotonic, interval=1.5,
                 grace=1.5, max_redirects=12, max_seconds=900.):
        self.scanner, self.clock= scanner,clock
        self.interval,self.grace=interval,grace
        self.max_redirects=max_redirects
        self.deadline=clock()+max_seconds
        self.index=0;self.issued=set();self.confirmed=set()
        self.redirects=0;self.wait_key=None;self.wait_since=0.;self.last_scan=-float('inf');self.previous=None
        self.last_redirect=None;self.start_issued=False
        self.step_retries={}

    def check(self):
        if self.clock()>=self.deadline:raise Limit('Adaptive reconnect navigation deadline exceeded')

    def begin(self,index):
        self.index=index;self.wait_key=None;self.previous=None;self.last_scan=-float('inf')

    def action(self,index):self.issued.add(index)
    def complete(self,index):self.confirmed.add(index)

    def _allowed(self,obs):
        target=obs.index
        if target<self.index:
            # A visible list card does not prove selection was lost. Once the
            # Female detail was confirmed, rewind only on positive evidence
            # of a different selection, not a transient CREATE mismatch.
            if obs.label=='Select Female Titan' and target in self.confirmed and not obs.rewind_evidence:
                return False
            return True
        if target==self.index:return False
        for i,(label,_,_) in enumerate(self.scanner.route[:target]):
            if label=='Enter PS Code' and i not in self.confirmed:return False
            if label in ('Select Slot A','Open Public Servers','Generate Private Server','Generate Gamepass Server','Join Lobby','Create Mission','Create Raid') and i not in self.issued:return False
        # An already-open room is not proof that our selected destination
        # was used. Require a dispatched CREATE from the verified route.
        if target==len(self.scanner.route):
            return target-1 in self.issued
        return True

    def miss(self,frame,name):
        self.check()
        if self.start_issued:return
        now=self.clock(); key=(self.index,name)
        if key!=self.wait_key:
            self.wait_key=key;self.wait_since=now;self.previous=None
        if now-self.wait_since<self.grace or now-self.last_scan<self.interval:return
        self.last_scan=now
        obs=self.scanner.scan(frame)
        if not obs or not self._allowed(obs):self.previous=None;return
        prev=self.previous;self.previous=(obs,now)
        if prev is None:return
        old,at=prev
        if (now-at>max(5.,self.interval*3) or old.index!=obs.index or
                abs(old.hit.x-obs.hit.x)>12 or abs(old.hit.y-obs.hit.y)>12):return
        self.redirects+=1
        if self.redirects>self.max_redirects:raise Limit('Adaptive reconnect redirect budget exhausted')
        self.last_redirect=obs
        raise Redirect(obs.index,obs.label)

    def recover(self, first, second):
        """Reclassify after an exhausted legacy step before discarding the route.

        Require two consistent fresh frames. A forward jump still requires all
        existing receipts; a same-step recovery gets one extra bounded retry.
        Never reissue a START after it was dispatched.
        """
        self.check()
        if self.start_issued:return None
        a,b=self.scanner.scan(first),self.scanner.scan(second)
        if (not a or not b or a.index!=b.index or
                abs(a.hit.x-b.hit.x)>12 or abs(a.hit.y-b.hit.y)>12):return None
        if b.index==self.index:
            if self.step_retries.get(b.index,0)>=1:return None
            self.step_retries[b.index]=self.step_retries.get(b.index,0)+1
        elif not self._allowed(b):return None
        self.redirects+=1
        if self.redirects>self.max_redirects:raise Limit('Adaptive reconnect redirect budget exhausted')
        self.last_redirect=b
        return b

    def seen_expected(self):
        self.wait_key=None;self.previous=None

    def redirect(self,index):
        # Re-entering an earlier step invalidates all later action receipts.
        if index<self.index:
            self.issued={i for i in self.issued if i<index}
            self.confirmed={i for i in self.confirmed if i<index}
        self.begin(index)


@dataclass(frozen=True)
class EntryObservation:
    kind: str
    hit: object


class EntryScanner:
    """Read-only screen classifier before the navigation route.

    A recognized disconnect (even one with no classified buttons) wins over
    anything behind it. The original OpenCV detectors always run first.
    """
    def __init__(self, matcher, legacy, universal):
        self.matcher,self.legacy,self.universal=matcher,legacy,universal

    def scan(self, frame):
        leave=self.legacy.find_leave_disconnect(frame)
        if leave:return EntryObservation('leave',leave)
        hit=self.matcher.find(frame,'reconnect')
        if hit:return EntryObservation('reconnect',hit)
        dialog=self.universal.detect(frame)
        if dialog:return EntryObservation('disconnect',dialog.title)
        for name, detector in (
            ('slot',self.matcher.slot_a_select),
            ('game_page',self.legacy.find_roblox_game_play),
            ('home_game',self.legacy.find_roblox_home_game),
            ('home_shell',self.legacy.find_roblox_home_shell)):
            hit=detector(frame)
            if hit:return EntryObservation(name,hit)
        return None


def wait_for_entry(scanner, capture, check, progress=lambda *_:None, *, clock=time,
                   timeout=25., interval=.45):
    """Two fresh matching observations, or fail closed. No input here."""
    deadline=clock.monotonic()+timeout;prev=None;last_kind=None
    while clock.monotonic()<deadline:
        check();frame=capture();obs=scanner.scan(frame)
        kind=obs.kind if obs else 'unknown'
        if kind!=last_kind:progress(kind);last_kind=kind
        if (obs and prev and obs.kind==prev.kind and
                abs(obs.hit.x-prev.hit.x)<=16 and abs(obs.hit.y-prev.hit.y)<=16):
            return obs,frame
        prev=obs
        clock.sleep(interval)
    raise Limit('No verified reconnect entry screen; waiting for game or disconnect dialog')
