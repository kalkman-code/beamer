"""Non-prompting session checks and Apple's Control+Command+Q lock shortcut.

Only Q events are posted; modifier ownership held by physical or remote input is untouched.
The screen-lock dictionary key follows Chromium's lock-screen check; it is absent unlocked.
"""

import logging
import os

LOGGER = logging.getLogger("Beamer")


def _quartz(quartz):
    if quartz is not None:
        return quartz
    import Quartz
    return Quartz


def session_safe(quartz=None):
    try:
        quartz = _quartz(quartz)
        state = quartz.CGSessionCopyCurrentDictionary()
        if not state:
            return False
        return (state.get(getattr(quartz, "kCGSessionOnConsoleKey", "kCGSSessionOnConsoleKey")) is True
                and state.get(getattr(quartz, "kCGSessionLoginDoneKey", "kCGSessionLoginDoneKey")) is True
                and state.get(getattr(quartz, "kCGSessionUserIDKey", "kCGSSessionUserIDKey")) == os.getuid()
                and not state.get("CGSSessionScreenIsLocked", False))
    except Exception:
        return False


def lock_desktop(quartz=None):
    try:
        quartz = _quartz(quartz)
        if not session_safe(quartz) or quartz.CGPreflightPostEventAccess() is not True:
            return False
        from input_injector_mac import INJECTED_MARK
        down = quartz.CGEventCreateKeyboardEvent(None, 12, True)
        up = quartz.CGEventCreateKeyboardEvent(None, 12, False)
        if down is None or up is None:
            return False
        flags = quartz.kCGEventFlagMaskControl | quartz.kCGEventFlagMaskCommand
        for event in (down, up):
            quartz.CGEventSetFlags(event, flags)
            quartz.CGEventSetIntegerValueField(event, quartz.kCGEventSourceUserData, INJECTED_MARK)
        try:
            quartz.CGEventPost(quartz.kCGHIDEventTap, down)
        finally:
            quartz.CGEventPost(quartz.kCGHIDEventTap, up)
        return True
    except Exception:
        LOGGER.warning("Could not post the desktop lock shortcut", exc_info=True)
        return False
