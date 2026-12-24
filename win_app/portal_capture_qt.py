"""Explicitly approved, bounded portal snapshots; no idle screenshot source."""

import ctypes
import os
import subprocess
import sys
import threading
import time

from PySide6.QtCore import QBuffer, QIODevice, QObject, QThread, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication, QImage

from core.portal_peek import Frame, MAX_BYTES, MAX_CROP_HEIGHT, MAX_CROP_WIDTH
from core.portal_wire import frame_dimensions
from portal_physical import physical_displays


def valid_region(region):
    return (type(region) is tuple and len(region) == 4
            and all(type(value) is int for value in region)
            and 0 < region[2] <= MAX_CROP_WIDTH and 0 < region[3] <= MAX_CROP_HEIGHT)


def decode_frame(frame):
    if (not isinstance(frame, Frame) or type(frame.width) is not int or type(frame.height) is not int
            or frame_dimensions(frame.data, frame.codec) != (frame.width, frame.height)):
        return None
    try:
        image = QImage.fromData(frame.data)
    except Exception:
        return None
    if image.isNull() or (image.width(), image.height()) != (frame.width, frame.height):
        return None
    return image


def _windows_safe():
    """Never accept an inaccessible input desktop or session zero as an unlocked console."""
    from ctypes import wintypes as w
    u32, k32, wts = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32"), ctypes.WinDLL("wtsapi32")
    u32.OpenInputDesktop.argtypes, u32.OpenInputDesktop.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    u32.GetThreadDesktop.argtypes, u32.GetThreadDesktop.restype = [w.DWORD], w.HANDLE
    u32.GetUserObjectInformationW.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD)]
    u32.CloseDesktop.argtypes = [w.HANDLE]
    k32.ProcessIdToSessionId.argtypes = [w.DWORD, ctypes.POINTER(w.DWORD)]
    k32.WTSGetActiveConsoleSessionId.restype = w.DWORD
    wts.WTSQuerySessionInformationW.argtypes = [w.HANDLE, w.DWORD, ctypes.c_int,
                                              ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.DWORD)]
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    session = w.DWORD()
    if (not k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)) or not session.value
            or session.value != k32.WTSGetActiveConsoleSessionId()):
        return False
    pointer, size = ctypes.c_void_p(), w.DWORD()
    if not wts.WTSQuerySessionInformationW(None, session.value, 8, ctypes.byref(pointer), ctypes.byref(size)):
        return False
    try:
        if size.value < 4 or ctypes.cast(pointer, ctypes.POINTER(ctypes.c_int))[0] != 0:
            return False
    finally:
        wts.WTSFreeMemory(pointer)
    desktop = u32.OpenInputDesktop(0, False, 1)
    if not desktop:
        return False
    def default(handle):
        name, needed = ctypes.create_unicode_buffer(256), w.DWORD()
        return bool(u32.GetUserObjectInformationW(handle, 2, name, ctypes.sizeof(name), ctypes.byref(needed))
                    and name.value == "Default")
    try:
        thread = u32.GetThreadDesktop(k32.GetCurrentThreadId())
        active, needed = w.BOOL(), w.DWORD()
        return bool(default(desktop) and default(thread)
                    and u32.GetUserObjectInformationW(thread, 6, ctypes.byref(active),
                                                    ctypes.sizeof(active), ctypes.byref(needed)) and active.value)
    finally:
        u32.CloseDesktop(desktop)


LOCAL_SESSION_SECONDS = 1.0
_local_session_lock = threading.Lock()
_local_session = (False, float("-inf"))


def _linux_local_session():
    global _local_session
    with _local_session_lock:
        local, due = _local_session
        if time.monotonic() < due:
            return local
        try:
            result = subprocess.run(["loginctl", "show-session", "self", "-p", "Active", "-p", "Remote"],
                                    capture_output=True, text=True, timeout=.3, check=False)
            local = result.returncode == 0 and set(result.stdout.splitlines()) == {"Active=yes", "Remote=no"}
        except (OSError, subprocess.SubprocessError):
            local = False
        _local_session = (local, time.monotonic() + LOCAL_SESSION_SECONDS)
        return local


def _linux_safe():
    global _local_session
    from desktop_x11 import refresh_lock_state
    if refresh_lock_state() is not False:
        with _local_session_lock:
            _local_session = (False, float("-inf"))
        return False
    return _linux_local_session()


def desktop_safe():
    try:
        return _windows_safe() if sys.platform == "win32" else _linux_safe()
    except Exception:
        return False


