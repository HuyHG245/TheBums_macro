import math
import cv2
import numpy as np
import pytest
from thebums_performance import summarize,recent_stage_timings,advice,benchmark_picture


def test_percentiles():
    r=summarize(range(1,21));assert r==dict(count=20,mean_ms=10.5,p50_ms=10,p95_ms=19,max_ms=20)

@pytest.mark.parametrize('v',[[],[-1],[float('nan')],[float('inf')]])
def test_invalid_samples(v):
    with pytest.raises(ValueError):summarize(v)

def test_log_allowlist_and_latest():
    lines=['password: secret capture: n=3 mean=1.0ms max=2.0ms','Female Raid scan stage timing: capture: n=4 mean=2.0ms max=3.0ms; username: n=2 mean=1.0ms max=3.0ms','Female Raid buff scan timing: capture: n=7 mean=4.0ms max=5.0ms; input: n=3 mean=9.0ms max=1.0ms']
    assert recent_stage_timings(lines)=={'capture':{'count':7,'mean_ms':4.,'max_ms':5.}}

@pytest.mark.parametrize('report',[{},dict(client_size=[1920,1080],suggested_monitor=1,monitor_count=1,window_dpi=96),dict(client_size=[1366,768],suggested_monitor=2,monitor_count=2,window_dpi=144)])
def test_readonly_advice(report):
    old=repr(report);assert advice(report);assert repr(report)==old

@pytest.fixture
def pics(tmp_path):
    tpl=np.random.default_rng(21).integers(0,255,(20,25,3),dtype=np.uint8);frame=np.zeros((100,120,3),np.uint8);frame[34:54,55:80]=tpl
    a=tmp_path/'private_screenshot.png';b=tmp_path/'private_template.png';cv2.imwrite(str(a),frame);cv2.imwrite(str(b),tpl);return a,b

def test_benchmark_consistency_and_privacy(pics):
    r=benchmark_picture(*pics,repeats=5);assert r['timing']['count']==5 and r['stable_result'] and r['match_score']>.999;assert r['screen_size']==[120,100] and r['picture_size']==[25,20];assert 'private_' not in str(r)

def test_cancellation(pics):
    n=[0]
    def cancel():n[0]+=1;return n[0]>=3
    assert benchmark_picture(*pics,repeats=5,cancel=cancel) is None

@pytest.mark.parametrize('v',[0,26,True,3.5])
def test_repeat_budget(pics,v):
    with pytest.raises(ValueError):benchmark_picture(*pics,repeats=v)
