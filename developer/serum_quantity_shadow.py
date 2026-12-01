"""Offline-only candidate: read Female Serum quantity on an already located grid.
The reference comes from one user-labelled screenshot; not a runtime detector.
"""
from pathlib import Path
import cv2
from grid114.perks import number

REFERENCE=Path(__file__).resolve().parents[1]/'image/loot_female_serum_result_alt.png'

def icon_score(tile, reference):
    if tile.ndim!=3 or tile.shape[2]!=3 or min(tile.shape[:2])<20:
        return 0.0
    normalized=cv2.resize(tile,(70,70),interpolation=cv2.INTER_AREA)
    return float(cv2.matchTemplate(normalized[:52],reference,cv2.TM_CCOEFF_NORMED).max())

def serum_quantity(tile, reference, bank):
    if icon_score(tile,reference)<.95:return None
    first=number(tile,bank)
    if type(first) is not int or first<=0:return None
    second=number(cv2.convertScaleAbs(tile,alpha=.94),bank)
    return first if first==second else None
