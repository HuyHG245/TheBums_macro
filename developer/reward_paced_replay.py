"""Development-only paced replay of existing recordings; no game input or capture."""
import argparse,json,time
from pathlib import Path
import cv2
from grid114.reward_preview import RewardReader, RewardObserver

CASES=(('raid','Screen Recording 2026-11-29 195238.mp4','Female Raid',129.5,135.5),
       ('mission_initial','demo_macro (1).mp4','Shiki',0.,6.),
       ('mission_final','demo_macro (1).mp4','Shiki',153.,157.))

def main():
    p=argparse.ArgumentParser();p.add_argument('--data-dir',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--segment',choices=[c[0] for c in CASES]);a=p.parse_args()
    cv2.setNumThreads(2)
    results=json.loads(a.output.read_text())['results'] if a.output.exists() else []
    for name,file,family,begin,end in CASES:
        if a.segment and a.segment!=name:continue
        cap=cv2.VideoCapture(str(a.data_dir/file));assert cap.isOpened();fps=cap.get(cv2.CAP_PROP_FPS)
        frames=[]
        try:
            for i in range(round((end-begin)*2)+1):
                source_time=begin+i*.5;index=round(source_time*fps)
                cap.set(cv2.CAP_PROP_POS_FRAMES,index);ok,im=cap.read()
                assert ok and int(cap.get(cv2.CAP_PROP_POS_FRAMES))==index+1
                frames.append((source_time,im))
        finally:cap.release()
        reader=RewardReader(family=family);ready=[];log=[]
        observer=RewardObserver(log.append,lambda:reader,on_finish=lambda m,v:ready.append((m,v)))
        started=time.monotonic();lag=[]
        try:
            for t,im in frames:
                due=started+t-begin;time.sleep(max(0.,due-time.monotonic()))
                now=time.monotonic();lag.append((now-due)*1000)
                observer.submit(im,1,now,trusted_capture=True)
            seal_start=time.monotonic();assert observer.request_finish(1)
            seal_ms=(time.monotonic()-seal_start)*1000
            observer.close();observer.thread.join(30);assert not observer.thread.is_alive()
            assert len(ready)==1
            report=dict(segment=name,source_start=begin,source_end=end,interval=.5,attempted=len(frames),result=ready[0][1],seal_call_ms=round(seal_ms,3),max_producer_lag_ms=round(max(lag),3),diagnostics=observer.diagnostics)
            results=[r for r in results if r['segment']!=name]+[report];a.output.write_text(json.dumps(dict(scope='selected development video windows; paced in Linux, not a Windows benchmark or independent accuracy test',results=results),indent=2),encoding='utf-8')
            print(json.dumps(report),flush=True)
        finally:observer.close();observer.thread.join(30)
if __name__=='__main__':main()
