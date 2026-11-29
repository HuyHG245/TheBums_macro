"""Bounded local telemetry. No image storage, network, or input actions."""
import atexit
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import threading
import uuid

class Telemetry:
    def __init__(self, directory, *, capacity=512, max_bytes=2*1024*1024, backups=4):
        self.directory=Path(directory)
        self.path=self.directory/'shadow.jsonl'
        self.max_bytes=max_bytes; self.backups=backups
        self.run=uuid.uuid4().hex
        self.q=queue.Queue(maxsize=capacity)
        self.lock=threading.Lock(); self.counts=Counter(); self.thread=None
        self.closed=False
        self.job=threading.local()

    def record(self, kind, **fields):
        # Only caller-supplied diagnostic scalars; no frame arrays or paths to user assets.
        fields={**getattr(self.job,"fields",{}),**fields}
        with self.lock:
            if self.closed:return
            self.counts[kind]+=1
            task=fields.get('task')
            if task in ('terminal','retry','loot') and kind.startswith('audit_'):
                self.counts['audit_'+task+'_'+kind[6:]]+=1
                if kind=='audit_result' and fields.get('reason')=='inferred':self.counts['audit_'+task+'_inferred']+=1
            if kind=='audit_crop':self.counts['audit_crop_'+str(fields.get('reason','unknown'))]+=1
            if kind=='audit_result':
                reason=fields.get('reason')
                if reason=='inferred':self.counts['audit_inferred']+=1
                elif reason=='error':self.counts['audit_errors']+=1
                elif reason=='locator_abstain':self.counts['audit_locator_abstain']+=1
            try:
                self.q.put_nowait(dict(timestamp=datetime.now(timezone.utc).isoformat(),run=self.run,event=kind,**fields))
            except queue.Full:
                self.counts['log_dropped']+=1
                return
            if self.thread is None:
                self.thread=threading.Thread(target=self._write,daemon=True,name='shadow-log')
                try:self.thread.start()
                except Exception:
                    self.thread=None
                    self.counts['log_errors']+=1

    def snapshot(self):
        with self.lock:return dict(self.counts)

    def _rotate(self, size):
        if not self.path.exists() or self.path.stat().st_size+size<=self.max_bytes:return
        if self.backups<=0:
            self.path.unlink(missing_ok=True);return
        self.path.with_name(self.path.name+f'.{self.backups}').unlink(missing_ok=True)
        for i in range(self.backups-1,0,-1):
            source=self.path.with_name(self.path.name+f'.{i}')
            if source.exists():source.replace(self.path.with_name(self.path.name+f'.{i+1}'))
        self.path.replace(self.path.with_name(self.path.name+'.1'))

    def _write(self):
        while True:
            try:item=self.q.get(timeout=.1)
            except queue.Empty:
                with self.lock:
                    if self.closed:return
                continue
            try:
                raw=(json.dumps(item,ensure_ascii=True,allow_nan=False,separators=(',',':'))+'\n').encode('utf-8')
                if len(raw)>self.max_bytes:raise ValueError('oversize record')
                self.directory.mkdir(parents=True,exist_ok=True)
                self._rotate(len(raw))
                with self.path.open('ab') as f:f.write(raw)
                with self.lock:self.counts['log_written']+=1
            except Exception:
                with self.lock:self.counts['log_errors']+=1
            finally:self.q.task_done()

    def close(self, timeout=1.):
        with self.lock:self.closed=True;thread=self.thread
        if thread:thread.join(timeout)
        return thread is None or not thread.is_alive()

_monitor=None
_monitor_lock=threading.Lock()

def get_monitor(directory=None):
    global _monitor
    with _monitor_lock:
        if _monitor is None and directory is not None:
            _monitor=Telemetry(directory)
            atexit.register(_monitor.close)
        return _monitor
