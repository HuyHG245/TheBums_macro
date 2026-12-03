"""Offline macro tools. The production parser is injected; no second script grammar,
input hooks, capture, network, or production runtime calls belong here.
"""
from collections import deque
from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import tempfile
import time


class StudioError(ValueError):
    pass


LABELS = dict(press='Press key', doubletap='Press key twice', down='Hold key down',
              up='Release key', hold='Hold key', wait='Wait', strafe='Repeat dash',
              directional_dash='Directional dash', spam='Repeat key', click='Click',
              move='Move pointer', moverel='Move pointer by distance', imgclick='Find and click picture',
              waitimage='Wait for picture', native_wait='Wait for built-in game action',
              native_freechest='Open free chest', retry='Wait for next round', trackloot='Track loot',
              openchest='Open chest', addwin='Count completed round', addlose='Count failed round',
              addmission='Count mission', addraid='Count raid', log='Write log message',
              status='Show status', repeat='Repeat actions', if_='If picture condition', native='Built-in action')
LABELS['if'] = LABELS.pop('if_')


def action_name(node):
    return LABELS.get(node[0], 'Script command')


def walk(nodes, depth=0):
    for n in nodes:
        yield n, depth
        if n[0] == 'repeat':
            yield from walk(n[2], depth+1)
        elif n[0] == 'if':
            yield from walk(n[2], depth+1)
            yield from walk(n[3], depth+1)


@dataclass(frozen=True)
class Block:
    start: int  # zero-based, inclusive
    end: int    # exclusive
    node: tuple


class Workflow:
    """Lossless text-backed editor. Moves complete top-level blocks, including nested
    code and internal comments. Metadata remains untouched. All edits reparse atomically.
    """
    def __init__(self, text, parser, strip_comment, header_pattern):
        self.parser, self.strip_comment, self.header_pattern = parser, strip_comment, header_pattern
        self._load(text)

    def _load(self, text):
        meta, nodes, errors = self.parser(text)
        if errors:
            raise StudioError(f'Line {errors[0][0]}: {errors[0][1]}')
        if 'recording' in meta:
            raise StudioError('Use Recording Timeline for a lossless recording.')
        lines = text.splitlines(keepends=True)
        blocks = []
        for node in nodes:
            start = node[-1]-1
            end = start+1
            if node[0] in ('repeat', 'if'):
                depth = 1
                while end < len(lines) and depth:
                    code = self.strip_comment(lines[end])
                    if code:
                        if self.header_pattern.match(code):
                            raise StudioError('A block contains metadata. Edit it in the script editor first.')
                        cmd = code.split()[0].lower()
                        depth += (cmd in ('repeat','if')) - (cmd == 'end')
                    end += 1
                if depth:
                    raise StudioError('Incomplete action block.')
            blocks.append(Block(start,end,node))
        self.text, self.lines, self.nodes, self.blocks = text, lines, nodes, blocks

    def source(self, index):
        b = self.blocks[index]
        return ''.join(self.lines[b.start:b.end])

    def _check_action_text(self, text):
        if any(self.header_pattern.match(self.strip_comment(line)) for line in text.splitlines()):
            raise StudioError('Change macro information in the script editor, not an action.')

    def replace(self, index, text):
        self._check_action_text(text)
        b = self.blocks[index]
        self._load(''.join(self.lines[:b.start]) + self._line(text) + ''.join(self.lines[b.end:]))

    @staticmethod
    def _line(text):
        return text + ('\n' if text and not text.endswith(('\n','\r')) else '')

    def add(self, text, index=None):
        self._check_action_text(text)
        end = len(self.lines) if index is None else self.blocks[index].start
        self._load(self._line(''.join(self.lines[:end])) + self._line(text) + ''.join(self.lines[end:]))

    def move(self, index, direction):
        if direction not in (-1,1) or not 0 <= index+direction < len(self.blocks):
            return False
        lo = min(index,index+direction)
        a,b = self.blocks[lo:lo+2]
        # Do not move actions across intervening metadata.
        if any(self.header_pattern.match(self.strip_comment(s)) for s in self.lines[a.end:b.start]):
            raise StudioError('Cannot move an action across macro information.')
        self._load(''.join(self.lines[:a.start]) + self._line(''.join(self.lines[b.start:b.end])) +
                   ''.join(self.lines[a.end:b.start]) + self._line(''.join(self.lines[a.start:a.end])) +
                   ''.join(self.lines[b.end:]))
        return True

    def delete(self, index):
        self.replace(index, '')


def condition_value(cond, pictures):
    """Three-valued logic: unobserved images are not assumed absent."""
    op = cond[0]
    if op == 'find': return pictures.get(cond[1])
    a = condition_value(cond[1], pictures)
    if op == 'not': return None if a is None else not a
    b = condition_value(cond[2], pictures)
    if op == 'and': return False if False in (a,b) else True if a is True and b is True else None
    if op == 'or': return True if True in (a,b) else False if a is False and b is False else None
    raise StudioError('Unsupported condition')


@dataclass
class _Frame:
    nodes: list
    index: int = 0
    remaining: int = 1


