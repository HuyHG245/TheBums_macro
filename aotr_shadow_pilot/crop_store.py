"""Opt-in local research crop store. Never stores full frames or assigns ground truth."""
from pathlib import Path
import hashlib,json,os,shutil,uuid,sys
import cv2
import numpy as np


def pixel_digest(rgb):
    # Canonical shape + RGB bytes; deterministic across PNG compression variants.
    return hashlib.sha256(f'{rgb.shape[0]}x{rgb.shape[1]}x3:'.encode()+np.ascontiguousarray(rgb).tobytes()).hexdigest()

def verify_pair(directory,digest,*,expected_png=None,expected_meta=None):
    # Read the published pair, not just existence checks (which may hide access errors).
    if directory.is_symlink() or any((directory/n).is_symlink() for n in ('crop.png','metadata.json')):
        raise ValueError('unexpected symlink in review store')
    png_path=directory/'crop.png';meta_path=directory/'metadata.json'
    if png_path.stat().st_size>2*1024*1024 or meta_path.stat().st_size>64*1024:raise ValueError('oversized review pair')
    png=png_path.read_bytes();raw=meta_path.read_bytes()
    if len(png)>2*1024*1024 or len(raw)>64*1024:raise ValueError('oversized review pair')
    meta=json.loads(raw)
    if meta.get('pixel_sha256')!=digest or meta.get('png_sha256')!=hashlib.sha256(png).hexdigest():raise ValueError('review hash mismatch')
    if expected_png is not None and png!=expected_png:raise ValueError('published PNG differs')
    if expected_meta is not None and raw!=expected_meta:raise ValueError('published metadata differs')
    im=cv2.imdecode(np.frombuffer(png,np.uint8),cv2.IMREAD_COLOR)
    if im is None or pixel_digest(im[:,:,::-1])!=digest:raise ValueError('review pixel mismatch')
    return meta

def staging_mode(platform=None):
    # Windows ignores ordinary POSIX modes except 0700; inherit parent ACL.
    # Preserve private staging directories on POSIX.
    return 0o777 if (platform or sys.platform)=='win32' else 0o700

class CropStore:
    def __init__(self,directory,*,max_items=500,max_bytes=32*1024*1024):
        self.directory=Path(directory);self.max_items=max_items;self.max_bytes=max_bytes
    def save(self,rgb,fields):
        if fields.get('task') not in ('terminal','retry','loot') or fields.get('relation') not in ('disagree','abstain'):
            return 'not_eligible',None
        if not isinstance(rgb,np.ndarray) or rgb.dtype!=np.uint8 or rgb.ndim!=3 or rgb.shape[2]!=3 or min(rgb.shape[:2])<8 or rgb.shape[0]*rgb.shape[1]>262144:
            return 'invalid_crop',None
        digest=pixel_digest(rgb);self.directory.mkdir(parents=True,exist_ok=True)
        lock=self.directory/'.writer-lock'
        try:lock.mkdir()
        except FileExistsError:return 'store_busy',digest
        tmp=None
        try:
            target=self.directory/digest
            if target.exists():
                verify_pair(target,digest)
                return 'duplicate',digest
            # Include any previous partial/orphan data in the disk budget; never silently delete user data.
            entries=[p for p in self.directory.iterdir() if p!=lock]
            # Fail closed if existing directories cannot be enumerated; otherwise
            # inaccessible data could silently bypass the disk budget.
            def fail(error):raise error
            used=sum((Path(root)/name).stat().st_size for root,dirs,files in os.walk(self.directory,onerror=fail,followlinks=False) for name in files)
            if len(entries)>=self.max_items:return 'item_limit',digest
            ok,encoded=cv2.imencode('.png',rgb[:,:,::-1])
            if not ok:return 'encode_error',digest
            png=encoded.tobytes()
            meta=dict(fields,pixel_sha256=digest,png_sha256=hashlib.sha256(png).hexdigest(),width=rgb.shape[1],height=rgb.shape[0],ground_truth=None,review_status='unreviewed',dataset_role='research_review_only',source_group='unverified_live_'+str(fields.get('run') or 'unknown'),schema_version=1)
            raw=json.dumps(meta,allow_nan=False,sort_keys=True,indent=2).encode('utf-8')
            if used+len(png)+len(raw)>self.max_bytes:return 'byte_limit',digest
            # mkdtemp uses mode 0700; Windows Python 3.13+ may assign a restricted
            # ACL to that directory, which survives rename. Use a fresh unpredictable
            # sibling with the parent's inherited ACL, without changing any existing ACL.
            pending=self.directory/('.pending-'+uuid.uuid4().hex)
            pending.mkdir(mode=staging_mode(),exist_ok=False);tmp=pending
            (tmp/'crop.png').write_bytes(png);(tmp/'metadata.json').write_bytes(raw)
            tmp.rename(target);tmp=None
            verify_pair(target,digest,expected_png=png,expected_meta=raw)
            return 'saved',digest
        finally:
            if tmp is not None:shutil.rmtree(tmp,ignore_errors=True)
            lock.rmdir()
