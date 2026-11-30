"""Bounded, read-only reward estimates using the retained OpenCV assets.
No gameplay input, new screenshot, model training, or confirmed-ledger writes.
"""
from collections import Counter, OrderedDict, deque
from hashlib import sha256
from pathlib import Path
from math import isfinite
from queue import Queue, Empty, Full
from threading import Condition, Event, Lock, Thread
import time
import cv2
import numpy as np
from .currency_v7 import load_bank, preprocess, raid_review
from .panel_v114 import match
from .result_grid_replay import grid
from .train_icon_v114 import icon, scores
from .reward_summary import LABELS

ROOT=Path(__file__).resolve().parent
# Gem identity is now explicitly confirmed from user-provided examples.
# Keep the gate conservative so blue EXP tiles are not reinterpreted as Gem.
CURRENCY_LABELS=frozenset(('gold','gem'))
CURRENCY_THRESHOLDS={'gold':(.75,.70),'gem':(.80,.95)}


def crop_digest(a):
    return sha256(str(a.shape).encode()+a.tobytes()).hexdigest()


def clear_crop(a):
    # Same conservative boundary/render suspicion checks as Grid quality guard.
    if not isinstance(a,np.ndarray) or a.ndim!=3 or a.shape[2]!=3 or min(a.shape[:2])<10:return False
    h,w=a.shape[:2];prep=preprocess(a,.46)
    if prep is None:return False
    _,m=prep;m=m.copy();m[round(.77*h):]=False;m[m.sum(1)>.65*w]=False
    n,components,stats,_=cv2.connectedComponentsWithStats(m.astype(np.uint8),8)
    for i in range(1,n):
        if stats[i,cv2.CC_STAT_AREA]==1:m[components==i]=False
    xs=np.flatnonzero(m.any(0))
    if not len(xs) or xs[0]<=2 or xs[-1]>=w-3:return False
    if len(xs)>1 and np.diff(xs).max()-1>.30*h:return False
    g=a.min(2).astype(np.float32)[round(.16*h):round(.77*h),2:-2]
    if not g.size:return False
    hi=float(np.percentile(g,95));g=np.clip((g-35)/max(50,hi-35),0,1)
    active=g>.3
    if not active.any():return False
    cols=np.flatnonzero(active.any(0));g=g[:,max(0,cols[0]-1):min(g.shape[1],cols[-1]+2)]
    return float(cv2.Laplacian(g,cv2.CV_32F).var())>.390150249004364 and float(np.mean(g>.3))<=.27247025072574615


def currency_gate(label, conf, corr):
    """Per-label acceptance thresholds.

    Gem is intentionally stricter than Gold so the blue EXP tile is not
    miscounted as Gem by the light-weight currency classifier.
    """
    if label not in CURRENCY_LABELS:
        return False
    need_conf, need_corr = CURRENCY_THRESHOLDS[label]
    return conf >= need_conf and corr >= need_corr


