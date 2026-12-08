"""Lossless TinyTask EVENTMSG import, validated metadata and deterministic playback.
No Windows APIs or UI dependencies here: tests can inject a clock and input sink.
Only explicitly understood messages are supported; recorded HWNDs are never reused.
"""
from dataclasses import dataclass
from pathlib import Path
import base64
import hashlib
import struct
import time
import math
import json
import zipfile
import io

RECORD = struct.Struct('<5I')
MAX_BYTES = 2 * 1024 * 1024
MAX_MS = 3600000
KEY_MSG = {0x100,0x101,0x104,0x105}
MOUSE_MSG = set(range(0x200,0x20a))
BUTTONS = {0x201:('left',True),0x202:('left',False),0x204:('right',True),0x205:('right',False),0x207:('middle',True),0x208:('middle',False),0x203:('left',True),0x206:('right',True),0x209:('middle',True)}
# Documented ordinary keyboard VKs, including navigation, numpad and OEM punctuation.
# No speculative wheel/relative mouse, Unicode packet or vendor-specific encoding.
VKS = (set(range(0x30,0x3a)) | set(range(0x41,0x5b)) | set(range(0x60,0x70)) |
       set(range(0x70,0x88)) | set(range(0x21,0x29)) | set(range(0xa0,0xa6)) |
       set(range(0xba,0xc1)) | set(range(0xdb,0xe0)) |
       {8,9,12,13,16,17,18,19,20,27,32,44,45,46,0x90,0x91,0xe2})
EXTENDED_VKS = {0x21,0x22,0x23,0x24,0x25,0x26,0x27,0x28,0x2d,0x2e,0x6f,0xa3,0xa5,0x90,0x2c}


def key_flags(vk, down):
    return (1 if vk in EXTENDED_VKS else 0) | (0 if down else 2)

class RecordingError(ValueError): pass

class RecordingFocusLost(RuntimeError): pass


class HeatwaveWatch:
    """Recording-only, positive visual ACK -> lock -> fresh Ready dwell."""
    def __init__(self, lock=40., grace=2.):
        self.lock=float(lock); self.grace=float(grace)
        self.unlock=0.; self.ready_since=None; self.frames=0
        self.last=None; self.last_cast=None; self.form=False; self.sequence=[]
        self.pending=None; self.dark_frames=0; self.ack_count=0
        self.initial_dark=0

    def note_skill(self, slot, now):
        self.sequence.append((slot, now))
        if slot == '4' and now>=self.unlock and self.pending is None:
            self.last_cast=now; self.pending=now
            self.dark_frames=0; self.ready_since=None; self.frames=0

    def observe(self, now, hud, heat):
        if self.last is not None and now<=self.last:return False
        if self.last_cast is not None and now<=self.last_cast:return False
        gap=self.last is not None and now-self.last>2.0
        self.last=now; self.form=bool(hud)
        if self.pending is not None:
            if hud and heat is False and not gap:
                self.dark_frames+=1
                if self.dark_frames>=2:
                    self.unlock=now+self.lock;self.pending=None;self.ack_count+=1
            else:self.dark_frames=0
            # A failed recorded cast does not lock Heatwave for 40s. Wait for
            # fresh Ready rather than treating an input attempt as activation.
            if self.pending is not None and now-self.pending>=max(2.,self.grace):
                if hud and heat is True:self.pending=None
            if self.pending is not None:
                self.ready_since=None;self.frames=0;return False
        # If playback first sees an already-cooling Colossal icon, protect
        # against the intermediate Ready phase even without a recorded cast ACK.
        if self.ack_count==0 and self.last_cast is None and self.unlock==0.:
            self.initial_dark=self.initial_dark+1 if hud and heat is False and not gap else 0
            if self.initial_dark>=2:self.unlock=now+self.lock
        if not hud or heat is not True or gap or now<self.unlock:
            self.ready_since=None; self.frames=0
            return False
        if self.ready_since is None:self.ready_since=now
        self.frames+=1
        return self.frames>=2 and now-self.ready_since>=self.grace

    def ready(self, now):
        return (self.pending is None and self.form and self.last is not None and 0<=now-self.last<=1.5
                and self.ready_since is not None and self.frames>=2
                and self.last-self.ready_since>=self.grace and now>=self.unlock)

    def reset_evidence(self):
        self.form=False;self.last=None;self.ready_since=None;self.frames=0;self.dark_frames=0;self.initial_dark=0


