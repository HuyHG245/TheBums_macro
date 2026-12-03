"""Developer-only source package gate. Verifies integrity without extraction or execution.
A manifest detects corruption; it does not authenticate the publisher. No release upload.
"""
from pathlib import Path, PurePosixPath
import argparse
import ast
import hashlib
import json
import re
import stat
import zipfile

MANIFEST='SOURCE_MANIFEST.json'
MAX_MEMBER=32*1024*1024
MAX_TOTAL=128*1024*1024
MAX_FILES=2000
REQUIRED={'main.py','version_info.txt','README.md','requirements.txt','setup.bat','run.bat','build.bat','updater.ps1',
          'image/thebums.ico','thebums_input.py','thebums_reconnect.py','thebums_universal_reconnect.py','thebums_adaptive_reconnect.py',
          'thebums_studio.py','thebums_studio_ui.py','thebums_performance.py','thebums_session_explorer.py',
          'thebums_update_download.py','thebums_update_handoff.py','thebums_update_recovery.py'}
PRIVATE_COMPONENTS={'__pycache__','.pytest_cache','.venv','.buildenv','.git','asset_override','custom-macros','macro-history',
                    'error_snapshots','fixtures','screenshots','recordings','userdata','user_data','secrets','private','datasets','dist','build'}
PRIVATE_SUFFIXES={'.exe','.dll','.rec','.tbmacro','.tbpack','.pyc','.zip','.mp4','.mkv','.mov','.har','.pem','.key','.pfx','.sqlite','.csv','.log'}
PRIVATE_NAMES={'settings.json','config.json','credentials.json','stats.json','session_history.jsonl','session_history.old.jsonl','diagnostics_report.json'}
RESERVED={'con','prn','aux','nul',*(f'com{i}' for i in range(1,10)),*(f'lpt{i}' for i in range(1,10))}
VERSION_RE=re.compile(r'\d+\.\d+\.\d+')


class PreflightError(ValueError):pass


def digest(raw):return hashlib.sha256(raw).hexdigest()


def safe_name(name):
    if not isinstance(name,str) or not name or len(name)>240 or '\\' in name or ':' in name or any(ord(c)<32 for c in name):raise PreflightError('Unsafe archive path')
    parts=name.split('/')
    if any(not p or p in ('.','..') or p.endswith((' ','.')) or p.split('.')[0].casefold() in RESERVED for p in parts):raise PreflightError('Unsafe archive path')
    if any(any(c in p for c in '<>"|?*') for p in parts):raise PreflightError('Unsafe Windows filename')
    p=PurePosixPath(name);lower=[x.casefold() for x in p.parts];leaf=lower[-1]
    if any(x in PRIVATE_COMPONENTS for x in lower) or leaf in PRIVATE_NAMES or leaf.startswith(('.env','credentials','token','secret')) or p.suffix.casefold() in PRIVATE_SUFFIXES:
        raise PreflightError('Private, cache or build artifact in source package: '+name)
    return p


def inspect_zip(path):
    """Return relative path bytes from a bounded, single-root source archive."""
    with zipfile.ZipFile(path) as z:
        infos=z.infolist();files={};seen=set();roots=set();total=0
        if not 1<=len(infos)<=MAX_FILES:raise PreflightError('Unexpected archive member count')
        for info in infos:
            rawname=info.orig_filename
            if info.is_dir():
                safe_name(rawname.rstrip('/'));continue
            p=safe_name(rawname)
            if len(p.parts)<2:raise PreflightError('Source ZIP must contain one root folder')
            roots.add(p.parts[0]);name='/'.join(p.parts[1:]);fold=name.casefold()
            if fold in seen:raise PreflightError('Duplicate or case-colliding source path: '+name)
            seen.add(fold)
            if stat.S_ISLNK(info.external_attr>>16) or info.flag_bits&1:raise PreflightError('Symlink or encrypted archive entry')
            if info.file_size>MAX_MEMBER or info.file_size>max(1,info.compress_size)*200:raise PreflightError('Oversized or suspicious compression ratio')
            total+=info.file_size
            if total>MAX_TOTAL:raise PreflightError('Archive exceeds size budget')
            files[name]=z.read(info)
        if len(roots)!=1:raise PreflightError('Multiple source root folders')
        if any('/'.join(n.split('/')[:i]).casefold() in seen for n in files for i in range(1,len(n.split('/')))):raise PreflightError('File/directory path collision')
        return files


