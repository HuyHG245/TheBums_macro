"""Shared positioned click sequence, derived from the original macro click.

Visual recognition belongs to the caller. No hover-sensitive matching occurs
between movement and click. The caller supplies optional live safety checks.
"""
class InputRejected(RuntimeError):
    def __init__(self, message, *, dispatched=False):
        super().__init__(message)
        self.dispatched = dispatched


def prepare_pointer(api, x, y, *, sleep, guard=lambda: None,
                    pointer_safe=None, geometry_safe=None, settle=.08, after_nudge=.05):
    """Shared movement phase; legacy click bursts can retain their pacing."""
    def verify(px, py):
        guard()
        if geometry_safe is not None and not geometry_safe():
            raise InputRejected('window geometry changed')
        if pointer_safe is not None and not pointer_safe(px, py):
            raise InputRejected('cursor or Roblox window changed')
    guard()
    if x is not None:
        if api.moveTo(x, y) is False:
            raise InputRejected('pointer move rejected')
        sleep(settle)
        verify(x, y)
        if api.moveRel(1, 0) is False:
            raise InputRejected('pointer nudge rejected')
        sleep(after_nudge)
        verify(x+1, y)
    else:
        guard()


def dispatch_click(api, *, button='left'):
    result = api.click() if button == 'left' else api.click(button=button)
    if result is False:
        raise InputRejected('click rejected or unconfirmed', dispatched=True)
    return True


def positioned_click(api, x, y, *, button='left', sleep, guard=lambda: None,
                     pointer_safe=None, geometry_safe=None, settle=.08, after_nudge=.05):
    """Move, settle 80ms, nudge 1px, settle 50ms, dispatch exactly once.

    A successful return means input was dispatched, not accepted by the game.
    Never automatically replay an uncertain paid action.
    """
    prepare_pointer(api,x,y,sleep=sleep,guard=guard,pointer_safe=pointer_safe,
                    geometry_safe=geometry_safe,settle=settle,after_nudge=after_nudge)
    guard()
    return dispatch_click(api,button=button)


class RecordingDesktopInput:
    """Checked Win32 SendInput for lossless down/up and injected cursor motion.

    Uses the same input mechanism as the native desktop backend, without its
    automatic focus activation or per-call pauses. No posted window messages.
    """
    def __init__(self, user32, width, height):
        import ctypes as c
        from ctypes import wintypes as w
        class Mouse(c.Structure):
            _fields_ = [('dx',c.c_int32),('dy',c.c_int32),('data',c.c_uint32),('flags',c.c_uint32),('time',c.c_uint32),('extra',c.c_size_t)]
        class Key(c.Structure):
            _fields_ = [('vk',c.c_uint16),('scan',c.c_uint16),('flags',c.c_uint32),('time',c.c_uint32),('extra',c.c_size_t)]
        class Hardware(c.Structure):
            _fields_ = [('msg',c.c_uint32),('lo',c.c_uint16),('hi',c.c_uint16)]
        class Payload(c.Union):
            _fields_ = [('mouse',Mouse),('key',Key),('hardware',Hardware)]
        class Input(c.Structure):
            _fields_ = [('kind',c.c_uint32),('payload',Payload)]
        self.c,self.Mouse,self.Key,self.Input=c,Mouse,Key,Input
        self.send=user32.SendInput
        self.send.argtypes=[c.c_uint32,c.POINTER(Input),c.c_int]
        self.send.restype=c.c_uint32
        self.width,self.height=width,height

    @staticmethod
    def normalize(value, extent):
        if not 0<=value<extent:raise InputRejected('mouse coordinate outside monitor')
        return min(65535,(value*65536+extent-1)//extent)

    def _send(self, event):
        if self.send(1,self.c.byref(event),self.c.sizeof(event))!=1:
            raise InputRejected('Windows SendInput rejected event')

    def move(self,x,y):
        e=self.Input();e.kind=0
        e.payload.mouse=self.Mouse(self.normalize(x,self.width),self.normalize(y,self.height),0,0x8001,0,0)
        self._send(e)

    def key(self,vk,scan,flags):
        e=self.Input();e.kind=1
        # Keep recorded scan codes and extended/release flags. VK is used only
        # when no scan code was recorded.
        e.payload.key=self.Key(0 if scan else vk,scan,flags|(8 if scan else 0),0,0)
        self._send(e)

    def button(self,flags):
        e=self.Input();e.kind=0;e.payload.mouse=self.Mouse(0,0,0,flags,0,0)
        self._send(e)
