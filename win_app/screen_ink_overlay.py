"""Input-transparent Qt overlay for Pocket screen ink."""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from core.screen_ink import SCALE, stroke_width
import theme

DURATION_MS = 8_000
FADE_MS = 500
INK = QColor("#FFD60A")
# Yellow alone vanishes on a white page; a soft dark edge keeps it legible on any desktop.
HALO = QColor(0, 0, 0, 115)
HALO_DIP = 1.5


def resolve_screen(display, screens=None):
    screens = list(QGuiApplication.screens() if screens is None else screens)
    if not screens:
        return None
    text = str(display or "")
    gdi_name = text.split("|", 1)[0]
    match = next((screen for screen in screens if screen.name() == gdi_name), None)
    if match is not None:
        return match
    if text.isdecimal() and int(text) < len(screens):
        return screens[int(text)]
    return QGuiApplication.primaryScreen() if screens else None


def native_size(screen, fallback):
    if screen is None:
        return fallback
    factor = screen.devicePixelRatio()
    geometry = screen.geometry()
    width, height = round(geometry.width() * factor), round(geometry.height() * factor)
    return (width, height) if width > 0 and height > 0 else fallback


def _system_reduced_motion():
    try:
        from effect_overlay import system_reduced_motion
        return system_reduced_motion()
    except Exception:
        return False


class InkWindow(QWidget):
    def __init__(self, screen, strokes, pixels, *, parent=None):
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput
                 | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.strokes = strokes
        self.pixels = pixels
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if screen is not None:
            self.setScreen(screen)
            self.setGeometry(screen.geometry())
        else:
            self.setGeometry(0, 0, pixels[0], pixels[1])

    @theme.qt_override
    def paintEvent(self, _event):
        width, height = self.width(), self.height()
        native_width, native_height = self.pixels
        ratio = self.devicePixelRatioF() or 1.0
        line = stroke_width(native_width, native_height) / ratio
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for colour, extra in ((HALO, HALO_DIP * 2), (INK, 0.0)):
            width_px = line + extra
            pen = QPen(QColor(colour), width_px)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            for stroke in self.strokes:
                points = tuple(QPointF(x * width / SCALE, y * height / SCALE) for x, y in stroke)
                if len(points) == 1:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(colour))
                    painter.drawEllipse(points[0], width_px / 2, width_px / 2)
                    continue
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                path = QPainterPath(points[0])
                for point in points[1:]:
                    path.lineTo(point)
                painter.drawPath(path)
        painter.end()


class ScreenInkOverlay:
    def __init__(self, parent=None, *, clock=time.monotonic, reduce_motion=None):
        self.parent = parent
        self._clock = clock
        self._reduce_motion = reduce_motion or _system_reduced_motion
        self._window = None
        self._still = False
        self._started = 0.0
        self._timer = QTimer(parent)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._tick)

    @property
    def window(self):
        return self._window

    def show(self, drawing):
        self.hide()
        screen = resolve_screen(drawing["display"])
        pixels = native_size(screen, (drawing["width"], drawing["height"]))
        window = InkWindow(screen, drawing["strokes"], pixels, parent=self.parent)
        self._window = window
        self._started = self._clock()
        # Read once: on Linux it asks gsettings or kreadconfig, far too slow for every tick.
        self._still = self._reduce_motion()
        window.show()
        self._timer.start()
        return True

    def _tick(self):
        window = self._window
        if window is None:
            self._timer.stop()
            return
        elapsed = self._clock() - self._started
        if elapsed >= DURATION_MS / 1000:
            self.hide()
            return
        # Reduced motion: the ink stays solid and goes at the end, with no fade.
        if elapsed >= (DURATION_MS - FADE_MS) / 1000 and not self._still:
            window.setWindowOpacity(max(0.0, (DURATION_MS / 1000 - elapsed) / (FADE_MS / 1000)))

    def hide(self):
        self._timer.stop()
        window, self._window = self._window, None
        if window is not None:
            window.close()
