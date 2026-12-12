"""Bounded selected-window capture. No screen grab or desktop fallback exists here."""

import base64
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage

from core.app_beam import MAX_BYTES, QUALITIES, dimensions
from core import feature_flags

WORKER_ARGUMENT = '--app-beam-window-worker'


def decode_image(raw):
    size = dimensions(raw)
    if size is None:
        return None
    image = QImage.fromData(raw, 'JPEG')
    return image if not image.isNull() and (image.width(), image.height()) == size else None


def _encode(image, quality):
    if image is None or image.isNull() or not (0 < image.width() <= 4096 and 0 < image.height() <= 4096):
        return None
    image = image.scaled(*QUALITIES[quality][:2], Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    for compression in (65, 40, 20):
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if image.save(buffer, 'JPEG', compression) and buffer.size() <= MAX_BYTES:
            return bytes(buffer.data())
    return None


class AppWindowCapture:
    def __init__(self, *, run=None, platform=None, wayland=None, portal_capture=None):
        self.platform = platform or sys.platform
        self.wayland = (bool(os.environ.get('WAYLAND_DISPLAY')) or os.environ.get('XDG_SESSION_TYPE') == 'wayland'
                        if wayland is None else wayland)
        self._run = run or self._worker
        self._windows = {}
        self._closed = False
        self._lock = threading.Lock()
        self._portal_capture = portal_capture
        if self.wayland and self.platform.startswith('linux') and self._portal_capture is None:
            from app_beam_wayland import WindowPortalCapture
            self._portal_capture = WindowPortalCapture()

    @property
    def requires_consent(self):
        return self._portal_capture is not None

    @property
    def reason(self):
        if self._portal_capture is not None:
            return self._portal_capture.reason
        return 'Choose an app window to share.'

    def available(self):
        return not self._closed and (self._portal_capture is not None
                                    or not self.wayland and (self.platform == 'win32' or self.platform.startswith('linux')))

    def prepare_selection(self):
        return self._portal_capture.prepare_selection() if self._portal_capture is not None else None

    def windows(self, selection=None):
        if not self.available():
            return []
        if self._portal_capture is not None:
            return self._portal_capture.windows(selection)
        rows = self._run({'operation': 'windows'})
        if not isinstance(rows, list):
            rows = []
        choices = {}
        for row in rows[:128]:
            if (isinstance(row, dict) and set(row) == {'window', 'pid', 'started', 'title'}
                    and type(row['window']) is int and row['window'] > 0
                    and type(row['pid']) is int and row['pid'] > 0
                    and isinstance(row['started'], str) and 0 < len(row['started']) < 80
                    and isinstance(row['title'], str) and 0 < len(row['title']) <= 160
                    and not any(ord(char) < 32 or ord(char) == 127 for char in row['title'])):
                key = json.dumps([row['window'], row['pid'], row['started']], separators=(',', ':'))
                choices[key] = row
        with self._lock:
            if self._closed:
                return []
            self._windows = choices
        return [(key, row['title']) for key, row in choices.items()]

    def capture(self, window, quality):
        if not self.available() or quality not in QUALITIES:
            return None
        if self._portal_capture is not None:
            raw = self._portal_capture.capture(window, quality)
            image = decode_image(raw)
            width, height, _fps = QUALITIES[quality]
            return raw if image is not None and image.width() <= width and image.height() <= height else None
        with self._lock:
            row = self._windows.get(window)
        if row is None:
            return None
        result = self._run({'operation': 'capture', 'window': row, 'quality': quality})
        if not self.available() or not isinstance(result, str) or len(result) > 4 * ((MAX_BYTES + 2) // 3):
            return None
        try:
            raw = base64.b64decode(result, validate=True)
            image = decode_image(raw)
            width, height, _fps = QUALITIES[quality]
            return raw if image is not None and image.width() <= width and image.height() <= height else None
        except (ValueError, TypeError):
            return None

    def _worker(self, request):
        if getattr(sys, 'frozen', False):
            command = [sys.executable, WORKER_ARGUMENT]
        else:
            command = [sys.executable, str(Path(__file__).resolve()), WORKER_ARGUMENT]
        try:
            result = subprocess.run(command, input=json.dumps(request).encode('utf-8'),
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1.5,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if result.returncode == 0 and len(result.stdout) <= 100000:
                return json.loads(result.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        return None

    def close(self):
        if self._portal_capture is not None:
            self._portal_capture.close()
        with self._lock:
            self._closed = True
            self._windows.clear()

    def stop(self):
        if self._portal_capture is not None:
            self._portal_capture.stop()


def _windows_api():
    from ctypes import wintypes as w
    from shell_windows import _win_api
    user, kernel = _win_api()
    user.IsWindow.argtypes = [w.HWND]
    user.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    user.GetDesktopWindow.restype = user.GetShellWindow.restype = w.HWND
    user.GetAncestor.argtypes, user.GetAncestor.restype = [w.HWND, w.UINT], w.HWND
    return user, kernel


def _windows_record(hwnd, user, kernel):
    from ctypes import wintypes as w
    if (not user.IsWindow(hwnd) or not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd)
            or hwnd in (user.GetDesktopWindow(), user.GetShellWindow()) or user.GetAncestor(hwnd, 2) != hwnd):
        return None
    rect, pid = w.RECT(), w.DWORD()
    if not user.GetWindowRect(hwnd, ctypes.byref(rect)) or not (0 < rect.right-rect.left <= 4096 and 0 < rect.bottom-rect.top <= 4096):
        return None
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process = kernel.OpenProcess(0x1000, False, pid.value)
    if not process:
        return None
    try:
        created, ended, system, client = (w.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(process, ctypes.byref(created), ctypes.byref(ended),
                                      ctypes.byref(system), ctypes.byref(client)):
            return None
        title = ctypes.create_unicode_buffer(161)
        user.GetWindowTextW(hwnd, title, len(title))
        label = ''.join(char if ord(char) >= 32 and ord(char) != 127 else ' ' for char in title.value).strip()
        return dict(window=int(hwnd), pid=pid.value,
                    started=str((created.dwHighDateTime << 32) | created.dwLowDateTime), title=label) if label else None
    finally:
        kernel.CloseHandle(process)


def _same_window(selected, current):
    return current is not None and all(current[key] == selected[key] for key in ('window', 'pid', 'started'))


def _windows_capture(selected, user, kernel):
    from ctypes import wintypes as w
    hwnd = selected['window']
    if not _same_window(selected, _windows_record(hwnd, user, kernel)):
        return None
    gdi = ctypes.WinDLL('gdi32', use_last_error=True)
    user.GetDC.argtypes, user.GetDC.restype = [w.HWND], w.HDC
    user.ReleaseDC.argtypes = [w.HWND, w.HDC]
    user.PrintWindow.argtypes = [w.HWND, w.HDC, w.UINT]
    gdi.CreateCompatibleDC.argtypes, gdi.CreateCompatibleDC.restype = [w.HDC], w.HDC
    gdi.SelectObject.argtypes, gdi.SelectObject.restype = [w.HDC, w.HANDLE], w.HANDLE
    gdi.DeleteObject.argtypes, gdi.DeleteDC.argtypes = [w.HANDLE], [w.HDC]
    class BitmapInfo(ctypes.Structure):
        _fields_ = [('size', w.DWORD), ('width', w.LONG), ('height', w.LONG), ('planes', w.WORD),
                    ('bits', w.WORD), ('compression', w.DWORD), ('image_size', w.DWORD),
                    ('x', w.LONG), ('y', w.LONG), ('used', w.DWORD), ('important', w.DWORD)]
    gdi.CreateDIBSection.argtypes = [w.HDC, ctypes.POINTER(BitmapInfo), w.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]
    gdi.CreateDIBSection.restype = w.HANDLE
    rect = w.RECT()
    if not user.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    width, height = rect.right-rect.left, rect.bottom-rect.top
    if not (0 < width <= 4096 and 0 < height <= 4096):
        return None
    info = BitmapInfo(ctypes.sizeof(BitmapInfo), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    source = user.GetDC(hwnd)
    dc = gdi.CreateCompatibleDC(source) if source else None
    pixels = ctypes.c_void_p()
    bitmap = gdi.CreateDIBSection(dc, ctypes.byref(info), 0, ctypes.byref(pixels), None, 0) if dc else None
    previous = gdi.SelectObject(dc, bitmap) if bitmap else None
    try:
        # PrintWindow renders this HWND into private memory; BitBlt/grabWindow could expose other apps.
        if not bitmap or not pixels.value or not user.PrintWindow(hwnd, dc, 2):
            return None
        image = QImage(ctypes.string_at(pixels, width*height*4), width, height, width*4,
                       QImage.Format.Format_RGB32).copy()
        return image if _same_window(selected, _windows_record(hwnd, user, kernel)) else None
    finally:
        if previous:
            gdi.SelectObject(dc, previous)
        if bitmap:
            gdi.DeleteObject(bitmap)
        if dc:
            gdi.DeleteDC(dc)
        if source:
            user.ReleaseDC(hwnd, source)


def _x11_record(conn, xid):
    from Xlib import X
    from desktop_x11 import _property
    if xid == conn.root.id:
        return None
    window = conn.display.create_resource_object('window', xid)
    if window.get_attributes().map_state != X.IsViewable:
        return None
    geometry = window.get_geometry()
    if not (0 < geometry.width <= 4096 and 0 < geometry.height <= 4096):
        return None
    pid = _property(conn, window, '_NET_WM_PID')
    if not pid or int(pid[0]) <= 0:
        return None
    pid = int(pid[0])
    started = Path('/proc', str(pid), 'stat').read_text().rsplit(')', 1)[1].split()[19]
    raw = window.get_wm_name() or ''
    title = ''.join(char if ord(char) >= 32 and ord(char) != 127 else ' ' for char in str(raw))[:160].strip()
    return dict(window=int(xid), pid=pid, started=started, title=title) if title else None


def _x11_capture(conn, selected):
    from Xlib import X
    from Xlib.ext import composite
    xid = selected['window']
    if not conn.display.has_extension('Composite') or not _same_window(selected, _x11_record(conn, xid)):
        return None
    window = conn.display.create_resource_object('window', xid)
    pixmap = None
    redirected = False
    try:
        window.composite_redirect_window(composite.RedirectAutomatic)
        conn.display.sync()
        redirected = True
        pixmap = window.composite_name_window_pixmap()
        geometry = pixmap.get_geometry()
        if geometry.depth not in (24, 32) or not (0 < geometry.width <= 4096 and 0 < geometry.height <= 4096):
            return None
        image = pixmap.get_image(0, 0, geometry.width, geometry.height, X.ZPixmap, 0xffffffff)
        formats = conn.display.display.info.pixmap_formats
        fmt = next((item for item in formats if item.depth == geometry.depth), None)
        if fmt is None or fmt.bits_per_pixel != 32 or len(image.data) != geometry.width*geometry.height*4:
            return None
        # Fail closed for unusual pixel layouts instead of interpreting another drawable as a window.
        visual = next((v for screen in conn.display.display.info.roots for depth in screen.allowed_depths
                       for v in depth.visuals if v.visual_id == window.get_attributes().visual), None)
        if (visual is None or (visual.red_mask, visual.green_mask, visual.blue_mask) != (0xff0000, 0xff00, 0xff)
                or conn.display.display.info.image_byte_order != X.LSBFirst or sys.byteorder != 'little'):
            return None
        result = QImage(bytes(image.data), geometry.width, geometry.height, geometry.width*4,
                        QImage.Format.Format_RGB32).copy()
        return result if _same_window(selected, _x11_record(conn, xid)) else None
    finally:
        if pixmap is not None:
            pixmap.free()
        if redirected:
            window.composite_unredirect_window(composite.RedirectAutomatic)
        conn.display.sync()


def _native(request):
    from portal_capture_qt import desktop_safe
    if not desktop_safe() or request.get('operation') not in ('windows', 'capture'):
        return None
    selected, quality = request.get('window'), request.get('quality')
    if request['operation'] == 'capture' and (not isinstance(selected, dict) or quality not in QUALITIES):
        return None
    if sys.platform == 'win32':
        from ctypes import wintypes as w
        user, kernel = _windows_api()
        if request['operation'] == 'windows':
            rows = []
            callback_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
            def inspect(hwnd, _):
                row = _windows_record(hwnd, user, kernel)
                if row is not None:
                    rows.append(row)
                return len(rows) < 128
            user.EnumWindows.argtypes = [callback_type, w.LPARAM]
            user.EnumWindows(callback_type(inspect), 0)
            return rows
        image = _windows_capture(selected, user, kernel)
    elif sys.platform.startswith('linux') and not os.environ.get('WAYLAND_DISPLAY') and os.environ.get('XDG_SESSION_TYPE') != 'wayland':
        import desktop_x11
        with desktop_x11._session() as conn:
            if request['operation'] == 'windows':
                rows = []
                for xid in (desktop_x11._property(conn, conn.root, '_NET_CLIENT_LIST') or [])[:256]:
                    try:
                        row = _x11_record(conn, xid)
                        if row is not None:
                            rows.append(row)
                    except Exception:
                        continue
                    if len(rows) >= 128:
                        break
                return rows
            image = _x11_capture(conn, selected)
    else:
        return None
    raw = _encode(image, quality) if desktop_safe() else None
    return base64.b64encode(raw).decode('ascii') if raw else None


def _pipe_stream(standard, mode):
    if sys.platform != 'win32':
        return None
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetStdHandle.argtypes, kernel.GetStdHandle.restype = [ctypes.c_ulong], ctypes.c_void_p
    handle = kernel.GetStdHandle(standard)
    if not handle or handle == ctypes.c_void_p(-1).value:
        return None
    flags = os.O_BINARY | (os.O_RDONLY if standard == -10 else os.O_WRONLY)
    return os.fdopen(msvcrt.open_osfhandle(handle, flags), mode)


def dispatch_native_worker(argv=None):
    """Call before QApplication construction, including from the frozen executable's entry point."""
    argv = sys.argv if argv is None else argv
    if WORKER_ARGUMENT not in argv:
        return False
    if not feature_flags.APP_BEAM_ENABLED:
        return True
    incoming = outgoing = None
    try:
        # Windowed frozen executables have no Python stdio, even when the parent supplies pipes.
        incoming = getattr(sys.stdin, 'buffer', None) or _pipe_stream(-10, 'rb')
        outgoing = getattr(sys.stdout, 'buffer', None) or _pipe_stream(-11, 'wb')
        if incoming is None or outgoing is None:
            return True
        request = json.loads(incoming.read(4097))
        result = _native(request) if isinstance(request, dict) else None
    except Exception:
        result = None
    if outgoing is not None:
        outgoing.write(json.dumps(result).encode('utf-8'))
        outgoing.flush()
    return True


if __name__ == '__main__':
    dispatch_native_worker()
