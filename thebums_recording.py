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
MOUSE_MSG = {0x200,0x201,0x202,0x204,0x205,0x207,0x208}
BUTTONS = {0x201:('left',True),0x202:('left',False),0x204:('right',True),0x205:('right',False),0x207:('middle',True),0x208:('middle',False)}
# Limited to documented VK values; unsupported encodings fail closed.
VKS = set(range(0x30,0x3a)) | set(range(0x41,0x5b)) | set(range(0x70,0x7c)) | {8,9,13,16,17,18,27,32,0xa0,0xa1,0xa2,0xa4}

class RecordingError(ValueError): pass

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
    if start not in ('result','cutscene','hud'):raise RecordingError('Unknown recording start point')
    if mode not in ('original','hybrid'):raise RecordingError('Unknown recording playback mode')
    if meta.get('recording_chest','off') not in ('off','finish','free'):raise RecordingError('Unknown recording chest policy')
    if meta.get('recording_reconnect','off') not in ('on','off'):raise RecordingError('Unknown recording reconnect policy')
    if meta.get('type')!='raid' or meta.get('native_profile')!='female':
        raise RecordingError('Recording runtime currently supports Female Raid only')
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
                if check() is False:return sent,worst,True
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
