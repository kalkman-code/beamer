"""Win32 pointer and monitor geometry, imported lazily by the receiver so the
crossing logic stays testable without ctypes.windll. GetCursorPos, SetCursorPos
and EnumDisplayMonitors share one coordinate space — virtual-desktop pixels,
DPI-virtualised identically for this process — so values from one feed the
others unconverted."""

import atexit
import ctypes
import logging
import hashlib
import os
import sys
import threading
import time
from typing import List, Tuple

from core.i18n import tr
from core.return_edge import Rect

_IS_WINDOWS = sys.platform == "win32"
CAN_HIDE_POINTER = _IS_WINDOWS
user32 = ctypes.WinDLL("user32", use_last_error=True) if _IS_WINDOWS else None
LOGGER = logging.getLogger(__name__)

class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


if _IS_WINDOWS:
    MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_ssize_t)
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, MONITORENUMPROC, ctypes.c_ssize_t]
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.IsZoomed.argtypes = [ctypes.c_void_p]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
    user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
    user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(POINT)]
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.IsIconic.argtypes = [ctypes.c_void_p]
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.EnumDisplayDevicesW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.CreateCursor.restype = ctypes.c_void_p
    user32.CreateCursor.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p
    ]
    user32.SetSystemCursor.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    user32.SystemParametersInfoW.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    user32.OpenInputDesktop.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    user32.GetUserObjectInformationW.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)
    ]
    user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


def _require() -> None:
    if user32 is None:
        raise RuntimeError("Win32 desktop geometry is only available on Windows")


def monitors() -> List[Rect]:
    _require()
    found: List[Rect] = []

    def collect(_monitor, _dc, rect, _lparam):
        r = rect.contents
        found.append(Rect(r.left, r.top, r.right - r.left, r.bottom - r.top))
        return 1

    if not user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(collect), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return found


def display_map() -> dict:
    return {str(index): rect for index, rect in enumerate(monitors())}


class MONITORINFOEX(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT), ("rcWork", RECT),
                ("dwFlags", ctypes.c_ulong), ("szDevice", ctypes.c_wchar * 32)]


class DISPLAY_DEVICE(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("DeviceName", ctypes.c_wchar * 32),
                ("DeviceString", ctypes.c_wchar * 128), ("StateFlags", ctypes.c_ulong),
                ("DeviceID", ctypes.c_wchar * 128), ("DeviceKey", ctypes.c_wchar * 128)]


def monitor_device(name):
    first = None
    for index in range(16):
        device = DISPLAY_DEVICE()
        device.cb = ctypes.sizeof(device)
        if not user32.EnumDisplayDevicesW(name, index, ctypes.byref(device), 1):
            break
        if device.DeviceID and device.StateFlags & 1:
            return device
        first = first or device
    return first


def local_display_map() -> dict:
    """Hardware interface identities, kept separate from protocol display indices."""
    _require()
    rows = []
    def collect(monitor, _dc, _rect, _data):
        info = MONITORINFOEX()
        info.cbSize = ctypes.sizeof(info)
        device = monitor_device(info.szDevice) if user32.GetMonitorInfoW(monitor, ctypes.byref(info)) else None
        if device is not None and device.DeviceID:
            ident = "win:" + hashlib.sha256(device.DeviceID.encode("utf-8")).hexdigest()
            r = info.rcMonitor
            rows.append((ident, Rect(r.left, r.top, r.right-r.left, r.bottom-r.top)))
        return 1
    if not user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(collect), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return {key: rect for key, rect in rows if sum(other == key for other, _ in rows) == 1}


def stable_display_ids(rectangles=None) -> dict:
    """Map protocol display keys to hardware stable IDs by matching monitor geometry."""
    rects = display_map() if rectangles is None else rectangles
    try:
        hardware = local_display_map()
    except Exception:
        return {}
    by_geom = {}
    for ident, rect in hardware.items():
        by_geom.setdefault((rect.x, rect.y, rect.width, rect.height), []).append(ident)
    found = {}
    for key, rect in rects.items():
        matches = by_geom.get((rect.x, rect.y, rect.width, rect.height), ())
        if len(matches) == 1:
            found[str(key)] = matches[0]
    return found


