"""Real hover template and optional local screenshot regressions; no desktop input."""
import os
from pathlib import Path
import cv2
import numpy as np
import pytest
from thebums_reconnect import ImageMatcher

ROOT = Path(__file__).resolve().parents[2]

def matcher():
    return ImageMatcher(str(ROOT/'image'))

def test_real_hover_fallback_is_additive_and_bounded():
    m=matcher(); t=m.templates['codes_hover']; h,w=t.shape[:2]
    f=np.zeros((1080,1920,3),np.uint8)
    f[799:799+h,899:899+w]=t
    hit=m._codes_real_hover_fallback(f)
    assert hit and abs(hit.x-960)<=2 and abs(hit.y-817)<=2
    f[:]=0;f[799:799+h,1550:1550+w]=t
    assert m._codes_real_hover_fallback(f) is None
    m.templates.pop('codes_hover')
    assert m._codes_real_hover_fallback(f) is None

def test_real_hover_fallback_rejects_duplicates():
    m=matcher(); t=m.templates['codes_hover']; h,w=t.shape[:2]
    f=np.zeros((1080,1920,3),np.uint8)
    f[799:799+h,899:899+w]=t
    f[799:799+h,680:680+w]=t
    assert m._codes_real_hover_fallback(f) is None

@pytest.mark.parametrize('width,height',[(1920,1080),(1366,768),(1280,720)])
def test_local_menu_screenshots(width,height):
    # Full user screenshots remain private; supply the directory for local tests.
    directory=os.environ.get('THEBUMS_CODES_SCREENSHOTS')
    if not directory:pytest.skip('Private screenshots not distributed')
    m=matcher();m.native_scale=lambda:width/1920
    for suffix,opened in [('080532',False),('080538',True)]:
        p=Path(directory)/f'image(20261203-{suffix}).webp'
        raw=cv2.imread(str(p));assert raw is not None
        frame=cv2.resize(cv2.resize(raw,(width,height),interpolation=cv2.INTER_AREA),(1920,1080),interpolation=cv2.INTER_LINEAR)
        codes=m.find(frame,'codes');assert codes and abs(codes.x-960)<5 and abs(codes.y-817)<5
        generate=m.find(frame,'generate');field=m.find(frame,'ps_input')
        if opened:
            assert generate and field and generate.x<300 and field.x<300 and field.y<generate.y
        else:assert generate is None and field is None
