from pathlib import Path
import cv2
import numpy as np
from grid114.currency_v7 import load_bank, review
from grid114.glyph_distance import GlyphDistance
from grid114.reward_preview import RewardReader


def test_distance_exact_on_retained_bank():
    bank=load_bank(Path('grid114/results/currency_v7/glyph_bank.npz'))
    fn=GlyphDistance(bank,capacity=3)
    for p in list(bank.values())[0][:5]:
        for c,q in bank.items():
            a,b=p[216:432],q[:,216:432]
            dice=1-(2*np.minimum(a,b).sum(1)+1e-5)/(a.sum()+b.sum(1)+1e-5)
            expected=float(np.min(.58*np.mean(abs(p[:216]-q[:,:216]),axis=1)+.28*dice+np.sum(abs(p[-3:]-q[:,-3:])*[.09,.20,.15],axis=1)))
            assert fn(p,c)==expected
            assert fn(p.copy(),c)==expected
    assert len(fn.cache)<=3 and fn.hits>0


def test_decoder_parity_synthetic_and_rejection():
    bank=load_bank(Path('grid114/results/currency_v7/glyph_bank.npz'))
    fn=GlyphDistance(bank)
    crop=np.zeros((28,70,3),np.uint8)
    cv2.putText(crop,'123,456',(4,19),cv2.FONT_HERSHEY_SIMPLEX,.46,(220,220,220),1,cv2.LINE_AA)
    for image in (crop, cv2.convertScaleAbs(crop,alpha=.94),np.zeros_like(crop)):
        assert review(image,bank)==review(image,bank,distance=fn)


def test_reader_baseline_switch():
    assert RewardReader(optimize_glyphs=False).glyph_distance is None
    assert isinstance(RewardReader().glyph_distance,GlyphDistance)


def test_observer_diagnostics_and_unchanged_estimates():
    from grid114.reward_preview import RewardObserver
    class FakeReader:
        def read(self,frame):
            return {'gold':(100,str(frame[0,0,0]))}
    logs=[];o=RewardObserver(logs.append,reader_factory=FakeReader)
    try:
        for i,t in enumerate((10.,10.3,10.6)):
            o.submit(np.full((3,3,3),i,np.uint8),1,t)
        o.submit(np.zeros((3,3,3),np.uint8),1,10.65)
        assert o.request_finish(1)
        assert o.snapshot(1)==({'gold':100},{'gold':100},1)
    finally:
        o.close();o.thread.join(3)
    assert not o.thread.is_alive()
    d=o.diagnostics
    assert d['submitted']==d['processed']==d['panel_accepted']==3
    assert d['throttled']==1 and d['finished']==d['with_estimates']==1
    assert d['max_read_ms']>=d['mean_read_ms']>=0
    assert len([s for s in logs if s.startswith('Reward Analytics diagnostics:')])==1
