"""Click-through pointer-style overlay for Windows and X11 Linux."""

from __future__ import annotations

import ctypes
import ctypes.util
import sys

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPainterPath, QPen, QRegion
from PySide6.QtWidgets import QWidget

from core import pointer_style
from frame_clock import frame_timer, start_paced
import platform_parts
import theme

_STATIC_CLASS = "STATIC"


def supported() -> bool:
    """Return True when the current desktop session supports click-through pointer overlays."""
    if sys.platform == "win32":
        return True
    if sys.platform.startswith("linux") and not platform_parts.WAYLAND:
        x11_name = ctypes.util.find_library("X11") or "libX11.so.6"
        xext_name = ctypes.util.find_library("Xext") or "libXext.so.6"
        try:
            ctypes.CDLL(x11_name)
            ctypes.CDLL(xext_name)
            return True
        except OSError:
            return False
    return False


if sys.platform == "win32":
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    WS_POPUP = 0x80000000
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    SW_SHOWNOACTIVATE = 4
    SW_HIDE = 0
    ULW_ALPHA = 0x00000002
    AC_SRC_OVER = 0x00
    AC_SRC_ALPHA = 0x01
    DIB_RGB_COLORS = 0

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class SIZE(ctypes.Structure):
        _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte),
            ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte),
            ("AlphaFormat", ctypes.c_ubyte),
        ]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
         ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.UpdateLayeredWindow.restype = wintypes.BOOL
    user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND,
        wintypes.HDC,
        ctypes.POINTER(POINT),
        ctypes.POINTER(SIZE),
        wintypes.HDC,
        ctypes.POINTER(POINT),
        wintypes.COLORREF,
        ctypes.POINTER(BLENDFUNCTION),
        wintypes.DWORD,
    ]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]


def _paint_pointer_style(painter: QPainter, rect: QRectF, cx: float, cy: float, state: dict[str, object]) -> None:
    r, g, b = state.get("rgb", (0.95, 0.25, 0.22))
    colour = QColor.fromRgbF(float(r), float(g), float(b), 0.94)
    radius = float(state.get("radius", 16.0))
    style = state.get("style", "dot")
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    if style == "spotlight":
        spot = float(state.get("spotlight_radius", 84.0))
        outer = QPainterPath()
        outer.addRect(rect)
        hole = QPainterPath()
        hole.addEllipse(QPointF(cx, cy), spot, spot)
        dim = outer.subtracted(hole)
        painter.fillPath(dim, QColor(8, 10, 16, 142))
        pen = QPen(colour, 2.2)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), spot, spot)
        return

    if style == "dot":
        glow = QColor.fromRgbF(float(r), float(g), float(b), 0.28)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QPointF(cx, cy), radius * 1.45, radius * 1.45)
        painter.setBrush(colour)
        painter.drawEllipse(QPointF(cx, cy), radius, radius)
        return

    if style == "ring":
        pen = QPen(colour, max(2.5, radius * 0.22))
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), radius, radius)
        return

    if style == "crosshair":
        arm = radius * 1.35
        gap = max(4.0, radius * 0.35)
        pen = QPen(colour, 2.2)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(cx - arm, cy), QPointF(cx - gap, cy))
        painter.drawLine(QPointF(cx + gap, cy), QPointF(cx + arm, cy))
        painter.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy - gap))
        painter.drawLine(QPointF(cx, cy + gap), QPointF(cx, cy + arm))
        ring_pen = QPen(colour, 1.6)
        painter.setPen(ring_pen)
        painter.drawEllipse(QPointF(cx, cy), radius * 0.65, radius * 0.65)


