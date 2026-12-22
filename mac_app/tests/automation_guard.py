"""Keep Automation non-interactive for the lifetime of the Mac test process."""

from collections import Counter
import ctypes
from pathlib import Path
import traceback
import unittest


_SYMBOL = "AEDeterminePermissionToAutomateTarget"
_NAMES = (_SYMBOL, _SYMBOL.encode("ascii"))


def installed():
    return getattr(ctypes.CDLL.__getitem__, "_beamer_automation_attempts", None) is _attempts


def assert_no_requests():
    # unittest reports only the first module cleanup error. Keep every caller,
    # including requests swallowed by an adapter or made in a worker thread.
    if _attempts:
        sites = "\n".join(f"{count} at {site}" for site, count in Counter(_attempts).items())
        raise AssertionError(f"Blocked {len(_attempts)} {_SYMBOL}(ask=True)\n{sites}")


def _install():
    # CDLL uses the same lookup for library.symbol and library["symbol"]. Install
    # once even when a runner imports both tests.* and mac_app.tests.*.
    lookup = ctypes.CDLL.__getitem__
    if hasattr(lookup, "_beamer_automation_attempts"):
        return lookup._beamer_automation_attempts
    attempts = []

    def guarded_lookup(library, name):
        if name not in _NAMES:
            return lookup(library, name)

        def permission(target, event_class, event_id, ask):
            if ask:
                frames = traceback.extract_stack(limit=7)[:-1]
                attempts.append(" <- ".join(
                    f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(frames)))
                return -1744  # errAEEventWouldRequireUserConsent
            # Preserve the native silent preflight, including its ctypes signature.
            preflight = lookup(library, name)
            preflight.argtypes = getattr(permission, "argtypes", None)
            preflight.restype = getattr(permission, "restype", ctypes.c_int32)
            return preflight(target, event_class, event_id, False)

        return permission

    guarded_lookup._beamer_automation_attempts = attempts
    ctypes.CDLL.__getitem__ = guarded_lookup
    # Registered before the fixture cleanups, so this runs after them. Never
    # restore the real lookup: a queued callback may still hold a reference.
    unittest.addModuleCleanup(assert_no_requests)
    return attempts


_attempts = _install()
