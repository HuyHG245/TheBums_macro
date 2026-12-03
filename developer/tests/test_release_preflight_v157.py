from developer.release_preflight import inspect_zip,verify_source,manifest_for,compare,PreflightError,REQUIRED,MANIFEST
import json
import zipfile
import pytest


def payload():
    files={n:b'' for n in REQUIRED};files['main.py']=b'VERSION = "TheBumsMacro_v1.5.7"\n';files['version_info.txt']=b"filevers=(1,5,7,0), prodvers=(1,5,7,0)\nStringStruct('FileVersion','1.5.7.0')\nStringStruct('ProductVersion','1.5.7.0')\n";return files

def make():
    f=payload();f[MANIFEST]=json.dumps(manifest_for(f,'1.5.7')).encode();return f

def archive(p,files):
    with zipfile.ZipFile(p,'w',zipfile.ZIP_DEFLATED) as z:
        for n,v in files.items():z.writestr('root/'+n,v)
    return p

def test_valid_and_compare(tmp_path):
    f=make();p=archive(tmp_path/'source.zip',f);got=inspect_zip(p);assert got==f and verify_source(got)['verified_files']==len(f)-1
    new=dict(f);new['main.py']=b'changed';new['extra.py']=b'x=1';assert compare(f,new)['changed']==['main.py'] and compare(f,new)['added']==['extra.py']

@pytest.mark.parametrize('name',['../bad.py','C:/bad.py','x\\bad.py','con.txt','settings.json','developer/tests/fixtures/private.png','asset_override/p.png','private/file.txt','custom-macros/test.tbmacro','a.py:stream','x./a.py','a?.py','token.txt','dist/m.exe','demo.rec'])
def test_unsafe_zip_paths(tmp_path,name):
    with pytest.raises(PreflightError):inspect_zip(archive(tmp_path/'unsafe.zip',{name:b'x'}))

@pytest.mark.parametrize('alter',['change','add','remove','version','invalid_python','version_numbers'])
def test_integrity_or_version_failure(alter):
    f=make()
    if alter=='change':f['README.md']=b'changed'
    if alter=='add':f['extra.py']=b'x=1'
    if alter=='remove':del f['main.py']
    if alter=='version':f['version_info.txt']=f['version_info.txt'].replace(b'1.5.7.0',b'1.5.8.0')
    if alter=='version_numbers':f['version_info.txt']=f['version_info.txt'].replace(b'(1,5,7,0)',b'(1,5,8,0)')
    if alter=='invalid_python':
        del f[MANIFEST];f['extra.py']=b'def bad(';f[MANIFEST]=json.dumps(manifest_for(f,'1.5.7')).encode()
    with pytest.raises(PreflightError):verify_source(f)

@pytest.mark.parametrize('files',[{'a.py':b'1','A.py':b'2'},{'a':b'1','a/b.py':b'2'}])
def test_path_collisions(tmp_path,files):
    with pytest.raises(PreflightError):inspect_zip(archive(tmp_path/'collision.zip',files))