@dataclass(frozen=True)
class Event:
    message:int
    low:int
    high:int
    timestamp:int
    hwnd:int
    elapsed_ms:int
    def bytes(self):return RECORD.pack(self.message,self.low,self.high,self.timestamp,self.hwnd)
    def key(self):return self.low & 0xff, self.high
    def xy(self):return self.low,self.high

@dataclass(frozen=True)
class Recording:
    events:tuple
    sha256:str
    @property
    def duration_ms(self):return self.events[-1].elapsed_ms
    def raw(self):return b''.join(e.bytes() for e in self.events)
    def encoded(self):return self.sha256+':'+base64.b64encode(self.raw()).decode('ascii')


def parse(raw):
    if not isinstance(raw,bytes) or not 0<len(raw)<=MAX_BYTES or len(raw)%RECORD.size:
        raise RecordingError('Expected nonempty 20-byte TinyTask records (max 2 MiB)')
    events=[]; total=0; last=None
    held_keys=set(); held_buttons=set()
    for i,(m,l,h,t,hwnd) in enumerate(RECORD.iter_unpack(raw),1):
        if last is not None:total+=(t-last)&0xffffffff
        last=t
        if total>MAX_MS:raise RecordingError(f'Event {i}: invalid timestamp / duration > 1 hour')
        if m in KEY_MSG:
            vk=l&255; scan=l>>8
            if vk not in VKS or h>255 or scan not in (0,h):raise RecordingError(f'Event {i}: unsupported key encoding {l:#x}/{h:#x}')
            # The original can contain repeat key-downs; retain them. Orphan releases
            # are not silently discarded, but rejected so replay never releases foreign input.
            key=(vk,h)
            if m in (0x100,0x104):held_keys.add(key)
            elif key not in held_keys:raise RecordingError(f'Event {i}: release without recorded key-down')
            else:held_keys.remove(key)
        elif m in MOUSE_MSG:
            if l>32767 or h>32767:raise RecordingError(f'Event {i}: unsupported signed/large coordinates')
            if m in BUTTONS:
                button,down=BUTTONS[m]
                if down:
                    if button in held_buttons:raise RecordingError(f'Event {i}: repeated button-down')
                    held_buttons.add(button)
                elif button not in held_buttons:raise RecordingError(f'Event {i}: orphan button release')
                else:held_buttons.remove(button)
        else:raise RecordingError(f'Event {i}: unsupported message {m:#x}; no events were discarded')
        events.append(Event(m,l,h,t,hwnd,total))
    if held_keys or held_buttons:raise RecordingError('Recording ends with held input; cannot claim exact self-contained playback')
    return Recording(tuple(events),hashlib.sha256(raw).hexdigest())


