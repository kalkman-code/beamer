"""Shared Qt interaction-state paint geometry and colours."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QBrush, QPainter, QPen

import theme
import tokens


STATES = frozenset(("hover", "pressed", "focus", "selected"))


def content_rect(rect):
    horizontal, vertical = tokens.STATE_PADDING
    return QRectF(rect).adjusted(horizontal, vertical, -horizontal, -vertical)


def paint_rect(painter, rect, state, *, radius=5, fill=None, outline=None, extra=0):
    if state not in STATES and state is not None:
        raise ValueError(f"Unknown highlight state: {state}")
    target = content_rect(rect).adjusted(extra, extra, -extra, -extra)
    if target.width() <= 0 or target.height() <= 0 or state is None:
        return target
    if fill is None:
        fill = {"hover": theme.hover_fill(), "pressed": theme.pressed_fill(),
                "focus": None, "selected": theme.colour("signal_dim")}[state]
    if outline is None and state in ("focus", "selected"):
        outline = "signal" if state == "selected" else "ink"
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(theme.colour(outline)), 2) if outline else QPen(Qt.PenStyle.NoPen))
    painter.setBrush(QBrush(QColor(fill)) if fill else QBrush(Qt.BrushStyle.NoBrush))
    painter.drawRoundedRect(target, radius, radius)
    painter.restore()
    return target


def paint_box(painter, rect, *, fill, border, dashed, pressed=False, focused=False):
    """Paint the frame of a boxed control around its already inset content."""
    frame = QRectF(rect).adjusted(.5, .5, -.5, -.5)
    pen = QPen(border, 1)
    if dashed:
        pen.setDashPattern([3.0, 3.0])
    painter.save()
    painter.setPen(pen)
    painter.setBrush(fill if fill is not None else Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(frame, 5, 5)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if pressed:
        painter.setPen(QPen(QColor(0, 0, 0, 90), 1))
        painter.drawRoundedRect(frame.adjusted(1, 1, -1, -1), 4, 4)
    if focused:
        painter.setOpacity(1)
        painter.setPen(QPen(QColor(theme.colour("signal")), 2))
        painter.drawRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), 5, 5)
    painter.restore()


def control_state(control):
    if hasattr(control, "isDown") and control.isDown():
        return "pressed"
    if hasattr(control, "isChecked") and control.isChecked():
        return "selected"
    if control.underMouse():
        return "hover"
    return None
