"""Local development replay; user data is never included in distribution."""
import argparse,json,time
from pathlib import Path
import cv2
from grid114.reward_preview import RewardReader, RewardObserver, Evidence, crop_digest

def main():
    p=argparse.ArgumentParser();p.add_argument('--data-dir',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--stage',choices=['static','video','recovered'],required=True);a=p.parse_args()
    base=a.data_dir;cv2.setNumThreads(2)
    report=json.loads(a.output.read_text()) if a.output.exists() else {'scope':'development replay, non-independent sources, no Windows gameplay'}
    rows=[]
    def save():
        report[a.stage]=rows;a.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
    if a.stage=='static':
        cases=[('114132','Female Raid',dict(gold=811250,legendary_perk=1,female_serum=2)),('133404','Female Raid',dict(gold=379500,epic_perk=2,legendary_perk=1,mythic_perk=1)),('134805','Female Raid',dict(gold=811250,epic_perk=2,mythic_perk=1)),('142047','Female Raid',dict(gold=783750,epic_perk=1,legendary_perk=1,female_serum=1)),('142158','Shiki',dict(gold=1049664,gem=154,epic_perk=1,legendary_perk=1)),('142213','Shiki',dict(gold=471086,gem=154,epic_perk=3)),('142235','Shiki',dict(gold=1059696,gem=154,epic_perk=3))]
        for suffix,family,expected in cases:
            f=base/f'image(20261130-{suffix}).png';im=cv2.imread(str(f));assert im is not None
            vals={};ms={}
            for opt in (False,True):
                r=RewardReader(family=family,optimize_glyphs=opt);t=time.perf_counter();vals[str(opt)]=r.read(im);ms[str(opt)]=round((time.perf_counter()-t)*1000,2)
            observed={k:v[0] for k,v in (vals['True'] or {}).items()};row=dict(file=f.name,expected=expected,observed=observed,exact=observed==expected,arithmetic_parity=vals['False']==vals['True'],cold_ms=ms)
            rows.append(row);save();print(row,flush=True)
    elif a.stage=='video':
        cases=[('raid','Screen Recording 2026-11-29 195238.mp4','Female Raid',[129.5,130.5,131.5]),('mission_initial','demo_macro (1).mp4','Shiki',[0.,1.,2.]),('mission_final','demo_macro (1).mp4','Shiki',[153.,154.,155.])]
        for name,file,family,times in cases:
            cap=cv2.VideoCapture(str(base/file));assert cap.isOpened();fps=cap.get(cv2.CAP_PROP_FPS);frames=[]
            try:
                for t in times:
                    index=round(t*fps);cap.set(cv2.CAP_PROP_POS_FRAMES,index);ok,im=cap.read();assert ok and int(cap.get(cv2.CAP_PROP_POS_FRAMES))==index+1;frames.append((t,index,im))
            finally:cap.release()
            r=RewardReader(family=family);old=Evidence();new=Evidence();samples=[]
            for t,index,im in frames:
                start=time.perf_counter();v=r.read(im);ms=round((time.perf_counter()-start)*1000,2);h=crop_digest(im)
                if v is not None:old.add(t,v);new.add(t,v,h)
                else:new.panel_lost(t)
                samples.append(dict(t=t,index=index,full_hash=h,values=v,read_ms=ms))
            o=RewardObserver(lambda _:None,reader_factory=lambda:r)
            try:
                for t,index,im in frames:o.submit(im,1,100+t,trusted_capture=True)
                assert o.request_finish(1);o.close();o.thread.join(20);assert not o.thread.is_alive()
                actual=o.snapshot(1)[0];row=dict(segment=name,samples=samples,baseline=old.estimates(),candidate=new.estimates(),observer=actual,parity=actual==new.estimates(),diagnostics=o.diagnostics)
                rows.append(row);save();print(name,row['baseline'],row['candidate'],actual,flush=True)
            finally:o.close()
    else:
        from collections import Counter,defaultdict
        source=base/'aotr_recovery';annotations=json.loads((source/'shadow_icon_eval_v2.json').read_text());grouped=defaultdict(Counter);metrics=defaultdict(Counter)
        for row in annotations:
            label='gem' if row['truth']=='crystal_blue' else row['truth']
            if label in ('gold','gem','epic_perk','legendary_perk','mythic_perk'):grouped[row['file']][label]+=row['quantity']
        r=RewardReader(family='Shiki')
        for file,truth in sorted(grouped.items()):
            im=cv2.imread(str(source/'images'/file));assert im is not None;t=time.perf_counter();v=r.read(im);ms=round((time.perf_counter()-t)*1000,2);actual={k:v[0] for k,v in (v or {}).items()}
            for k in set(truth)|set(actual):metrics[k]['unlabelled_prediction' if k not in truth else 'unknown' if k not in actual else 'exact' if actual[k]==truth[k] else 'wrong']+=1
            rows.append(dict(file=file,truth=dict(truth),observed=actual,read_ms=ms));report['recovered_metrics']={k:dict(v) for k,v in metrics.items()};save();print(file,actual,flush=True)
if __name__=='__main__':main()
