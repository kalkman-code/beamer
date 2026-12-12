"""Pointer input for Qt widget tests and capture drivers."""

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QHoverEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


def move_pointer(widget, point=None):
    """Move within a shown test window. Start on a neutral point before moving onto a control."""
    if point is None:
        point = widget.rect().center()
    window = widget.window().windowHandle()
    # The QWidget overload can move the desktop cursor. The QWindow overload delivers the move in Qt.
    QTest.mouseMove(window, window.mapFromGlobal(widget.mapToGlobal(point)))


def move_popup_pointer(view, point):
    """Dispatch the popup viewport events independently of the desktop cursor."""
    viewport = view.viewport()
    local = QPointF(point)
    global_position = QPointF(viewport.mapToGlobal(point))
    QApplication.sendEvent(viewport, QMouseEvent(
        QEvent.Type.MouseMove, local, global_position, Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    QApplication.sendEvent(viewport, QHoverEvent(
        QEvent.Type.HoverMove, local, global_position, QPointF(-1, -1)))
