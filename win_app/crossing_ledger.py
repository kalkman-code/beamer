"""The Crossing ledger: kept intent, edited directly in each machine's row."""

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QAccessible, QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAccessibleWidget, QCheckBox, QFrame, QGraphicsOpacityEffect,
                               QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QPushButton,
                               QSizePolicy, QStyle, QStyleOptionButton, QVBoxLayout, QWidget)
from shiboken6 import isValid

from core.i18n import N_, tr
from core import alpha as core_alpha, profiles, ways
import highlight_style
import theme
import widgets


def _accessible_factory(_name, obj):
    role = obj.property("ledger_role") if isinstance(obj, QWidget) else None
    roles = {"table": QAccessible.Role.Table, "row": QAccessible.Role.Row,
             "columnheader": QAccessible.Role.ColumnHeader, "rowheader": QAccessible.Role.RowHeader,
             "cell": QAccessible.Role.Cell}
    if role in roles:
        return QAccessibleWidget(obj, roles[role])


QAccessible.installFactory(_accessible_factory)


def _quiet(text, callback=None):
    button = QPushButton(text)
    button.setProperty("vernier", "plain")
    button.setProperty("ledger_quiet", True)
    button.setFont(theme.font(theme.TYPE["note"]))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setMinimumWidth(0)
    button.setFixedHeight(24)
    _quiet_style(button)
    if callback:
        button.clicked.connect(callback)
    return button


def _quiet_style(button):
    theme.keep_text_style(button, lambda: f"QPushButton {{ color: {theme.colour('ink_2')}; background: transparent; border: 0; padding: 0; font-size: {theme.text_px(theme.TYPE['note'])}px; font-weight: 400; text-align: left; }} QPushButton:focus {{ border: 1px solid {theme.colour('signal')}; }}")


SIDE_NAMES = {"left": N_("Left"), "right": N_("Right"), "top": N_("Top"), "bottom": N_("Bottom")}
CORNER_TITLES = {"top_left": N_("Top left"), "top_right": N_("Top right"),
                 "bottom_left": N_("Bottom left"), "bottom_right": N_("Bottom right")}
CHIP_HEIGHT = 28


def _tone(name, alpha=1.0):
    tone = QColor(theme.colour(name))
    tone.setAlphaF(alpha)
    return tone


def _mix(one, two, amount):
    one, two = QColor(theme.colour(one)), QColor(theme.colour(two))
    return QColor(*(round(a + (b - a) * amount) for a, b in zip(one.getRgb()[:3], two.getRgb()[:3])))


class _Flow(QLayout):
    """Chips that wrap onto further lines at the cell's width, 6 px apart."""

    def __init__(self, parent=None, gap=6):
        super().__init__(parent)
        self._items, self._gap = [], gap
        widgets.dispose_layout_items_on_destroy(self, self._items)
        self.setContentsMargins(0, 0, 0, 0)

    @theme.qt_override
    def addItem(self, item):
        self._items.append(item)

    def _live_items(self):
        live = []
        for item in self._items:
            if not isValid(item):
                continue
            try:
                widget = item.widget()
            except RuntimeError:
                continue
            if widget is not None and not isValid(widget):
                widgets.delete_layout_item(item)
                continue
            live.append(item)
        if len(live) != len(self._items):
            self._items[:] = live
        return live

    @theme.qt_override
    def count(self):
        return len(self._live_items())

    @theme.qt_override
    def itemAt(self, index):
        items = self._live_items()
        return items[index] if 0 <= index < len(items) else None

    @theme.qt_override
    def takeAt(self, index):
        items = self._live_items()
        return self._items.pop(index) if 0 <= index < len(items) else None

    def order(self, ordered_widgets):
        by_widget = {item.widget(): item for item in self._live_items() if item.widget() is not None}
        self._items[:] = []
        for widget in ordered_widgets:
            if not isValid(widget):
                continue
            item = by_widget.pop(widget, None)
            if item is None:
                self.addWidget(widget)
            else:
                self._items.append(item)
        for item in by_widget.values():
            if isValid(item):
                widgets.delete_layout_item(item)
        self.invalidate()

    @theme.qt_override
    def hasHeightForWidth(self):
        return True

    @theme.qt_override
    def heightForWidth(self, width):
        return self._place(QRect(0, 0, width, 0), False)

    @theme.qt_override
    def minimumHeightForWidth(self, width):
        return self.heightForWidth(width)

    @theme.qt_override
    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._place(rect, True)

    @theme.qt_override
    def sizeHint(self):
        shown = [item for item in self._live_items() if not item.isEmpty()]
        margins = self.contentsMargins()
        width = (sum(item.sizeHint().width() for item in shown) + self._gap * max(0, len(shown) - 1)
                 + margins.left() + margins.right())
        return QSize(width, self.heightForWidth(width))

    @theme.qt_override
    def minimumSize(self):
        shown = [item for item in self._live_items() if not item.isEmpty()]
        margins = self.contentsMargins()
        return QSize(max((item.minimumSize().width() for item in shown), default=0)
                     + margins.left() + margins.right(),
                     (CHIP_HEIGHT if shown else 0) + margins.top() + margins.bottom())

    def _place(self, rect, apply):
        origin_y = rect.y()
        margins = self.contentsMargins()
        rect = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line = rect.x(), rect.y(), 0
        shown = [item for item in self._live_items() if not item.isEmpty()]
        for item in shown:
            hint = item.sizeHint()
            width = min(hint.width(), max(1, rect.width()))
            remaining = rect.right() + 1 - x
            if isinstance(item.widget(), _Chip) and remaining >= item.widget().minimumSizeHint().width():
                width = min(width, remaining)
            if x > rect.x() and x + width > rect.x() + rect.width():
                x, y = rect.x(), y + line + self._gap
                line = 0
            if getattr(self, 'trailing_last', False) and item is shown[-1]:
                # A destructive last action is separated by the free space on its line.
                x = max(x, rect.x() + rect.width() - width)
            widget = item.widget()
            height = widget.heightForWidth(width) if isinstance(widget, _Chip) or widget.hasHeightForWidth() else hint.height()
            if apply:
                item.setGeometry(QRect(QPoint(x, y), QSize(width, height)))
            x += width + self._gap
            line = max(line, height)
        return y + line - origin_y + margins.bottom() if line else margins.top() + margins.bottom()