class _Invoker(QObject):
    invoke = Signal(object)

    def __init__(self):
        super().__init__()
        self.invoke.connect(self.run, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def run(self, work):
        work()


class PortalCapture:
    """Construct on the GUI thread; capture may be called by the portal worker."""

    def __init__(self, *, safety=None, grab=None, timeout=.35):
        self._safety, self._grab, self._timeout = safety or desktop_safe, grab or self._screen_grab, timeout
        self._poll_safety = safety is None and sys.platform.startswith("linux")
        self._safety_observation = (False, float("-inf"))
        self._safety_stop = None
        self._enabled = False
        self._generation = 0
        self._physical_bindings = {}
        self._invoker = _Invoker()
        app = QGuiApplication.instance()
        if app is not None:
            self._invoker.moveToThread(app.thread())
        self._wayland = None
        if grab is None and sys.platform.startswith("linux") and (
                os.environ.get("XDG_SESSION_TYPE") == "wayland" or os.environ.get("WAYLAND_DISPLAY")):
            from portal_screencast import ScreenCastCapture
            self._wayland = ScreenCastCapture(safety=self.safe)

    def set_enabled(self, enabled):
        wanted = enabled is True
        if wanted == self._enabled and (
                not wanted or not self._poll_safety
                or (self._safety_stop is not None and not self._safety_stop.is_set())):
            if self._wayland:
                self._wayland.set_enabled(self._enabled)
            return
        self._enabled = wanted
        self._generation += 1
        if self._safety_stop is not None:
            self._safety_stop.set()
            self._safety_stop = None
        self._safety_observation = (False, float("-inf"))
        if self._enabled and self._poll_safety:
            stopping = self._safety_stop = threading.Event()
            def observe():
                while not stopping.is_set():
                    self._fresh_safe(stopping)
                    stopping.wait(.5)
            threading.Thread(target=observe, name="Beamer-portal-safety", daemon=True).start()
        if self._wayland:
            self._wayland.set_enabled(self._enabled)

    def request_permission(self):
        self.set_enabled(True)
        if self._wayland:
            return self._wayland.request_permission()
        return self.available()

    def available(self):
        return self._enabled and (self._wayland.available() if self._wayland else QGuiApplication.instance() is not None)

    def safe(self):
        try:
            if self._poll_safety:
                observed, when = self._safety_observation
                return self._enabled and observed and time.monotonic() - when < .75
            return self._enabled and self._safety() is True
        except Exception:
            return False

    def _fresh_safe(self, stopping=None):
        try:
            observed = self._enabled and self._safety() is True
        except Exception:
            observed = False
        if stopping is None or not stopping.is_set():
            self._safety_observation = (observed, time.monotonic())
        return observed

    def stop(self):
        self.set_enabled(False)

    def capture(self, region):
        if self._poll_safety and QThread.currentThread() != self._invoker.thread():
            self._fresh_safe()
        if not valid_region(region) or not self.available() or not self.safe():
            return None
        generation = self._generation
        if self._wayland:
            result = self._wayland.capture(region)
            return result if generation == self._generation and self._fresh_safe() else None
        completed, cancelled, result = threading.Event(), threading.Event(), []
        def grab():
            if cancelled.is_set() or generation != self._generation or not self.safe():
                completed.set()
                return
            try:
                image = self._grab(region)
                if (image is not None and not image.isNull() and not cancelled.is_set()
                        and generation == self._generation and self.safe()):
                    image = image.scaled(160, 96, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
                    buffer = QBuffer()
                    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                    if image.save(buffer, "JPEG", 55):
                        data = bytes(buffer.data())
                        if len(data) <= MAX_BYTES and frame_dimensions(data, "jpeg") == (image.width(), image.height()):
                            result.append(Frame(data, image.width(), image.height(), "jpeg"))
            except Exception:
                pass
            finally:
                completed.set()
        if QThread.currentThread() == self._invoker.thread():
            grab()
        else:
            self._invoker.invoke.emit(grab)
            if not completed.wait(self._timeout):
                cancelled.set()
        if self._poll_safety and QThread.currentThread() != self._invoker.thread():
            self._fresh_safe()
        return result[0] if result and generation == self._generation and self.safe() else None

    def _screen_grab(self, region):
        x, y, width, height = region
        candidates = []
        for screen in QGuiApplication.screens():
            rect = screen.geometry()
            ratio = screen.devicePixelRatio() or 1.0
            if (rect.x() <= x and rect.y() <= y
                    and x + width <= rect.x() + rect.width() * ratio
                    and y + height <= rect.y() + rect.height() * ratio):
                candidates.append(screen)
        if len(candidates) != 1:
            return None
        screen = candidates[0]
        rect = screen.geometry()
        ratio = screen.devicePixelRatio() or 1.0
        geometry = (rect.x(), rect.y(), round(rect.width() * ratio), round(rect.height() * ratio))
        physical = [identity for name, identity, box in physical_displays()
                    if name == screen.name() and box == geometry]
        if len(physical) != 1:
            return None
        retained = self._physical_bindings.get(screen)
        if retained is not None and retained != physical[0]:
            return None
        self._physical_bindings[screen] = physical[0]
        image = screen.grabWindow(0, round((x - rect.x()) / ratio), round((y - rect.y()) / ratio),
                                  max(1, int(width / ratio)), max(1, int(height / ratio))).toImage()
        if (screen not in QGuiApplication.screens() or
                [(name, identity, box) for name, identity, box in physical_displays()
                 if name == screen.name() and box == geometry] != [(screen.name(), physical[0], geometry)]):
            return None
        return image


Capture = PortalCapture
