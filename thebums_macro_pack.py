"""Validated self-contained macro sharing. Only script + referenced image files.
No extraction, executables, system configuration, or implicit overwrite.
"""
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
import cv2
import numpy as np
from thebums_recording import RecordingError, MAX_BYTES, read_pack

MAX_IMAGE=1024*1024
MAX_TOTAL=12*1024*1024
MAX_IMAGES=40

def valid_name(name):
    return isinstance(name,str) and len(name)<=100 and re.fullmatch(r'[\w\-][\w.\-]*\.(?:png|jpg|jpeg|bmp|webp)',name,re.I) is not None and '..' not in name

def image_png(raw):
    if not 0<len(raw)<=MAX_IMAGE:raise RecordingError('Invalid image size')
    img=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_UNCHANGED)
    if img is None or min(img.shape[:2])<2 or max(img.shape[:2])>1920:raise RecordingError('Invalid image dimensions')
    ok,buf=cv2.imencode('.png',img)
    if not ok or len(buf)>MAX_IMAGE:raise RecordingError('Image exceeds package limits')
    return buf.tobytes()

def digest(raw):return hashlib.sha256(raw).hexdigest()

def create(script,images):
    data=script.encode('utf8')
    if len(data)>3*MAX_BYTES or len(images)>MAX_IMAGES:raise RecordingError('Macro package too large')
    canonical={}
    for name,raw in images.items():
        if not valid_name(name):raise RecordingError('Invalid image name')
        canonical[name]=image_png(raw)
    if sum(map(len,canonical.values()))+len(data)>MAX_TOTAL:raise RecordingError('Macro package too large')
    manifest={'schema':2,'type':'tbmacro','sha256':digest(data),'images':{k:digest(v) for k,v in canonical.items()}}
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False));z.writestr('macro.tbmacro',data)
        for k,v in canonical.items():z.writestr('images/'+k,v)
    return out.getvalue()

def read(raw):
    if len(raw)>MAX_TOTAL:raise RecordingError('Macro package too large')
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos=z.infolist();names=[i.filename for i in infos]
            if len(names)!=len(set(names)) or len(names)>MAX_IMAGES+2 or any(i.flag_bits&1 for i in infos) or sum(i.file_size for i in infos)>MAX_TOTAL:raise RecordingError('Invalid package entries')
            if 'manifest.json' not in names or 'macro.tbmacro' not in names:raise RecordingError('Missing manifest or macro')
            if z.getinfo('manifest.json').file_size>64000 or z.getinfo('macro.tbmacro').file_size>3*MAX_BYTES:raise RecordingError('Package exceeds limits')
            m=json.loads(z.read('manifest.json'))
            if m.get('schema')==1:return read_pack(raw),{}
            if m.get('schema')!=2 or m.get('type')!='tbmacro' or not isinstance(m.get('images'),dict):raise RecordingError('Unsupported package schema')
            expected=m['images']
            if any(not valid_name(k) for k in expected) or set(names)!={'manifest.json','macro.tbmacro',*('images/'+k for k in expected)}:raise RecordingError('Unexpected package entries')
            data=z.read('macro.tbmacro')
            if m.get('sha256')!=digest(data):raise RecordingError('Macro checksum mismatch')
            images={}
            for k,d in expected.items():
                if z.getinfo('images/'+k).file_size>MAX_IMAGE:raise RecordingError('Image too large')
                b=z.read('images/'+k)
                if digest(b)!=d:raise RecordingError('Image checksum mismatch')
                if not b.startswith(b'\x89PNG\r\n\x1a\n') or len(b)<24 or b[12:16]!=b'IHDR':raise RecordingError('Pack image must be canonical PNG')
                if not all(2<=int.from_bytes(b[i:i+4],'big')<=1920 for i in (16,20)):raise RecordingError('Image dimensions exceed limits')
                image_png(b) # validate decoded image before offering import
                images[k]=b
            return data.decode('utf8'),images
    except (ValueError,OSError,KeyError,TypeError,AttributeError,zipfile.BadZipFile,RuntimeError,cv2.error) as e:
        raise RecordingError('Invalid macro package: '+str(e)) from e

def remap_script(script, mapping, normalize):
    """Only rewrite references inside actual image commands/if conditions."""
    def line(s):
        if not re.match(r'^\s*(?:if|imgclick|waitimage)\s+',s,re.I):return s
        parts=re.split(r'(\s+(?:#|//))',s,maxsplit=1)
        parts[0]=re.sub(r'(\b(?:find|imgclick|waitimage)\s+)([\w.\-]+)',lambda m:m[1]+mapping.get(normalize(m[2]),m[2]),parts[0],flags=re.I)
        return ''.join(parts)
    return '\n'.join(line(s) for s in script.split('\n'))

def private_names(images):
    return {k:'pack_'+digest(v)[:24]+'.png' for k,v in images.items()}


def missing_dependencies(references, images, exists):
    """A pack must have every reference locally available or included in the pack."""
    return sorted(name for name in set(references) if name not in images and not exists(name))


def install_images(folder, images):
    """Preflight every hashed target before creating any file. Roll back only files
    created by this operation on failure; never replace existing assets.
    """
    folder=Path(folder)
    mapping=private_names(images)
    pending={}
    for name,raw in images.items():
        target=folder/mapping[name]
        if target.is_symlink():raise RecordingError('Package target is a symbolic link')
        if target.exists():
            if not target.is_file() or target.stat().st_size!=len(raw) or target.read_bytes()!=raw:
                raise RecordingError('Private image name collision; no file overwritten')
        else:
            pending[target]=raw
    created=[]
    try:
        for target,raw in pending.items():
            with target.open('xb') as out:
                created.append(target)
                out.write(raw)
    except OSError:
        for target in created:
            try:target.unlink()
            except OSError:pass
        raise
    return mapping