def local_action_state() -> dict:
    _require()
    foreground = user32.GetForegroundWindow()
    state = ctypes.c_int(0)
    queried = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0
    fullscreen = "unknown"
    if queried and state.value == 3 and not user32.IsZoomed(foreground) and _foreground_covers_its_monitor():
        fullscreen = "confirmed"
    elif queried and state.value not in (2, 3, 4):
        fullscreen = "windowed"
    bounds = RECT()
    fullscreen_rect = None
    if fullscreen == "confirmed" and user32.GetWindowRect(foreground, ctypes.byref(bounds)):
        fullscreen_rect = Rect(bounds.left, bounds.top, bounds.right-bounds.left, bounds.bottom-bounds.top)
    return dict(fullscreen=fullscreen, fullscreen_rect=fullscreen_rect, app=_foreground_app_name() or "", window=foreground,
                buttons=any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4, 5, 6)),
                modifiers=any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5b, 0x5c)))


def cursor_position() -> Tuple[int, int]:
    _require()
    import input_injector

    point = POINT()
    with input_injector.desktop_gate:
        if not user32.GetCursorPos(ctypes.byref(point)):
            raise ctypes.WinError(ctypes.get_last_error())
    return point.x, point.y


_refused_under = [None]


def set_cursor_position(x: int, y: int) -> None:
    set_cursor_position_with_callback(x, y)


def set_cursor_position_with_callback(x: int, y: int, on_placed=None, *, place_if_current=None) -> None:
    """Report blocked placement without claiming that the receiver arrived."""
    _require()
    import input_injector

    x, y = int(x), int(y)
    error = None
    def place():
        nonlocal error
        # Capture here: the ownership guard and foreground queries also call Win32.
        with input_injector.desktop_gate:
            ctypes.set_last_error(0)
            placed = user32.SetCursorPos(x, y)
            error = ctypes.get_last_error() or None
        if placed:
            _refused_under[0] = None
            if on_placed is not None:
                on_placed()
            return True
        return False

    # The warp and its completion share the receiver's ownership lock.
    result = place_if_current(place) if place_if_current is not None else place()
    if result is not False:
        return

    blocker = input_injector.foreground_blocker()
    input_injector.report_input_problem(blocker, operation="SetCursorPos", error=error)
    # Placed through this function again, so a refusal after the restart is logged too.
    if input_injector.release_gameinput_foreground(after=lambda: set_cursor_position_with_callback(
            x, y, on_placed, place_if_current=place_if_current)):
        return
    # A hold at the return edge lands here on every move, so once per blocker.
    if blocker.key != _refused_under[0]:
        _refused_under[0] = blocker.key
        LOGGER.warning(
            "SetCursorPos refused (last_error=%s): process=%r pid=%s class=%r elevated=%s integrity=%s query_error=%s",
            error, blocker.process_name, blocker.pid, blocker.window_class,
            blocker.elevated, blocker.integrity, blocker.query_error,
        )
    def retry():
        place_if_current(place)

    if blocker.window_class == input_injector.GAMEINPUT_WINDOW_CLASS:
        # Sender pins and return-edge corrections have no visit guard and can become stale.
        input_injector.release_gameinput_foreground(after=retry if place_if_current is not None else None)


# What SHQueryUserNotificationState says while something owns the whole screen. 3 is a Direct3D
# exclusive full-screen game and 4 is Presentation Settings, both unambiguous. 2, QUNS_BUSY, is
# also what a borderless game or a browser on F11 gives, but overlays such as NVIDIA's raise it
# with nothing full screen at all (PowerToys PR #45891 split it out of its own guard for that), so
# it counts only with the foreground window covering its whole monitor. A maximised window stops
# at the taskbar and never does, which is what keeps this from becoming the size test the Mac
# learned catches every zoomed window.
_EXCLUSIVE_STATES = {3, 4}
QUNS_BUSY = 2
# The desktop and the taskbar are monitor-sized and foreground whenever the desktop is clicked.
_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
_GWL_STYLE = -16
_WS_CAPTION = 0x00C00000
_WS_THICKFRAME = 0x00040000
_BORDERLESS_FORBIDDEN_STYLES = _WS_CAPTION | _WS_THICKFRAME


