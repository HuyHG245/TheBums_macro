"""Details icons only: bounded public CDN retrieval and atomic local cache."""
from pathlib import Path
import re
import urllib.request
import tempfile
import os
import cv2
import numpy as np

MAX_DOWNLOAD = 262144

def emoji_id(markup):
    m=re.fullmatch(r'<a?:[^:>]+:(\d{17,20})>', markup or '')
    return m.group(1) if m else None

def path_for(folder, ident):
    if not re.fullmatch(r'\d{17,20}',ident or ''):raise ValueError('Invalid emoji id')
    return Path(folder)/('discord_'+ident+'.png')

def image_bytes(raw):
    if not 0<len(raw)<=MAX_DOWNLOAD:return None
    # only static image signatures; never process HTML/errors from CDN
    if not (raw.startswith(b'\x89PNG\r\n\x1a\n') or raw.startswith(b'RIFF') and raw[8:12]==b'WEBP'):return None
    img=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_UNCHANGED)
    if img is None or img.ndim!=3 or max(img.shape[:2])>256 or min(img.shape[:2])<4:return None
    ok,buf=cv2.imencode('.png',img)
    return buf.tobytes() if ok else None

def fetch(folder,ident,opener=urllib.request.urlopen):
    p=path_for(folder,ident)
    try:
        if p.is_file() and p.stat().st_size<=MAX_DOWNLOAD and image_bytes(p.read_bytes()) is not None:return p
        req=urllib.request.Request(f'https://cdn.discordapp.com/emojis/{ident}.webp?size=32',headers={'User-Agent':'TheBumsMacro/1.5'})
        with opener(req,timeout=3) as resp:
            png=image_bytes(resp.read(MAX_DOWNLOAD+1))
        if png is None:return None
        p.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=p.parent,suffix='.tmp')
        try:
            with os.fdopen(fd,'wb') as f:f.write(png)
            os.replace(tmp,p)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        return p
    except (OSError,ValueError,cv2.error):return None
