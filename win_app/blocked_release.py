from __future__ import annotations

import ctypes
import logging
import time
import uuid

import input_injector


LOGGER = logging.getLogger(__name__)
KINDS = ("system",)
MENU_SECONDS = 0.3
SETTLE_SECONDS = 0.05
RETURN_SECONDS = 1.0
FRONT_SECONDS = 0.2
POLL_SECONDS = 0.01
REPEATS = 5
REPEAT_SECONDS = 10.0

SW_MINIMIZE = 6
SW_RESTORE = 9
WS_POPUP = 0x80000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
GUI_MENU = 0x0004 | 0x0008 | 0x0010
UOI_NAME = 2
DESKTOP_READOBJECTS = 0x0001
DESKTOP_CREATEWINDOW = 0x0002
DESKTOP_SWITCHDESKTOP = 0x0100


class _RECT(ctypes.Structure):
    _fields_ = [(name, ctypes.c_long) for name in ("left", "top", "right", "bottom")]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("flags", ctypes.c_uint32)] + [
        (name, ctypes.c_void_p) for name in ("active", "focus", "capture", "menu", "move", "caret")
    ] + [("rect", _RECT)]


class NativeWindows:
    def __init__(self) -> None:
        user = ctypes.WinDLL("user32", use_last_error=True)
        handle, integer, boolean = ctypes.c_void_p, ctypes.c_int, ctypes.c_int32
        for name, result, arguments in (
            ("CreateWindowExW", handle, [ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
                                         integer, integer, integer, integer, handle, handle, handle, handle]),
            ("DestroyWindow", boolean, [handle]),
            ("ShowWindow", boolean, [handle, integer]),
            ("GetForegroundWindow", handle, []),
            ("SetForegroundWindow", boolean, [handle]),
            ("GetShellWindow", handle, []),
            ("IsWindowVisible", boolean, [handle]),
            ("IsIconic", boolean, [handle]),
            ("GetGUIThreadInfo", boolean, [ctypes.c_uint32, ctypes.POINTER(_GUITHREADINFO)]),
            ("OpenInputDesktop", handle, [ctypes.c_uint32, boolean, ctypes.c_uint32]),
            ("CreateDesktopW", handle, [ctypes.c_wchar_p, ctypes.c_wchar_p, handle, ctypes.c_uint32,
                                        ctypes.c_uint32, handle]),
            ("SwitchDesktop", boolean, [handle]),
            ("CloseDesktop", boolean, [handle]),
            ("GetUserObjectInformationW", boolean, [handle, integer, handle, ctypes.c_uint32, handle]),
        ):
            function = getattr(user, name)
            function.restype, function.argtypes = result, arguments
        self._user = user

    def create(self) -> int:
        return self._user.CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_LAYERED, "Static", None, WS_POPUP,
                                          0, 0, 1, 1, None, None, None, None) or 0

    def destroy(self, hwnd) -> None:
        self._user.DestroyWindow(hwnd)

    def minimise(self, hwnd) -> None:
        self._user.ShowWindow(hwnd, SW_MINIMIZE)

    def restore(self, hwnd) -> None:
        self._user.ShowWindow(hwnd, SW_RESTORE)

    def foreground(self) -> int:
        return self._user.GetForegroundWindow() or 0

    def set_foreground(self, hwnd) -> bool:
        return bool(self._user.SetForegroundWindow(hwnd))

    def shell(self) -> int:
        return self._user.GetShellWindow() or 0

    def usable(self, hwnd) -> bool:
        return bool(hwnd and self._user.IsWindowVisible(hwnd) and not self._user.IsIconic(hwnd))

    def menu_open(self) -> bool:
        info = _GUITHREADINFO(cbSize=ctypes.sizeof(_GUITHREADINFO))
        return bool(self._user.GetGUIThreadInfo(0, ctypes.byref(info)) and info.flags & GUI_MENU)

    def blink_desktop(self) -> None:
        with input_injector.desktop_gate:
            current = self._user.OpenInputDesktop(0, False, DESKTOP_READOBJECTS | DESKTOP_SWITCHDESKTOP)
            if not current:
                return
            own = None
            try:
                name = ctypes.create_unicode_buffer(256)
                if (not self._user.GetUserObjectInformationW(current, UOI_NAME, name, ctypes.sizeof(name), None)
                        or name.value != "Default"):
                    return
                own = self._user.CreateDesktopW(
                    input_injector.RELEASE_DESKTOP + uuid.uuid4().hex, None, None, 0,
                    DESKTOP_READOBJECTS | DESKTOP_CREATEWINDOW | DESKTOP_SWITCHDESKTOP, None)
                if own and self._user.SwitchDesktop(own):
                    end = time.monotonic() + RETURN_SECONDS
                    while not self._user.SwitchDesktop(current) and time.monotonic() < end:
                        time.sleep(POLL_SECONDS)
            finally:
                if own:
                    self._user.CloseDesktop(own)
                self._user.CloseDesktop(current)


class BlockRelease:
    def __init__(self, *, blocks, previous=lambda: 0, windows=None, clock=time.monotonic, sleep=time.sleep) -> None:
        self._blocks = blocks
        self._previous = previous
        self._windows = windows
        self._clock = clock
        self._sleep = sleep
        self._recent = []

    def release(self, blocker, kind: str) -> bool:
        if kind not in KINDS:
            return False
        now = self._clock()
        self._recent = [entry for entry in self._recent if now - entry[0] < REPEAT_SECONDS]
        if sum(key == blocker.key for _, key in self._recent) >= REPEATS:
            LOGGER.warning("%r (%s) keeps coming back to the front; leaving it there", blocker.window_class,
                           blocker.process_name or "unknown process")
            return False
        self._recent.append((now, blocker.key))
        try:
            released = self._end_menu() or self._bring_ordinary_window_forward()
        except Exception:
            LOGGER.exception("Could not take the front back from a blocking window")
            return False
        LOGGER.info("%r (%s, %s) blocked Beamer's input; %s in %d ms", blocker.window_class,
                    blocker.process_name or "unknown process", kind,
                    "released" if released else "still blocked", (self._clock() - now) * 1000)
        return released

    def _native(self):
        if self._windows is None:
            self._windows = NativeWindows()
        return self._windows

    def _clear(self) -> bool:
        return bool(self._native().foreground()) and not self._blocks()

    def _end_menu(self) -> bool:
        windows = self._native()
        if not windows.menu_open():
            return False
        windows.blink_desktop()
        self._until(lambda: not windows.menu_open(), MENU_SECONDS)
        return self._until(self._clear, SETTLE_SECONDS)

    def _bring_ordinary_window_forward(self) -> bool:
        windows = self._native()
        own = windows.create()
        if not own:
            return False
        try:
            windows.minimise(own)
            windows.restore(own)
            if not self._until(lambda: windows.foreground() == own, FRONT_SECONDS):
                return False
            previous = self._previous()
            for target in (previous if windows.usable(previous) else 0, windows.shell()):
                if (target and windows.set_foreground(target)
                        and self._until(lambda: windows.foreground() not in (0, own), FRONT_SECONDS)
                        and not self._blocks()):
                    break
        finally:
            windows.destroy(own)
        return self._clear()

    def _until(self, done, seconds) -> bool:
        end = self._clock() + seconds
        while not done():
            if self._clock() >= end:
                return False
            self._sleep(POLL_SECONDS)
        return True