def decode(value):
    try:
        digest,data=value.split(':',1)
        if len(data)>((MAX_BYTES+2)//3)*4:raise RecordingError('Recording too large')
        raw=base64.b64decode(data,validate=True)
    except (ValueError,TypeError) as exc:raise RecordingError('Invalid embedded recording') from exc
    rec=parse(raw)
    if digest!=rec.sha256:raise RecordingError('Recording SHA-256 mismatch')
    return rec


def resolution(value):
    try:w,h=map(int,value.lower().split('x'))
    except (ValueError,AttributeError) as exc:raise RecordingError('Resolution must be WIDTHxHEIGHT') from exc
    if not (640<=w<=7680 and 480<=h<=4320):raise RecordingError('Unsupported recording resolution')
    return w,h


def metadata(meta,program):
    if 'recording' not in meta:return None
    if program:raise RecordingError('Original recording cannot also contain executable script commands')
    rec=decode(meta['recording']); size=resolution(meta.get('recording_resolution',''))
    if any(e.low>=size[0] or e.high>=size[1] for e in rec.events if e.message in MOUSE_MSG):
        raise RecordingError('Recorded mouse position outside source resolution')
    start=meta.get('recording_start','result'); mode=meta.get('recording_mode','original')
    if start not in ('result','cutscene','hud','manual'):raise RecordingError('Unknown recording start point')
    if mode not in ('original','hybrid','image'):raise RecordingError('Unknown recording playback mode')
    if meta.get('recording_chest','off') not in ('off','finish','free'):raise RecordingError('Unknown recording chest policy')
    if meta.get('recording_reconnect','off') not in ('on','off'):raise RecordingError('Unknown recording reconnect policy')
    kind=meta.get('type','mission'); profile=meta.get('native_profile','legacy')
    if kind not in ('raid','mission') or profile not in ('legacy','female','attack','mission'):
        raise RecordingError('Invalid recording type or native profile')
    if profile!='legacy' and (kind=='raid')!=(profile in ('female','attack')):
        raise RecordingError('Recording profile must agree with macro type')
    if start=='manual':
        if mode!='original' or meta.get('recording_reconnect','off')!='off' or meta.get('recording_chest','off')!='off':
            raise RecordingError('Manual playback requires Original mode, Chest and Reconnect off')
    elif profile=='legacy':
        raise RecordingError('Choose a native profile or Manual start for arbitrary recordings')
    if mode=='image':
        if kind!='raid' or profile!='attack' or start!='result':raise RecordingError('Image-driven actions require Attack Raid and Result start')
        compile_attack_actions(rec)
    rescue=meta.get('recording_rescue','off')
    if rescue not in ('off','attack_shift'):
        raise RecordingError('Unknown recording combat fallback')
    if rescue=='attack_shift' and (kind!='raid' or profile!='attack' or start=='manual'):
        raise RecordingError('Combat fallback requires Attack Raid and a visual start trigger')
    if kind=='mission' and (start=='cutscene' or meta.get('recording_chest','off')!='off'):
        raise RecordingError('Mission recordings use Result/HUD/Manual start without Raid chest handling')
    scale=meta.get('recording_scale','exact')
    if scale not in ('exact','desktop','client'):raise RecordingError('Unknown recording scaling mode')
    if scale=='client':client_rect(meta.get('recording_client',''),size)
    if meta.get('recording_timeout_rejoin','off') not in ('on','off'):raise RecordingError('Invalid timeout recovery option')
    if meta.get('recording_timeout_rejoin')=='on' and (start=='manual' or meta.get('recording_reconnect')!='on' or rescue!='attack_shift'):raise RecordingError('Timeout rejoin requires automatic reconnect and visual start')
    allow_shift=meta.get('recording_allow_shift','off')
    if allow_shift not in ('on','off') or (allow_shift=='on' and rescue!='attack_shift'):raise RecordingError('Missed Shift recovery requires Attack combat fallback')
    try:checkpoint=float(meta.get('recording_recovery_after','0'))
    except (TypeError,ValueError) as exc:raise RecordingError('Expected raid finish must be seconds') from exc
    if not math.isfinite(checkpoint) or not 0<=checkpoint<=3600:raise RecordingError('Expected raid finish must be 0–3600 seconds')
    if checkpoint and (rescue!='attack_shift' or mode not in ('hybrid','image')):raise RecordingError('Progress checkpoint requires Smart handoff and Attack fallback')
    monitor=meta.get('recording_heatwatch','off')
    if monitor not in ('on','off') or (monitor=='on' and (mode not in ('hybrid','image') or profile!='attack' or kind!='raid' or start=='manual')):
        raise RecordingError('Heatwave watchdog requires Attack Raid and Smart handoff')
    try: lock=float(meta.get('recording_heatlock','40')); grace=float(meta.get('recording_heatgrace','2'))
    except (ValueError,TypeError):raise RecordingError('Heatwave lock/grace must be seconds')
    if not math.isfinite(lock) or not 1<=lock<=180 or not math.isfinite(grace) or not .5<=grace<=15:
        raise RecordingError('Heatwave lock: 1–180s; Ready grace: 0.5–15s')
    return rec,size,start,mode


def playback(rec,emit,check,release,*,clock=time.monotonic,sleep=time.sleep,max_late=.100):
    """Check may return False for deliberate Hybrid handoff. No implicit event skips.
    Timing uses absolute elapsed time; missed deadline aborts rather than catch-up burst.
    Cleanup always runs, including failure/Stop/Disconnect. Emit owns input safety.
    """
    if not math.isfinite(max_late) or max_late<0:raise RecordingError('Invalid playback timing budget')
    started=clock(); sent=0; worst=0.
    try:
        for e in rec.events:
            deadline=started+e.elapsed_ms/1000.
            while True:
                decision=check()
                if decision is False:return sent,worst,True
                # Explicit, measured recovery pause, never a silent catch-up burst.
                if type(decision) is float and decision>0:
                    started+=decision;deadline+=decision
                remaining=deadline-clock()
                if remaining<=0:break
                sleep(min(.01,remaining))
            late=max(0.,clock()-deadline)
            if late>max_late:raise RecordingError(f'Event {sent+1}: timing late by {late*1000:.1f} ms; playback aborted')
            emit(e); sent+=1; worst=max(worst,late)
            completed_late=max(0.,clock()-deadline)
            if completed_late>max_late:
                raise RecordingError(f'Event {sent}: dispatch completed {completed_late*1000:.1f} ms late; playback aborted')
        return sent,worst,False
    finally:release()


def convert(rec,source,target):
    """Explicit derivative. Only absolute mouse coordinates scale, not time or keys."""
    for size in (source,target):
        if len(size)!=2 or any(type(v) is not int for v in size):raise RecordingError('Invalid dimensions')
        resolution(f'{size[0]}x{size[1]}')
    out=[]
    for e in rec.events:
        l,h=e.low,e.high
        if e.message in MOUSE_MSG:
            if l>=source[0] or h>=source[1]:raise RecordingError('Mouse coordinate outside source')
            l=min(target[0]-1,round(l*target[0]/source[0]));h=min(target[1]-1,round(h*target[1]/source[1]))
        out.append(RECORD.pack(e.message,l,h,e.timestamp,e.hwnd))
    return parse(b''.join(out))


def timeline(rec):
    return [(i+1,e.elapsed_ms,('key down' if e.message in (0x100,0x104) else 'key up') if e.message in KEY_MSG else ('move' if e.message==0x200 else ('mouse '+BUTTONS[e.message][0]+(' down' if BUTTONS[e.message][1] else ' up'))),
             f'VK={e.key()[0]:02X} scan={e.key()[1]:02X}' if e.message in KEY_MSG else f'{e.low}, {e.high}') for i,e in enumerate(rec.events)]


def make_pack(script):
    """Self-contained script pack only; no system config/credentials/history."""
    data=script.encode('utf8')
    if len(data)>3*MAX_BYTES:raise RecordingError('Macro too large')
    manifest={'schema':1,'sha256':hashlib.sha256(data).hexdigest(),'type':'tbmacro'}
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('manifest.json',json.dumps(manifest));z.writestr('macro.tbmacro',data)
    return out.getvalue()


def read_pack(raw):
    if len(raw)>3*MAX_BYTES:raise RecordingError('Package too large')
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos=z.infolist()
            if sorted(x.filename for x in infos)!=['macro.tbmacro','manifest.json'] or any(x.file_size>3*MAX_BYTES or x.flag_bits&1 for x in infos):raise RecordingError('Unexpected package entries')
            m=json.loads(z.read('manifest.json'));data=z.read('macro.tbmacro')
            if m!={'schema':1,'sha256':hashlib.sha256(data).hexdigest(),'type':'tbmacro'}:raise RecordingError('Package manifest mismatch')
            return data.decode('utf8')
    except (OSError,ValueError,KeyError,zipfile.BadZipFile,RuntimeError) as exc:raise RecordingError('Invalid macro package') from exc


def edited_copy(rows, base_timestamp=0):
    """Rebuild an explicit derivative from (message, low, high, delay_ms, hwnd).
    All mutations are validated as a new recording; original remains immutable.
    """
    raw=bytearray();t=base_timestamp & 0xffffffff; total=0
    for i,row in enumerate(rows):
        if len(row)!=5 or any(type(v) is not int or not 0<=v<=0xffffffff for v in row):raise RecordingError('Invalid timeline row')
        m,l,h,d,hwnd=row
        if not i and d:raise RecordingError('First event delay must be zero')
        total+=d
        if total>MAX_MS or len(raw)+RECORD.size>MAX_BYTES:raise RecordingError('Edited timeline exceeds limits')
        t=(t+d)&0xffffffff;raw.extend(RECORD.pack(m,l,h,t,hwnd))
    return parse(bytes(raw))


def editable_rows(rec):
    previous=0;rows=[]
    for e in rec.events:
        rows.append((e.message,e.low,e.high,e.elapsed_ms-previous,e.hwnd))
        previous=e.elapsed_ms
    return rows


def retry_prefix(rec):
    """Recognize only a balanced initial mouse-click block + long loading gap.
    Return the number of prefix events; no guessing for other layouts.
    """
    held=set();clicked=False
    for i,e in enumerate(rec.events):
        if e.message in KEY_MSG:
            return i if i and clicked and not held and e.elapsed_ms-rec.events[i-1].elapsed_ms>=1000 else None
        if e.message in BUTTONS:
            button,down=BUTTONS[e.message]
            if down:held.add(button)
            else:
                held.discard(button)
                if button=='left':clicked=True
    return None


@dataclass(frozen=True)
class AttackActionPlan:
    actions: Recording
    prefix: int
    loading_ms: int
    gates: tuple


def compile_attack_actions(rec):
    """Compile a supported Attack opening into exact keyboard actions.

    No arbitrary semantic inference: result-click prefix, E opening, D-D,
    1/2/5 opening and first 4 are required. All subsequent key events remain
    byte-for-byte identical. Gate boundaries must have no held input.
    """
    prefix=retry_prefix(rec)
    if prefix is None:raise RecordingError('Image-driven actions need a balanced Retry mouse block and loading gap')
    suffix=rec.events[prefix:]
    if any(e.message not in KEY_MSG for e in suffix):
        raise RecordingError('Image-driven Attack actions support keyboard-only combat after Retry')
    keys=set();downs=[];boundaries={}
    for i,e in enumerate(suffix):
        key=e.key();vk=key[0]
        if vk not in map(ord,'ED12345W'):raise RecordingError('Unsupported key in Attack action sequence')
        if e.message in (0x100,0x104):
            if not keys and vk not in boundaries:boundaries[vk]=i
            keys.add(key);downs.append(vk)
        else:keys.discard(key)
    runs=[]
    for vk in downs:
        if not runs or runs[-1]!=vk:runs.append(vk)
    if runs[:6]!=list(map(ord,'ED1254')) or downs.count(ord('D'))!=2 or any(ord(k) not in boundaries for k in 'D4'):
        raise RecordingError('Unsupported Attack opening: expected E, D-D, 1, 2, 5, 4 in order')
    actions=parse(b''.join(e.bytes() for e in suffix))
    return AttackActionPlan(actions,prefix,suffix[0].elapsed_ms-rec.events[prefix-1].elapsed_ms,
                            ((boundaries[ord('D')],'human'),(boundaries[ord('4')],'colossal')))


def client_rect(value, size):
    try:x,y,w,h=map(int,value.split(','))
    except (AttributeError,ValueError) as exc:raise RecordingError('Source client must be left,top,width,height') from exc
    if min(x,y)<0 or w<1 or h<1 or x+w>size[0] or y+h>size[1]:raise RecordingError('Source client outside recording desktop')
    return x,y,w,h


def adapt(rec,source,target,mode='exact',source_client='',target_client=None):
    """In-memory derivative, never changes stored recording or timestamps."""
    if mode=='exact':
        if source!=target:raise RecordingError('Desktop resolution differs; select Auto scale or convert a copy')
        return rec
    if mode=='desktop':return convert(rec,source,target)
    if mode!='client':raise RecordingError('Unknown recording scaling mode')
    sx,sy,sw,sh=client_rect(source_client,source)
    tx,ty,tw,th=target_client
    if min(tx,ty)<0 or tw<1 or th<1 or tx+tw>target[0] or ty+th>target[1]:raise RecordingError('Target client outside primary monitor')
    out=[]
    for e in rec.events:
        x,y=e.low,e.high
        if e.message in MOUSE_MSG:
            if not (sx<=x<sx+sw and sy<=y<sy+sh):raise RecordingError('Recorded mouse position outside declared source client')
            x=tx+round((x-sx)*(tw-1)/max(1,sw-1));y=ty+round((y-sy)*(th-1)/max(1,sh-1))
        out.append(RECORD.pack(e.message,x,y,e.timestamp,e.hwnd))
    return parse(b''.join(out))
