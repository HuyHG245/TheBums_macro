"""Presentation-only wording. Never used for parser tokens, health state or logs."""
import re

TERMS = {'HUD':'in-game screen','ROI':'detection area','OCR':'text recognition',
         'DPI':'display scaling','Watchdog':'background monitor','ONNX':'AI model runtime'}
PATTERN = re.compile(r'\b(?:'+ '|'.join(map(re.escape,TERMS))+r')\b')


def screen_label(value):
    return PATTERN.sub(lambda m:TERMS[m.group(0)],str(value))
