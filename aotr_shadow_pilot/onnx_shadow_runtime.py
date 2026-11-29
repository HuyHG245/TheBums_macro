"""Research-only ONNX CPU backend. No PyTorch or action path."""
from dataclasses import dataclass
from pathlib import Path
from math import isfinite
import csv, json, hashlib
import numpy as np
import cv2
from PIL import Image
import onnxruntime as ort
ROOT=Path(__file__).resolve().parent/'runtime'
LABELS=['__background__','loot_body','loot_defence','loot_offence','loot_scroll','loot_support']
def feature(a):
 # color-spatial template, not the macro's production OpenCV implementation
 rgb=cv2.resize(a,(12,12),interpolation=cv2.INTER_AREA).astype(np.float32)/255
 hsv=cv2.cvtColor(a,cv2.COLOR_RGB2HSV); h,s,v=cv2.split(hsv); mask=(s>65)&(v>65); hist=np.bincount((h[mask]//15).astype(int),weights=(s[mask]/255),minlength=12).astype(np.float32); hist/=max(hist.sum(),1)
 x=np.r_[rgb.ravel()/np.sqrt(rgb.size),hist*.55]; return x/(np.linalg.norm(x)+1e-8)
ROUTES={'retry':{'mission_results','raid_results'},'terminal':{'mission_results'},'loot':{'mission_rewards','raid_rewards'}}
LABEL_MAP={'retry':['other','retry'],'terminal':['mission_completed','mission_failed','other'],'loot':LABELS}
DISABLED={'reconnect','chest','finish','raid_terminal','serum','vessel'}
@dataclass(frozen=True)
class Observation:
 task:str
 label:str|None
 confidence:float|None
 reason:str
 production_override:bool=False

class ResearchModels:
 def __init__(self,root=ROOT,model_root=None,threads=2,spin=False):
  if type(threads) is not int or not 1<=threads<=4 or type(spin) is not bool:raise ValueError("invalid session configuration")
  self.threads=threads;self.spin=spin
  self.root=Path(root); self.model_root=Path(model_root) if model_root else ROOT.parent/'onnx_research'; self.models={}; self.bank=None
 def load(self,task):
  if task not in ROUTES:raise ValueError('disabled task')
  if task not in self.models:
   metadata=json.loads((self.model_root/'metadata.json').read_text())[task]
   path=self.model_root/f'{task}.onnx'
   expected=[1,3,48,48] if task=='loot' else [1,3,32,128]
   if metadata.get('research_only') is not True or metadata.get('onnx_status')!='parity_pass' or metadata.get('labels')!=LABEL_MAP[task] or metadata.get('shape')!=expected or metadata.get('confidence_threshold')!=.98 or metadata.get('onnx_sha256')!=hashlib.sha256(path.read_bytes()).hexdigest():raise ValueError('model metadata/hash mismatch')
   options=ort.SessionOptions(); options.intra_op_num_threads=self.threads; options.inter_op_num_threads=1
   options.execution_mode=ort.ExecutionMode.ORT_SEQUENTIAL
   options.add_session_config_entry("session.intra_op.allow_spinning", "1" if self.spin else "0")
   options.add_session_config_entry("session.inter_op.allow_spinning", "0")
   m=ort.InferenceSession(str(path),sess_options=options,providers=['CPUExecutionProvider'])
   inputs=m.get_inputs(); outputs=m.get_outputs()
   if len(inputs)!=1 or inputs[0].name!='image' or inputs[0].shape!=expected or inputs[0].type!='tensor(float)' or len(outputs)!=1 or outputs[0].name!='logits' or outputs[0].shape!=[1,len(LABEL_MAP[task])] or outputs[0].type!='tensor(float)':raise ValueError('model IO mismatch')
   self.models[task]=m
  return self.models[task]
 def template(self,a):
  if self.bank is None:
   with (self.root/'manifest.csv').open() as fh:rows=[r for r in csv.DictReader(fh) if r['split']=='train' and r['exact_duplicate']=='0']
   fs=[feature(np.asarray(Image.open(self.root/r['image']).convert('RGB').resize((48,48),Image.Resampling.BILINEAR))) for r in rows]; self.bank=(np.array(fs),np.array([LABELS.index(r['label']) for r in rows]))
  f,labels=self.bank;s=f@feature(a);k=labels[s.argmax()];margin=s.max()-s[labels!=k].max();return LABELS[k],float(s.max()),float(margin)
 def predict_details(self,task,roi):
  size=(48,48) if task=='loot' else (128,32); a=np.asarray(Image.fromarray(roi,'RGB').resize(size,Image.Resampling.BILINEAR)); x=np.ascontiguousarray(a.transpose(2,0,1)[None],dtype=np.float32)/np.float32(255)
  logits=self.load(task).run(['logits'],{'image':x})[0][0]
  if logits.shape!=(len(LABEL_MAP[task]),) or not np.isfinite(logits).all():raise ValueError('invalid logits')
  pr=np.exp(logits-logits.max()); pr/=pr.sum(); idx=int(pr.argmax()); label=LABEL_MAP[task][idx]; conf=float(pr[idx])
  guarded=label; guard=None
  if task=='loot':
   tl,sim,margin=self.template(a)
   guard=dict(label=tl,similarity=sim,margin=margin)
   if tl!=label or sim<.96 or margin<.035:guarded='other'
  return dict(raw_label=label,confidence=conf,guarded_label=guarded,guard=guard,probabilities=[float(v) for v in pr],logits=[float(v) for v in logits])
 def predict(self,task,roi):
  d=self.predict_details(task,roi);self.last_prediction_details=d;return d['guarded_label'],d['confidence']

def observe(models,task,context,roi,cv_uncertain,enabled=False):
 def reject(reason):return Observation(task,None,None,reason)
 if enabled is not True:return reject('shadow_disabled')
 if task in DISABLED:return reject('candidate_disabled')
 if task not in ROUTES:return reject('unsupported_task')
 if context not in ROUTES[task]:return reject('context_mismatch')
 if cv_uncertain is not True:return reject('opencv_not_uncertain')
 if not isinstance(roi,np.ndarray) or roi.dtype!=np.uint8 or roi.ndim!=3 or roi.shape[2]!=3 or min(roi.shape[:2])<8 or max(roi.shape[:2])>2048:return reject('invalid_roi')
 try:
  label,conf=models.predict(task,roi)
  if (label not in LABEL_MAP[task] and label!='other') or not isfinite(conf) or not 0<=conf<=1:return reject('invalid_prediction')
  if conf<.98 or label in ('other','__background__'):return reject('abstain')
  return Observation(task,label,conf,'research_only')
 except Exception:return reject('inference_error')