class _Segment(QPushButton):
    """One third of a contact chip's bar: a 9 px wide button laid over the drawn bar."""

    def __init__(self, parent, callback):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlat(True)
        self.restyle()
        self.clicked.connect(lambda _checked=False: callback())

    def restyle(self):
        self.setStyleSheet("QPushButton { background: transparent; border: 0; padding: 0; min-width: 0; min-height: 0; }"
                           " QPushButton[keyboard_ring=\"true\"]:focus { border: 1px solid " + theme.colour("signal") + "; }")

    @theme.qt_override
    def nextCheckState(self):
        pass


class _Chip(QPushButton):
    """One side of This PC as a chip: a drawn icon, the label, and for the contact side a thirds bar."""

    def __init__(self, side, on_click, on_third):
        super().__init__()
        self.side, self.kind, self.text_, self.picked = side, "free", "", ()
        self.edge_on = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(CHIP_HEIGHT)
        # The flow owns height; a page-wide fit can observe a temporary chip width.
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setSizePolicy(policy)
        self.setStyleSheet("QPushButton { padding: 0; min-width: 0; min-height: 0; }")
        self.setFont(theme.font(12))
        self.clicked.connect(lambda _checked=False: on_click(self.side))
        self.segments = {}
        for third in ways.PARTS:
            segment = _Segment(self, lambda third=third: on_third(third))
            segment.hide()
            self.segments[third] = segment

    @theme.qt_override
    def nextCheckState(self):
        pass

    def set_state(self, kind, text, on, tooltip, name, edge_on=False, picked=(), enabled=True, segments_enabled=True):
        self.kind, self.text_, self.edge_on, self.picked = kind, text, edge_on, tuple(picked)
        self.setFont(theme.font(12))
        self.setToolTip(tooltip)
        self.setAccessibleName(name)
        self.setEnabled(enabled)
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.blockSignals(True)
        self.setChecked(on)
        self.blockSignals(False)
        for third, segment in self.segments.items():
            segment.restyle()
            segment.setVisible(kind == "contact")
            segment.setEnabled(segments_enabled)
            title = ways.part_names(self.side)[third]
            lit = edge_on and third in picked
            segment.setAccessibleName(tr("{side} edge, {third} third, {state}").format(
                side=tr(SIDE_NAMES[self.side]),
                third=tr(ways.PART_NAMES_LOWER[title.lower()]), state=tr("on" if lit else "off")))
            segment.setToolTip((tr("{third} third: click to leave it out") if lit else
                                tr("{third} third: click to turn it on")).format(third=tr(title)))
            segment.blockSignals(True)
            segment.setChecked(lit)
            segment.blockSignals(False)
        self.updateGeometry()
        self.update()

    def _natural(self):
        advance = QFontMetrics(self.font()).horizontalAdvance(self.text_)
        return 8 + advance + 10 + (28 if self.kind == "contact" else 0) + 2

    @theme.qt_override
    def sizeHint(self):
        return QSize(self._natural(), CHIP_HEIGHT)

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(min(self._natural(), 84), CHIP_HEIGHT)

    @theme.qt_override
    def heightForWidth(self, width):
        room = max(1, width - 18 - (28 if self.kind == "contact" else 0))
        bounds = self.fontMetrics().boundingRect(QRect(0, 0, room, 10000), int(Qt.TextFlag.TextWordWrap), self.text_)
        return max(CHIP_HEIGHT, bounds.height() + 10)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        bar_x = self.width() - 10 - 22
        for index, segment in enumerate(self.segments.values()):
            centre = bar_x + 1 + index * 7.3 + 2.5
            segment.setGeometry(round(centre - 4.5), 2, 9, CHIP_HEIGHT - 4)

    @theme.qt_override
    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    @theme.qt_override
    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    @theme.qt_override
    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    @theme.qt_override
    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        kind, live = self.kind, self.isEnabled()
        lit = kind == "on" or (kind == "contact" and self.edge_on)
        hover = self.underMouse() and live
        pressed = self.isDown() and live
        border, fill, ink = _tone("edge"), None, _tone("ink_2")
        dashed = False
        if lit:
            border, fill, ink = _tone("signal"), _tone("signal_dim"), _tone("ink")
        elif kind == "contact":
            ink = _tone("ink_3")
        elif kind == "kept":
            border, ink, dashed = _tone("signal", .45), _tone("ink_3"), True
        elif kind == "free":
            dashed = True
        elif kind == "held":
            border, ink = _tone("rule"), _tone("ink_3")
            painter.setOpacity(.45)
        if not live:
            border, fill, ink, dashed = _tone("rule"), None, _tone("ink_3"), False
        if pressed:
            border, fill, ink, dashed = _tone("signal"), _mix("signal_dim", "signal", .12), _tone("ink"), False
        elif hover:
            border, fill, ink, dashed = _tone("ink_2"), _mix("panel", "well", .5), _tone("ink"), False
        highlight_style.paint_box(painter, self.rect(), fill=fill, border=border, dashed=dashed,
                                  pressed=pressed, focused=widgets.focus_ring_visible(self))
        bar = 28 if kind == "contact" else 0
        painter.setFont(self.font())
        painter.setPen(ink)
        room = max(1, self.width() - 8 - 10 - bar)
        painter.drawText(QRectF(8, 0, room, self.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft |
                         Qt.TextFlag.TextWordWrap, self.text_)
        if kind == "contact":
            bar_x = self.width() - 10 - 22
            for index, third in enumerate(ways.PARTS):
                on = self.edge_on and third in self.picked
                stroke = QPen(_tone("ink_3" if not live else "signal" if on else "edge"), 3 if on else 1.5)
                stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(stroke)
                start = bar_x + 1 + index * 7.3
                painter.drawLine(QPointF(start, CHIP_HEIGHT / 2), QPointF(start + 5, CHIP_HEIGHT / 2))
        painter.end()


class EdgeChips(QWidget):
    """The Edges cell: the contact side first, then left, right, top and bottom, as chips."""

    def __init__(self, peer, owner, parent=None):
        super().__init__(parent)
        self.setProperty("vernier", "plain")
        self.setMinimumWidth(0)
        self.flow = _Flow(self)
        self.chips = {side: _Chip(side, lambda side, peer=peer: self._clicked(peer, owner, side),
                                  lambda third, peer=peer: owner._ledger_third(peer, third)) for side in ways.EDGES}
        for chip in self.chips.values():
            self.flow.addWidget(chip)
            chip.hide()
        self.kinds = {}

    def _clicked(self, peer, owner, side):
        if self.kinds.get(side) == "contact":
            owner._ledger_edge(peer)
        else:
            owner._ledger_side(peer, side)

    def reflect(self, sides, name, labels, edge_on, picked, contact, left_out):
        order = ([contact] if contact else []) + [side for side in ways.EDGES if side != contact]
        self.flow.order([self.chips[side] for side in order])
        self.kinds = {side: sides.get(side, {}).get("state", "unavailable") for side in ways.EDGES}
        lock = "Left out: Put back to change its ways"
        for side in ways.EDGES:
            chip, kind = self.chips[side], self.kinds[side]
            title = tr(SIDE_NAMES[side])
            if kind == "unavailable" or left_out and kind in ("free", "held"):
                # A left-out row shows only the ways it keeps.
                chip.hide()
                continue
            held_by = labels.get(sides[side].get("by"), tr('Another computer')) if kind == "held" else ""
            if kind == "contact":
                answer = tr("turn it off" if edge_on else "turn it on")
                chip.set_state("contact", title, edge_on,
                               tr("Left out: Put back to change its ways") if left_out else tr("{side} edge: touches {name}; click to {action}").format(side=title, name=name, action=answer),
                               tr("{side} edge, touches {name}, {state}").format(side=title, name=name, state=tr("on" if edge_on else "off")), edge_on, picked,
                               enabled=not left_out, segments_enabled=not left_out)
            elif kind == "on":
                chip.set_state("on", tr("{side}, wraps").format(side=title), True, tr("Left out: Put back to change its ways") if left_out else tr("{side} edge wraps round to {name}; click to remove").format(side=title, name=name),
                               tr("{side} edge, wraps round, on").format(side=title), enabled=not left_out)
            elif kind == "kept":
                tip = tr("Left out: Put back to change its ways") if left_out else (
                    tr("{side} edge wraps round to {name} once Edge is on; click to turn Edge on").format(side=title, name=name) if not edge_on
                    else tr("{side} edge: none of it is free just now; click to remove").format(side=title))
                chip.set_state("kept", tr("{side}, wraps").format(side=title), False, tip,
                               tr("{side} edge, wraps round, kept").format(side=title), enabled=not left_out)
            elif kind == "held":
                chip.set_state("held", tr("{side}, {name}").format(side=title, name=held_by), False,
                               tr("{side} edge: {name}'s").format(side=title, name=held_by),
                               tr("{side} edge, held by {name}").format(side=title, name=held_by), enabled=False)
            else:
                chip.set_state("free", title, False, tr("Left out: Put back to change its ways") if left_out else tr("{side} edge: click to wrap round to {name}").format(side=title, name=name),
                               tr("{side} edge, wraps round, off").format(side=title), enabled=not left_out)
            chip.show()
        self.updateGeometry()

    def any_shown(self):
        return any(kind != "unavailable" for kind in self.kinds.values())


class _CornerButton(QPushButton):
    """One corner of This PC: a 28 px square with an L bracket drawn at that corner."""

    def __init__(self, corner, callback):
        super().__init__()
        self.corner, self.kind = corner, "unavailable"
        self.setCheckable(True)
        # No min-width or min-height in the sheet: a style sheet's minimum replaces the one
        # setFixedSize sets, and the grid then squashed the square to 28 x 19 and clipped the bracket.
        self.setFixedSize(28, 28)
        self.setStyleSheet("QPushButton { padding: 0; }")
        self.clicked.connect(lambda _checked=False: callback(self.corner))

    @theme.qt_override
    def nextCheckState(self):
        pass

    def set_state(self, kind, tooltip, name, enabled):
        self.kind = kind
        self.setToolTip(tooltip)
        self.setAccessibleName(name)
        self.setEnabled(enabled)
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.blockSignals(True)
        self.setChecked(kind == "on")
        self.blockSignals(False)
        self.update()

    @theme.qt_override
    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    @theme.qt_override
    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    @theme.qt_override
    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.update()

    @theme.qt_override
    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.update()

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        kind = self.kind
        hover = self.underMouse() and self.isEnabled()
        pressed = self.isDown() and self.isEnabled()
        border, fill, bracket, dashed, opacity = _tone("edge"), None, _tone("ink_2"), True, 1.0
        if kind == "on":
            border, fill, bracket, dashed = _tone("signal"), _tone("signal"), _tone("ground"), False
        elif kind == "held":
            border, bracket, dashed = _tone("signal", .35), _tone("signal", .5), False
        elif kind == "unavailable":
            opacity = .4
        if not self.isEnabled():
            border, fill, bracket, dashed, opacity = _tone("rule"), None, _tone("ink_3"), False, 1.0
        if pressed:
            border, fill, dashed = _tone("signal"), _mix("signal_dim", "signal", .12), False
            bracket = _tone("ink")
        elif hover:
            border, dashed = _tone("ink_2"), False
            fill = fill if fill is not None else _mix("panel", "well", .5)
        painter.setOpacity(opacity)
        highlight_style.paint_box(painter, self.rect(), fill=fill, border=border, dashed=dashed,
                                  focused=widgets.focus_ring_visible(self))
        vertical, horizontal = self.corner.split("_")
        dx, dy = (1 if horizontal == "left" else -1), (1 if vertical == "top" else -1)
        # The 7 px bracket sits centred in the square, its corner towards the square's corner.
        inset_x, inset_y = (self.width() - 7) / 2, (self.height() - 7) / 2
        x = inset_x if horizontal == "left" else self.width() - inset_x
        y = inset_y if vertical == "top" else self.height() - inset_y
        stroke = QPen(bracket, 1.8)
        stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(stroke)
        path = QPainterPath(QPointF(x, y + dy * 7))
        path.lineTo(x, y)
        path.lineTo(x + dx * 7, y)
        painter.drawPath(path)
        painter.end()


class CornerGrid(QWidget):
    """The Corners cell: a 2 x 2 grid of corner buttons in screen order."""

    def __init__(self, peer, owner, parent=None):
        super().__init__(parent)
        self.setProperty("vernier", "plain")
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        self.buttons = {}
        for index, corner in enumerate(("top_left", "top_right", "bottom_left", "bottom_right")):
            button = _CornerButton(corner, lambda corner, peer=peer: owner._ledger_corner(peer, corner))
            self.buttons[corner] = button
            grid.addWidget(button, index // 2, index % 2)
        self.setFixedWidth(60)

    def reflect(self, corners, name, labels, platform_word, left_out):
        lock = "Left out: Put back to change its ways"
        for corner, button in self.buttons.items():
            kind = corners.get(corner, {}).get("state", "unavailable")
            title = tr(CORNER_TITLES[corner])
            if kind == "held":
                holder = labels.get(corners[corner].get("by"), tr('Another computer'))
                button.set_state("held", tr("Left out: Put back to change its ways") if left_out else tr("{name}'s corner").format(name=holder), tr("{corner} corner, held by {name}").format(corner=title, name=holder), False)
            elif kind == "blocked":
                button.set_state("unavailable", tr("Left out: Put back to change its ways") if left_out else tr("Blocked"),
                                 tr("{corner} corner, unavailable").format(corner=title), False)
            elif kind == "unavailable":
                button.set_state("unavailable", tr("Left out: Put back to change its ways") if left_out else tr("Place {name} beside this {platform} first").format(name=name, platform=platform_word),
                                 tr("{corner} corner, unavailable").format(corner=title), False)
            else:
                on = kind == "on"
                button.set_state(kind, tr("Left out: Put back to change its ways") if left_out else tr("{corner} corner: click to turn it {state}").format(corner=title, state=tr("off" if on else "on")),
                                 tr("{corner} corner, {state}").format(corner=title, state=tr("on" if on else "off")), not left_out)


class _Name(QLabel):
    def __init__(self):
        super().__init__()
        self.full_text = ""
        self.setMinimumWidth(0)
        self.setFont(theme.font(theme.TYPE["body"], 600))

    def set_name(self, text):
        self.full_text = text
        self.setAccessibleName(text)
        self.setToolTip(text)
        self._fit()

    @theme.qt_override
    def sizeHint(self):
        return QSize(132, self.fontMetrics().height())

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, self.fontMetrics().height())

    def _fit(self):
        self.setText(QFontMetrics(self.font()).elidedText(self.full_text, Qt.TextElideMode.ElideRight, max(1, self.width())))

    @theme.qt_override
    def resizeEvent(self, event):
        self._fit()
        super().resizeEvent(event)


class _Jump(widgets.JumpKeyRecorder):
    def __init__(self, callback, on_arm):
        super().__init__(callback, on_arm)
        self.setMinimumHeight(24)
        self.layout().setContentsMargins(5, 2, 5, 2)
        self.key.setFont(theme.mono_font(theme.TYPE["small"]))
        self.hint.hide()

    @theme.qt_override
    def sizeHint(self):
        return QSize(self.key.fontMetrics().horizontalAdvance(self.key.text()) + 10,
                     24 if not self.armed else 56)

    @theme.qt_override
    def heightForWidth(self, width):
        return 24 if not self.armed else 56

    def set_value(self, value):
        super().set_value(value)
        if not value and not self.armed and not self.property('settings_page'):
            self.key.setText(tr("Set a key"))
        self._reflect_style()

    def chord_title(self, value):
        if self.property('settings_page'):
            return (super().chord_title(value) if value else tr('Change jump shortcut')) + ' ›'
        return super().chord_title(value)

    def _reflect_style(self):
        chip = bool(self.value) or self.armed
        widgets.set_role(self, "keycap-live" if self.armed else "keycap" if chip else "plain")
        self.key.setFont(theme.mono_font(theme.TYPE["small"]) if chip else theme.font(theme.TYPE["note"]))
        if chip:
            self.setStyleSheet("")
        else:
            _quiet_style(self)

    def _toggle(self):
        navigate = getattr(self, 'open_settings', None)
        if navigate is not None and navigate():
            return
        super()._toggle()
        self._reflect_style()
        self.hint.setVisible(self.armed)
        self.updateGeometry()

    def cancel(self):
        if not self.armed:
            return
        super().cancel()
        self._reflect_style()
        self.hint.hide()
        self.updateGeometry()

    @theme.qt_override
    def eventFilter(self, watched, event):
        if self.armed and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.cancel()
            return True
        return super().eventFilter(watched, event)


class _Cycle(QCheckBox):
    @theme.qt_override
    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme.colour("ground")), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        points = [QPointF(rect.x() + rect.width() * x, rect.y() + rect.height() * y)
                  for x, y in ((.25, .52), (.43, .7), (.78, .28))]
        painter.drawLine(points[0], points[1])
        painter.drawLine(points[1], points[2])
        painter.end()


