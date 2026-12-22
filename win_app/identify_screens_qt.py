"""Static, click-through Qt numbers on the physical displays used by the Crossing map."""

from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QWidget

import theme
from core import screen_identification as identify
from core.return_edge import Rect


class ScreenNumber(QWidget):
    def __init__(self, number, screen):
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.X11BypassWindowManagerHint)
        self.number = number
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setScreen(screen)
        g = screen.geometry()
        self.setGeometry(*identify.badge(Rect(g.x(), g.y(), g.width(), g.height())))

    @theme.qt_override
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.colour("panel")))
        painter.drawRoundedRect(QRectF(self.rect()), theme.RADIUS["keycap"], theme.RADIUS["keycap"])
        painter.setPen(QColor(theme.colour("ink")))
        painter.setFont(theme.font(min(theme.TYPE["code"], self.height() * .6), 600, exact=True))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.number)
        painter.end()


class ScreenIdentifier(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.windows = []
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        QApplication.instance().aboutToQuit.connect(self.hide)
        QApplication.instance().screenRemoved.connect(self.hide)

    def show(self, display_map, *, dark=None):
        self.hide()
        if dark is not None:
            theme.set_dark(dark)
        from desktop_portal import _match_rectangles

        screens = QApplication.screens()
        geometry = [Rect(s.geometry().x(), s.geometry().y(), s.geometry().width(), s.geometry().height())
                    for s in screens]
        source = list(display_map.values())
        matched = _match_rectangles(geometry, source)
        if len(matched) != len(screens):
            raise RuntimeError("Display geometry could not be matched to the screen numbers")
        entries = identify.screens(display_map)
        try:
            for screen, rect in zip(screens, matched):
                number = next(number for _, number, physical in entries if physical == rect)
                window = ScreenNumber(number, screen)
                self.windows.append(window)
                window.show()
        except Exception:
            self.hide()
            raise
        self.timer.start(identify.DURATION_MS)

    def hide(self):
        self.timer.stop()
        for window in self.windows:
            window.close()
            window.deleteLater()
        self.windows.clear()
