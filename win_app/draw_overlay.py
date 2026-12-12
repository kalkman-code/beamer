"""Draw the crossing: a window over every display, and a line that follows the pointer round the
edge of the display first clicked (core.drawn), on the GUI thread."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from core import alpha as core_alpha, drawn
from core.i18n import tr

import edge_glow
import theme
from identify_overlay import screen_assignments

# The line runs just inside the edge so the whole of it shows, and turns each corner on this radius.
INSET = 8.0
RADIUS = 28.0
LINE = 6.0


def display_screens(screens, displays, wayland=False):
    """[(display key, screen)]: the app's display keys matched to Qt's screens as Identify screens
    matches them. A machine that keys no display has one screen, keyed None, or none it can draw on."""
    if displays:
        return [(key, screen) for screen, key in
                screen_assignments(screens, displays, {key: key for key in displays}, wayland=wayland)]
    return [(None, screens[0])] if len(screens) == 1 else []


def local_on(origin, point):
    """`point` (global) in the display whose top-left is `origin`, for core.drawn, which clamps a
    point off that display to its nearest edge."""
    return point[0] - origin[0], point[1] - origin[1]


class DrawWindow(QWidget):
    """One display's part of the overlay. It shows; the session it reports to decides."""

    def __init__(self, session, key, screen, wayland, parent=None):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.session, self.key, self.wayland = session, key, wayland
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setWindowTitle(core_alpha.titled(tr("Beamer — Draw the crossing")))
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.hover = None
        self.hinted = ""
        self.card = QFrame(self)
        self.card.setObjectName("draw_card")
        self.card.setStyleSheet(
            f"QFrame#draw_card {{ background: {theme.colour('panel')}; border: 1px solid {theme.colour('edge')};"
            f" border-radius: {round(theme.RADIUS['keycap'] * 2)}px; }}")
        row = QHBoxLayout(self.card)
        row.setContentsMargins(16, 10, 10, 10)
        row.setSpacing(14)
        self.hint = QLabel("")
        self.hint.setFont(theme.font(theme.TYPE["body"]))
        self.hint.setStyleSheet(f"color: {theme.colour('ink')}; background: transparent;")
        row.addWidget(self.hint)
        cancel = QPushButton(tr("Cancel"))
        cancel.setProperty("vernier", "small")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(lambda: self.session.finish(None))
        row.addWidget(cancel)
        if QGuiApplication.platformName() == "xcb":
            self.setWindowFlag(Qt.WindowType.X11BypassWindowManagerHint, True)

    def open(self):
        if self.wayland:
            # A Wayland client cannot place a window; asked for full screen, the compositor puts it
            # on the output of the screen it was given.
            self.showFullScreen()
        else:
            self.show()
            edge_glow.keep_on_top(self)

    def set_hint(self, text):
        self.hinted = text
        self.card.setVisible(bool(text))
        if text:
            self.hint.setText(core_alpha.titled(text))
            self.card.adjustSize()
            self.card.move(round((self.width() - self.card.width()) / 2), round((self.height() - self.card.height()) / 2))

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Kept as text, not read back from the card: a card is never visible before its window is.
        self.set_hint(self.hinted)

    def _global(self, event):
        point = self.mapToGlobal(event.position().toPoint())
        return float(point.x()), float(point.y())

    @theme.qt_override
    def mouseMoveEvent(self, event):
        self.session.moved(self, self._global(event))

    @theme.qt_override
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.session.clicked(self, self._global(event))
        elif event.button() == Qt.MouseButton.RightButton:
            self.session.finish(None)

    @theme.qt_override
    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.session.finish(None)
        else:
            super().keyPressEvent(event)

    @theme.qt_override
    def closeEvent(self, event):
        # Closed some other way than by the session (Alt+F4, the compositor): the same as Cancel.
        self.session.finish(None)
        super().closeEvent(event)

    @theme.qt_override
    def paintEvent(self, _event):
        session = self.session
        chosen = session.window is self
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        scrim = QColor(theme.colour("panel"))
        scrim.setAlphaF(.62 if session.window is not None and not chosen else .38)
        painter.fillRect(self.rect(), scrim)
        width, height = float(self.width()), float(self.height())
        if session.window is None or chosen:
            guide = QPen(QColor(theme.colour("edge")), 1.5)
            guide.setDashPattern([4.0, 4.0])
            painter.setPen(guide)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(INSET, INSET, width - 2 * INSET, height - 2 * INSET), RADIUS, RADIUS)
        signal = QColor(theme.colour("signal"))
        if chosen and session.stroke is not None:
            stroke = session.stroke
            points = drawn.line_points(width, height, stroke.start, stroke.travel, INSET, RADIUS, spacing=3.0)
            line = QPainterPath(QPointF(*points[0]))
            for point in points[1:]:
                line.lineTo(QPointF(*point))
            pen = QPen(signal, LINE)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPath(line)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(signal)
            painter.drawEllipse(QPointF(*points[0]), LINE, LINE)
            painter.setBrush(QColor(theme.colour("panel")))
            painter.setPen(QPen(signal, 2.0))
            painter.drawEllipse(QPointF(*points[-1]), LINE - 1, LINE - 1)
        elif self.hover is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(signal)
            painter.drawEllipse(QPointF(*self.hover), LINE, LINE)
        painter.end()


class DrawCrossing:
    """One drawing: shows a DrawWindow on every display, and calls `on_done` once, with
    {"display", "path"} for a finished line or None when it was cancelled."""

    def __init__(self, displays, name, on_done, screens=None, *, parent=None):
        self.name, self.on_done = name, on_done
        self.window = self.stroke = None
        self.windows = []
        self._done = False
        wayland = QGuiApplication.platformName().startswith("wayland")
        screens = list(QGuiApplication.screens() if screens is None else screens)
        self.windows = [DrawWindow(self, key, screen, wayland, parent)
                        for key, screen in display_screens(screens, displays, wayland)]

    def open(self):
        """False when there is no display it can tell apart to draw on."""
        if not self.windows:
            return False
        for window in self.windows:
            window.set_hint(tr("Click the edge where the way to {name} starts · Esc cancels").format(name=self.name))
            window.open()
        under = next((window for window in self.windows if window.geometry().contains(QCursor.pos())),
                     self.windows[0])
        under.raise_()
        under.activateWindow()
        under.setFocus()
        return True

    def _origin(self, window):
        top_left = window.mapToGlobal(window.rect().topLeft())
        return float(top_left.x()), float(top_left.y())

    def moved(self, window, point):
        if self.stroke is not None:
            self.stroke.move(*local_on(self._origin(self.window), point))
            self.window.update()
            return
        for other in self.windows:
            other.hover = None
        x, y = local_on(self._origin(window), point)
        width, height = float(window.width()), float(window.height())
        window.hover = drawn.rounded_point(width, height, drawn.project(width, height, x, y), INSET, RADIUS)
        for other in self.windows:
            other.update()

    def clicked(self, window, point):
        if self.stroke is None:
            self.window = window
            self.stroke = drawn.Stroke(window.width(), window.height())
            self.stroke.begin(*local_on(self._origin(window), point))
            for other in self.windows:
                other.hover = None
                other.set_hint(tr("Follow the edge, round a corner if you like, and click to finish · Esc cancels")
                               if other is window else "")
                other.update()
            return
        pieces = self.stroke.finish(*local_on(self._origin(self.window), point))
        if pieces:
            self.finish({"display": self.window.key, "path": pieces})

    def finish(self, drawing):
        if self._done:
            return
        self._done = True
        for window in self.windows:
            window.hide()
            window.close()
        self.windows = []
        self.on_done(drawing)

