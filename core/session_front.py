import ctypes
import ctypes.util
import logging
import os
import sys
import threading
import time

LOGGER = logging.getLogger("Beamer")
CHECK_SECONDS = 1.0
NOTE_SECONDS = 5.0
WTS_CONNECT_STATE = 8
WTS_ACTIVE = 0


class SessionFront:

    def __init__(self, probe=None, *, changed=None, clock=time.monotonic):
        self._probe = probe or platform_probe()
        self._changed = changed
        self._clock = clock
        self._lock = threading.Lock()
        self._front = True
        self._next_check = float("-inf")

    def __call__(self) -> bool:
        with self._lock:
            now = self._clock()
            if now < self._next_check:
                return self._front
            self._next_check = now + CHECK_SECONDS
        try:
            front = self._probe()
        except Exception:
            LOGGER.debug("Could not tell whether this session is in front", exc_info=True)
            front = None
        return self._set(front)

    def note(self, front: bool) -> None:
        with self._lock:
            self._next_check = self._clock() + NOTE_SECONDS
        self._set(front)

    def _set(self, front) -> bool:
        with self._lock:
            if front is None or front is self._front:
                return self._front
            self._front = front
        LOGGER.info("This sign-in session is %s", "in front" if front else "no longer in front")
        if self._changed is not None:
            try:
                self._changed(front)
            except Exception:
                LOGGER.exception("Could not follow a change of sign-in session")
        return front


def mac_front(quartz=None):
    if quartz is None:
        import Quartz as quartz
    session = quartz.CGSessionCopyCurrentDictionary()
    return None if session is None else bool(session.get("kCGSSessionOnConsoleKey"))


def windows_front(kernel32=None, wtsapi32=None):
    kernel32 = kernel32 or ctypes.WinDLL("kernel32")
    wtsapi32 = wtsapi32 or ctypes.WinDLL("wtsapi32")
    session = ctypes.c_uint32()
    if not kernel32.ProcessIdToSessionId(ctypes.c_uint32(os.getpid()), ctypes.byref(session)):
        return None
    state, size = ctypes.c_void_p(), ctypes.c_uint32()
    if not wtsapi32.WTSQuerySessionInformationW(None, session, WTS_CONNECT_STATE,
                                                ctypes.byref(state), ctypes.byref(size)):
        return None
    try:
        if size.value < ctypes.sizeof(ctypes.c_int):
            return None
        return ctypes.cast(state, ctypes.POINTER(ctypes.c_int))[0] == WTS_ACTIVE
    finally:
        wtsapi32.WTSFreeMemory(state)


def _login_library():
    for name in ("libsystemd.so.0", "libelogind.so.0", ctypes.util.find_library("systemd")):
        if name:
            try:
                return ctypes.CDLL(name)
            except OSError:
                continue
    return None


class LinuxFront:
    def __init__(self, library=None, *, free=None, environ=None):
        self._library = library if library is not None else _login_library()
        self._free = free or self._libc_free
        self._environ = os.environ if environ is None else environ

    @staticmethod
    def _libc_free(pointer):
        libc = ctypes.CDLL(None)
        libc.free.argtypes = [ctypes.c_void_p]
        libc.free(pointer)

    def _name(self, function, argument):
        found = ctypes.c_void_p()
        if function(argument, ctypes.byref(found)) < 0 or not found.value:
            return None
        try:
            return ctypes.string_at(found.value)
        finally:
            self._free(found)

    def __call__(self):
        if self._library is None:
            return None
        named = self._environ.get("XDG_SESSION_ID", "").encode()
        for session in (lambda: self._name(self._library.sd_pid_get_session, ctypes.c_int(0)),
                        lambda: named or None,
                        lambda: self._name(self._library.sd_uid_get_display, ctypes.c_uint32(os.getuid()))):
            name = session()
            if name is not None:
                active = self._library.sd_session_is_active(ctypes.c_char_p(name))
                if active >= 0:
                    return active > 0
        return None


def platform_probe():
    if sys.platform == "darwin":
        return mac_front
    if sys.platform == "win32":
        return windows_front
    return LinuxFront()