class ScriptDebugger:
    """Bounded simulation; no real input or native action execution. Unknown branches
    pause for an explicit assumption. Indefinite loops are deliberately capped.
    """
    def __init__(self, nodes, limit=10000):
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise StudioError('Invalid simulation limit')
        self.nodes, self.limit = nodes, limit
        self.breakpoints = set()
        self.lines = {n[-1] for n,_ in walk(nodes)}
        self.reset()

    def reset(self):
        self.stack = [_Frame(self.nodes)]
        self.steps = 0
        self.wait_min = self.wait_max = 0.
        self.history = deque(maxlen=500)
        self.pictures = {}
        self.stop_reason = None
        self.held = set()

    def next_node(self):
        while self.stack and not self.stop_reason:
            f = self.stack[-1]
            if f.index < len(f.nodes): return f.nodes[f.index]
            f.remaining -= 1
            if f.remaining > 0 and f.nodes: f.index = 0
            else: self.stack.pop()
        return None

    def toggle(self, line):
        if line not in self.lines: raise StudioError('Select a command line')
        if line in self.breakpoints: self.breakpoints.remove(line)
        else: self.breakpoints.add(line)

    def step(self, assume=None):
        n = self.next_node()
        if n is None: return self.stop_reason or 'finished'
        if self.steps >= self.limit:
            self.stop_reason = 'Simulation limit reached'; return self.stop_reason
        op = n[0]
        decision = condition_value(n[1], self.pictures) if op == 'if' else None
        if op == 'if' and decision is None:
            if type(assume) is not bool: return 'Choose condition result'
            decision = assume
        if op == 'repeat' and n[1] is None:
            # An unbounded loop cannot be declared completed by a dry run.
            self.stop_reason = 'Open-ended repeat: simulation stopped before loop'; return self.stop_reason
        self.stack[-1].index += 1
        self.steps += 1
        outcome = 'Simulated'
        if op == 'if':
            self.stack.append(_Frame(n[2] if decision else n[3]))
            outcome = 'Condition assumed true' if decision else 'Condition assumed false'
        elif op == 'repeat':
            if n[2]: self.stack.append(_Frame(n[2], remaining=n[1]))
        elif op == 'wait':
            self.wait_min += n[1]; self.wait_max += n[2]
        elif op == 'hold':
            self.wait_min += n[2]; self.wait_max += n[2]
        elif op == 'down': self.held.add(n[1])
        elif op == 'up': self.held.discard(n[1])
        elif op == 'directional_dash':
            duration = max(0,n[2]-1)*n[3]; self.wait_min += duration; self.wait_max += duration
        elif op == 'retry':
            self.stop_reason = 'Next round boundary'; outcome = 'Stopped at next round (no real input)'
        elif op in ('native','native_wait','native_freechest','trackloot','openchest','addwin','addlose','addmission','addraid','imgclick','waitimage','spam','strafe'):
            outcome = 'Not executed; requires live game or input'
        self.history.append((self.steps,n[-1],action_name(n),outcome))
        return 'stepped'

    def advance(self, budget=100):
        if type(budget) is not int or not 1 <= budget <= 1000: raise StudioError('Invalid step budget')
        for _ in range(budget):
            n = self.next_node()
            if n is None: return self.stop_reason or 'finished'
            if n[-1] in self.breakpoints: return 'Pause point reached'
            result = self.step()
            if result != 'stepped': return result
        return self.stop_reason or ('finished' if self.next_node() is None else 'Step budget reached')


class VersionHistory:
    """Local-only snapshots of overwritten macro files; content-addressed and bounded.
    Does not modify live scripts or delete older files automatically.
    """
    MAX_BYTES = 32*1024*1024
    def __init__(self, directory, filename):
        key = hashlib.sha256(str(filename).casefold().encode('utf-8')).hexdigest()
        self.folder = Path(directory)/key

    def entries(self):
        return sorted((p for p in self.folder.glob('*.tbmacro') if p.stem.split('-',1)[0].isdigit() and len(p.stem.split('-',1)[-1])==64 and not p.is_symlink()), key=lambda p:p.name, reverse=True)[:100]

    def capture(self, source):
        source = Path(source)
        if not source.is_file(): return None
        with source.open('rb') as f: raw = f.read(self.MAX_BYTES+1)
        if len(raw) > self.MAX_BYTES: raise StudioError('Macro exceeds history size limit')
        digest = hashlib.sha256(raw).hexdigest()
        for p in self.entries():
            if p.name.endswith('-'+digest+'.tbmacro'): return p
        if len(self.entries()) >= 100: raise StudioError('Local history is full; archive old snapshots before saving')
        self.folder.mkdir(parents=True,exist_ok=True)
        target = self.folder/f'{time.time_ns()}-{digest}.tbmacro'
        fd, tmp = tempfile.mkstemp(dir=self.folder,prefix='.snapshot-')
        try:
            with os.fdopen(fd,'wb') as f: f.write(raw); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,target)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        return target

    def read(self, entry):
        entry = Path(entry)
        if entry not in self.entries() or entry.is_symlink(): raise StudioError('Invalid history entry')
        with entry.open('rb') as f: raw=f.read(self.MAX_BYTES+1)
        if len(raw)>self.MAX_BYTES or hashlib.sha256(raw).hexdigest()!=entry.stem.split('-',1)[-1]:
            raise StudioError('History file failed integrity check')
        return raw.decode('utf-8-sig')
