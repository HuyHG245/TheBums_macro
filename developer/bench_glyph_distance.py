"""Identical images, same decoder/bank, cold cache each repetition."""
import json,sys,time,statistics
from pathlib import Path
import cv2
from grid114.reward_preview import RewardReader, clear_crop, currency_gate
from grid114.currency_v7 import raid_review
from grid114.glyph_distance import GlyphDistance
from grid114.result_grid_replay import grid

def run(paths):
    report=[]
    for p in paths:
        frame=cv2.imread(str(p)); assert frame is not None,p
        r=RewardReader(); crops=[]
        for row in grid(frame):
            for x,y,w,h in row:
                label,conf,corr=r.classify(frame[y:y+h,x:x+w])
                if currency_gate(label,conf,corr):
                    crops.append((label,frame[y+round(.67*h):y+h,x+2:x+w-2]))
        def read(distance):
            out=[]
            for label,crop in crops:
                if not clear_crop(crop):
                    out.append((label,None));continue
                a=raid_review(crop,r.bank,label,distance=distance)
                b=raid_review(cv2.convertScaleAbs(crop,alpha=.94),r.bank,label,distance=distance) if a[0] is not None else None
                out.append((label,a,b))
            return out
        timings=[[],[]]; outputs=[None,None]; hits=misses=0
        for repeat in range(2):
            for i in ([0,1] if repeat==0 else [1,0]):
                t=time.perf_counter(); distance=GlyphDistance(r.bank) if i else None
                out=read(distance);timings[i].append((time.perf_counter()-t)*1000)
                if outputs[i] is None:outputs[i]=out
                assert outputs[i]==out
                if distance:hits,misses=distance.hits,distance.misses
        assert outputs[0]==outputs[1],p
        report.append(dict(file=Path(p).name,crops=len(crops),baseline_ms=round(statistics.median(timings[0]),2),candidate_ms=round(statistics.median(timings[1]),2),hits=hits,misses=misses,exact_parity=True))
        print(report[-1],flush=True)
    return report

if __name__=='__main__':
    report=run(sys.argv[1:]);Path('developer/glyph_distance_benchmark.json').write_text(json.dumps(report,indent=2))