class RewardReader:
    def __init__(self, *, optimize_glyphs=True, family=None):
        with np.load(ROOT/'v114/icon_candidate.npz',allow_pickle=False) as d:self.gate=dict(d)
        with np.load(ROOT/'v114/panel_candidate.npz',allow_pickle=False) as d:self.panel=dict(d)
        self.bank=load_bank(ROOT/'results/currency_v7/glyph_bank.npz')
        from .glyph_distance import GlyphDistance
        self.glyph_distance=GlyphDistance(self.bank) if optimize_glyphs else None
        from .perks import read_perks, number
        self.read_perks=read_perks
        self.perk_number=lambda tile, bank:number(tile,bank,distance=self.glyph_distance)
        self.perk_cache=OrderedDict()
        self.cache=OrderedDict()
        self.serum=None
        if family == 'Female Raid':
            from .serum_quantity import SerumReader
            self.serum=SerumReader(self.bank,number_reader=self.perk_number)

    def classify(self,tile):
        s=scores(icon(tile),self.gate['refs']); logits=self.gate['coef']@s+self.gate['intercept']
        p=np.exp(logits-logits.max());p/=p.sum();k=p.argmax()
        return str(self.gate['classes'][k]),float(p[k]),float(max(s))

    def quantity(self,crop,label):
        key=label,crop_digest(crop)
        if key not in self.cache:
            value=None
            if clear_crop(crop):
                a,_=raid_review(crop,self.bank,label,distance=self.glyph_distance)
                if a is not None:
                    b,_=raid_review(cv2.convertScaleAbs(crop,alpha=.94),self.bank,label,distance=self.glyph_distance)
                    if a==b:value=a
            self.cache[key]=value
            if len(self.cache)>128:self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]

    def perk_quantity(self,tile):
        # Exact pixel match only; cache both accepted and rejected readings.
        # Reader owns a fixed glyph bank and cache. No changes to evidence rules.
        key=crop_digest(tile)
        if key not in self.perk_cache:
            self.perk_cache[key]=self.perk_number(tile,self.bank)
            if len(self.perk_cache)>128:self.perk_cache.popitem(last=False)
        self.perk_cache.move_to_end(key)
        return self.perk_cache[key]

    def read(self,frame):
        header=match(frame,self.panel['tpl'])
        if self.panel['slope']*header+self.panel['bias']<0:return None
        rows=grid(frame);found={};values={};occupied=set()
        for row in rows:
            if not row:continue
            for x,y,w,h in row:
                tile=frame[y:y+h,x:x+w]
                label,conf,corr=self.classify(tile)
                if not currency_gate(label,conf,corr):continue
                occupied.add((x//8,y//8))
                crop=frame[y+round(.67*h):y+h,x+2:x+w-2]
                value=self.quantity(crop,label)
                found.setdefault(label,[]).append((value,crop_digest(crop)))
        for label,items in found.items():
            if len(items)==1 and type(items[0][0]) is int:values[label]=items[0]
        # The existing perk reader provides labelled slots and quantities; keep
        # the whole slot-set identity so missed rows cannot silently agree.
        for label,slots in self.read_perks(frame,rows,self.bank,number_reader=self.perk_quantity).items():
            if slots and all(type(s[2]) is int and s[2]>0 for s in slots):
                fingerprint=sha256(repr(slots).encode()).hexdigest()
                values[label]=(sum(s[2] for s in slots),fingerprint)
                occupied.update((s[0],s[1]) for s in slots)
        if self.serum is not None:
            amount=self.serum.read(frame,rows,occupied)
            if amount is not None:values['female_serum']=amount
        return values


class Evidence:
    def __init__(self):
        self.tail=deque(maxlen=3); self.frame_hashes=deque(maxlen=3); self.values={}; self.last_t=-1
        self.terminal_estimate={}
        self.panel_frames=0; self.value_frames=0; self.rejected_panels=0

    def add(self,timestamp,values,frame_hash=None):
        if (type(timestamp) not in (float,int) or not isfinite(timestamp) or
                timestamp<=self.last_t):return
        self.panel_frames+=1
        self.value_frames+=bool(values)
        self.terminal_estimate={}
        if self.last_t>=0 and timestamp-self.last_t>=2:
            self.tail.clear();self.frame_hashes.clear()
        self.last_t=timestamp
        self.tail.append((timestamp,values.copy()))
        self.frame_hashes.append(frame_hash)
        for k,v in values.items(): self.values.setdefault(k,set()).add(v[0])

    def panel_lost(self,timestamp):
        if (type(timestamp) not in (float,int) or not isfinite(timestamp) or
                timestamp<=self.last_t):return
        self.rejected_panels+=1
        # Preserve a complete streak if the terminal panel disappears just
        # before sealing. Never bridge this gap with subsequent observations.
        if self.tail:self.terminal_estimate=self.estimates()
        self.tail.clear();self.frame_hashes.clear();self.last_t=timestamp

    def estimates(self):
        if not self.tail:return dict(self.terminal_estimate)
        if len(self.tail)!=3 or self.tail[-1][0]-self.tail[0][0]<.4:return {}
        result={}
        for label, candidates in self.values.items():
            if len(candidates)!=1:continue
            seq=[v.get(label) for _,v in self.tail]
            if any(v is None for v in seq) or len({v[0] for v in seq})!=1:continue
            # Require distinct crop evidence for currency, same slot layout for perks.
            if label in CURRENCY_LABELS and len({v[1] for v in seq})!=3:
                # Beta only: an independently acquired desktop image may have
                # an unchanged number region. Require three distinct complete
                # frame hashes from trusted capture sites, not a caller's ID
                # alone. This is still an estimate, not proof of new renders.
                if None in self.frame_hashes or len(set(self.frame_hashes))!=3:continue
            if label not in CURRENCY_LABELS and len({v[1] for v in seq})!=1:continue
            result[label]=seq[0][0]
        return result


class RewardObserver:
    """Bounded FIFO with separate frame and terminal-control reservations.

    A burst of frames must not crowd out a terminal handoff. Preserve acquisition
    order, never evict an accepted frame, and never wait for OCR on the caller.
    """
    FRAME_CAPACITY=5
    FINISH_CAPACITY=8
    SNAPSHOT_WAIT=12
    def __init__(self,log,reader_factory=RewardReader,on_finish=None):
        self.log=log;self.queue=Queue(maxsize=self.FRAME_CAPACITY+self.FINISH_CAPACITY);self.stop=Event();self.lock=Lock()
        self.completed={};self.last_submitted=0;self.failed=False
        self.on_finish=on_finish;self.changed=Condition(self.lock);self.drained=False
        self.submit_lock=Lock();self.requested=set()
        self.submit_counts=Counter();self.diagnostics=None
        self.pending_frames=0;self.pending_finishes=0
        self.latest_frame_mission=0
        self.thread=Thread(target=self._run,args=(reader_factory,),daemon=True,name='RewardAnalytics')
        self.thread.start()

    def submit(self,frame,mission,captured_at=None,*,trusted_capture=False):
        if self.stop.is_set() or self.failed or type(mission) is not int or mission<=0:return
        now=time.monotonic() if captured_at is None else captured_at
        if type(now) not in (int,float) or not isfinite(now):return
        with self.submit_lock:
            if self.stop.is_set() or self.failed or mission in self.requested:return
            if mission<self.latest_frame_mission:
                self.submit_counts['stale_mission']+=1;return
            if now-self.last_submitted<.20:
                self.submit_counts['throttled']+=1;return
            if self.pending_frames>=self.FRAME_CAPACITY:
                self.submit_counts['queue_rejected']+=1;return
            if (not isinstance(frame,np.ndarray) or frame.ndim!=3 or
                    frame.dtype!=np.uint8 or frame.shape[2]!=3 or not frame.size):
                self.submit_counts['invalid_frame']+=1;return
            frozen=frame.copy();frozen.setflags(write=False)
            try:self.queue.put_nowait(('frame',mission,now,(frozen, trusted_capture is True,time.monotonic())))
            except Full:
                self.submit_counts['queue_rejected']+=1;return
            self.pending_frames+=1
            self.submit_counts['peak_pending_frames']=max(self.submit_counts['peak_pending_frames'],self.pending_frames)
            self.submit_counts['submitted']+=1
            self.latest_frame_mission=mission
            self.last_submitted=now

    def request_finish(self,mission,*,terminal_frame=None):
        """Nonblocking terminal handoff, independent of Discord."""
        if type(mission) is not int or mission<=0:return False
        with self.submit_lock:
            if mission in self.requested:return True
            if self.stop.is_set() or self.failed:return False
            if self.pending_finishes>=self.FINISH_CAPACITY:
                self.submit_counts['finish_rejected']+=1;return False
            # Reserve the independently verified pre-Retry capture for this run.
            frozen=None
            if (isinstance(terminal_frame,np.ndarray) and terminal_frame.ndim==3 and
                    terminal_frame.dtype==np.uint8 and terminal_frame.shape[2]==3 and terminal_frame.size):
                frozen=terminal_frame.copy();frozen.setflags(write=False)
            try:self.queue.put_nowait(('finish',mission,None,frozen))
            except Full:
                self.submit_counts['finish_rejected']+=1;return False
            self.requested.add(mission)
            self.pending_finishes+=1
            self.submit_counts['peak_pending_finishes']=max(self.submit_counts['peak_pending_finishes'],self.pending_finishes)
            return True

    def snapshot(self,mission):
        """Read only; Discord worker may wait, never seals a result itself."""
        if type(mission) is not int or mission<=0:return {},{},0
        with self.changed:
            self.changed.wait_for(lambda:mission in self.completed or self.failed or self.drained,timeout=self.SNAPSHOT_WAIT)
            # A late or failed current read must not erase previously sealed totals.
            # The current run remains unknown until its own finish is processed.
            current=self.completed.get(mission,{})
            totals={};coverage=0
            for key,values in self.completed.items():
                if key<=mission:
                    if values:coverage+=1
                    for label,val in values.items():totals[label]=totals.get(label,0)+val
            return dict(current),totals,coverage

    def close(self):
        with self.submit_lock:
            self.stop.set() # no join blocking macro shutdown; worker owns no mutable gameplay state

    def _run(self,reader_factory):
        evidence={};sealed=set()
        counts=Counter();total_ms=0.;max_ms=0.;queue_ms=0.;max_queue_ms=0.
        try:
            reader=reader_factory()
            self.log('Reward Analytics reader ready')
            while not self.stop.is_set() or not self.queue.empty():
                try:kind,mission,t,frame=self.queue.get(timeout=.2)
                except Empty:continue
                with self.submit_lock:
                    if kind=='finish':self.pending_finishes-=1
                    else:self.pending_frames-=1
                if kind=='finish':
                    if mission not in sealed:
                        observed=evidence.pop(mission,Evidence());current=observed.estimates();sealed.add(mission)
                        consensus_labels=sorted(current)
                        fallback_labels=[]; conflict_labels=[]
                        if frame is not None:
                            # Beta fallback for Fast Mode: two image processing passes
                            # of the independently verified terminal capture, not two renders.
                            # Never accept an amount contradicted by any earlier read.
                            try:
                                started_terminal=time.perf_counter()
                                first=reader.read(frame) or {}
                                second=reader.read(cv2.convertScaleAbs(frame,alpha=.94)) or {}
                                for label in (set(first)|set(second)) & set(LABELS):
                                    a,b=first.get(label),second.get(label)
                                    prior=observed.values.get(label,set())
                                    amounts=prior|{v[0] for v in (a,b) if v is not None}
                                    if len(amounts)>1:
                                        current.pop(label,None)
                                        counts['terminal_conflicts']+=1
                                        conflict_labels.append(label)
                                        continue
                                    if (a is not None and b is not None and type(a[0]) is int and a[0]>0
                                            and a[0]==b[0] and (label in CURRENCY_LABELS or a[1]==b[1])):
                                        if label not in current:
                                            current[label]=a[0];counts['terminal_fallback_values']+=1
                                            fallback_labels.append(label)
                                    elif (label in CURRENCY_LABELS and label not in current and not prior and
                                            a is not None and b is None and type(a[0]) is int and a[0]>0):
                                        # Beta-only rescue: keep a single strong read from the verified
                                        # terminal capture when the dimmed reprocess abstains instead of
                                        # contradicting it. Never accept a dim-only read.
                                        current[label]=a[0];counts['terminal_single_pass_values']+=1
                                        fallback_labels.append(label)
                                counts['terminal_read_ms_total']+=round((time.perf_counter()-started_terminal)*1000,2)
                                counts['terminal_frames_reviewed']+=1
                            except Exception as exc:
                                counts['terminal_read_errors']+=1
                                self.log('Reward Analytics terminal read unavailable: '+type(exc).__name__)
                        if not current:counts['empty_finished']+=1
                        self.log(f'Reward Analytics run {mission}: panel={observed.panel_frames}, '
                                 f'with_values={observed.value_frames}, rejected_panels={observed.rejected_panels}, '
                                 f'last_streak={len(observed.tail)}, consensus={consensus_labels}, '
                                 f'terminal capture={frame is not None}, fallback={sorted(fallback_labels)}, '
                                 f'conflicts={sorted(conflict_labels)}, saved={sorted(current)}')
                        counts['finished']+=1
                        if current:counts['with_estimates']+=1
                        if self.on_finish is not None:
                            try:self.on_finish(mission,dict(current))
                            except Exception:
                                try:self.log('Reward Analytics journal write failed; gameplay unchanged')
                                except Exception:pass
                        with self.changed:
                            self.completed[mission]=current
                            self.changed.notify_all()
                    continue
                if mission in sealed:continue
                # Do not let obsolete incomplete missions accumulate indefinitely.
                for old in list(evidence):
                    if old<mission-2:evidence.pop(old,None)
                frame,trusted_capture,enqueued_at=frame
                delay=max(0.,(time.monotonic()-enqueued_at)*1000)
                queue_ms+=delay;max_queue_ms=max(max_queue_ms,delay)
                started=time.perf_counter()
                values=reader.read(frame)
                elapsed=(time.perf_counter()-started)*1000
                total_ms+=elapsed;max_ms=max(max_ms,elapsed)
                counts['processed']+=1
                if values is not None:
                    counts['panel_accepted']+=1
                    if values:counts['frames_with_values']+=1
                    signature=crop_digest(frame) if trusted_capture and values else None
                    evidence.setdefault(mission,Evidence()).add(t,values,signature)
                else:
                    # A rejected panel cannot bridge a consensus streak.
                    evidence.setdefault(mission,Evidence()).panel_lost(t)
        except Exception as exc:
            with self.changed:
                self.failed=True
                self.changed.notify_all()
            try:self.log('Reward Analytics unavailable: '+type(exc).__name__+'; gameplay unchanged')
            except Exception:pass
        finally:
            # One bounded, aggregate diagnostic at worker exit, never per frame.
            # No pixels, paths, session identifiers or credentials are recorded.
            with self.submit_lock:
                self.stop.set()
                submitted=dict(self.submit_counts)
            processed=counts['processed']
            self.diagnostics={**submitted, **dict(counts),
                              'mean_read_ms':round(total_ms/processed,2) if processed else None,
                              'max_read_ms':round(max_ms,2) if processed else None,
                              'mean_queue_ms':round(queue_ms/processed,2) if processed else None,
                              'max_queue_ms':round(max_queue_ms,2) if processed else None,
                              'failed':self.failed}
            try:self.log('Reward Analytics diagnostics: '+str(self.diagnostics))
            except Exception:pass
            with self.changed:
                self.drained=True
                self.changed.notify_all()


def preview_field(snapshot, family=None):
    current,totals,coverage=snapshot or ({},{},0)
    lines=['Reward          This run      Session']
    for key,name in LABELS.items():
        if key=='female_serum' and family not in (None,'Female Raid'):continue
        v=f'~{current[key]:,}' if key in current else '?'
        total=f'~{totals[key]:,}' if key in totals else '?'
        lines.append(f'{name:<15} {v:>8} {total:>12}')
    return {'name':'REWARD ESTIMATES (BETA)','inline':False,'value':'```\n'+'\n'.join(lines)+'\n```\n~ = unverified estimate; ? = unknown. Session sums estimates only. '+f'Runs with estimates: {coverage}.'}
