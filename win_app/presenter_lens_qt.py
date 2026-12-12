"""Local click-through lens for Windows and X11; no portal prompt or remote frames."""

import os
import sys

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QCursor, QGuiApplication, QPainter, QPainterPath, QPen, QColor
from PySide6.QtWidgets import QWidget

from core.presenter_lens import Lens, overlaps
from portal_capture_qt import PortalCapture, decode_frame
from portal_physical import physical_displays
import theme


def supported():
    return (sys.platform == 'win32' or sys.platform.startswith('linux')
            and not os.environ.get('WAYLAND_DISPLAY') and os.environ.get('XDG_SESSION_TYPE') != 'wayland')


class _LensCapture(PortalCapture):
    def __init__(self):
        self._bindings = {}
        super().__init__(grab=self._screen_grab)

    def available(self):
        return supported() and super().available()

    def _screen_grab(self, region):
        x, y, width, height = region
        screens = []
        for screen in QGuiApplication.screens():
            rect = screen.geometry()
            if (rect.x() <= x and rect.y() <= y and x + width <= rect.x() + rect.width()
                    and y + height <= rect.y() + rect.height()):
                screens.append(screen)
        if len(screens) != 1:
            return None
        screen = screens[0]
        rect, ratio = screen.geometry(), screen.devicePixelRatio() or 1
        geometry = (rect.x(), rect.y(), round(rect.width() * ratio), round(rect.height() * ratio))
        physical = [identity for name, identity, box in physical_displays()
                    if name == screen.name() and box == geometry]
        if len(physical) != 1 or self._bindings.get(id(screen), physical[0]) != physical[0]:
            return None
        self._bindings[id(screen)] = physical[0]
        image = screen.grabWindow(0, x - rect.x(), y - rect.y(), width, height).toImage()
        if (screen not in QGuiApplication.screens() or
                [(name, identity, box) for name, identity, box in physical_displays()
                 if name == screen.name() and box == geometry] != [(screen.name(), physical[0], geometry)]):
            return None
        return image


class _LensWindow(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.image = None

    @theme.qt_override
    def paintEvent(self, _event):
        if self.image is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(3, 3, self.width() - 6, self.height() - 6)
        path = QPainterPath()
        path.addEllipse(rect)
        painter.setClipPath(path)
        painter.drawImage(rect, self.image)
        painter.setClipping(False)
        painter.setPen(QPen(QColor('black'), 5))
        painter.drawEllipse(rect)
        painter.setPen(QPen(QColor('white'), 2))
        painter.drawEllipse(rect)
        painter.end()


class _Overlay:
    def __init__(self):
        self.window = None
        self._shown = None

    def locate(self):
        point = QCursor.pos()
        screens = []
        for screen in QGuiApplication.screens():
            rect = screen.geometry()
            screens.append((rect.x(), rect.y(), rect.width(), rect.height()))
        return (point.x(), point.y()), screens

    def prepare(self, plan):
        if self._shown is not None and overlaps(self._shown, plan.source):
            self.hide()
            # Flush the hide to X11/the window system before a queued grab can sample it.
            QGuiApplication.sync()
        return True

    def present(self, frame, plan):
        image = decode_frame(frame)
        if image is None:
            return False
        if self.window is None:
            self.window = _LensWindow()
        self.window.image = image
        self.window.setGeometry(*plan.lens)
        self._shown = plan.lens
        self.window.show()
        self.window.update()
        return True

    def hide(self):
        if self.window is not None:
            self.window.image = None
            self.window.hide()
        self._shown = None

    def close(self):
        self.hide()
        if self.window is not None:
            self.window.close()
            self.window.deleteLater()
            self.window = None


class PresenterLens(QObject):
    _completed = Signal(object)

    def __init__(self):
        super().__init__()
        self._completed.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        self._lens = Lens(_LensCapture, _Overlay(), self._completed.emit)
        self._clock = QTimer(self)
        self._clock.setInterval(125)
        self._clock.timeout.connect(self.tick)

    @Slot(object)
    def _deliver(self, callback): callback()

    @property
    def active(self): return self._lens.active

    @property
    def status(self): return self._lens.status

    def set_enabled(self, enabled, *, zoom=2.0, radius=96):
        accepted = self._lens.set_enabled(enabled, zoom=zoom, radius=radius)
        if self.active:
            self._clock.start()
        else:
            self._clock.stop()
        return accepted

    def tick(self):
        self._lens.tick()
        if not self.active:
            self._clock.stop()

    def close(self):
        self._clock.stop()
        self._lens.close()
