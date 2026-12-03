from pathlib import Path
from types import SimpleNamespace
import cv2
import numpy as np
import pytest
import thebums_reconnect as legacy
import thebums_universal_reconnect as u

ROOT=Path(__file__).resolve().parents[2]

def sample(labels=('Cancel','Retry'),title=True):
    f=np.full((1080,1920,3),85,np.uint8)
    cv2.rectangle(f,(660,350),(1260,760),(30,30,30),-1)
    a=legacy._ui_template('disconnect_title');h,w=a.shape
    if title:f[420:420+h,960-w//2:960-w//2+w]=np.maximum(30,a[:,:,None])
    cv2.putText(f,'Error Code: 277',(850,540),cv2.FONT_HERSHEY_SIMPLEX,.7,(235,235,235),2,cv2.LINE_AA)
    for i,label in enumerate(labels):
        x=750+i*220 if len(labels)>1 else 860
        bg,fg=(75,240) if label.lower() in u.EXIT else (235,25)
        cv2.rectangle(f,(x,610),(x+200,660),(bg,)*3,-1)
        (tw,th),_=cv2.getTextSize(label,cv2.FONT_HERSHEY_SIMPLEX,.8,2)
        cv2.putText(f,label,(x+(200-tw)//2,635+th//2),cv2.FONT_HERSHEY_SIMPLEX,.8,(fg,)*3,2,cv2.LINE_AA)
    return f

@pytest.mark.parametrize('size',[(1920,1080),(1366,768),(1280,720)])
def test_real_ocr_synthetic_277(size):
    if not u._ocr_executable():pytest.skip('optional Tesseract not installed')
    d=u.detect(cv2.resize(sample(),size),fresh=True)
    assert d and {b.name for b in d.buttons}=={'cancel','retry'}
    assert d.choose(u.RECOVER).name=='retry'


def test_no_title_never_ocr_or_click():
    assert u.detect(sample(title=False),reader=lambda f:pytest.fail('OCR ran without disconnect title')) is None


def test_missing_ocr_abstains():
    d=u.detect(sample(),reader=lambda _:[])
    assert d and not d.buttons


@pytest.mark.parametrize('name',['mission84.png','raid363.png','raid364.png','modifier.png','serum1.png','serum2.png'])
def test_gameplay_rejected(name):
    p=ROOT/'developer/tests/fixtures/windows_feedback'/name
    if not p.exists():pytest.skip('private gameplay fixture not distributed')
    frame=cv2.imread(str(p));assert frame is not None
    assert not u.modal_present(frame)


class Clock:
    def __init__(self):self.t=0.
    def monotonic(self):return self.t
    def sleep(self,dt):self.t+=dt


def dialog(*names):
    return u.Dialog(legacy.Match('title',100,100,.99,143,33),tuple(legacy.Match(n,100+i*100,300,.99,80,30,'universal_ocr') for i,n in enumerate(names)))


def harness(names,after,*,stop_at=None,stall=30.,timeout=85.):
    c=Clock();clicks=[];entries=[];reports=[];d=dialog(*names)
    def capture():return after(c.t,clicks) if clicks else d
    def check():
        if stop_at is not None and c.t>=stop_at:raise SystemExit
    nav=u.Navigator(capture,lambda h:clicks.append((h.name,c.t)),check,lambda f:f in ('slot','home','detail'),lambda f:entries.append(f) or True,detector=lambda f,**kw:f if isinstance(f,u.Dialog) else None,report=lambda f,d,r:reports.append(r),clock=c,stall=stall,timeout=timeout)
    return nav,d,clicks,entries,reports


@pytest.mark.parametrize('names,first,exit_name',[(('cancel','retry'),'retry','cancel'),(('leave','retry'),'retry','leave'),(('cancel','reconnect'),'reconnect','cancel'),(('leave','reconnect'),'reconnect','leave')])
def test_recovery_failure_exits_after_verified_30s(names,first,exit_name):
    nav,d,clicks,entries,_=harness(names,lambda t,c:'home' if len(c)>1 else dialog(*names))
    assert nav.run(d,d)
    assert [x[0] for x in clicks]==[first,exit_name]
    assert clicks[1][1]-clicks[0][1]>=30 and entries==['home']


@pytest.mark.parametrize('names,first,entry',[(('cancel','retry'),'retry','slot'),(('retry',),'retry','slot'),(('reconnect',),'reconnect','slot'),(('cancel',),'cancel','detail'),(('leave',),'leave','home')])
def test_recover_or_exit_success(names,first,entry):
    nav,d,clicks,entries,_=harness(names,lambda t,c:entry)
    assert nav.run(d,d);assert [x[0] for x in clicks]==[first];assert entries==[entry]


def test_no_action_no_click():
    nav,d,clicks,_,_=harness((),lambda t,c:None)
    with pytest.raises(u.UnsafeDisconnect):nav.run(d,d)
    assert not clicks


def test_unknown_after_retry_does_not_guess_cancel():
    nav,d,clicks,_,_=harness(('cancel','retry'),lambda t,c:None,timeout=4.)
    with pytest.raises(u.UnsafeDisconnect):nav.run(d,d)
    assert [x[0] for x in clicks]==['retry']


def test_stop_interrupts_fallback():
    nav,d,clicks,_,_=harness(('cancel','retry'),lambda t,c:dialog('cancel','retry'),stop_at=10)
    with pytest.raises(SystemExit):nav.run(d,d)
    assert [x[0] for x in clicks]==['retry']


def test_fallback_timer_resets_on_disappearance():
    nav,d,clicks,entries,_=harness(('cancel','retry'),lambda t,c:'slot' if len(c)>1 else None if 10<t<20 else dialog('cancel','retry'))
    assert nav.run(d,d);assert clicks[1][1]>=50


def test_fresh_moved_target_no_click():
    nav,d,clicks,_,_=harness(('retry',),lambda t,c:None)
    nav.capture=lambda:dialog('cancel','retry') # Retry shifts 100px
    with pytest.raises(u.UnsafeDisconnect):nav.run(d,d)
    assert not clicks


def test_local_collection_only(tmp_path):
    f=sample();d=u.detect(f,reader=lambda _:[]);u.collect(f,d,tmp_path,'unknown')
    paths=list(tmp_path.iterdir());assert len(paths)==2
    img=cv2.imread(str(next(p for p in paths if p.suffix=='.png')))
    assert img.shape[0]<f.shape[0] and img.shape[1]<f.shape[1]

@pytest.mark.parametrize('size',[(1920,1080),(1366,768),(1280,720)])
@pytest.mark.parametrize('names',[('Leave',),('Cancel',),('Reconnect',),('Retry',),('Leave','Reconnect'),('Cancel','Retry'),('Leave','Retry'),('Cancel','Reconnect')])
def test_geometry_all_layouts(size,names,monkeypatch):
    # Independent of Tesseract for most synthetic layouts; 720p may abstain.
    monkeypatch.setattr(u,'_words',lambda *a,**k:[])
    d=u.detect(cv2.resize(sample(names),size),fresh=True)
    assert d is not None
    assert {b.name for b in d.buttons} in (set(),set(n.lower() for n in names))
    if size!=(1280,720):
        assert {b.name for b in d.buttons}=={n.lower() for n in names}
    assert all(b.source=='universal_geometry' for b in d.buttons)

@pytest.mark.parametrize('labels',[('Cancel','Confirm'),('Leave','Reset'),('Return',),('Close',),('Okay',),('Retry','Retry'),('Rejoin',),('Quit',),('Try',),('Next',)])
def test_unknown_or_duplicate_button_never_authorizes_partial_row(labels,monkeypatch):
    monkeypatch.setattr(u,'_words',lambda *a,**k:[])
    d=u.detect(sample(labels),fresh=True)
    assert d and not d.buttons

@pytest.mark.parametrize('name',['Leave','Cancel'])
def test_single_pale_exit_not_recover(name,monkeypatch):
    f=sample((name,));f[610:661,860:1061]=255-f[610:661,860:1061]
    monkeypatch.setattr(u,'_words',lambda *a,**k:[])
    d=u.detect(f,fresh=True)
    assert d and d.choose(u.EXIT).name==name.lower() and not d.choose(u.RECOVER)


def test_unresolved_companion_ocr_is_not_allowed_to_choose_exit(monkeypatch):
    # Even if one label is confidently classified, do not act on an unknown row.
    monkeypatch.setattr(u,'_words',lambda *a,**k:[])
    d=u.detect(sample(('Cancel','Confirm')),fresh=True)
    assert d and not d.buttons
