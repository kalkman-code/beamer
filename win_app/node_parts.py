"""Receiver platform adapters without capture, sender, update or settings surfaces."""

import os
import sys
from types import SimpleNamespace


def load():
    if sys.platform.startswith('linux'):
        import linux_stand_ins
        if os.environ.get('XDG_SESSION_TYPE', '').lower() == 'x11' or (os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY')):
            import inject_x11
            import desktop_x11
            import clipboard_x11
            return SimpleNamespace(injector=inject_x11, desktop=desktop_x11, clipboard=clipboard_x11,
                                   unlock=linux_stand_ins.unlock)
        import inject_portal
        import desktop_portal
        import clipboard_portal
        return SimpleNamespace(injector=inject_portal, desktop=desktop_portal, clipboard=clipboard_portal,
                               unlock=linux_stand_ins.unlock)
    import input_injector
    import desktop_win
    import clipboard_win
    import unlock_win
    return SimpleNamespace(injector=input_injector, desktop=desktop_win, clipboard=clipboard_win, unlock=unlock_win)
