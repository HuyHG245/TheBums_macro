"""Recording-only start gate; no input, no native detector changes."""
from pathlib import Path
import os
import cv2
import numpy as np
import pytest
from test_recording_retry_recovery import load, gate
from thebums_multires_raid import SupplementalRaidControls
from raid_vision import locate_raid_fast

ROOT=Path(__file__).resolve().parents[2]

def env():
    def read(n):return cv2.imread(str(ROOT/'image'/n))
    e=dict(cv2=cv2,os=os,LOW_FOLDER='low quality fix',_supplemental_raid_controls=SupplementalRaidControls(),
        asset_path=lambda n:str(ROOT/'image'/n),override_path=lambda n:None,TEMPLATE_FILE='retry_text.png',ALT_RETRY_FILE='alt_retry_button.png',
        _retry_template={'normal':read('retry_text.png')},_alt_retry_templates=[({'normal':read('alt_retry_button.png')},0)],
        THRESHOLD=.92,ALT_RETRY_THRESHOLD=.92,RETRY_SCALES=[.8,.85,.9,.95,1,1.05,1.1,1.15,1.2,1.3],
        locate_raid_fast=locate_raid_fast,_match_retry=lambda *a:None)
    load(['gold_mask','raid_terminal_heading','recording_result_heading','_retry_inside_panel','recording_find_retry','recording_guarded_result'],e)
    e['_result_templates']={k:e['gold_mask'](read('result_'+k+'.png')) for k in ('completed','failed')}
    return e

@pytest.mark.parametrize('client',[False,True])
def test_actual_video_recording_gate(client):
    path=Path('/mnt/data/20261201-0943-05.3444844.mp4')
    if not path.is_file():pytest.skip('private maintainer video not bundled')
    cap=cv2.VideoCapture(str(path));e=env()
    try:
        for sec,expected in [(0,True),(1,True),(3,False),(25,False),(35,False),(115,False)]:
            cap.set(cv2.CAP_PROP_POS_MSEC,sec*1000);ok,frame=cap.read();assert ok
            if client:frame=frame[24:721]
            scale=1080/frame.shape[0];f=cv2.resize(frame,None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
            hit=e['recording_guarded_result'](f)
            assert bool(hit)==expected,(sec,client,hit)
            if hit:
                assert hit[0][2]>=.92
                x,y=hit[0][:2];assert abs(x/scale-817)<5 and abs(y/scale+(24 if client else 0)-569)<5
    finally:cap.release()

def test_heading_must_precede_retry_search():
    e=env();e['recording_find_retry']=lambda f:pytest.fail('Retry search on non-result')
    assert e['recording_guarded_result'](np.zeros((1080,1920,3),np.uint8)) is None

@pytest.mark.parametrize('override',['retry_text.png','low quality fix/retry_text.png','alt_retry_button.png','retry_button.png'])
def test_recording_override_disables_new_template(override):
    e=env();e['override_path']=lambda name:name==override
    e['_supplemental_raid_controls']=type('Probe',(),{'find':lambda *a:pytest.fail('fallback before override')})()
    e['locate_raid_fast']=lambda *a,**kw:None
    assert e['recording_find_retry'](np.zeros((1080,1920,3),np.uint8)) is None


def test_slow_wait_explains_missing_heading_and_retry():
    e,s,events,cnt=gate(['combat']*60+['completed','completed'],recovery=False)
    logs=[];e['log']=logs.append
    e['recording_wait_start']({'recording_start':'result'})
    assert any('heading=none; verified Retry=False' in m for m in logs)
    assert 'event 1' in logs[-1] and not events
