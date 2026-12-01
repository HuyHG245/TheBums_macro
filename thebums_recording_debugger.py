"""Input-free deterministic recording debugger. Breakpoints stop before events."""
from thebums_recording import KEY_MSG, BUTTONS, RecordingError

class RecordingDebugger:
    def __init__(self, recording):
        self.recording = recording
        self.breakpoints = set()
        self.reset()

    def reset(self):
        self.index = self.elapsed_ms = 0
        self.keys = set()
        self.buttons = set()
        self.pointer = None

    @property
    def done(self):
        return self.index == len(self.recording.events)

    def toggle_breakpoint(self, index):
        if type(index) is not int or not 0 <= index < len(self.recording.events):
            raise RecordingError('Breakpoint outside recording')
        if index in self.breakpoints:
            self.breakpoints.remove(index)
            return False
        self.breakpoints.add(index)
        return True

    def step(self):
        if self.done:return None
        event = self.recording.events[self.index]
        if event.message in KEY_MSG:
            key = event.key()
            if event.message in (0x100, 0x104):self.keys.add(key)
            else:self.keys.remove(key)
        else:
            self.pointer = event.xy()
            if event.message in BUTTONS:
                button, down = BUTTONS[event.message]
                if down:self.buttons.add(button)
                else:self.buttons.remove(button)
        self.index += 1
        self.elapsed_ms = event.elapsed_ms
        return event

    def advance(self, limit=1000):
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise RecordingError('Invalid debugger step budget')
        for _ in range(limit):
            if self.done:return 'finished'
            if self.index in self.breakpoints:return 'breakpoint'
            self.step()
        return 'finished' if self.done else 'budget'

    def snapshot(self):
        return {'next_index':self.index, 'total':len(self.recording.events),
                'elapsed_ms':self.elapsed_ms, 'held_keys':tuple(sorted(self.keys)),
                'held_buttons':tuple(sorted(self.buttons)), 'pointer':self.pointer,
                'done':self.done}
