"""Offline paired replay. No capture, mouse, game or live CPU benchmark.
Pass saved local frames; never writes images or paths into the report.
"""
import argparse, json, statistics, time
from pathlib import Path
import cv2
from thebums_universal_reconnect import title_anchor, modal_present


def run(paths, repeats=5):
    cv2.setNumThreads(1)
    frames=[cv2.imread(str(p)) for p in paths]
    if any(f is None for f in frames):raise ValueError('Unreadable frame')
    frames=[cv2.resize(f,(1920,1080)) if f.shape[:2]!=(1080,1920) else f for f in frames]
    old=[];new=[];cold=[];warm=[];parity=0;positives=0
    for frame in frames:
        expected=title_anchor(frame) is not None
        positives+=int(expected)
        for n in range(repeats):
            # New identity for each replay; same owned immutable frame within
            # each triple. Baseline calls identical detector 3x without reuse.
            f=frame.copy();f.setflags(write=False)
            def baseline():
                start=time.perf_counter();r=[title_anchor(f) is not None for _ in range(3)]
                old.append((time.perf_counter()-start)*1000);return r
            def candidate():
                start=time.perf_counter();r=modal_present(f);mid=time.perf_counter()
                a=[r,modal_present(f),modal_present(f)];end=time.perf_counter()
                cold.append((mid-start)*1000);warm.append((end-mid)*1000);new.append((end-start)*1000);return a
            if n%2: b=candidate();a=baseline()
            else:a=baseline();b=candidate()
            assert a==b==[expected]*3
            parity+=3
    med=lambda a:round(statistics.median(a),4)
    return dict(workload='three queries on each identical immutable captured frame; v1.5.4 uncached detector vs v1.5.5 cache; not representative of all runtime calls',resolution=[1920,1080],opencv_threads=1,frames=len(frames),positive_frames=positives,repeats_per_frame=repeats,decision_parity=parity,baseline_triple_median_ms=med(old),candidate_triple_median_ms=med(new),candidate_first_median_ms=med(cold),candidate_two_cached_median_ms=med(warm),limits='Same local fixtures used in regression; no new independent samples. No Windows input, FPS, full foreground tick, v1.5.2 live timing or raid duration measured.')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('frames',nargs='+',type=Path);parser.add_argument('--repeats',type=int,default=5);args=parser.parse_args()
    print(json.dumps(run(args.frames,args.repeats),indent=2))
