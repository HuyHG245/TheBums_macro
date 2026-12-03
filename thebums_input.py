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
