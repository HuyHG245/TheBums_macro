"""Explicit local export, no upload. Run only after Stop and closing macro."""
import argparse, ctypes, datetime, hashlib, json, os, re, sys, zipfile
from pathlib import Path


def default_source():
    if sys.platform=='win32':
        try:
            buf=ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None,5,None,0,buf)==0 and buf.value:
                return Path(buf.value)/'The Bums'/'shadow_logs'
        except Exception:pass
    return Path.home()/'Documents'/'The Bums'/'shadow_logs'

def export(source,out,include_crops=False, *, crop_source=None):
    source=Path(source);out=Path(out)
    if not source.is_dir():raise FileNotFoundError('Shadow log folder not found: '+str(source))
    chosen=[]
    def add(path,cap):
        if path.is_symlink() or not path.is_file():return
        if path.stat().st_size>cap:raise ValueError('file exceeds expected diagnostic limit: '+path.name)
        chosen.append(path)
    for name in ['shadow.jsonl']+[f'shadow.jsonl.{i}' for i in range(1,5)]:add(source/name,2*1024*1024)
    expected=set()
    for path in chosen:
        for line in path.read_text(encoding='utf-8',errors='replace').splitlines():
            try:r=json.loads(line)
            except ValueError:continue
            if isinstance(r,dict) and r.get('event')=='audit_crop' and r.get('reason')=='saved' and re.fullmatch('[0-9a-f]{64}',str(r.get('pixel_sha256',''))):
                expected.add(r['pixel_sha256'])
    review=Path(crop_source) if crop_source is not None else source/'review_crops'
    found=set();invalid=[]
    print('Log source: '+str(source.resolve()))
    if include_crops:print('Crop source: '+str(review.resolve()))
    if include_crops and review.is_dir() and not review.is_symlink():
        for d in sorted(review.iterdir()):
            if not d.is_dir() or d.is_symlink() or not re.fullmatch('[0-9a-f]{64}',d.name):continue
            png,meta=d/'crop.png',d/'metadata.json'
            try:
                if png.is_symlink() or meta.is_symlink():raise ValueError('symlink pair')
                if png.stat().st_size>2*1024*1024 or meta.stat().st_size>64*1024:raise ValueError('oversized pair')
                m=json.loads(meta.read_text(encoding='utf-8'))
                if m.get('pixel_sha256')!=d.name or m.get('png_sha256')!=hashlib.sha256(png.read_bytes()).hexdigest():raise ValueError('hash mismatch')
                if m.get('dataset_role')!='research_review_only' or m.get('ground_truth') is not None:raise ValueError('unexpected review metadata')
                add(png,2*1024*1024);add(meta,64*1024);found.add(d.name)
            except PermissionError as exc:invalid.append(d.name+': ACCESS DENIED (check Windows ACL): '+str(exc))
            except (OSError,ValueError,AttributeError,TypeError) as exc:invalid.append(d.name+': '+str(exc))
    if include_crops:
        missing=expected-found
        print(f'Crop hashes recorded as saved: {len(expected)}; verified pairs found: {len(found)}; missing: {len(missing)}')
        for digest in sorted(missing):print('MISSING: '+digest)
        for error in invalid:print('INVALID: '+error)
        if not review.is_dir():print('Review directory does not exist.')
        if missing or invalid:
            raise ValueError('Incomplete crop export. No ZIP created. Check the printed folder or pass --crop-source with the actual review_crops folder.')
    if not chosen:raise ValueError('No diagnostic files found')
    if len(chosen)>1005 or sum(p.stat().st_size for p in chosen)>42*1024*1024:raise ValueError('diagnostic limits exceeded; inspect directory manually')
    created=False
    try:
        with zipfile.ZipFile(out,'x',compression=zipfile.ZIP_DEFLATED) as z:
            created=True
            for p in chosen:
                arc=('shadow_logs/review_crops/'+p.relative_to(review).as_posix() if p.parent.name in found and p.name in ('crop.png','metadata.json') else 'shadow_logs/'+p.relative_to(source).as_posix())
                z.write(p,arc)
        with zipfile.ZipFile(out) as z:
            if z.testzip() is not None:raise ValueError('ZIP CRC failure')
    except Exception:
        if created:out.unlink(missing_ok=True)
        raise
    return len(chosen)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,default=default_source());p.add_argument('--out',type=Path,default=Path('shadow-diagnostics-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'.zip'));p.add_argument('--include-crops',action='store_true');p.add_argument('--crop-source',type=Path);a=p.parse_args()
    try:count=export(a.source,a.out,a.include_crops,crop_source=a.crop_source)
    except (OSError,ValueError) as exc:
        print('Export failed: '+str(exc));sys.exit(1)
    print(f'Exported {count} files: {a.out.resolve()}')
    print('Inspect the ZIP before sharing. Nothing has been uploaded.')