def display_viewer(display):
    """Identify the unobscured window whose client area exactly fills a host display."""
    _require()
    if not _on_default_desktop():
        return None
    screen = display_map().get(display)
    if screen is None:
        return None
    found = []
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_ssize_t)
    def inspect(hwnd, _unused):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return 1
        name = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, name, len(name))
        if name.value in _SHELL_CLASSES:
            return 1
        bounds = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(bounds)):
            return 0
        if (bounds.right <= screen.x or bounds.left >= screen.x + screen.width
                or bounds.bottom <= screen.y or bounds.top >= screen.y + screen.height):
            return 1
        client, origin = RECT(), POINT()
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if (pid.value != os.getpid() and user32.GetClientRect(hwnd, ctypes.byref(client))
                and user32.ClientToScreen(hwnd, ctypes.byref(origin))
                and (origin.x, origin.y, client.right, client.bottom) ==
                    (screen.x, screen.y, screen.width, screen.height)):
            found.append((int(hwnd), pid.value))
        # Any higher intersecting window means the viewer is obscured.
        return 0
    user32.EnumWindows.argtypes = [callback_type, ctypes.c_ssize_t]
    user32.EnumWindows(callback_type(inspect), 0)
    return found[0] if found else None


def full_screen_app():
    """The name of the foreground app while it is full screen, else None. GUI thread, once a
    second, as the Mac checks."""
    _require()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = _window_process_id(hwnd)
    if pid is None or pid == os.getpid():
        return None
    state = ctypes.c_int(0)
    queried = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0
    if queried and (
        state.value in _EXCLUSIVE_STATES
        or (state.value == QUNS_BUSY and _foreground_covers_its_monitor())
    ):
        return _foreground_app_name() or tr("An app")
    if _foreground_is_borderless_fullscreen(hwnd):
        return _foreground_app_name() or tr("An app")
    return None


def foreground_app(*, path=False):
    """The foreground application's process stem or executable path, excluding Beamer and the shell."""
    _require()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = _window_process_id(hwnd)
    if pid is None or pid == os.getpid():
        return None
    if _window_class_name(hwnd) in _SHELL_CLASSES:
        return None
    return _foreground_app_path(hwnd) if path else _foreground_app_name(hwnd)


def foreground_app_ids() -> Tuple[str, ...]:
    """Process stem, executable name and full path for the foreground application."""
    path = foreground_app(path=True)
    if not path:
        return ()
    name = path.rsplit("\\", 1)[-1]
    stem = name[:-4] if name.lower().endswith(".exe") and len(name) > 4 else name
    return (stem, name, path)


def _window_process_id(hwnd):
    if not hwnd:
        return None
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _foreground_process_id():
    return _window_process_id(user32.GetForegroundWindow())


def _window_class_name(hwnd) -> str:
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, name, 64)
    return name.value


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]


def _window_covers_its_monitor(hwnd, *, exact: bool = True) -> bool:
    if not hwnd:
        return False
    if _window_class_name(hwnd) in _SHELL_CLASSES:
        return False
    window = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(window)):
        return False
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    monitor = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return False
    screen = info.rcMonitor
    if screen.right <= screen.left or screen.bottom <= screen.top:
        return False
    if exact:
        return (window.left, window.top, window.right, window.bottom) == (
            screen.left, screen.top, screen.right, screen.bottom
        )
    return (
        window.left <= screen.left
        and window.top <= screen.top
        and window.right >= screen.right
        and window.bottom >= screen.bottom
    )


def _foreground_covers_its_monitor() -> bool:
    return _window_covers_its_monitor(user32.GetForegroundWindow(), exact=True)


def _foreground_is_borderless_fullscreen(hwnd=None) -> bool:
    """Detect borderless full-screen games even when SHQueryUserNotificationState skips QUNS_BUSY."""
    if hwnd is None:
        hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return False
    if _window_class_name(hwnd) in _SHELL_CLASSES:
        return False
    style = user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)
    if style & _BORDERLESS_FORBIDDEN_STYLES:
        return False
    return _window_covers_its_monitor(hwnd, exact=False)


# The hook reports logical buttons; GetAsyncKeyState reads physical ones, so with the buttons
# swapped in Settings the left and right virtual keys trade places.
_BUTTON_VKS = {"left": 0x01, "right": 0x02, "middle": 0x04, "back": 0x05, "forward": 0x06}