# Machine, Edges, Corners, Keys: minimum width and stretch, the spec's minmax(132, 1.3fr), minmax(220, 2fr), 70, minmax(128, 1fr).
COLUMNS = ((N_('Computer'), 132, 13), (N_("Edges"), 220, 20), (N_("Corners"), 70, 0), (N_("Keys"), 128, 10))


class LedgerRow(QFrame):
    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, self.grid.minimumSize().height())

    def __init__(self, peer, owner):
        super().__init__()
        self.peer, self.owner, self.selected, self.narrow = peer, owner, False, None
        self.remote = self.remote_mac = self.read_only = False
        self.setProperty("ledger_role", "row")
        self.setProperty("vernier", "plain")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(12, 12, 0, 12)
        self.grid.setHorizontalSpacing(16)
        self.grid.setVerticalSpacing(8)
        self.cells = []
        for _ in range(4):
            cell = QWidget(self)
            cell.setProperty("vernier", "plain")
            cell.setProperty("ledger_role", "cell")
            cell.setMinimumWidth(0)
            self.cells.append(cell)
        self.machine, self.edge, self.corner_cell, self.keys = self.cells
        self.machine.setProperty("ledger_role", "rowheader")
        machine = QVBoxLayout(self.machine)
        machine.setContentsMargins(0, 0, 0, 0)
        machine.setSpacing(2)
        machine.setSizeConstraint(machine.SizeConstraint.SetMinimumSize)
        self.name = _Name()
        self.name.installEventFilter(self)
        self.machine.installEventFilter(self)
        self.status = widgets.label("", "small", wrap=True)
        self.status.installEventFilter(self)
        status_line = QHBoxLayout()
        status_line.setSpacing(6)
        self.dot = QLabel()
        self.dot.setFixedSize(6, 6)
        status_line.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        status_line.addWidget(self.status, 1)
        self.edit = QLineEdit()
        self.edit.setMinimumWidth(0)
        self.edit.hide()
        self.edit.returnPressed.connect(self.save_name)
        self.edit.installEventFilter(self)
        self.rename_hint = widgets.label(tr('Return saves, Escape cancels · Only on this computer'), "small", wrap=True)
        self.rename_hint.hide()
        machine.addWidget(self.name)
        machine.addWidget(self.edit)
        machine.addWidget(self.rename_hint)
        machine.addLayout(status_line)
        from page_homes import link
        self.design_link = link(owner, N_('Change animation in Design'), 'design', 'preview', elide=True, peer=peer)
        self.design_link.setMaximumWidth(16777215)
        cue_policy = self.design_link.sizePolicy()
        cue_policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.design_link.setSizePolicy(cue_policy)
        machine.addWidget(self.design_link)
        self.rename = link(owner, N_('Computer settings'), 'computers', 'paired', elide=True, peer=peer)
        self.rename.setMaximumWidth(16777215)
        self.rename.clicked.disconnect()
        self.rename.clicked.connect(self.begin_rename)
        owner_cue_policy = self.rename.sizePolicy()
        owner_cue_policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.rename.setSizePolicy(owner_cue_policy)
        machine.addWidget(self.rename)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.leave = _quiet(tr("Leave out"), lambda: owner._canvas_left_out(peer, not self.left_out))
        actions.addWidget(self.leave)
        actions.addStretch()
        machine.addLayout(actions)
        machine.addStretch()
        self.edge_chips = EdgeChips(peer, owner)
        edges = QVBoxLayout(self.edge)
        edges.setContentsMargins(0, 0, 0, 0)
        edges.setSpacing(2)
        edges.addWidget(self.edge_chips, 0, Qt.AlignmentFlag.AlignTop)
        self.edge_note = widgets.label(tr("Place it on the map"), "small", wrap=True)
        edges.addWidget(self.edge_note, 0, Qt.AlignmentFlag.AlignTop)
        self.drawn_line = QWidget()
        self.drawn_line.setProperty("vernier", "plain")
        drawn_row = QHBoxLayout(self.drawn_line)
        drawn_row.setContentsMargins(0, 0, 0, 0)
        drawn_row.setSpacing(10)
        self.drawn_note = widgets.label(core_alpha.titled(tr("Drawn on screen")), "small")
        self.draw = _quiet(core_alpha.titled(tr("Draw it")), lambda: owner._ledger_draw(peer))
        self.redraw = _quiet(core_alpha.titled(tr("Redraw")), lambda: owner._ledger_draw(peer))
        self.undraw = _quiet(tr("Remove drawn crossing"), lambda: owner._ledger_clear_drawing(peer))
        self.undraw.setAccessibleName(tr("Remove drawn crossing"))
        for widget in (self.drawn_note, self.draw, self.redraw, self.undraw):
            drawn_row.addWidget(widget)
        drawn_row.addStretch()
        edges.addWidget(self.drawn_line, 0, Qt.AlignmentFlag.AlignTop)
        edges.addStretch()
        self.corner_grid = CornerGrid(peer, owner)
        corners = QVBoxLayout(self.corner_cell)
        corners.setContentsMargins(0, 0, 0, 0)
        corners.addWidget(self.corner_grid, 0, Qt.AlignmentFlag.AlignTop)
        corners.addStretch()
        keys = QVBoxLayout(self.keys)
        keys.setContentsMargins(0, 0, 0, 0)
        keys.setSpacing(4)
        self.cycle = _Cycle()
        self.cycle.setFont(theme.font(theme.TYPE["body"]))
        self.cycle.setToolTip(tr("In the shortcut's cycle"))
        self.cycle.toggled.connect(lambda on: owner._set_shortcut_cycle(peer, on))
        keys.addWidget(self.cycle)
        jump = QHBoxLayout()
        jump.setSpacing(5)
        jump.addWidget(widgets.label(tr("Jump"), "small"))
        self.jump = _Jump(lambda value: owner._ledger_jump(peer, value), owner._jump_arming)
        self.jump.setProperty('settings_page', 'crossing')
        self.jump.setProperty('settings_section', 'switching')
        def open_shortcut():
            if not hasattr(owner, 'settings_filter'):
                return False
            owner.settings_filter.navigate('crossing', 'switching', shortcut='peer:' + peer)
            return True
        self.jump.open_settings = open_shortcut
        if hasattr(owner, 'settings_filter'):
            self.jump.installEventFilter(owner.settings_filter)
        jump.addWidget(self.jump, 0, Qt.AlignmentFlag.AlignLeft)
        self.clear = _quiet(tr("Clear"), lambda: owner._ledger_jump(peer, ""))
        self.clear.setAccessibleName(tr("Clear jump key"))
        jump.addWidget(self.clear)
        jump.addStretch()
        keys.addLayout(jump)
        keys.addStretch()
        self.notch_cell = QWidget(self)
        self.notch_cell.setProperty("vernier", "plain")
        self.notch_cell.setProperty("ledger_role", "cell")
        notch_layout = QVBoxLayout(self.notch_cell)
        notch_layout.setContentsMargins(0, 0, 0, 0)
        notch_layout.setSpacing(4)
        self.notch = QCheckBox(tr("Notch"))
        self.notch.toggled.connect(lambda on: owner._write_ways(peer=peer, notch=on))
        notch_layout.addWidget(self.notch)
        self.notch_return = QCheckBox(tr("Come back through the notch"))
        self.notch_return.toggled.connect(lambda on: owner._write_ways(peer=peer, notch_return=on))
        notch_layout.addWidget(self.notch_return)
        notch_layout.addStretch()
        self.effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.effect)
        self.reflow(False)

    def reflow(self, narrow, remote=None, remote_mac=None):
        remote = self.remote if remote is None else remote
        remote_mac = self.remote_mac if remote_mac is None else remote_mac
        if (self.narrow, self.remote, self.remote_mac) == (narrow, remote, remote_mac):
            return
        self.narrow, self.remote, self.remote_mac = narrow, remote, remote_mac
        for cell in (*self.cells, self.notch_cell):
            self.grid.removeWidget(cell)
        self.keys.setVisible(not remote)
        self.notch_cell.setVisible(remote_mac)
        self.rename.setVisible(not remote)
        self.leave.setVisible(not remote and not hasattr(self.owner, 'settings_destinations'))
        if remote:
            self.jump.cancel()
            self.cancel_name()
        cells = self.cells[:3] + ([self.notch_cell] if remote_mac else [] if remote else [self.keys])
        for col in range(4):
            self.grid.setColumnMinimumWidth(col, 0)
            self.grid.setColumnStretch(col, 0)
        if narrow:
            self.grid.addWidget(self.machine, 0, 0)
            self.grid.addWidget(self.edge, 0, 1)
            self.grid.addWidget(self.corner_cell, 1, 0)
            if len(cells) == 4:
                self.grid.addWidget(cells[3], 1, 1)
            self.grid.setColumnMinimumWidth(0, COLUMNS[0][1])
            self.grid.setColumnStretch(0, COLUMNS[0][2])
            self.grid.setColumnStretch(1, COLUMNS[1][2])
        else:
            for index, (cell, (_title, minimum, stretch)) in enumerate(zip(cells, COLUMNS)):
                self.grid.addWidget(cell, 0, index)
                self.grid.setColumnMinimumWidth(index, minimum)
                self.grid.setColumnStretch(index, stretch)
        self.grid.invalidate()
        self.updateGeometry()

    def reflect(self, settings, entry, name, side, linked, selected, trigger, labels, legacy="", reach=None):
        self.read_only = bool(getattr(self.owner, "_profile_read_only", lambda: False)())
        self.map_locked = bool(getattr(self.owner, "_selected_screen_locked", lambda: False)())
        seen = (theme.is_dark(), id(settings), repr(entry), name, side, linked, selected, trigger,
                repr(labels), legacy, repr(reach), self.remote, self.remote_mac, self.read_only, self.map_locked,
                hasattr(self.owner, 'settings_destinations'))
        if seen == getattr(self, "_reflection_seen", None):
            return
        self._reflection_seen = seen
        self._reflection = (settings, entry, name, side, linked, selected, trigger, labels, legacy, reach)
        for button in (self.leave, self.clear, self.draw, self.redraw, self.undraw):
            _quiet_style(button)
        self.entry, self.left_out, self.selected = entry, bool(entry.get("left_out")), selected
        self.setAccessibleName(name)
        self.machine.setAccessibleName(name)
        self.name.set_name(name)
        self.name.setStyleSheet(f"color: {theme.colour('ink' if linked and not self.left_out else 'ink_2')}")
        platform = {"windows": N_("Windows"), "macos": N_("macOS"), "linux": N_("Linux")}.get(
            entry.get("platform"), N_("Computer"))
        status = tr("Left out") if self.left_out else tr("Linked") if linked else tr("Offline, ways kept")
        self.status.setText(legacy if legacy else tr("{platform} · {status}").format(platform=tr(platform), status=status))
        self.status.setStyleSheet(f"color: {theme.colour('amber' if legacy else 'ink_3')}")
        self.dot.setStyleSheet(f"background: {theme.colour('amber' if legacy else 'signal' if linked and not self.left_out else 'ink_3')}; border-radius: 3px;")
        self.status.setAccessibleDescription(tr("Linked") if linked else status)
        self.leave.setText(tr("Put back" if self.left_out else "Leave out"))
        self.leave.setToolTip(tr("Left out computers stay paired and linked. The shortcut, menu and clipboard still reach them." if self.left_out else "Leave this computer out of crossings"))
        held = ways.ways(settings, self.peer)
        picked = ways.picked_thirds(held["methods"], held["parts"])
        edge_on = bool(picked)
        reach = reach or {}
        # A left-out row's reach is answered as if put back; `self.left_out` makes it inert below.
        sides, corners = reach.get("sides", {}), reach.get("corners", {})
        corners ={corner: ({"state": "on"} if corner in held["corners"] and value.get("state") == "unavailable" else value)
                   for corner, value in corners.items()}
        contact = next((edge for edge, value in sides.items() if value.get("state") == "contact"), "")
        self.edge_chips.reflect(sides, name, labels, edge_on, picked if edge_on else (), contact, self.left_out)
        # A drawing stands in for the sides and thirds, so their chips go while it is there. It is
        # this PC's own screen, so another machine's ways never show one.
        # Shown by the zones it made, so a drawing kept but not in use (Edge off, its display gone)
        # gives the page its ordinary controls back.
        drawn = not self.remote and any(zone.get("drawn") and zone.get("peer") == self.peer
                                        for zone in settings.get("zones", []))
        drawable = not (self.remote or self.left_out or self.read_only or self.map_locked)
        self.edge_chips.setVisible(not drawn)
        self.edge_note.setVisible(not drawn and not self.edge_chips.any_shown())
        self.drawn_line.setVisible(drawn or drawable)
        self.drawn_note.setVisible(drawn)
        self.draw.setVisible(drawable and not drawn)
        self.draw.setText(tr("Draw a crossing to {name}").format(name=name))
        self.draw.setToolTip(tr("Draw where the pointer crosses to {name}: along the screen's edge, round a corner if you like").format(name=name))
        self.redraw.setVisible(drawable and drawn)
        self.undraw.setVisible(drawable and drawn)
        self.corner_grid.reflect(corners, name, labels, tr("Mac") if self.remote_mac else tr('computer'), self.left_out)
        self.edge_chips.setEnabled(not self.read_only)
        self.corner_grid.setEnabled(not self.read_only)
        self.notch_cell.setEnabled(not self.read_only and not self.left_out)
        notch_on = "notch" in held["methods"]
        for check, value in ((self.notch, notch_on),
                             (self.notch_return, entry.get("notch_return") is not False)):
            check.blockSignals(True)
            check.setChecked(bool(value))
            check.blockSignals(False)
        self.notch.setAccessibleName(tr("Notch, on") if notch_on else tr("Notch, off"))
        self.notch.setToolTip(tr("Push into the notch to reach {name}").format(name=name))
        self.notch_return.setVisible(self.remote_mac and notch_on)
        if not self.notch_return.isHidden():
            self.notch_return.setMinimumWidth(self.notch_return.sizeHint().width())
        self.notch_return.setEnabled(not self.read_only and not self.left_out)
        self.notch_return.setAccessibleName(tr("Come back through the notch, on") if self.notch_return.isChecked()
                                           else tr("Come back through the notch, off"))
        self.notch_return.setToolTip(tr("After a notch crossing, push through the same stretch of the other computer's edge to come home at the notch. The layout edge also works."))
        self.cycle.blockSignals(True)
        self.cycle.setText(trigger)
        self.cycle.setChecked(entry.get("shortcut_cycle", True))
        self.cycle.blockSignals(False)
        self.jump.set_value(entry.get("jump_key", ""))
        self.jump.setToolTip(tr("Press {key} to send input to {name}; press again to bring it home.").format(key=self.jump.key.text().removesuffix(' ›'), name=name) if self.jump.value else tr("Choose a key combination to jump to {name} and back.").format(name=name))
        self.clear.setVisible(bool(self.jump.value) and not hasattr(self.owner, 'settings_destinations'))
        if hasattr(self.owner, 'settings_destinations'):
            self.cycle.hide()
            self.leave.hide()
            self.rename.set_full_text(tr('Computer settings') + ' ›')
            destination = tr('Opens Switching shortcuts for {name}.').format(name=name)
            self.jump.setToolTip(destination)
            self.jump.setAccessibleDescription(destination)
        self.effect.setOpacity(.5 if self.left_out or not linked else 1)
        self.update()

    def refresh_colours(self):
        if hasattr(self, "_reflection"):
            self.reflect(*self._reflection)

    def begin_rename(self):
        if hasattr(self.owner, 'settings_filter'):
            self.owner.settings_filter.navigate('computers', 'paired', peer=self.peer)
            return
        if self.remote or self.read_only:
            return
        hide = getattr(self.owner, "_hide_addresses", lambda: False)()
        self.edit.setText("" if hide else self.entry.get("label") or self.entry.get("name") or "")
        self.name.hide()
        self.edit.show()
        self.rename_hint.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def save_name(self):
        if not self.remote and not self.read_only:
            self.owner._rename_canvas_peer(self.peer, self.edit.text().strip()[:64])
        self.cancel_name()

    def cancel_name(self):
        self.edit.hide()
        self.rename_hint.hide()
        self.name.show()

    @theme.qt_override
    def eventFilter(self, watched, event):
        if watched is self.edit and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.cancel_name()
            return True
        if watched in (self.machine, self.name, self.status) and event.type() == QEvent.Type.MouseButtonPress:
            self.owner._choose_machine(self.peer)
            return True
        return False

    @theme.qt_override
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(QPen(QColor(theme.colour("rule")), 1))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        if self.selected:
            painter.fillRect(0, 12, 3, max(1, self.height() - 24), QColor(theme.colour("signal")))
        painter.end()