class _Win32PointerOverlay:
    def __init__(self) -> None:
        self._hwnd = 0
        self._visible = False

    def ensure_hwnd(self) -> int:
        if self._hwnd:
            return self._hwnd
        ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        self._hwnd = user32.CreateWindowExW(
            ex_style,
            _STATIC_CLASS,
            "",
            WS_POPUP,
            0,
            0,
            1,
            1,
            0,
            0,
            0,
            None,
        )
        return self._hwnd

    def hide(self) -> None:
        if self._hwnd and self._visible:
            user32.ShowWindow(self._hwnd, SW_HIDE)
            self._visible = False

    def close(self) -> None:
        if self._hwnd:
            user32.DestroyWindow(self._hwnd)
            self._hwnd = 0
            self._visible = False

    def render(self, state: dict[str, object]) -> None:
        hwnd = self.ensure_hwnd()
        if not hwnd:
            return
        pt = POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return
        cx_phys, cy_phys = int(pt.x), int(pt.y)
        style = state.get("style", "dot")
        if style == "spotlight":
            mon = self._monitor_for_point(cx_phys, cy_phys)
            left, top, width, height = mon
            local_x = float(cx_phys - left)
            local_y = float(cy_phys - top)
        else:
            pad = int(max(float(state.get("radius", 16.0)) * 2.2, 48.0))
            width = height = pad * 2
            left = cx_phys - pad
            top = cy_phys - pad
            local_x = float(pad)
            local_y = float(pad)

        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        _paint_pointer_style(painter, QRectF(0.0, 0.0, float(width), float(height)), local_x, local_y, state)
        painter.end()

        screen_dc = user32.GetDC(0)
        if not screen_dc:
            return
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        dib = gdi32.CreateDIBSection(screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if dib and bits.value:
            buf = image.constBits()
            ctypes.memmove(bits.value, buf, image.sizeInBytes())
            old = gdi32.SelectObject(mem_dc, dib)
            pos = POINT(left, top)
            size = SIZE(width, height)
            src = POINT(0, 0)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            user32.UpdateLayeredWindow(
                hwnd,
                screen_dc,
                ctypes.byref(pos),
                ctypes.byref(size),
                mem_dc,
                ctypes.byref(src),
                0,
                ctypes.byref(blend),
                ULW_ALPHA,
            )
            if not self._visible:
                user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                self._visible = True
            gdi32.SelectObject(mem_dc, old)
        if dib:
            gdi32.DeleteObject(dib)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(0, screen_dc)

    @staticmethod
    def _monitor_for_point(x: int, y: int) -> tuple[int, int, int, int]:
        for screen in QGuiApplication.screens():
            geom = screen.geometry()
            dpr = float(screen.devicePixelRatio() or 1.0)
            left = int(round(geom.x() * dpr))
            top = int(round(geom.y() * dpr))
            width = max(1, int(round(geom.width() * dpr)))
            height = max(1, int(round(geom.height() * dpr)))
            if left <= x <= left + width and top <= y <= top + height:
                return left, top, width, height
        primary = QGuiApplication.primaryScreen()
        if primary is not None:
            geom = primary.geometry()
            dpr = float(primary.devicePixelRatio() or 1.0)
            return (
                int(round(geom.x() * dpr)),
                int(round(geom.y() * dpr)),
                max(1, int(round(geom.width() * dpr))),
                max(1, int(round(geom.height() * dpr))),
            )
        return 0, 0, 1920, 1080


class _QtX11PointerOverlay(QWidget):
    def __init__(self) -> None:
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.BypassWindowManagerHint
        )
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._state: dict[str, object] | None = None
        self._cursor = QPointF(0.0, 0.0)

    def render_state(self, state: dict[str, object]) -> None:
        self._state = state
        pos = QCursor.pos()
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        geom: QRect = screen.geometry()
        if self.geometry() != geom:
            self.setGeometry(geom)
        self._cursor = QPointF(float(pos.x() - geom.x()), float(pos.y() - geom.y()))
        self._apply_x11_click_through()
        if not self.isVisible():
            self.show()
        self.update()

    def _apply_x11_click_through(self) -> None:
        try:
            self.setMask(QRegion())
            x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
            xext = ctypes.CDLL(ctypes.util.find_library("Xext") or "libXext.so.6")
            x11.XOpenDisplay.restype = ctypes.c_void_p
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            x11.XFlush.argtypes = [ctypes.c_void_p]
            xext.XShapeCombineRectangles.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            dpy = x11.XOpenDisplay(None)
            if dpy:
                xext.XShapeCombineRectangles(dpy, int(self.winId()), 2, 0, 0, None, 0, 0, 0)
                x11.XFlush(dpy)
                x11.XCloseDisplay(dpy)
        except Exception:
            pass

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        if not pointer_style.shown(self._state):
            return
        painter = QPainter(self)
        _paint_pointer_style(
            painter,
            QRectF(0.0, 0.0, float(self.width()), float(self.height())),
            float(self._cursor.x()),
            float(self._cursor.y()),
            self._state,
        )
        painter.end()


class PointerStyleOverlay(QObject):
    """Platform dispatcher for Windows and X11 Linux pointer-style overlays."""

    def __init__(self) -> None:
        super().__init__()
        self._supported = supported()
        self._state: dict[str, object] | None = None
        self._clock = frame_timer(self, self._tick)
        self._win32 = _Win32PointerOverlay() if sys.platform == "win32" else None
        self._x11: _QtX11PointerOverlay | None = None

    def update(self, state: dict[str, object] | None) -> bool:
        if state is not None and not self._supported:
            return False
        if not self._supported:
            return True
        self._state = dict(state) if isinstance(state, dict) else None
        if pointer_style.shown(self._state):
            self._render()
            start_paced(self._clock)
        else:
            self._clock.stop()
            self._hide()
        return True

    def close(self) -> None:
        self._clock.stop()
        self._state = None
        if self._win32 is not None:
            self._win32.close()
        if self._x11 is not None:
            self._x11.hide()
            self._x11.close()
            self._x11 = None

    def _hide(self) -> None:
        if self._win32 is not None:
            self._win32.hide()
        if self._x11 is not None:
            self._x11.hide()

    def _tick(self) -> None:
        if not pointer_style.shown(self._state):
            self._clock.stop()
            self._hide()
            return
        self._render()

    def _render(self) -> None:
        if self._state is None:
            return
        if self._win32 is not None:
            self._win32.render(self._state)
            return
        if self._x11 is None:
            self._x11 = _QtX11PointerOverlay()
        self._x11.render_state(self._state)