def button_down(name: str) -> bool:
    _require()
    vk = _BUTTON_VKS.get(name)
    if vk is None:
        return False
    if vk in (0x01, 0x02) and user32.GetSystemMetrics(23):  # SM_SWAPBUTTON
        vk = 0x03 - vk
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def _foreground_app_name(hwnd=None):
    path = _foreground_app_path(hwnd)
    if path is None:
        return None
    name = path.rsplit("\\", 1)[-1]
    return name[:-4] if name.lower().endswith(".exe") else name


def _foreground_app_path(hwnd=None):
    if hwnd is None:
        hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = ctypes.c_ulong(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        kernel32.CloseHandle(handle)


# Every system cursor a pointer can show as, the OCR_* ids SetSystemCursor takes.
_SYSTEM_CURSORS = (
    32512, 32513, 32514, 32515, 32516, 32642, 32643, 32644, 32645, 32646, 32648, 32649, 32650, 32651, 32671,
    32672,
)
_SPI_SETCURSORS = 0x0057
_DESKTOP_READOBJECTS = 0x0001
_UOI_NAME = 2
_GUARD_SECONDS = 0.25
_pointer_lock = threading.Lock()
_pointer_hidden_for = set()
_guard = [0]
_exit_hook = [False]
_pointer_snapshot = None


def capture_pointer():
    """Copy the current cursor, including application cursors, without moving or hiding it."""
    if _pointer_hidden_for:
        return _pointer_snapshot
    from PySide6.QtGui import QImage
    from core.cursor_dissolve import Snapshot
    import cursor_overlay

    api, gdi = cursor_overlay.user32, cursor_overlay.gdi32
    if api is None:
        return None
    current = cursor_overlay.CURSORINFO(cbSize=ctypes.sizeof(cursor_overlay.CURSORINFO))
    if not api.GetCursorInfo(ctypes.byref(current)) or not current.hCursor:
        return None
    info = cursor_overlay.ICONINFO()
    if not api.GetIconInfo(current.hCursor, ctypes.byref(info)):
        return None
    try:
        # Qt rejects monochrome HCURSORs; the existing mouseless overlay uses this icon conversion.
        info.fIcon = True
        icon = api.CreateIconIndirect(ctypes.byref(info))
        if not icon:
            return None
        try:
            image = QImage.fromHICON(icon).convertToFormat(QImage.Format.Format_RGBA8888)
        finally:
            api.DestroyIcon(icon)
        if image.isNull() or not 0 < image.width() <= 1024 or not 0 < image.height() <= 1024:
            return None
        scale = _cursor_scale(current.ptScreenPos)
        return Snapshot(image.width(), image.height(), bytes(image.constBits()),
                        (info.xHotspot, info.yHotspot), scale)
    finally:
        for bitmap in (info.hbmMask, info.hbmColor):
            if bitmap:
                gdi.DeleteObject(bitmap)


def _cursor_scale(point):
    try:
        user32.MonitorFromPoint.argtypes = [POINT, ctypes.c_ulong]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        monitor = user32.MonitorFromPoint(POINT(point.x, point.y), 2)
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.GetDpiForMonitor.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                          ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        xdpi, ydpi = ctypes.c_uint(), ctypes.c_uint()
        if shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(xdpi), ctypes.byref(ydpi)) == 0 and xdpi.value:
            return xdpi.value / 96.0
    except (AttributeError, OSError):
        pass
    return 1.0


_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x20
_WS_EX_LAYERED = 0x80000


def set_click_through(hwnd: int, through: bool) -> None:
    """Let clicks pass through a window, or stop them. Safe from any thread and immediate, which a
    Qt hide queued for the window's own thread is not."""
    _require()
    style = user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
    wanted = (style | _WS_EX_TRANSPARENT | _WS_EX_LAYERED) if through else (style & ~_WS_EX_TRANSPARENT)
    if wanted != style:
        user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, wanted)


def _pointer_marker():
    from core import portable_runtime
    if portable_runtime.enabled():
        return str(portable_runtime.data_path() / "pointer-hidden")
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, "Beamer", "pointer-hidden") if base else None