def manifest_for(files,version):
    if not isinstance(version,str) or VERSION_RE.fullmatch(version) is None:raise PreflightError('Invalid source version')
    if MANIFEST in files:raise PreflightError('Manifest cannot hash itself')
    return {'schema':1,'version':version,'files':{name:{'bytes':len(raw),'sha256':digest(raw)} for name,raw in sorted(files.items())}}


def versions(files):
    tree=ast.parse(files['main.py'].decode('utf-8-sig'))
    values=[n.value.value for n in tree.body if isinstance(n,ast.Assign) and isinstance(n.value,ast.Constant) and any(isinstance(t,ast.Name) and t.id=='VERSION' for t in n.targets)]
    if len(values)!=1 or not isinstance(values[0],str) or re.fullmatch(r'TheBumsMacro_v\d+\.\d+\.\d+',values[0]) is None:raise PreflightError('Missing or invalid application version')
    app=values[0].split('_v')[1]
    text=files['version_info.txt'].decode('utf-8-sig')
    for field in ('FileVersion','ProductVersion'):
        vals=re.findall(r"StringStruct\('"+field+r"',\s*'([^']+)'\)",text)
        if vals!=[app+'.0']:raise PreflightError('Windows version metadata mismatch: '+field)
    expected=tuple(map(int,app.split('.')))+(0,)
    for field in ('filevers','prodvers'):
        vals=re.findall(r'\b'+field+r'\s*=\s*\(([^)]+)\)',text)
        try:actual=tuple(map(int,vals[0].split(','))) if len(vals)==1 else None
        except ValueError:actual=None
        if actual!=expected:raise PreflightError('Windows numeric version metadata mismatch: '+field)
    return app


def verify_source(files):
    missing=REQUIRED-files.keys()
    if missing:raise PreflightError('Missing required source: '+', '.join(sorted(missing)))
    if MANIFEST not in files:raise PreflightError('Source manifest missing')
    try:m=json.loads(files[MANIFEST])
    except (ValueError,UnicodeError):raise PreflightError('Invalid source manifest') from None
    version=versions(files)
    payload={n:raw for n,raw in files.items() if n!=MANIFEST}
    if m!=manifest_for(payload,version):raise PreflightError('Source manifest mismatch (missing, changed or unexpected file)')
    python_files=0
    for n,raw in payload.items():
        if n.endswith('.py'):
            try:ast.parse(raw,filename=n)
            except (SyntaxError,ValueError):raise PreflightError('Invalid Python source: '+n) from None
            python_files+=1
    return {'version':version,'verified_files':len(payload),'python_syntax_files':python_files,'source_integrity':'passed','windows_validation':'not established','publisher_authentication':'not established'}


def compare(previous,current):
    old=set(previous)-{MANIFEST};new=set(current)-{MANIFEST}
    return {'added':sorted(new-old),'removed':sorted(old-new),'changed':sorted(n for n in old&new if previous[n]!=current[n]),'unchanged':sum(previous[n]==current[n] for n in old&new)}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('archive');parser.add_argument('--previous-zip');args=parser.parse_args()
    try:
        path=Path(args.archive);files=inspect_zip(path);result=verify_source(files)
        with path.open('rb') as f:
            h=hashlib.sha256()
            for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
        result['archive_sha256']=h.hexdigest()
        if args.previous_zip:result['comparison']=compare(inspect_zip(args.previous_zip),files)
        print(json.dumps(result,indent=2));return 0
    except (OSError,ValueError,TypeError,KeyError,UnicodeError,SyntaxError,zipfile.BadZipFile,RuntimeError) as exc:
        print('Source preflight failed: '+str(exc));return 1


if __name__=='__main__':raise SystemExit(main())
