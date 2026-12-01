"""Compare original and cached HUD observations using local video; no inputs."""
import argparse, json, time, zipfile, types
from pathlib import Path
import cv2
from raid_vision import ColossalHUD


def main():
    p=argparse.ArgumentParser();p.add_argument('--baseline',type=Path,required=True);p.add_argument('--video',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    cv2.setNumThreads(2)
    old=types.ModuleType('old_raid_vision')
    with zipfile.ZipFile(a.baseline) as z:
        name=next(n for n in z.namelist() if n.endswith('/raid_vision.py'));exec(compile(z.read(name),name,'exec'),old.__dict__)
    root=Path(__file__).resolve().parents[1]
    templates={k:{'normal':cv2.imread(str(root/'image'/file))} for k,file in (
        ('form2','colossal_form2.png'),('form3','colossal_form3.png'),('heat_ready','colossal_heat_ready.png'),('seismic_local','colossal_seismic_ready.png'))}
    assert all(v['normal'] is not None for v in templates.values())
    cap=cv2.VideoCapture(str(a.video));assert cap.isOpened();fps=cap.get(cv2.CAP_PROP_FPS)
    frames=[]
    try:
        for seconds in [2,8,16,25,35,50,65,80,100,120,130]:
            i=round(seconds*fps);cap.set(cv2.CAP_PROP_POS_FRAMES,i);ok,frame=cap.read();assert ok;frames.append((seconds,frame))
    finally:cap.release()
    result=[]
    for method in ('observe','observe_skills'):
        before=old.ColossalHUD(templates);after=ColossalHUD(templates)
        for seconds,frame in frames:
            # Force reacquisition to exercise cache; this is not normal gameplay timing.
            before.geometry=after.geometry=None
            t=time.perf_counter();x=getattr(before,method)(frame);ms1=(time.perf_counter()-t)*1000
            t=time.perf_counter();y=getattr(after,method)(frame);ms2=(time.perf_counter()-t)*1000
            result.append(dict(seconds=seconds,method=method,baseline=x,candidate=y,geometry_equal=before.geometry==after.geometry,exact=x==y and before.geometry==after.geometry,baseline_ms=round(ms1,2),candidate_ms=round(ms2,2)))
    report=dict(scope='development video samples; forced geometry reacquisition; single paired measurement, not Windows benchmark',samples=result,exact=sum(x['exact'] for x in result),total=len(result),baseline_ms=sum(x['baseline_ms'] for x in result),candidate_ms=sum(x['candidate_ms'] for x in result))
    a.output.write_text(json.dumps(report,indent=2));print({k:v for k,v in report.items() if k!='samples'});assert report['exact']==report['total']
if __name__=='__main__':main()