def hide_pointer(reason: str) -> None:
    """Hide the pointer everywhere until show_pointer(reason) and every other reason is shown again.

    ShowCursor only reaches this process's own windows, so the system cursors themselves are swapped
    for a blank one, and given back with SPI_SETCURSORS, which reloads the user's own scheme, size and
    colour included. That outlives the process, so a marker file stands for the hide until it is
    undone: if Beamer dies first, restore_pointer at the next start gives the pointer back, and any
    Python exit gives it back on the way out.

    The lock screen, Ctrl+Alt+Del and a UAC prompt share the session's cursors but not the hooks, so
    a pointer hidden while driving would be a blank one moving over a password box. A guard gives the
    cursors back for as long as another desktop has the input, and blanks them again on return."""
    global _pointer_snapshot
    _require()
    with _pointer_lock:
        first = not _pointer_hidden_for
        if first:
            try:
                _pointer_snapshot = capture_pointer()
            except Exception:
                _pointer_snapshot = None
                LOGGER.exception("Could not copy the cursor before hiding it")
        _pointer_hidden_for.add(reason)
        if not first:
            return
        marker = _pointer_marker()
        if marker:
            try:
                os.makedirs(os.path.dirname(marker), exist_ok=True)
                open(marker, "w").close()
            except OSError:
                LOGGER.exception("Could not write the pointer-hidden marker")
        if not _exit_hook[0]:
            _exit_hook[0] = True
            atexit.register(restore_pointer)
        _blank_cursors()
        _guard[0] += 1
        threading.Thread(target=_guard_desktop, args=(_guard[0],), name="Beamer-pointer-guard", daemon=True).start()


def _blank_cursors() -> None:
    and_mask = (ctypes.c_ubyte * 128)(*([0xFF] * 128))
    xor_mask = (ctypes.c_ubyte * 128)()
    for cursor_id in _SYSTEM_CURSORS:
        # SetSystemCursor takes the handle over and destroys it, so each id gets its own.
        blank = user32.CreateCursor(None, 0, 0, 32, 32, and_mask, xor_mask)
        if not blank or not user32.SetSystemCursor(blank, cursor_id):
            LOGGER.warning("Could not blank system cursor %s (error %s)", cursor_id, ctypes.get_last_error())


def _on_default_desktop() -> bool:
    """False while the lock screen, the secure attention screen or UAC has the input: Beamer may not
    even open those, which is itself the answer."""
    desktop = user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
    if not desktop:
        return False
    try:
        name = ctypes.create_unicode_buffer(64)
        needed = ctypes.c_ulong(0)
        if not user32.GetUserObjectInformationW(desktop, _UOI_NAME, name, ctypes.sizeof(name), ctypes.byref(needed)):
            return False
        return name.value.lower() == "default"
    finally:
        user32.CloseDesktop(desktop)


def _guard_desktop(generation: int) -> None:
    blanked = True
    while True:
        time.sleep(_GUARD_SECONDS)
        with _pointer_lock:
            if _guard[0] != generation or not _pointer_hidden_for:
                return
            try:
                here = _on_default_desktop()
            except Exception:
                LOGGER.exception("Could not read the input desktop; showing the pointer")
                here = False
            if blanked and not here:
                LOGGER.info("Another desktop has the input; the pointer is shown until it returns")
                user32.SystemParametersInfoW(_SPI_SETCURSORS, 0, None, 0)
                blanked = False
            elif here and not blanked:
                _blank_cursors()
                blanked = True


def show_pointer(reason: str) -> None:
    _require()
    with _pointer_lock:
        if reason not in _pointer_hidden_for:
            return
        if len(_pointer_hidden_for) == 1:
            _restore_pointer()
        _pointer_hidden_for.discard(reason)


def restore_pointer() -> None:
    """Give back a pointer a previous run hid and never showed, and every hide on the way out."""
    _require()
    with _pointer_lock:
        marker = _pointer_marker()
        if _pointer_hidden_for or (marker and os.path.exists(marker)):
            _restore_pointer()
            _pointer_hidden_for.clear()


def _restore_pointer() -> None:
    if not user32.SystemParametersInfoW(_SPI_SETCURSORS, 0, None, 0):
        raise OSError(ctypes.get_last_error(), "Could not reload the system cursors")
    _guard[0] += 1
    marker = _pointer_marker()
    if marker:
        try:
            os.remove(marker)
        except FileNotFoundError:
            pass
        except OSError:
            LOGGER.exception("Could not remove the pointer-hidden marker")
