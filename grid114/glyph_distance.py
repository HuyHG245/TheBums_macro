"""Exact-feature memoization for the retained glyph decoder. No model changes."""
from collections import OrderedDict
import numpy as np

class GlyphDistance:
    def __init__(self, bank, capacity=2048):
        if type(capacity) is not int or capacity < 1:
            raise ValueError('positive cache capacity required')
        self.capacity = capacity
        self.bank = {k: np.array(v, copy=True) for k,v in bank.items()}
        for v in self.bank.values():
            v.setflags(write=False)
        self.mask_sums = {k: v[:,216:432].sum(1) for k,v in self.bank.items()}
        self.cache = OrderedDict()
        self.hits = self.misses = 0

    def __call__(self, p, c):
        key = (p.dtype.str, p.tobytes())
        distances = self.cache.get(key)
        if distances is None:
            distances = {}
            self.cache[key] = distances
            if len(self.cache) > self.capacity:
                self.cache.popitem(last=False)
        else:
            self.cache.move_to_end(key)
        if c in distances:
            self.hits += 1
            return distances[c]
        self.misses += 1
        q = self.bank[c]
        a,b = p[216:432],q[:,216:432]
        dice = 1-(2*np.minimum(a,b).sum(1)+1e-5)/(a.sum()+self.mask_sums[c]+1e-5)
        d = float(np.min(.58*np.mean(abs(p[:216]-q[:,:216]),axis=1)+.28*dice+np.sum(abs(p[-3:]-q[:,-3:])*[.09,.20,.15],axis=1)))
        distances[c] = d
        return d