class CrossingLedger(QWidget):
    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, self.column.minimumSize().height())

    def __init__(self, owner):
        super().__init__()
        self.owner, self.rows, self.narrow = owner, {}, True
        self.setProperty("ledger_role", "table")
        self.setProperty("vernier", "plain")
        self.setAccessibleName(tr('How each computer is reached'))
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(0)
        self.header = QWidget()
        self.header.setProperty("vernier", "plain")
        head = QGridLayout(self.header)
        head.setContentsMargins(12, 0, 0, 8)
        head.setHorizontalSpacing(16)
        for index, (title, minimum, stretch) in enumerate(COLUMNS):
            label = widgets.Eyebrow(tr(title))
            label.setProperty("ledger_role", "columnheader")
            label.setAccessibleName(tr(title))
            head.addWidget(label, 0, index)
            head.setColumnMinimumWidth(index, minimum)
            head.setColumnStretch(index, stretch)
        self.header.setStyleSheet(f"border-bottom: 1px solid {theme.colour('rule')};")
        self.column.addWidget(self.header)
        self.header.hide()

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < sum(column[1] for column in COLUMNS) + 60
        if narrow != self.narrow:
            self.narrow = narrow
            self.header.setVisible(not narrow)
            for row in self.rows.values():
                row.reflow(narrow)
            self.column.invalidate()
            self.updateGeometry()

    def cancel_recording(self):
        for row in self.rows.values():
            row.jump.cancel()

    def refresh_colours(self):
        self.header.setStyleSheet(f"border-bottom: 1px solid {theme.colour('rule')};")

    def reflect(self, settings, layout, labels, chosen, live, trigger, legacy=None, reach=None):
        self.header.setStyleSheet(f"border-bottom: 1px solid {theme.colour('rule')};")
        remote = bool(getattr(self.owner, "_profile_remote", lambda: False)())
        if remote and hasattr(self.owner, "_crossing_view_settings"):
            settings = self.owner._crossing_view_settings()
        remote_mac = (remote and hasattr(self.owner, "_profile_settings")
                      and hasattr(self.owner, "_profile_machine")
                      and profiles.view_platform(self.owner._profile_settings(), self.owner._profile_machine()) == "mac")
        head = self.header.layout()
        last_header = head.itemAtPosition(0, 3).widget()
        last_header.setVisible(not remote or remote_mac)
        last_header.setText(tr("Notch") if remote_mac else tr("Keys"))
        last_header.setAccessibleName(tr("Notch") if remote_mac else tr("Keys"))
        head.setColumnMinimumWidth(3, COLUMNS[3][1] if not remote or remote_mac else 0)
        head.setColumnStretch(3, COLUMNS[3][2] if not remote or remote_mac else 0)
        entries = {p["id"]: p for p in settings.get("peers", [])}
        order = sorted(entries, key=lambda p: (0, layout[p]["x"], layout[p]["y"]) if p in layout else (1, 0, 0))
        for peer in self.rows.keys() - entries.keys():
            row = self.rows.pop(peer)
            row.jump.cancel()
            self.column.removeWidget(row)
            row.hide()
            row.setParent(None)
            row.deleteLater()
        for index, peer in enumerate(order):
            row = self.rows.get(peer)
            if row is None:
                row = LedgerRow(peer, self.owner)
                self.rows[peer] = row
            row.reflow(self.narrow, remote, remote_mac)
            if self.column.indexOf(row) != index + 1:
                self.column.insertWidget(index + 1, widgets.detach_widget(row))
            own = layout.get(settings.get("machine_id"))
            tile = layout.get(peer)
            contact = ways._rect_contact(own, tile) if own and tile else None
            side = contact[0] if contact and contact[0] != "corner" else ""
            row.reflect(settings, entries[peer], labels.get(peer, tr('Other computer')), side, live(peer), chosen == peer, trigger, labels, (legacy or {}).get(peer, ""), (reach or {}).get(peer))
        self.setVisible(bool(entries))

