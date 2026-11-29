"""Mission-only diagnostic adapter; never returns an action or result to macro."""
import math
import time
import uuid
from .shadow_bridge import ShadowBridge

class Pilot:
    def __init__(self, bridge=None, *, heading_mode=False, telemetry=None, paired_audit=False, collect_crops=False):
        self.audit = None
        if paired_audit:
            from .audit import Audit
            from .crop_store import CropStore
            store = CropStore(telemetry.directory / "review_crops") if collect_crops and telemetry is not None else None
            self.audit = Audit(telemetry, crop_store=store)
        self.heading_mode = heading_mode
        self.telemetry = telemetry
        self.local = {}
        if bridge is None and heading_mode:
            from .heading_locator import HeadingModels
            bridge = ShadowBridge(enabled=True, threads=1, model_factory=lambda: HeadingModels(threads=1, telemetry=telemetry), telemetry=telemetry)
        self.bridge = bridge or ShadowBridge(enabled=True, threads=1)
        self.session = None
        self.frame = 0
        self.candidates = {}
        self.before = {}
        self.observations = {}
        self.unavailable = False

    def _record(self, reason, **fields):
        self.local[reason]=self.local.get(reason,0)+1
        if self.telemetry is not None:
            self.telemetry.record(reason,session=self.session,frame=self.frame,**fields)

    def begin(self):
        if self.unavailable:
            return False
        self.session = uuid.uuid4().hex
        self.frame = 0
        self.local.clear()
        self.candidates.clear()
        self.observations.clear()
        self.before, _ = self.bridge.snapshot()
        if self.audit is not None: self.audit.begin_scan(self.session)
        self.bridge.start(self.session)
        self.bridge.set_context('mission_results')
        self._record('scan_started')
        return True

    def _collect(self):
        _, events = self.bridge.snapshot()
        for e in events:
            if e.session == self.session:
                self.observations[e.frame] = (e.frame,self.candidates.get(e.frame),e.label,e.confidence,e.temporal_label,e.reason)
        while len(self.observations)>16:
            self.observations.pop(next(iter(self.observations)))

    def observe(self, screen, captured_at, candidates, threshold):
        if self.session is None:
            return
        self._collect()
        self.frame += 1
        self._record("frame_seen")
        # candidates: current fresh frame only; legacy coordinates are BGR pixels.
        rows = sorted(((float(m[2]), k, m) for k,m in candidates
                       if k in ('completed','failed') and math.isfinite(m[2])), reverse=True)
        if not rows:
            self._record('no_cv_candidate')
            self.bridge.set_context('unknown'); return
        score, kind, (cx,cy,_,w,h) = rows[0]
        # Confident legacy results always bypass the research worker.
        if self.heading_mode:
            from .heading_locator import heading_panel
            if not math.isfinite(threshold):
                self._record('invalid_threshold'); self.bridge.set_context('unknown'); return
            if score >= threshold:
                self._record('cv_certain',cv_label=kind,cv_score=score,threshold=threshold)
                self.bridge.set_context('unknown'); return
            panel = heading_panel(screen)
            if panel is None:
                self._record('invalid_panel'); self.bridge.set_context('unknown'); return
            self.bridge.set_context('mission_results')
            if self.bridge.submit(self.session,'mission_results','terminal',self.frame,captured_at,panel,cv_uncertain=True):
                self._record('routed',cv_label=kind,cv_score=score,threshold=threshold)
                self.candidates[self.frame]=(kind,round(score,5))
                if len(self.candidates)>256:
                    self.candidates.pop(next(iter(self.candidates)))
            else:self._record("submit_rejected",cv_label=kind,cv_score=score)
            return
        # Original near-miss prototype retained for regression comparison only.
        if not math.isfinite(threshold) or score >= threshold or score < threshold-.12 or (len(rows)>1 and score-rows[1][0]<.03):
            self.bridge.set_context('unknown'); return
        x,y = int(cx)-int(w)//2, int(cy)-int(h)//2
        w,h = int(w),int(h)
        if min(w,h)<8 or x<0 or y<0 or x+w>screen.shape[1] or y+h>screen.shape[0]:
            self.bridge.set_context('unknown'); return
        self.bridge.set_context('mission_results')
        if self.bridge.submit(self.session,'mission_results','terminal',self.frame,captured_at,
                              screen[y:y+h,x:x+w,::-1],cv_uncertain=True):
            self.candidates[self.frame]=(kind,round(score,5))
            if len(self.candidates)>256:
                self.candidates.pop(next(iter(self.candidates)))

    def audit_frame(self, screen, ts, terminal, threshold, loot, loot_threshold):
        if self.audit is not None and self.session is not None:
            self.audit.observe(screen, ts, self.frame, terminal, threshold, loot, loot_threshold)
    def audit_retry(self, screen, ts, match, threshold):
        if self.audit is not None:
            self.audit.retry(screen, ts, match, threshold)
    def pause(self):
        if self.audit is not None: self.audit.reset()
        self.bridge.pause()
    def resume(self):
        self.bridge.resume()
        # Audit remains disabled until the next result scan.
    def stop(self):
        if self.audit is not None: self.audit.reset()
        self.bridge.stop(); self.session=None
    def finish(self):
        stats, events=self.bridge.snapshot()
        summary={k:v-self.before.get(k,0) for k,v in stats.items() if v!=self.before.get(k,0)}
        self._collect()
        observations=list(self.observations.values())
        summary.update(self.local)
        self._record("scan_finished",summary=summary)
        self.bridge.stop(); self.session=None
        return summary,observations
    def close(self):
        self.stop()
        self.unavailable=True
        audit_closed = self.audit is None or self.audit.close()
        return self.bridge.close(timeout=0) and audit_closed
