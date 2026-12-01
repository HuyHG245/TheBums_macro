"""Offline only: visual reference bank, no gameplay, webhook, or ledger writes.
References must be manually labelled. User-confirmed blue crystal tiles are treated as Gem examples.
"""
import cv2
import numpy as np
from grid114.currency_v7 import review
from grid114.perks import number

def feature(tile):
    h,w=tile.shape[:2]
    return cv2.resize(tile[round(.12*h):round(.69*h),round(.13*w):round(.87*w)],(40,32),interpolation=cv2.INTER_AREA)

def exp_color(tile):
    h,w=tile.shape[:2]
    roi=tile[round(.25*h):round(.62*h),round(.25*w):round(.75*w)]
    hsv=cv2.cvtColor(roi,cv2.COLOR_BGR2HSV)
    hue=hsv[:,:,0][(hsv[:,:,1]>35)&(hsv[:,:,2]>100)]
    if len(hue)<max(8,.02*roi.shape[0]*roi.shape[1]):return None
    purple=float(np.mean((hue>=125)&(hue<=155)))
    blue=float(np.mean((hue>=85)&(hue<=120)))
    if purple>=.90:return 'purple_exp'
    if blue>=.90:return 'blue_exp'
    return None

class VisualGate:
    def __init__(self, refs, minimum=.88, margin=.08):
        self.refs={k:np.asarray(v) for k,v in refs.items()};self.minimum=minimum;self.margin=margin
    def classify(self,tile):
        v=feature(tile)
        ranked=sorted(((max(float(cv2.matchTemplate(v,ref,cv2.TM_CCOEFF_NORMED)[0,0]) for ref in refs),k) for k,refs in self.refs.items() if len(refs)),reverse=True)
        if len(ranked)<2:return None,ranked
        exp={'purple_exp','blue_exp'}
        if ranked[0][1] in exp:
            # The two letter shapes are almost identical. Require the visual
            # match to beat all non-EXP classes, plus separate color evidence.
            color=exp_color(tile)
            other=max((s for s,k in ranked if k not in exp),default=1.)
            score=dict((k,s) for s,k in ranked).get(color,0.)
            if color==ranked[0][1] and score>=.93 and score-other>=self.margin:return color,ranked
            return None,ranked
        if ranked[0][0]<self.minimum or ranked[0][0]-ranked[1][0]<self.margin:return None,ranked
        return (None if ranked[0][1]=='other' else ranked[0][1]),ranked

def read_quantity(tile,label,bank):
    h,w=tile.shape[:2]
    if label.endswith('_perk'):
        a=number(tile,bank)
        if type(a) is not int or a<=0:return None
        b=number(cv2.convertScaleAbs(tile,alpha=.94),bank)
    else:
        crop=tile[round(.67*h):,2:-2]
        a,_=review(crop,bank)
        if type(a) is not int or a<=0:return None
        b,_=review(cv2.convertScaleAbs(crop,alpha=.94),bank)
    if type(b) is int and a==b:return a
    return None
