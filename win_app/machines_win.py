"""Overview's two pieces for paired machines: the list with each one's state and switches, and the
pairing sheet. Plain widgets that hold no settings and make no calls of their own: the window feeds
them and gives each the one function it calls back."""

from __future__ import annotations

from core.i18n import tr
from core.row_descriptions import SETTINGS_ROW_HEIGHT
import ipaddress
import math
import re
import sys
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QRegularExpression, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionComboBox,
    QVBoxLayout,
    QWidget,
)

import peers_view
import theme
import widgets

_HOSTNAME_WITH_HYPHEN = re.compile(r"(?<![\w.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}(?![\w.-])")


def valid_pairing_address(text: str) -> bool:
    """Check IPv4 or a hostname locally without resolving it while the user types."""
    try:
        host = text.strip().encode("idna").decode("ascii").removesuffix(".")
    except UnicodeError:
        return False
    if not host or len(host) > 253:
        return False
    if "." in host and all(char in "0123456789." for char in host):
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            return False
        return True
    return all(re.fullmatch(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?", label)
               for label in host.split("."))


def _keep_hostnames_together(text: str) -> str:
    return _HOSTNAME_WITH_HYPHEN.sub(lambda match: match.group().replace("-", "\u2011"), text)
from core import alpha as core_alpha
from core import disk_usage, display_identity, feature_flags, pairing, peerlist, desk_power, secure_driver
from core.desktop_context_wire import permissions as context_permissions
from core.i18n import N_
from core.easy_pair import SAS_DIGITS

KEEP_NOTE = N_("It stays paired on that computer until you remove this one there too.")
EMPTY = "No computers paired yet."
CODE_DIGITS = 6
QR_SCALE = 5
QR_MIN_SCALE = 3
QR_VIEW_MARGIN = 8
CODE_CELL_GAP = 6
CODE_GROUP_GAP = 12
CODE_CELL_PAD_X = 4
CODE_CELL_PAD_Y = 6

CONTEXT_CHOICES = (
    ("enabled", N_("Share desktop context"), N_("App identity and volume are included when sharing is on.")),
    ("window_titles", N_("Window titles"), N_("May reveal document, site or conversation names.")),
    ("media", N_("Media"), N_("May reveal track, artist and playback state.")),
    ("presentation", N_("Presentation"), N_("Shares the current slide number and slide count.")),
    ("notes", N_("Speaker notes"), N_("May reveal private presenter text. Requires presentation.")),
)


def context_status(grant):
    if not grant["enabled"]:
        return tr("Desktop context off")
    selected = [label for field, label in (("window_titles", "window titles"), ("media", "media"),
                                          ("presentation", "presentation"), ("notes", "speaker notes")) if grant[field]]
    scopes = (", ".join(selected[:-1]) + " and " + selected[-1]) if len(selected) > 1 else "".join(selected)
    return tr("Sharing app identity and volume") + (", " + scopes if scopes else "")


def response_metrics_text(response, peer_response, jitter):
    values = (
        tr("Here:\u00a0{value}").format(value=f"{response} ms") if response is not None else None,
        tr("Other computer:\u00a0{value}").format(value=f"{peer_response} ms") if peer_response is not None else None,
        tr("Variation:\u00a0{value}").format(value=f"{jitter} ms") if jitter is not None else None,
    )
    return '\u00a0·\u00a0'.join(value for value in values if value)


def _plain() -> QWidget:
    item = QWidget()
    item.setProperty("vernier", "plain")
    return item


class _ReadoutLabel(widgets.ElidingLabel):
    """Single-line, tabular-figure readout line whose height never changes with its text."""

    _METRIC_EVENTS = (QEvent.Type.Polish, QEvent.Type.StyleChange, QEvent.Type.FontChange)

    def __init__(self, text: str = "", role: str = "grouped-fine", *, base_tooltip: str = "") -> None:
        super().__init__(text)
        self._base_tooltip = base_tooltip
        self._syncing_metrics = False
        self.setProperty("vernier", role)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        if base_tooltip:
            self.setToolTip(base_tooltip)
        self._sync_readout_metrics()

    def _sync_readout_metrics(self) -> None:
        if self._syncing_metrics:
            return
        self._syncing_metrics = True
        try:
            current = self.font()
            if theme.apply_tabular_figures(current):
                self.setFont(current)
            margins = self.contentsMargins()
            height = (self.fontMetrics().height()
                      + margins.top() + margins.bottom()
                      + 2 * self.margin() + 2 * self.frameWidth())
            if self.minimumHeight() != height or self.maximumHeight() != height:
                self.setFixedHeight(height)
        finally:
            self._syncing_metrics = False

    refresh_fonts = _sync_readout_metrics

    def displayed_text(self) -> str:
        content = self.contentsRect().adjusted(self.margin(), self.margin(),
                                               -self.margin(), -self.margin())
        indent = self.indent()
        if indent > 0:
            content.adjust(indent, 0, 0, 0)
        displayed = widgets._elide_lines(self.text(), self.fontMetrics(), content.width())
        if self._base_tooltip:
            tooltip = f"{self.text()}\n{self._base_tooltip}" if displayed != self.text() else self._base_tooltip
            if self.toolTip() != tooltip:
                self.setToolTip(tooltip)
        else:
            widgets._elision_tooltip(self, self.text(), displayed)
        return displayed

    @theme.qt_override
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in self._METRIC_EVENTS:
            self._sync_readout_metrics()


def _button(text: str, role: str = "") -> QPushButton:
    button = QPushButton(text)
    button.setMinimumHeight(widgets.MIN_TARGET)
    if role:
        button.setProperty("vernier", role)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class _EqualButtonRow(QWidget):
    """Places sibling choice buttons at one equal width (fitting the widest single-line label)
    and one equal height. Stacks vertically when the available width cannot hold them side by side."""

    def __init__(self, buttons: tuple[QPushButton, ...], spacing: int = 8) -> None:
        super().__init__()
        self.setProperty("vernier", "plain")
        self._buttons = tuple(buttons)
        self._spacing = spacing
        self._layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing)
        self._layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for button in self._buttons:
            self._layout.addWidget(button, 0)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._sync(0)

    def _cell_size(self) -> tuple[int, int]:
        if not self._buttons:
            return 0, widgets.MIN_TARGET
        width = max(button.sizeHint().width() for button in self._buttons)
        height = max(widgets.MIN_TARGET, *(button.sizeHint().height() for button in self._buttons))
        return width, height

    def _horizontal_needed(self, cell_width: int) -> int:
        count = len(self._buttons)
        return count * cell_width + self._spacing * max(0, count - 1)

    def _sync(self, available: int) -> None:
        if not self._buttons:
            return
        cell_width, cell_height = self._cell_size()
        count = len(self._buttons)
        needed = self._horizontal_needed(cell_width)
        horizontal = available <= 0 or needed <= available
        direction = (QBoxLayout.Direction.LeftToRight if horizontal
                     else QBoxLayout.Direction.TopToBottom)
        if self._layout.direction() != direction:
            self._layout.setDirection(direction)
        alignment = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter if horizontal
                     else Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._layout.setAlignment(alignment)
        if horizontal:
            if available > 0:
                slot = max(cell_width, (available - self._spacing * max(0, count - 1)) // count)
            else:
                slot = cell_width
            row_height = cell_height
        else:
            slot = max(cell_width, available) if available > 0 else cell_width
            row_height = count * cell_height + self._spacing * max(0, count - 1)
        changed = False
        for button in self._buttons:
            if button.minimumWidth() != slot or button.maximumWidth() != slot:
                button.setFixedWidth(slot)
                changed = True
            if button.minimumHeight() != cell_height or button.maximumHeight() != cell_height:
                button.setFixedHeight(cell_height)
                changed = True
        if self.minimumHeight() != row_height or self.maximumHeight() != row_height:
            self.setFixedHeight(row_height)
            changed = True
        if changed:
            self.updateGeometry()

    @theme.qt_override
    def hasHeightForWidth(self) -> bool:
        return True

    @theme.qt_override
    def heightForWidth(self, width: int) -> int:
        cell_width, cell_height = self._cell_size()
        count = len(self._buttons)
        if count == 0:
            return 0
        if width <= 0 or self._horizontal_needed(cell_width) <= width:
            return cell_height
        return count * cell_height + self._spacing * max(0, count - 1)

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        cell_width, cell_height = self._cell_size()
        return QSize(cell_width, cell_height)

    @theme.qt_override
    def sizeHint(self) -> QSize:
        cell_width, cell_height = self._cell_size()
        return QSize(self._horizontal_needed(cell_width), self.heightForWidth(self.width()))

    @theme.qt_override
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync(event.size().width())

    @theme.qt_override
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync(self.width())

    @theme.qt_override
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange,
                            QEvent.Type.Polish, QEvent.Type.ApplicationFontChange):
            self._sync(self.width())


class _PairCodeCells:
    """The pairing digits, each centred by its measured ink bounds inside its own cell."""

    _digit_count = CODE_DIGITS

    def _cell_size(self) -> QSize:
        metrics = QFontMetricsF(self.font())
        glyph_width = max(metrics.tightBoundingRect(digit).width() for digit in "0123456789")
        return QSize(math.ceil(max(34, glyph_width + CODE_CELL_PAD_X * 2)),
                     math.ceil(max(40, metrics.height() + CODE_CELL_PAD_Y * 2)))

    def _code_size_hint(self) -> QSize:
        cell = self._cell_size()
        return QSize(self._digit_count * cell.width() + (self._digit_count - 1) * CODE_CELL_GAP + CODE_GROUP_GAP,
                     cell.height())

    def _update_code_minimum(self) -> None:
        self.setMinimumSize(self._code_size_hint())

    def _cell_rectangles(self) -> list[QRectF]:
        # Whole pixels: glyphs land on the pixel grid, so a fractional cell pitch walked each digit
        # further off its cell's centre, up to a pixel and a half by the sixth.
        cell = self._cell_size()
        width, height = cell.width(), min(cell.height(), self.height())
        advances = [width + CODE_CELL_GAP] * self._digit_count
        advances[2] += CODE_GROUP_GAP
        group_width = sum(advances) - CODE_CELL_GAP
        x = float(round((self.width() - group_width) / 2))
        y = float(round((self.height() - height) / 2))
        cells = []
        for index in range(self._digit_count):
            cells.append(QRectF(x, y, width, height))
            x += advances[index]
        return cells

    def digit_cells(self) -> list[QRectF]:
        return [cell.adjusted(1, 1, -1, -1) for cell in self._cell_rectangles()]

    def caret_rect(self, position: int) -> QRectF:
        metrics = QFontMetricsF(self.font())
        digits = "".join(character for character in self.text() if character.isdigit())[:self._digit_count]
        cells = self._cell_rectangles()
        position = min(len(digits), max(0, position))
        # In the cell the next digit lands in, the one painted with the signal border; only a full code
        # puts it after the sixth digit. Putting it after the last digit leaves it a cell behind.
        if position < self._digit_count:
            index = position
            glyph = digits[index] if index < len(digits) else "0"
            cursor_x = cells[index].center().x() - metrics.horizontalAdvance(glyph) / 2
        else:
            index = self._digit_count - 1
            cursor_x = cells[index].center().x() + metrics.horizontalAdvance(digits[index]) / 2
        cell = cells[index]
        return QRectF(cursor_x, cell.top() + 8, 1, max(0, cell.height() - 16))

    def _paint_digits(self, painter: QPainter, text: str, selected: tuple[int, int] = (0, 0), focused: bool = False) -> None:
        metrics = QFontMetricsF(self.font())
        digits = "".join(character for character in text if character.isdigit())[:self._digit_count]
        cells = self._cell_rectangles()
        start, length = selected
        # The cell the caret is in: where the next digit goes, with the cursor moved back too.
        current = min(self._digit_count - 1, len(digits), self.cursorPosition()) if focused else None
        for index, cell in enumerate(cells):
            ink_box = cell.adjusted(1, 1, -1, -1)
            painter.setBrush(QColor(theme.colour("ground")))
            painter.setPen(QPen(QColor(theme.colour("signal" if index == current else "edge")), 1))
            # Half a pixel in, so the 1 px border sits on whole pixels, inside the widget.
            painter.drawRoundedRect(cell.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
            if start <= index < start + length:
                painter.fillRect(ink_box, QColor(theme.colour("signal_dim")))
            if index >= len(digits):
                continue
            character = digits[index]
            bounds = metrics.tightBoundingRect(character)
            centre = ink_box.center()
            baseline = QPointF(round(centre.x() - bounds.center().x()), round(centre.y() - bounds.center().y()))
            painter.setPen(QColor(theme.colour("ink")))
            painter.drawText(baseline, character)
        if focused and length == 0:
            caret = self.caret_rect(self.cursorPosition())
            painter.setPen(QPen(QColor(theme.colour("signal")), 1))
            painter.drawLine(caret.topLeft(), caret.bottomLeft())


class PairCodeEdit(QLineEdit, _PairCodeCells):
    """A QLineEdit with the usual paste, selection and deletion behaviour, painted as six cells."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setProperty("vernier", "pair-code")
        self.setFont(theme.mono_font(theme.PAIRING_ENTRY))
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setTextMargins(0, 0, 0, 0)
        self._mouse_anchor = 0
        self._mouse_selecting = False
        self._double_clicked = False
        self._update_code_minimum()

    @theme.qt_override
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._update_code_minimum()

    @theme.qt_override
    def sizeHint(self) -> QSize:
        return self._code_size_hint()

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        return self._code_size_hint()

    @theme.qt_override
    def inputMethodQuery(self, query, argument=None):
        if query == Qt.InputMethodQuery.ImCursorRectangle:
            return self.caret_rect(self.cursorPosition()).toRect()
        if query == Qt.InputMethodQuery.ImAnchorRectangle:
            position = self.cursorPosition()
            if self.hasSelectedText():
                start = self.selectionStart()
                end = start + len(self.selectedText())
                position = end if position == start else start
            return self.caret_rect(position).toRect()
        if argument is None:
            return super().inputMethodQuery(query)
        return super().inputMethodQuery(query, argument)

    @theme.qt_override
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        self._paint_digits(painter, self.text(), (self.selectionStart(), len(self.selectedText())), self.hasFocus())

    @theme.qt_override
    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        old_cursor = self.cursorPosition()
        if self.hasSelectedText():
            start = self.selectionStart()
            end = start + len(self.selectedText())
            anchor = end if old_cursor == start else start
        else:
            anchor = old_cursor
        super().mousePressEvent(event)
        target = self._cursor_at(event.position().x())
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self._mouse_anchor = anchor
            self._select_to(target)
        else:
            self._mouse_anchor = target
            self.setCursorPosition(target)
        self._mouse_selecting = True

    @theme.qt_override
    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        if self._mouse_selecting and event.buttons() & Qt.MouseButton.LeftButton:
            self._select_to(self._cursor_at(event.position().x()))

    @theme.qt_override
    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            if self._double_clicked:
                self._double_clicked = False
            else:
                self._select_to(self._cursor_at(event.position().x()))
            self._mouse_selecting = False

    @theme.qt_override
    def mouseDoubleClickEvent(self, event) -> None:
        super().mouseDoubleClickEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            slot = next((index for index, cell in enumerate(self._cell_rectangles())
                         if cell.left() <= event.position().x() <= cell.right()), CODE_DIGITS - 1)
            self._mouse_anchor = slot
            self.setSelection(slot, 1)
            self._double_clicked = True

    def _cursor_at(self, x: float) -> int:
        for index, cell in enumerate(self._cell_rectangles()):
            if cell.left() <= x <= cell.right():
                return index + (x >= cell.center().x())
            if x < cell.left():
                return index
        return CODE_DIGITS

    def _select_to(self, position: int) -> None:
        if position == self._mouse_anchor:
            self.setCursorPosition(position)
        else:
            self.setSelection(self._mouse_anchor, position - self._mouse_anchor)


class RenameEdit(QLineEdit):
    saved = Signal(str)
    cancelled = Signal()

    @theme.qt_override
    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.saved.emit(self.text())
            event.accept()
            return
        super().keyPressEvent(event)


class PairCodeLabel(QLabel, _PairCodeCells):
    """Read-only pairing digits in the same cell layout as the entry control."""

    def __init__(self, parent: Optional[QWidget] = None, *, digits: int = CODE_DIGITS) -> None:
        self._digit_count = digits
        super().__init__(parent)
        self.setAccessibleName(tr("Pairing code"))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._mouse_anchor = 0
        self._cursor_position = 0
        self._mouse_selecting = False
        self._double_clicked = False
        self._update_code_minimum()

    @theme.qt_override
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._update_code_minimum()

    @theme.qt_override
    def sizeHint(self) -> QSize:
        return self._code_size_hint()

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        return self._code_size_hint()

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        selected = (0, 0)
        if self.hasSelectedText():
            start = self.selectionStart()
            end = start + len(self.selectedText())
            positions = self._digit_positions()
            indexes = [index for index, position in enumerate(positions) if start <= position < end]
            if indexes:
                selected = (indexes[0], len(indexes))
        self._paint_digits(painter, self.text(), selected)

    @theme.qt_override
    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        if self.hasSelectedText():
            start = self.selectionStart()
            end = start + len(self.selectedText())
            anchor = end if self._cursor_position == start else start
        else:
            anchor = self._cursor_position
        super().mousePressEvent(event)
        target = self._text_position_at(event.position().x())
        self._mouse_anchor = (anchor if event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                              else target)
        self._cursor_position = target
        self._select_to(target)
        self._mouse_selecting = True

    @theme.qt_override
    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        if self._mouse_selecting and event.buttons() & Qt.MouseButton.LeftButton:
            self._select_to(self._text_position_at(event.position().x()))

    @theme.qt_override
    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            if self._double_clicked:
                self._double_clicked = False
            else:
                target = self._text_position_at(event.position().x())
                self._cursor_position = target
                self._select_to(target)
            self._mouse_selecting = False

    @theme.qt_override
    def mouseDoubleClickEvent(self, event) -> None:
        super().mouseDoubleClickEvent(event)
        if event.button() != Qt.MouseButton.LeftButton:
            return
        slot = min(self._digit_count - 1, self._slot_at(event.position().x()))
        positions = self._digit_positions()
        if slot >= len(positions):
            return
        self._cursor_position = positions[slot] + 1
        self._mouse_anchor = positions[slot]
        self.setSelection(self._mouse_anchor, 1)
        self._double_clicked = True

    def _slot_at(self, x: float) -> int:
        for index, cell in enumerate(self._cell_rectangles()):
            if x <= cell.center().x():
                return index
        return self._digit_count

    def _digit_positions(self):
        return tuple(index for index, character in enumerate(self.text()) if character.isdigit())

    def _text_position_at(self, x: float) -> int:
        digit_positions = self._digit_positions()
        if not digit_positions:
            return 0
        for index, cell in enumerate(self._cell_rectangles()[:len(digit_positions)]):
            if cell.left() <= x <= cell.right():
                return digit_positions[index] + (x >= cell.center().x())
            if x < cell.left():
                return digit_positions[index]
        return len(self.text())

    def _select_to(self, target: int) -> None:
        if target == self._mouse_anchor:
            self.setSelection(self._mouse_anchor, 0)
        else:
            self.setSelection(self._mouse_anchor, target - self._mouse_anchor)


class _DirectionChoice(QComboBox):
    @theme.qt_override
    def sizeHint(self):
        hint = super().sizeHint()
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        rect = option.rect
        rect.setSize(hint)
        option.rect = rect
        room = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option,
            QStyle.SubControl.SC_ComboBoxEditField, self).width()
        metrics = self.fontMetrics()
        required = max((max(metrics.horizontalAdvance(self.itemText(index)),
                            metrics.boundingRect(self.itemText(index)).width())
                        for index in range(self.count())), default=0)
        hint.setWidth(hint.width() + max(0, required - room))
        return hint


class PeerRow(QWidget):
    """One paired machine: its name and state, use switch, direction disclosure and Remove."""

    def __init__(self, token: str, on_send: Callable, on_allow: Callable, on_in_use: Callable,
                 on_left_out: Callable, on_remove: Callable, on_desktop_context: Optional[Callable] = None,
                 on_rename: Optional[Callable] = None, on_cycle: Optional[Callable] = None,
                 on_repair: Optional[Callable] = None, on_pin: Optional[Callable] = None,
                 on_send_input: Optional[Callable] = None, on_desk_power: Optional[Callable] = None,
                 on_screen_view: Optional[Callable] = None, screen_view_info: Optional[Callable] = None,
                 on_connect: Optional[Callable] = None, on_secure_input: Optional[Callable] = None) -> None:
        super().__init__()
        self.setProperty("vernier", "plain")
        self.token = token
        self._left_out = False
        self._phone = False
        self._context_phone = False
        self._context_supported = on_desktop_context is not None
        self._on_remove = on_remove
        self._on_connect = on_connect
        self._on_secure_input = on_secure_input
        self.secure_input = _button(tr("Secure input"))
        self.secure_input.hide()
        self.secure_input.clicked.connect(lambda: self._on_secure_input(self.token))
        self._on_desktop_context = on_desktop_context or (lambda *_: None)
        self._on_desk_power = on_desk_power
        self._on_rename = on_rename or (lambda *_: None)
        self._on_repair = on_repair or (lambda *_: None)
        self._on_send_input = on_send_input or (lambda *_: None)
        self._send_input_supported = on_send_input is not None
        self._on_screen_view = on_screen_view or (lambda *_: None)
        self._screen_view_info = screen_view_info or (lambda *_: (False, False))
        self._on_send, self._on_allow = on_send, on_allow
        self._entry = {}
        self._layout_wide = None
        self._same_on = False
        self.where = widgets.label("", "note-quiet", wrap=True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 8)
        column.setSpacing(4)
        self.divider = widgets.rule(False)
        column.addWidget(self.divider)
        head = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.head = head
        head.setSpacing(8)
        self.led = widgets.Led()
        name_line = QWidget()
        name_line.setProperty("vernier", "plain")
        name_layout = QHBoxLayout(name_line)
        name_layout.setContentsMargins(0, 0, 0, 0)
        name_layout.setSpacing(10)
        name_layout.addWidget(self.led, 0, Qt.AlignmentFlag.AlignVCenter)
        self.name = widgets.label("", "tile-name", wrap=True)
        name_layout.addWidget(self.name, 1)
        # Bordered, as this PC's own Rename further down the page and the Mac's.
        self.rename_button = _button(tr("Rename"), "small")
        self.rename_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.rename_button.clicked.connect(self._begin_rename)
        name_actions = widgets.SideBySide(name_line, self.rename_button, gap=10)
        name_actions.layout().setAlignment(self.rename_button, Qt.AlignmentFlag.AlignLeft)
        head.addWidget(name_actions, 1)
        self.rename_edit = RenameEdit()
        self.rename_edit.setAccessibleName(tr("Computer name"))
        self.rename_edit.saved.connect(self._save_rename)
        self.rename_edit.cancelled.connect(self._cancel_rename)
        self.rename_edit.setVisible(False)
        self.rename_note = widgets.label("", "note-quiet", wrap=True)
        self.rename_note.setVisible(False)
        self.word = widgets.label("", "readout")
        self.state_pill = QFrame()
        self.state_pill.setProperty("vernier", "plain")
        self.state_pill.setProperty("balanced_value_well", True)
        self.state_pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        pill = QHBoxLayout(self.state_pill)
        pill.setContentsMargins(0, 0, 0, 0)
        pill.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        pill.addWidget(self.word)
        head.addWidget(self.state_pill)
        column.addLayout(head)
        column.addWidget(self.rename_edit)
        column.addWidget(self.rename_note)
        self.pin_address = widgets.Switch(tr("Pin address"))
        self.pin_address.setToolTip(peerlist.keep_final_words_together(tr("Use the saved address even if Beamer finds a new one.")))
        self.pin_address.toggled.connect(lambda on: (on_pin or (lambda *_: None))(self.token, on))
        self.detail = widgets.label("", "note", wrap=True)
        column.addWidget(self.detail)
        response_help = tr("Here shows this computer's round trip. Other computer shows the paired computer's round trip. Variation is the change between this computer's two latest measurements.")
        self.response_metrics = _ReadoutLabel("", "note", base_tooltip=response_help)
        self.response_metrics.setAccessibleDescription(response_help)
        self.response_metrics.setVisible(False)
        column.addWidget(self.response_metrics)
        self.disk = _ReadoutLabel(disk_usage.describe(None), 'note')
        column.addWidget(self.disk)
        self.repair_button = _button(tr("Pair again"), "small")
        self.repair_button.clicked.connect(lambda: self._on_repair(self.token))
        self.shortcut_cycle = widgets.Switch(tr("Include in the switch shortcut cycle"))
        self.shortcut_cycle.setVisible(False)
        self.shortcut_cycle.toggled.connect(lambda enabled: (on_cycle or (lambda *_: None))(self._entry.get("id"), enabled))
        column.addWidget(self.shortcut_cycle)
        self.in_use = widgets.Switch(tr("Allow connection"))
        self.in_use.toggled.connect(self._refresh_in_use_help)
        self.in_use.toggled.connect(lambda on: on_in_use(self.token, on))
        self.state_pill.layout().addWidget(self.in_use)
        # Leave out / Put back is a state, so it is a toggle row like In use: on means left out.
        self.left_out = widgets.Switch(tr("Exclude from pointer crossings"))
        self.left_out.toggled.connect(lambda on: on_left_out(self.token, on))
        self.send = widgets.Switch(tr("This PC drives it"))
        self.send.setToolTip(tr("Input moves only when this PC enables this switch and the other computer enables It drives this PC."))
        self.allow = widgets.Switch(tr("It drives this PC"))
        self.allow.setToolTip(tr("Input moves only when the other computer enables its switch to drive this PC and this PC enables this switch."))
        for switch in (self.send, self.allow):
            switch.setFont(theme.font(theme.TYPE["body"]))
        self.send.toggled.connect(lambda on: on_send(self.token, on))
        self.allow.toggled.connect(lambda on: on_allow(self.token, on))
        self.remove_button = _button(tr("Remove"), "small")
        self.remove_button.setProperty("destructive", True)
        self.remove_button.setMinimumHeight(widgets.MIN_TARGET)
        self.remove_button.clicked.connect(self._request_removal)
        controls = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        controls.setSpacing(8)
        directions = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.direction_layout = directions
        directions.setContentsMargins(0, 0, 0, 0)
        directions.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        directions.setSpacing(2)
        directions.addWidget(self.send)
        directions.addWidget(self.allow)
        self.direction_group = QWidget()
        self.direction_group.setProperty('vernier', 'plain')
        self.direction_group.setLayout(directions)
        self.direction_group.setVisible(False)
        self.directions = _button(tr("Directions"), "small")
        self.directions.setCheckable(True)
        self.directions.toggled.connect(self.direction_group.setVisible)
        self.directions.toggled.connect(self._directions_title)
        for switch in (self.send, self.allow):
            switch.setMaximumWidth(300)
        controls.addWidget(self.direction_group)
        controls.addWidget(self.where, 1)
        controls.addWidget(self.pin_address)
        controls.addWidget(self.directions)
        controls.addWidget(self.repair_button)
        controls.addWidget(self.left_out)
        controls.addWidget(self.remove_button, 0, Qt.AlignmentFlag.AlignBottom)
        controls.addStretch(1)
        self.controls = controls
        column.addLayout(controls)
        self.context_status = widgets.label(tr("Desktop context off"), "note", wrap=True)
        column.addWidget(self.context_status)
        self.context_group = _plain()
        self.context_group.setProperty('ledger_available', feature_flags.PHONE_FEATURES)
        context_layout = QVBoxLayout(self.context_group)
        context_layout.setContentsMargins(0, 8, 0, 0)
        context_layout.setSpacing(8)
        context_layout.addWidget(widgets.with_alpha(widgets.label(tr("Choose what this phone may receive. These permissions stay on this PC."), "note", wrap=True), "overview-phone-context"))
        self.context_screen_note = widgets.label('', 'note', wrap=True)
        context_layout.addWidget(self.context_screen_note)
        self.context_switches = {}
        for field, title, explanation in CONTEXT_CHOICES:
            group = QVBoxLayout()
            group.setContentsMargins(0, 0, 0, 0)
            group.setSpacing(2)
            switch = widgets.Switch(tr(title))
            switch.setToolTip(tr(explanation))
            if on_desktop_context is not None:
                switch.toggled.connect(lambda on, field=field: on_desktop_context(self.token, field, on))
            self.context_switches[field] = switch
            group.addWidget(switch)
            group.addWidget(widgets.label(tr(explanation), "note", wrap=True))
            context_layout.addLayout(group)
        directions.addWidget(self.context_group)
        self.power_group = _plain()
        power_layout = QVBoxLayout(self.power_group)
        power_layout.setContentsMargins(0, 8, 0, 0)
        power_layout.setSpacing(8)
        power_layout.addWidget(widgets.label(tr("Power permissions stay on this computer."), "note", wrap=True))
        self.power_switches = {}
        for key, title in desk_power.permission_choices():
            switch = widgets.Switch(tr(title))
            switch.setEnabled(on_desk_power is not None)
            if on_desk_power is not None:
                switch.toggled.connect(lambda on, field=key: self._power_changed(field, on))
            self.power_switches[key] = switch
            power_layout.addWidget(widgets.FormRow(widgets.label(tr(title), "body", wrap=True), switch))
        self.power_group.hide()
        column.addWidget(self.power_group)
        self.confirm = _plain()
        sure = QVBoxLayout(self.confirm)
        sure.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        sure.setContentsMargins(0, 0, 0, 0)
        sure.setSpacing(8)
        self.confirm_text = widgets.label("", "note", wrap=True)
        sure.addWidget(self.confirm_text)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.really = _button(tr("Remove"), "small")
        self.really.setMinimumHeight(widgets.MIN_TARGET)
        self.really.clicked.connect(lambda: self._on_remove(self.token))
        self.keep = _button(tr("Keep"), "small")
        self.keep.setMinimumHeight(widgets.MIN_TARGET)
        self.keep.clicked.connect(lambda: self._ask(False))
        buttons.addWidget(self.really)
        buttons.addWidget(self.keep)
        buttons.addStretch(1)
        sure.addLayout(buttons)
        self.confirm.setVisible(False)
        column.addWidget(self.confirm)
        self.direction_choice = _DirectionChoice(self)
        self.direction_choice.setMinimumHeight(30)
        for title, value in ((tr("Both directions"), 3), (tr("This PC drives it"), 1),
                             (tr("It drives this PC"), 2), (tr("Neither direction"), 0)):
            self.direction_choice.addItem(title, value)
        self.direction_choice.activated.connect(self._choose_direction)
        self.direction_choice.currentIndexChanged.connect(self._describe_direction)
        self.direction_choice.setToolTip(tr("Input moves only when both computers allow that direction."))
        self.direction_choice.hide()
        self.send_input = _button(tr("Send input"), "small")
        self.send_input.setParent(self)
        self.send_input.clicked.connect(lambda: self._on_send_input(self._entry.get("id")))
        self.send_input.hide()
        self.screen_view = _button(tr('View screen'), 'small')
        self.screen_view.clicked.connect(lambda: self._on_screen_view(self._entry.get('id')))
        self.screen_view.hide()
        self._computer_layout = False
        self._name_line = name_line

    def _power_changed(self, key, value):
        try:
            accepted = self._on_desk_power(self.token, key, value) is not False
        except Exception:
            accepted = False
        if not accepted:
            switch = self.power_switches[key]
            switch.blockSignals(True)
            switch.setChecked(desk_power.permissions(self._entry)[key])
            switch.blockSignals(False)

    def _choose_direction(self, index):
        value = self.direction_choice.itemData(index)
        self._on_send(self.token, bool(value & 1))
        self._on_allow(self.token, bool(value & 2))

    def _describe_direction(self, index):
        value = self.direction_choice.itemData(index)
        self._direction_row.description.setText(tr(peerlist.INPUT_DIRECTION_HELP[value]))

    def _compact_computer(self):
        if self._computer_layout:
            return
        self._computer_layout = True
        self.layout().setContentsMargins(0, 0, 0, 4)
        self.layout().setSpacing(2)
        self.head.setSpacing(4)
        # Room under the line between two computers: the bordered Rename is taller than the name.
        self.head.setContentsMargins(0, 8, 0, 0)
        previous_name = self.name
        self.name = widgets.label(previous_name.text(), "tile-name", wrap=True)
        widgets.delete_layout_item(self._name_line.layout().replaceWidget(previous_name, self.name))
        previous_name.hide()
        previous_name.deleteLater()
        self.name.setMinimumWidth(0)
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.head.itemAt(0).widget().hide()
        widgets.take_widget(self.head)
        identity = _plain()
        identity_layout = QVBoxLayout(identity)
        identity_layout.setContentsMargins(0, 0, 0, 0)
        identity_layout.setSpacing(1)
        self._name_line.layout().addWidget(widgets.detach_widget(self.rename_button))
        self.remove_button.setText(tr("Forget"))
        self._name_line.layout().addWidget(widgets.detach_widget(self.remove_button))
        identity_layout.addWidget(widgets.detach_widget(self._name_line))
        self.head.removeWidget(self.state_pill)
        self.state_pill.layout().removeWidget(self.word)
        self.state_pill.layout().removeWidget(self.in_use)
        self.state_pill.hide()
        from grouped_settings import StatusPill
        self.word_pill = StatusPill(self.word)
        # Header: the state reads beside the name and Rename keeps the trailing edge; the facts
        # are one fine-print block under the name rather than loose lines at the card's edge.
        name_line = self._name_line.layout()
        # Never wider than its word, even while Rename hides the name.
        self.word_pill.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        name_line.insertWidget(2, self.word_pill)
        name_line.setStretchFactor(self.name, 1)
        self.name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        name_line.insertStretch(3, 0)
        # The name gives way first; Rename keeps its whole word at the narrowest window. The app
        # sheet's `min-width: 0` for flat small buttons is re-applied on every polish, so the
        # floor lives in the button's own sheet. It is measured again on a live font switch, or
        # Rename kept the old face's width until a fresh start (windows-82).
        self._floor_rename()
        self.rename_button.refresh_fonts = self._floor_rename
        self.where.setWordWrap(True)
        self.where.setMinimumWidth(0)
        self.where.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.facts = _ReadoutLabel('', 'grouped-fine')
        facts = _plain()
        self._facts_block = facts
        facts_layout = QVBoxLayout(facts)
        facts_layout.setContentsMargins(self.led.minimumWidth() + name_line.spacing(), 0, 0, 0)
        facts_layout.setSpacing(1)
        # A refusal reads under the state it explains, not below the settings.
        identity_layout.addWidget(widgets.detach_widget(self.detail))
        self.where.hide()
        self.layout().removeWidget(self.response_metrics)
        self.layout().removeWidget(self.disk)
        for label in (self.facts, self.response_metrics, self.disk):
            policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            policy.setRetainSizeWhenHidden(True)
            label.setSizePolicy(policy)
            label.setProperty('vernier', 'grouped-fine')
            theme.repolish(label)
            label._sync_readout_metrics()
            facts_layout.addWidget(label)
        self.connect_button = _button(tr("Connect"), "small")
        self.wake_button = _button(tr("Wake"), "small")
        self.connect_button.setToolTip(tr("Allow this computer to connect and try again now."))
        self.wake_button.setToolTip(tr("Send a wake request over the local network."))
        self.connect_button.clicked.connect(lambda: self._on_connect(self.token, wake=False))
        self.wake_button.clicked.connect(lambda: self._on_connect(self.token, wake=True))
        self.head.insertWidget(0, identity, 1)
        self._name_line.show()
        self.rename_button.show()
        self.head.removeWidget(self.word)
        self.word.show()
        self.controls.removeWidget(self.where)
        self.controls.removeWidget(self.pin_address)
        self.controls.removeWidget(self.left_out)
        self.controls.removeWidget(self.remove_button)
        from crossing_ledger import _Flow
        primary = _plain()
        first = _Flow(primary, gap=8)
        first.addWidget(self.send_input)
        secondary = _plain()
        second = _Flow(secondary, gap=8)
        second.addWidget(self.connect_button)
        second.addWidget(self.wake_button)
        second.addWidget(widgets.detach_widget(self.repair_button))
        identity_layout.addWidget(secondary)
        viewing = _plain()
        viewing_layout = QHBoxLayout(viewing)
        viewing_layout.setContentsMargins(0, 0, 0, 0)
        viewing_layout.setSpacing(8)
        viewing_layout.addWidget(widgets.detach_widget(self.screen_view))
        viewing_layout.addWidget(self.secure_input)
        buttons = _plain()
        actions = _Flow(buttons, gap=8)
        for group in (primary, viewing):
            actions.addWidget(group)

        # Why an action is greyed sits beside the actions, so the card still fits a short window.
        self._computer_actions = _plain()
        strip = QHBoxLayout(self._computer_actions)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(12)
        strip.addWidget(buttons)
        self._computer_action_help = widgets.label("", "note", wrap=True)
        strip.addWidget(self._computer_action_help, 1)
        self.pin_address.setText(tr("Keep saved address"))
        # State toggles are settings, so they read as label-left rows; the strip holds only actions.
        self.layout().removeWidget(self.shortcut_cycle)
        self._toggles, rows = self._toggle_rows((
            (self.in_use, ""),
            (self.pin_address, peerlist.keep_final_words_together(tr("Use the saved address even if Beamer finds a new one."))),
            (self.left_out, tr("Skip this computer at screen edges. Shortcuts and the clipboard still work.")),
            (self.shortcut_cycle, tr("Visit this computer when cycling with the switch shortcut."))))
        self._in_use_note = rows[0]._notes[0]
        self._cycle_row = rows[3]
        from grouped_settings import OptionRow, attach_note
        self._direction_row = OptionRow(tr("Input direction"), self.direction_choice,
                                        tr(peerlist.INPUT_DIRECTION_HELP[3]), child=True)
        self._toggles.add(self._direction_row)
        # The explanation runs under the title and the menu, on two lines instead of three.
        row = self._direction_row
        margins = row.line.contentsMargins()
        row.line.setContentsMargins(margins.left(), 6, margins.right(), 6)
        row.header.setMinimumHeight(0)
        attach_note(row, row.description, above_content=True)
        row.line.setContentsMargins(margins.left(), 4, margins.right(), 2)
        row.description.show()
        self._toggles.setProperty('grouped', 'peer-well')
        self._toggles.style().unpolish(self._toggles)
        self._toggles.style().polish(self._toggles)
        self._toggle_inset = _plain()
        inset_layout = QHBoxLayout(self._toggle_inset)
        inset_layout.setContentsMargins(0, 0, 0, 0)
        inset_layout.setSpacing(0)
        inset_layout.addWidget(self._toggles)
        from grouped_settings import DisclosureRow
        details = _plain()
        layout = QVBoxLayout(details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(facts)
        layout.addWidget(self._toggle_inset)
        layout.addWidget(self._computer_actions)
        layout.addWidget(widgets.detach_widget(self.power_group))
        self.more = DisclosureRow(tr("More"), details)
        # Show the readout in full from the first frame, then uncover the controls.
        self.more.well._motion_reveal_first = facts
        # The peer well already supplies the card inset.
        self.more.setProperty("grouped", "child")
        # Let Qt include the open well in the minimum when several computers share a column.
        self.more.setMinimumHeight(0)
        self.more.well.body.setContentsMargins(0, 0, 0, 0)
        self.more.well.installEventFilter(self)
        details.parentWidget().layout().setContentsMargins(0, 0, 0, 0)
        self.layout().insertWidget(self.layout().indexOf(self.rename_note) + 1, self.more)
        self.direction_choice.show()
        self.send_input.show()
        self.screen_view.show()
        self._computer_primary, self._computer_secondary = primary, secondary

    def _floor_rename(self):
        self.rename_button.ensurePolished()
        advance = self.rename_button.fontMetrics().horizontalAdvance(self.rename_button.text())
        sheet = f"min-width: {advance + 2}px;"
        if self.rename_button.styleSheet() != sheet:
            self.rename_button.setStyleSheet(sheet)

    def _toggle_rows(self, pairs):
        from grouped_settings import ChildWell, OptionRow
        holder = ChildWell()
        rows = []
        for switch, help_text in pairs:
            title = switch.text()
            switch.setProperty('setting_caption', title)
            switch.setText('')
            switch.setAccessibleName(title)
            row = OptionRow(title, switch, help_text or '', child=True)
            row._notes = (row.description,) if help_text is not None else ()
            holder.add(row)
            rows.append(row)
        return holder, rows

    def _compact_phone(self):
        if getattr(self, "_phone_layout", False):
            return
        # Same three zones as a computer card: header with Rename, setting rows, one actions row.
        self._phone_layout = True
        self.layout().setContentsMargins(0, 0, 0, 0)
        self.head.itemAt(0).widget().hide()
        widgets.take_widget(self.head)
        self.head.removeWidget(self.state_pill)
        self.state_pill.layout().removeWidget(self.word)
        self.state_pill.layout().removeWidget(self.in_use)
        self.state_pill.hide()
        identity = _plain()
        identity_layout = QVBoxLayout(identity)
        identity_layout.setContentsMargins(0, 0, 0, 0)
        identity_layout.setSpacing(1)
        from grouped_settings import StatusPill
        self.word_pill = StatusPill(self.word)
        self._name_line.layout().addWidget(self.word_pill)
        self._name_line.layout().addWidget(widgets.detach_widget(self.rename_button))
        identity_layout.addWidget(widgets.detach_widget(self._name_line))
        self.controls.removeWidget(self.where)
        identity_layout.addWidget(self.where)
        self._name_line.show()
        self.word.show()
        self.head.insertWidget(0, identity, 1)
        self.head.setDirection(QBoxLayout.Direction.LeftToRight)
        self.head.setSpacing(8)
        self.rename_button.show()
        self._toggles, rows = self._toggle_rows(((self.in_use, ""),))
        self._toggles.layout().setContentsMargins(0, 4, 0, 0)
        self._in_use_note = rows[0]._notes[0]
        self.direction_layout.removeWidget(self.context_group)
        self.layout().insertWidget(self.layout().indexOf(self.confirm), self.context_group)
        self.layout().insertWidget(self.layout().indexOf(self.context_group), self._toggles)
        from crossing_ledger import _Flow
        self._phone_actions = _plain()
        actions = _Flow(self._phone_actions, gap=8)
        actions.trailing_last = True
        self.controls.removeWidget(self.repair_button)
        self.controls.removeWidget(self.remove_button)
        # Remove sits in its own holder so the trailing slot never passes to Re-pair while it is hidden.
        removal = _plain()
        last = QHBoxLayout(removal)
        last.setContentsMargins(8, 0, 0, 0)
        last.addWidget(self.remove_button)
        for control in (self.screen_view, self.repair_button, removal):
            actions.addWidget(control)
        self.layout().insertWidget(self.layout().indexOf(self.confirm), self._phone_actions)
        self.directions.hide()
        self.direction_group.hide()

    def _reflow_computer(self):
        if not self._computer_layout:
            return
        self.controls.setDirection(QBoxLayout.Direction.TopToBottom)
        self.head.setDirection(QBoxLayout.Direction.TopToBottom)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is self.more.well:
            # A slide can freeze the details at their initial width before Qt
            # fits a new row. Rewrap at full height while the well clips it.
            layout = watched.layout()
            if not layout.isEnabled() and layout.geometry().width() != watched.width():
                rect = watched.rect()
                height = layout.totalHeightForWidth(rect.width())
                rect.setHeight(height if height >= 0 else layout.sizeHint().height())
                layout.setGeometry(rect)
        return super().eventFilter(watched, event)

    @theme.qt_override
    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setHeight(max(44 if self._computer_layout else SETTINGS_ROW_HEIGHT, hint.height()))
        return hint

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._computer_layout:
            self._reflow_computer()
            return
        if getattr(self, "_phone_layout", False):
            return
        wide = self.width() >= 900
        if wide != self._layout_wide:
            self._layout_wide = wide
            direction = QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
            self.head.setDirection(direction)
            self.head.setAlignment(self.word, Qt.AlignmentFlag.AlignRight if wide else Qt.AlignmentFlag.AlignLeft)
            self.head.setAlignment(self.in_use, Qt.AlignmentFlag.AlignRight if wide else Qt.AlignmentFlag.AlignLeft)
            self.controls.setDirection(direction)
            self.direction_layout.setDirection(direction)
            for control in (self.where, self.pin_address, self.directions, self.repair_button,
                            self.left_out, self.remove_button):
                self.controls.setAlignment(control, Qt.AlignmentFlag.AlignLeft)
        self._directions_title(self.directions.isChecked())

    def _directions_title(self, opened: bool) -> None:
        title = (core_alpha.titled(tr("Hide directions and context" if opened else "Directions and context"))
                 if getattr(self, "_context_phone", False) else tr("Hide directions" if opened else "Directions"))
        metrics = self.directions.fontMetrics()
        chrome = self.directions.sizeHint().width() - metrics.horizontalAdvance(self.directions.text())
        short = tr("Hide directions" if opened else "Directions")
        shown = title if metrics.horizontalAdvance(title) + chrome <= self.width() - 24 else short
        if metrics.horizontalAdvance(shown) + chrome > self.width() - 24:
            shown = tr("Open")
        if self.directions.text() != shown:
            self.directions.setText(shown)
        tooltip = title if shown != title else ""
        if self.directions.toolTip() != tooltip:
            self.directions.setToolTip(tooltip)
        accessible = tr("{name}: {control}").format(name=self.name.text(), control=title)
        if self.directions.accessibleName() != accessible:
            self.directions.setAccessibleName(accessible)

    def _request_removal(self) -> None:
        if not self._computer_layout:
            self._ask(True)
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(tr("Forget {name}?").format(name=self.name.text()))
        box.setInformativeText(tr("This removes the pairing from this computer. If {name} still lists this computer, remove it there before pairing again.").format(name=self.name.text()))
        cancel = box.addButton(tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
        remove = box.addButton(tr("Forget"), QMessageBox.ButtonRole.DestructiveRole)
        remove.setProperty("destructive", True)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        if box.clickedButton() is remove:
            self._on_remove(self.token)

    def _ask(self, asking: bool) -> None:
        self.confirm.setVisible(asking)
        if hasattr(self, "_toggles"):
            self._toggles.setVisible(not asking)
        self.remove_button.setVisible(not asking)
        self.in_use.setVisible(not asking)
        self.left_out.setVisible(not asking and not self._phone)
        self.directions.setVisible(False)
        self.direction_group.setVisible(False)
        self.context_group.setVisible(not asking and self._context_phone)
        self.power_group.setVisible(not asking and not self._phone and bool(self.power_switches))
        enabled = self._screen_view_info(self._entry.get('id'))[0]
        self.screen_view.setVisible(not asking and (not self._phone
                                   or feature_flags.PHONE_VIDEO_ENABLED
                                   and self._entry.get('platform') == 'ios' and bool(enabled)))
        if not self._phone:
            self.direction_choice.setVisible(not asking)
            self.send_input.setVisible(not asking)

    def _begin_rename(self) -> None:
        hide = getattr(self, "_hide_addresses", False)
        self.rename_edit.setEchoMode(QLineEdit.EchoMode.Password if hide else QLineEdit.EchoMode.Normal)
        self.rename_edit.setText(self._entry.get("label") or self._entry.get("name", ""))
        self.name.setVisible(False)
        self.rename_button.setVisible(False)
        self.rename_edit.setVisible(True)
        self.rename_note.setText(peerlist.rename_help(self._same_on))
        self.rename_note.show()
        self.rename_edit.setFocus()
        self.rename_edit.selectAll()

    def _save_rename(self, text: str) -> None:
        current = self._entry.get("label") or self._entry.get("name", "")
        if not getattr(self, "_hide_addresses", False) or text != current:
            self._on_rename(self.token, text)
        self._cancel_rename()

    def _cancel_rename(self) -> None:
        self.rename_edit.clearFocus()
        self.rename_edit.setVisible(False)
        self.rename_note.setVisible(False)
        self.name.setVisible(True)
        self.rename_button.setVisible(True)

    def refresh(self, entry: dict, label: str, state, where: str, same_on: bool = False,
                *, cycle_mode: str = "last", hide_addresses: bool = False) -> None:
        asking = self.confirm.isVisibleTo(self)
        seen = (repr(entry), label, state, where, same_on, cycle_mode, asking, hide_addresses, self.directions.isChecked(),
                self._screen_view_info(entry.get('id')))
        if seen == getattr(self, "_refresh_seen", None):
            return
        self._refresh_seen = seen
        if hide_addresses != getattr(self, "_hide_addresses", False):
            self._cancel_rename()
            self.rename_edit.clear()
        self._hide_addresses = hide_addresses
        self._phone = entry.get("port") == 0
        self._context_phone = (
            entry.get("platform") in ("ios", "android")
            and self._phone
        )
        self._entry = entry
        grant = desk_power.permissions(entry)
        self.power_group.setVisible(not self._phone and not asking and bool(self.power_switches))
        for key, switch in self.power_switches.items():
            switch.blockSignals(True)
            switch.setChecked(grant[key] and peerlist.shares(entry))
            switch.blockSignals(False)
            switch.setEnabled(self._on_desk_power is not None and peerlist.shares(entry))
            switch.setAccessibleName(tr("{name}: {control}").format(
                name=label, control=switch.property("setting_caption") or switch.text()))
        self.response_metrics.setVisible(not self._phone and not asking and bool(self.response_metrics.text()))
        self.disk.setVisible(not self._phone and not asking and bool(self.disk.text()))
        if not self._phone:
            self._compact_computer()
        else:
            self._compact_phone()
        self._same_on = same_on
        self._left_out = entry.get("left_out") is True
        dormant = peerlist.dormant_reason(entry) is not None
        self.pin_address.setVisible(not self._phone and not asking)
        self.pin_address.setEnabled(bool(entry.get("host")))
        self.pin_address.setAccessibleName(tr("Pin address for {name}").format(name=label))
        self.pin_address.blockSignals(True)
        self.pin_address.setChecked(bool(entry.get("host")) and entry.get("host_pinned") is not False)
        self.pin_address.blockSignals(False)
        self.shortcut_cycle.setVisible(not self._phone and cycle_mode == "ticked")
        if hasattr(self, "_cycle_row"):
            self._cycle_row.setVisible(not self._phone and cycle_mode == "ticked")
        self.shortcut_cycle.setEnabled(entry.get("in_use", True) is True and not dormant)
        self.shortcut_cycle.blockSignals(True)
        self.shortcut_cycle.setChecked(entry.get("shortcut_cycle", True))
        self.shortcut_cycle.blockSignals(False)
        waiting_phone = self._phone and state.word == tr("Waiting")
        repair = dormant or (not self._phone and state.word == tr("Pair again"))
        self.repair_button.setVisible(repair)
        if not self._phone:
            connect = (self._on_connect is not None and not repair and state.tone != "signal"
                       and state.word != tr("Group pending"))
            self.connect_button.setVisible(connect)
            self.wake_button.setVisible(connect and bool(entry.get("hw")) and entry.get("in_use", True)
                                        and state.word not in (tr("Refused"), tr("Version")))
            self._computer_secondary.setVisible(repair or connect)
            self.connect_button.setAccessibleName(tr("Connect to {name}").format(name=label))
            self.wake_button.setAccessibleName(tr("Wake {name}").format(name=label))
            self.more.button.setAccessibleName(tr("More settings for {name}").format(name=label))
        self.detail.setVisible((state.tone == "fault" or repair or waiting_phone
                                or state.word == tr("Group pending")) and not asking)
        self.where.setVisible(self._phone and not asking)
        self.repair_button.setAccessibleName(tr("Pair again with {name}").format(name=label))
        self.repair_button.setToolTip(tr("Get a new pairing code from {name} to restore this pairing.").format(name=label))
        self.left_out.setVisible(not self._phone and not asking)
        self.left_out.blockSignals(True)
        self.left_out.setChecked(self._left_out)
        self.left_out.blockSignals(False)
        self.left_out.setAccessibleName(tr("{name}: {control}").format(name=label, control=tr("Exclude from pointer crossings")))
        if hasattr(self, "_toggles"):
            self._toggles.setVisible(not asking)
        self.directions.setVisible(False)
        self.direction_group.setVisible(False)
        enabled, viewing, *caption = self._screen_view_info(entry.get('id'))
        self.screen_view.setVisible(not asking and (not self._phone
                                   or feature_flags.PHONE_VIDEO_ENABLED
                                   and entry.get('platform') == 'ios' and bool(enabled)))
        self.screen_view.setEnabled(bool(enabled) and not dormant and not asking)
        self.screen_view.setText(tr('Stop screen view') if viewing else caption[0] if caption else tr('View screen'))
        self.screen_view.setAccessibleName(tr('View screen of {name}').format(name=label))
        self.secure_input.setVisible(self._on_secure_input is not None and not self._phone and not asking
                                     and secure_driver.offered(entry))
        self.secure_input.setAccessibleName(tr("{name}: {control}").format(name=label, control=tr("Secure input")))
        self.context_screen_note.setText(tr('Shares Beamer Pocket only, after approval on your iPhone.')
                                        if entry.get('platform') == 'ios'
                                        else tr('Live screen viewing is unavailable on Android.'))
        self.context_screen_note.setVisible(feature_flags.PHONE_VIDEO_ENABLED)
        if not self._phone:
            self.direction_choice.setVisible(not asking)
            self.send_input.setVisible(not asking)
            self.direction_choice.setCurrentIndex(self.direction_choice.findData(
                int(bool(entry.get("send"))) + 2 * int(bool(entry.get("allow_drive")))))
            self.direction_choice.setAccessibleName(tr("Directions for {name}").format(name=label))
            self.name.setToolTip(label)
            here = getattr(state, 'input_there', False)
            self.send_input.setText(tr("Bring input back") if here else tr("Send input"))
            self.send_input.setEnabled(self._send_input_supported and (here or (
                entry.get("in_use", True) is True and bool(entry.get("send"))
                and state.tone == 'signal' and not dormant)))
            self.send_input.setAccessibleName(tr("Bring input back") if here else tr("Send input to {name}").format(name=label))
            if hasattr(self, "_computer_action_help"):
                help_text = []
                if not self.send_input.isEnabled():
                    if not self._send_input_supported:
                        help_text.append(tr("On Wayland, move the pointer through the screen edge to send input."))
                    elif not entry.get("in_use", True):
                        help_text.append(tr("Turn on Allow connection for this computer."))
                    elif state.tone != "signal" or dormant:
                        help_text.append(tr("Connect this computer first."))
                    elif not entry.get("send"):
                        help_text.append(tr("Allow this direction to send input."))
                # "Connect this computer first" already covers viewing its screen.
                if not enabled and not (state.tone != "signal" and tr("Connect this computer first.") in help_text):
                    help_text.append(tr("Connect this computer to check whether it supports screen viewing.")
                                     if state.tone != "signal" else tr("Screen viewing is unavailable on this computer."))
                self._computer_action_help.setText(" ".join(help_text))
                self._computer_action_help.setVisible(bool(help_text) and not asking)
                self.screen_view.setToolTip(tr("The other computer approves screen access.") if enabled else "")
        if hasattr(self, "context_group"):
            self.send.setVisible(not self._phone)
            self.allow.setVisible(not self._phone)
            self.context_group.setVisible(self._context_phone and not asking)
            self.context_status.setVisible(self._context_phone and not self._context_supported)
        self.led.set_tone(state.tone)
        if hasattr(self, "word_pill"):
            self.word_pill.set_tone(state.tone)
        detail_text = (
            tr("Open Beamer Pocket on this phone to connect.")
            if waiting_phone else state.detail
        )
        for item, text in ((self.name, label), (self.word, state.word), (self.where, where), (self.detail, detail_text),
                           (self.confirm_text, tr("Remove {name}? {note}").format(name=label, note=tr(KEEP_NOTE)))):
            if item.text() != text:
                item.setText(text)
        for switch, value in ((self.in_use, entry.get("in_use", True) is True),
                              (self.send, bool(entry.get("send"))), (self.allow, bool(entry.get("allow_drive")))):
            if switch.isChecked() != value:
                switch.blockSignals(True)
                switch.setChecked(value)
                switch.blockSignals(False)
        if hasattr(self, "context_group"):
            grant = context_permissions(entry.get("desktop_context"))
            status = context_status(grant) if self._context_supported else tr('Desktop context is unavailable on this platform.')
            self.context_status.setText(status)
            self.context_status.setAccessibleName(tr("{name}: {status}").format(name=label, status=status))
            for field, switch in self.context_switches.items():
                switch.blockSignals(True)
                switch.setChecked(grant[field])
                switch.blockSignals(False)
                switch.setEnabled(self._context_supported and (field == "enabled" or (grant["enabled"] and (field != "notes" or grant["presentation"]))))
                switch.setAccessibleName(tr("{name}: {control}").format(
                    name=label, control=switch.property("setting_caption") or switch.text()))
            self._directions_title(self.directions.isChecked())
        self.word.setAccessibleName(tr("{name}: {status}").format(name=label, status=state.word))
        self.word.setAccessibleDescription(where)
        self.remove_button.setAccessibleName((tr("Remove {name}") if self._phone else tr("Forget {name}")).format(name=label))
        self.really.setAccessibleName(tr("Confirm removal of {name}").format(name=label))
        self.keep.setAccessibleName(tr("Keep {name}").format(name=label))
        for switch in (self.in_use, self.send, self.allow):
            switch.setAccessibleName(tr("{name}: {control}").format(
                name=label, control=switch.property("setting_caption") or switch.text()))
        self._refresh_in_use_help(self.in_use.isChecked())
        self.send.setToolTip(tr("Input moves only when this PC enables this switch and {name} enables It drives this PC.").format(name=label))
        self.allow.setToolTip(tr("Input moves only when {name} enables This PC drives it and this PC enables this switch.").format(name=label))
        if not self._phone:
            self._refresh_facts()
            self._reflow_computer()

    def _refresh_in_use_help(self, enabled):
        if self._phone:
            template = tr("On: {name} can connect to this computer." if enabled else
                          "Off on this PC: {name} cannot connect or drive it. Turn it back on here to reconnect.")
            text = template.format(name=self.name.text())
        else:
            text = tr("The paired computer can connect." if enabled else
                      "The paired computer is disconnected. Its pairing, input directions, crossings and shortcut are kept.")
        self.in_use.setToolTip(text)
        if hasattr(self, "_in_use_note"):
            self._in_use_note.setText(text)
            self._in_use_note.show()

    def set_response_metrics(self, response, peer_response, jitter):
        text = response_metrics_text(response, peer_response, jitter)
        if self.response_metrics.text() != text:
            self.response_metrics.setText(text)
        self.response_metrics.setVisible(not self._phone and not self.confirm.isVisibleTo(self) and bool(text))
        self._refresh_facts()

    def set_disk_usage(self, text):
        if self.disk.text() != text:
            self.disk.setText(text)
        self.disk.setVisible(not self._phone and not self.confirm.isVisibleTo(self) and bool(text))
        self._refresh_facts()

    def _refresh_facts(self):
        if self._computer_layout:
            port = tr('port {port}').format(port=self._entry.get('port'))
            where = self.where.text()
            if (self._entry.get('port') and port not in where
                    and not getattr(self, '_hide_addresses', False)):
                where = ' · '.join(filter(None, (where, port)))
            if self._entry.get('hw') and not self._hide_addresses:
                where += ' · ' + tr("MAC address: {address}").format(address=self._entry['hw'])
            self.facts.setText(where)
            self.where.hide()


class MachinesModule(widgets.Module):
    """The paired machines, one row each, and the button that opens the pairing sheet."""

    def __init__(self, on_send: Callable, on_allow: Callable, on_in_use: Callable, on_left_out: Callable,
                 on_remove: Callable, on_pair: Callable, on_desktop_context: Optional[Callable] = None,
                 on_rename: Optional[Callable] = None, on_cycle: Optional[Callable] = None,
                 on_repair: Optional[Callable] = None, on_pair_phone: Optional[Callable] = None,
                 on_pair_nearby: Optional[Callable] = None, group_runtime=None,
                 peer_kind: str = "all", on_pin: Optional[Callable] = None,
                 on_send_input: Optional[Callable] = None, on_desk_power: Optional[Callable] = None,
                 on_screen_view: Optional[Callable] = None, screen_view_info: Optional[Callable] = None,
                 on_connect: Optional[Callable] = None, on_secure_input: Optional[Callable] = None) -> None:
        super().__init__(tr("Paired phones" if peer_kind == "phone" else "Computers"))
        if peer_kind in {"all", "computer"}:
            self.body.removeWidget(self.eyebrow)
            self.eyebrow.hide()
            self.eyebrow.deleteLater()
        self._peer_kind = peer_kind
        self._callbacks = (on_send, on_allow, on_in_use, on_left_out, on_remove,
                           on_desktop_context,
                           on_rename or (lambda *_: None), on_cycle,
                           on_repair or (lambda *_: None), on_pin, on_send_input, on_desk_power,
                           on_screen_view, screen_view_info, on_connect, on_secure_input)
        self.rows: dict = {}
        self.rows_layout = QVBoxLayout()
        # Computer cards stand apart from the pair buttons and from each other, as on the Mac.
        computers = peer_kind != "phone"
        self.rows_layout.setContentsMargins(0, 12 if computers else 0, 0, 0)
        self.rows_layout.setSpacing(20 if computers else 0)
        self.pair_button = _button(tr("Pair a computer"), "primary")
        self.pair_button.clicked.connect(on_pair)
        self.pair_phone_button = _button(tr("Pair a phone"))
        self.pair_phone_button.hide()
        self.pair_phone_button.clicked.connect(on_pair_phone or (lambda: None))
        self.pair_nearby_button = _button(tr("Pair nearby"))
        self.pair_nearby_button.clicked.connect(on_pair_nearby or (lambda: None))
        pair_actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.pair_actions = pair_actions
        pair_actions.setContentsMargins(0, 0, 0, 0)
        pair_actions.setSpacing(8)
        pair_actions.addWidget(self.pair_button)
        pair_actions.addWidget(self.pair_nearby_button)
        pair_actions.addStretch(1)
        self.body.addLayout(pair_actions)
        self.local_disk = widgets.label(disk_usage.describe(disk_usage.local_usage()), 'note', wrap=True)
        self.body.addWidget(self.local_disk)
        self.local_disk.setVisible(peer_kind != 'phone')
        self.pairing_divider = QFrame()
        self.pairing_divider.setFrameShape(QFrame.Shape.HLine)
        self.pairing_divider.setFrameShadow(QFrame.Shadow.Plain)
        self.pairing_divider.setProperty('vernier', 'rule')
        self.body.addWidget(self.pairing_divider)
        self.body.addLayout(self.rows_layout)
        self.empty = widgets.label(tr(EMPTY), "note", wrap=True)
        self.body.addWidget(self.empty)
        self.context_preview = _plain()
        preview = QVBoxLayout(self.context_preview)
        preview.setContentsMargins(0, 8, 0, 0)
        preview.addWidget(widgets.label(tr("Pair a phone to enable this.") if on_desktop_context is not None
                                        else tr("Desktop context is unavailable on this platform."), 'note', wrap=True))
        for _field, title, explanation in CONTEXT_CHOICES:
            switch = widgets.Switch(tr(title))
            switch.setEnabled(False)
            switch.setAccessibleDescription(tr("Pair a phone to enable this."))
            switch.setToolTip(tr(explanation))
            preview.addWidget(switch)
            preview.addWidget(widgets.label(tr(explanation), "note", wrap=True))
        self.body.addWidget(self.context_preview)
        self.context_preview.setProperty('ledger_available', feature_flags.PHONE_FEATURES)
        self.context_preview.setVisible(peer_kind == "phone")
        if peer_kind == "phone":
            self.empty.setText(tr("No phone paired yet."))
        from group_controls import GroupControls
        self.groups = GroupControls(group_runtime)
        self.groups.hide()
        self.groups_button = widgets.ActionButton(tr("Manage groups"))
        self.groups_button.setMinimumHeight(widgets.MIN_TARGET)
        self.groups_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.groups_button.clicked.connect(self._toggle_groups)
        self.groups_action = widgets.with_alpha(self.groups_button, "overview-groups")
        self.body.addWidget(self.groups_action)
        self.body.addWidget(self.groups)
        if peer_kind == "phone":
            self.pair_button.hide()
            self.pair_nearby_button.hide()
            self.groups_action.hide()
            self.groups.hide()

    def _toggle_groups(self):
        destination = getattr(self, "on_manage_groups", None)
        if destination is not None:
            destination()
            self.groups.refresh(force=True)
            return
        opened = self.groups.isHidden()
        self.groups.setVisible(opened)
        self.groups_button.setText(tr("Hide groups") if opened else tr("Manage groups"))
        self.groups.refresh(force=True)

    @theme.qt_override
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reflow_pair_actions(event.size().width())

    def adapt_to_width(self, width: Optional[int] = None) -> None:
        self._reflow_pair_actions(width)

    def _reflow_pair_actions(self, width: Optional[int] = None) -> None:
        measured = self.width() if width is None else width
        if measured <= 100 and not self.isVisible():
            self.pair_actions.setDirection(QBoxLayout.Direction.LeftToRight)
            return
        buttons = [button for button in (self.pair_button, self.pair_nearby_button) if not button.isHidden()]
        required = sum(button.sizeHint().width() for button in buttons)
        required += self.pair_actions.spacing() * max(0, len(buttons) - 1)
        margins = self.body.contentsMargins()
        available = measured - margins.left() - margins.right()
        direction = QBoxLayout.Direction.LeftToRight if available >= required else QBoxLayout.Direction.TopToBottom
        self.pair_actions.setDirection(direction)

    def set_peers(self, items: list, same_on: bool = False, cycle_mode: str = "last", *, hide_addresses=False) -> None:
        """`items`: (entry, label, state, where) for each paired machine, in the order to show them."""
        self.groups.hide_addresses = hide_addresses
        self.groups.refresh()
        if self._peer_kind == "phone":
            items = [item for item in items if item[0].get("port") == 0
                     and item[0].get("platform") in ("ios", "android")]
        elif self._peer_kind == "computer":
            items = [item for item in items if item[0].get("port") != 0]
        tokens = [entry["token"] for entry, *_ in items]
        for token in [held for held in self.rows if held not in tokens]:
            row = self.rows.pop(token)
            self.rows_layout.removeWidget(row)
            row.hide()
            row.setParent(None)
            row.deleteLater()
        for index, (entry, label, state, where) in enumerate(items):
            row = self.rows.get(entry["token"])
            if row is None:
                row = self.rows[entry["token"]] = PeerRow(entry["token"], *self._callbacks)
                self.rows_layout.insertWidget(index, row)
            elif self.rows_layout.indexOf(row) != index:
                self.rows_layout.removeWidget(row)
                self.rows_layout.insertWidget(index, row)
            row.refresh(entry, label, state, where, same_on, cycle_mode=cycle_mode,
                        hide_addresses=hide_addresses)
            settings_owner = getattr(self, 'settings_owner', None)
            if settings_owner is not None and not getattr(row, '_task_links', None):
                from page_homes import link
                row._task_links = [
                    link(settings_owner, N_('Arrange in Crossing'), 'crossing', 'map', peer=entry.get('id')),
                ]
                from crossing_ledger import _Flow
                cues = _plain()
                flow = _Flow(cues, gap=12)
                for cue in row._task_links:
                    flow.addWidget(cue)
                row.facts.parentWidget().layout().addWidget(cues)
            row.divider.setVisible(index > 0)
        self._align_status_pills(tokens)
        self.empty.setVisible(not items)
        self.pairing_divider.setVisible(self._peer_kind != "phone" and bool(items))
        self.context_preview.setVisible(self._peer_kind == "phone" and not items)
        # The linked Settings clock calls this every second; each tab-order pass walks the whole
        # window's focus chain, which dominated idle CPU with Settings open. Redo it only when the module's
        # rows or focusable controls change.
        tab_key = (tuple(tokens), tuple(getattr(self.rows[token], "_refresh_seen", None) for token in tokens),
                   tuple(child for child in self.findChildren(QWidget)
                         if child.focusPolicy() & Qt.FocusPolicy.TabFocus))
        if tab_key != getattr(self, "_tab_order_key", None):
            self._tab_order_key = tab_key
            widgets.order_tab_groups([self])

    def refresh_fonts(self):
        self._align_status_pills(self.rows)

    def _align_status_pills(self, tokens):
        rows = [self.rows[token] for token in tokens if hasattr(self.rows[token], "word_pill")]
        for row in rows:
            row.word_pill.set_floor(0)
        # A fixed width was measured in the font of the moment: a later font or zoom change left
        # the word wider than its pill and cut the last letter. A floor never undercuts the word.
        width = max((row.word_pill.sizeHint().width() for row in rows), default=0)
        for row in rows:
            row.word_pill.set_floor(width)

    def set_pairing_open(self, opened: bool) -> None:
        self.pair_button.setVisible(not opened)
        self.pair_nearby_button.setVisible(not opened)


class QrView(QWidget):
    """The pairing QR: dark modules on a light ground whatever the theme, since a phone reads
    contrast, not colour."""

    def __init__(self) -> None:
        super().__init__()
        self._rows: list = []
        self._limit = 0
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(tr("QR code for the pairing code"))

    def scale(self) -> int:
        """Whole pixels per module, so modules stay square and the quiet zone keeps its width."""
        if not self._limit or not self._rows:
            return QR_SCALE
        return max(QR_MIN_SCALE, min(QR_SCALE, self._limit // len(self._rows)))

    def _resize(self) -> None:
        side = len(self._rows) * self.scale()
        if self.size() != QSize(side, side):
            self.setFixedSize(side, side)
            self.updateGeometry()
            self.update()

    def set_rows(self, rows: list) -> None:
        if rows != self._rows:
            self._rows = rows
            self._resize()

    def set_limit(self, side: int) -> None:
        """The most height the code may take, 0 for none; it never drops below QR_MIN_SCALE."""
        if side != self._limit:
            self._limit = side
            self._resize()

    @theme.qt_override
    def sizeHint(self) -> QSize:
        side = len(self._rows) * self.scale()
        return QSize(side, side)

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#ffffff"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#000000"))
        scale = self.scale()
        for y, row in enumerate(self._rows):
            for x, dark in enumerate(row):
                if dark:
                    painter.drawRect(QRectF(x * scale, y * scale, scale, scale))


class PairingSheet(widgets.Module):
    """Both halves of pairing: showing a code on this PC, and entering one from another machine."""

    layout_changed = Signal(object)
    # The step or a status changed: the page brings the step's Back and action into view.
    settled = Signal()

    def __init__(self, on_show: Callable, on_cancel: Callable, on_pair: Callable, on_pick: Callable,
                 on_choose_nearby: Optional[Callable] = None,
                 on_confirm_nearby: Optional[Callable] = None,
                 on_cancel_nearby: Optional[Callable] = None,
                 on_start_nearby: Optional[Callable] = None,
                 shown: Callable[[str], str] = lambda text: text,
                 hide_addresses: Callable[[], bool] = lambda: False,
                 network_help_text: Optional[Callable] = None,
                 on_close: Optional[Callable] = None) -> None:
        super().__init__(tr("Pair a computer"))
        self._on_pair = on_pair
        self._on_pick = on_pick
        self._on_cancel = on_cancel
        self._shown = shown
        self._hide_addresses = hide_addresses
        self._network_help_text = network_help_text or (lambda: peerlist.network_pairing_help(pairing.PAIRING_PORT, 24820))
        self._on_close = on_close or (lambda: None)
        self._host_text = ""
        self._pair_text = ""
        self._machines: list = []
        self._listed: tuple = ()
        self._working = False
        self._code_active = False
        self._nearby_state = "inactive"
        self._nearby_rows: tuple = ()
        self._on_choose_nearby = on_choose_nearby or (lambda *_: None)
        self._on_confirm_nearby = on_confirm_nearby or (lambda *_: None)
        self._on_cancel_nearby = on_cancel_nearby or (lambda: None)
        self._on_start_nearby = on_start_nearby
        self.step = "choose"
        self.body.removeWidget(self.eyebrow)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self.eyebrow, 1)
        self.back_button = _button(tr("Cancel"), "small")
        self.back_button.setAccessibleName(tr("Close pairing"))
        self.back_button.clicked.connect(self._back_or_close)
        header.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(header)
        self.choose_box = _plain()
        choose = QVBoxLayout(self.choose_box)
        choose.setContentsMargins(0, 0, 0, 0)
        choose.setSpacing(8)
        self.choose_note = widgets.label(tr("Choose how to pair."), "note", wrap=True)
        choose.addWidget(self.choose_note)
        self.nearby_method_button = _button(tr("Pair nearby"))
        self.nearby_method_button.clicked.connect(self._choose_nearby_method)
        self.code_method_button = _button(tr("Pairing code"))
        self.code_method_button.clicked.connect(lambda: self.select_step("code"))
        self.address_method_button = _button(tr("Enter an address"))
        self.address_method_button.setToolTip(
            tr("Use a reachable IP address or hostname and a pairing code from the other computer."))
        self.address_method_button.clicked.connect(lambda: self.select_step("address"))
        self.method_buttons = {
            "nearby": self.nearby_method_button,
            "code": self.code_method_button,
            "address": self.address_method_button,
        }
        self.method_button_row = _EqualButtonRow(
            (self.nearby_method_button, self.code_method_button, self.address_method_button),
            spacing=8,
        )
        choose.addWidget(self.method_button_row)
        self.body.addWidget(self.choose_box)
        self.code_host_box = _plain()
        host = QVBoxLayout(self.code_host_box)
        host.setContentsMargins(0, 0, 0, 0)
        host.setSpacing(self.body.spacing())
        self.body.addWidget(self.code_host_box)
        host.addWidget(widgets.label(tr("Show a code on this PC"), "tile-name", wrap=True))
        self.host_instructions = widgets.label(tr(peerlist.PAIRING_HOST_INSTRUCTIONS), "note", wrap=True)
        host.addWidget(self.host_instructions)
        self.show_button = _button(tr("Show a code"), "primary")
        self.show_button.clicked.connect(on_show)
        self.cancel_button = _button(tr("Cancel"), "small")
        self.cancel_button.setMinimumHeight(widgets.MIN_TARGET)
        self.cancel_button.clicked.connect(on_cancel)
        self.cancel_button.setVisible(False)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.show_button)
        buttons.addStretch(1)
        host.addLayout(buttons)
        self.host_note = widgets.label("", "note", wrap=True)
        self.host_note.setVisible(False)
        host.addWidget(self.host_note)
        self.code_box = _plain()
        box = QVBoxLayout(self.code_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(18)
        self.code_label = PairCodeLabel()
        self.code_label.setFont(theme.mono_font(theme.PAIRING_CODE))
        self.code_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.code_label.setFixedWidth(self.code_label.sizeHint().width())
        self.code_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByKeyboard
                                                | Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code_label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        row.addWidget(self.code_label, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        self.count_label = widgets.label("", "count")
        self.count_label.setFont(theme.font(theme.TYPE["body"]))
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.count_label.setAccessibleName(tr("Time left"))
        box.addLayout(row)
        count_row = QHBoxLayout()
        count_row.addWidget(self.count_label, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(count_row)
        self.drain = widgets.Drain()
        box.addWidget(self.drain)
        self.address_note = widgets.label("", "note", wrap=True)
        self.address_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.address_note)
        self.qr = QrView()
        self.qr.setVisible(False)
        box.addWidget(self.qr, 0, Qt.AlignmentFlag.AlignHCenter)
        self.qr_caption = widgets.label("", "note-quiet", wrap=True)
        self.qr_caption.setMinimumWidth(0)
        box.addWidget(self.qr_caption, 0, Qt.AlignmentFlag.AlignHCenter)
        self.code_box.setVisible(False)
        host.addWidget(self.code_box)

        self.nearby_box = _plain()
        self.nearby_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        nearby = QVBoxLayout(self.nearby_box)
        nearby.setContentsMargins(0, 4, 0, 0)
        nearby.setSpacing(6)
        self.nearby_note = widgets.label("", "note", wrap=True)
        self.nearby_note.setMinimumWidth(0)
        nearby_note_policy = self.nearby_note.sizePolicy()
        nearby_note_policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        nearby_note_policy.setHeightForWidth(True)
        self.nearby_note.setSizePolicy(nearby_note_policy)
        self.nearby_note.setAccessibleName(tr("Nearby pairing status"))
        nearby.addWidget(self.nearby_note)
        self.nearby_back_button = _button(tr("Back"), "small")
        self.nearby_back_button.clicked.connect(self._cancel_nearby_clicked)
        self.nearby_back_button.setVisible(False)
        nearby.addWidget(self.nearby_back_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.nearby_count = widgets.label("", "count")
        self.nearby_count.setFont(theme.font(theme.TYPE["body"]))
        self.nearby_count.setAccessibleName(tr("Nearby pairing time left"))
        self.nearby_count_row = _plain()
        nearby_count_row = QHBoxLayout(self.nearby_count_row)
        nearby_count_row.setContentsMargins(0, 0, 0, 0)
        self.nearby_count.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        nearby_count_row.addWidget(self.nearby_count, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        nearby.addWidget(self.nearby_count_row)
        self.nearby_choices = QWidget()
        self.nearby_choices.setProperty("vernier", "plain")
        self.nearby_choices_layout = QVBoxLayout(self.nearby_choices)
        self.nearby_choices_layout.setContentsMargins(0, 0, 0, 0)
        self.nearby_choices_layout.setSpacing(6)
        self.nearby_group = QButtonGroup(self.nearby_choices)
        self.nearby_group.setExclusive(True)
        nearby.addWidget(self.nearby_choices)
        self.nearby_peer = widgets.label("", "note-quiet", wrap=True)
        self.nearby_peer.setMinimumWidth(0)
        nearby_peer_policy = self.nearby_peer.sizePolicy()
        nearby_peer_policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        nearby_peer_policy.setHeightForWidth(True)
        self.nearby_peer.setSizePolicy(nearby_peer_policy)
        nearby.addWidget(self.nearby_peer)
        self.nearby_digits = PairCodeLabel(digits=SAS_DIGITS)
        self.nearby_digits.setProperty("vernier", "code")
        self.nearby_digits.setFont(theme.mono_font(theme.PAIRING_CODE))
        self.nearby_digits.setFixedSize(self.nearby_digits.sizeHint())
        self.nearby_digits.setVisible(False)
        nearby.addWidget(self.nearby_digits, 0, Qt.AlignmentFlag.AlignLeft)
        self.nearby_actions = _plain()
        nearby_buttons = QVBoxLayout(self.nearby_actions)
        nearby_buttons.setContentsMargins(0, max(0, round(theme.tokens.PAGE_SECTION_GAP) - nearby.spacing()), 0, 0)
        self.nearby_confirm = _button(tr("Numbers match"), "primary")
        self.nearby_confirm.setDefault(False)
        self.nearby_confirm.setAutoDefault(False)
        self.nearby_confirm.clicked.connect(self._confirm_nearby)
        self.nearby_cancel = _button(tr("Cancel"))
        self.nearby_cancel.setDefault(False)
        self.nearby_cancel.setAutoDefault(False)
        self.nearby_cancel.clicked.connect(self._cancel_nearby_clicked)
        self.nearby_action_row = widgets.SideBySide(self.nearby_confirm, self.nearby_cancel, gap=8)
        nearby_buttons.addWidget(self.nearby_action_row)
        self._sync_nearby_action_sizes()
        nearby.addWidget(self.nearby_actions)
        self.nearby_actions.setVisible(False)
        self.nearby_box.setVisible(False)
        self.body.addWidget(self.nearby_box)

        self.code_entry_box = _plain()
        entry = QVBoxLayout(self.code_entry_box)
        entry.setContentsMargins(0, 0, 0, 0)
        entry.setSpacing(self.body.spacing())
        self.body.addWidget(self.code_entry_box)
        self.entry_rule = widgets.rule(False)
        entry.addWidget(self.entry_rule)
        self.entry_heading = widgets.label(tr("Enter a code from another computer"), "tile-name", wrap=True)
        entry.addWidget(self.entry_heading)
        self.network_box = _plain()
        network = QVBoxLayout(self.network_box)
        network.setContentsMargins(0, 0, 0, 0)
        network.setSpacing(self.body.spacing())
        network.addWidget(widgets.label(tr("On this network"), "note-quiet"))
        self.heard_layout = QVBoxLayout()
        self.heard_layout.setContentsMargins(0, 0, 0, 0)
        self.heard_layout.setSpacing(6)
        network.addLayout(self.heard_layout)
        self.none_heard = widgets.label(tr(peerlist.PAIRING_DISCOVERY_EMPTY), "note", wrap=True)
        network.addWidget(self.none_heard)
        entry.addWidget(self.network_box)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.address_box = _plain()
        address_layout = QVBoxLayout(self.address_box)
        address_layout.setContentsMargins(0, 0, 0, 0)
        address_layout.setSpacing(self.body.spacing())
        self.address_instructions = widgets.label(tr(peerlist.PAIRING_ADDRESS_INSTRUCTIONS), "note-quiet", wrap=True)
        address_layout.addWidget(self.address_instructions)
        self.address = QLineEdit()
        self.address.setAccessibleName(tr("Address of the other computer"))
        self.address.setPlaceholderText(tr("Other computer’s address"))
        self.address.textEdited.connect(self._typed_address)
        self.address.setObjectName("pairing_address")
        self.address_label = widgets.label(tr("Other computer’s address"), "note-quiet")
        self.address_label.setBuddy(self.address)
        address_layout.addWidget(self.address_label)
        address_layout.addWidget(self.address)
        self.network_help_button = widgets.ActionButton(tr("Network setup help"))
        self.network_help_button.setProperty("vernier", "small")
        self.network_help_button.clicked.connect(self._toggle_network_help)
        self.network_help_link = widgets.with_alpha(self.network_help_button, "overview-network-pairing")
        self.network_help_hint = widgets.label(tr("Use this if the other computer is missing or cannot connect."), "note", wrap=True)
        self.network_help = widgets.label("", "note", wrap=True)
        self.network_help.setVisible(False)
        address_layout.addWidget(self.network_help_link)
        address_layout.addWidget(self.network_help_hint)
        address_layout.addWidget(self.network_help)
        entry.addWidget(self.address_box)
        entry.addWidget(widgets.label(tr("Code shown on the other computer"), "note-quiet"))
        self.code = PairCodeEdit()
        self.code.setAccessibleName(tr("Code"))
        self.code.setValidator(QRegularExpressionValidator(QRegularExpression(r"[0-9 \s–—\-]{0,32}"), self.code))
        self.code.setFont(theme.mono_font(20))
        theme.keep_width_floor(self.code, lambda: self.code.sizeHint().width(), fixed=True)
        self.code.textEdited.connect(self._typed_code)
        self.code.returnPressed.connect(self._pair)
        entry.addWidget(self.code)
        self.pair_button = _button(tr("Pair"), "primary")
        self.pair_button.clicked.connect(self._pair)
        entry.addWidget(self.pair_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.pair_prompt = widgets.label("", "note", wrap=True)
        self.pair_prompt.setVisible(False)
        entry.addWidget(self.pair_prompt)
        self.pair_note = widgets.label("", "note", wrap=True)
        self.pair_note.setVisible(False)
        entry.addWidget(self.pair_note)
        self._refresh_pair_button()
        self.refresh_privacy()
        self._apply_step()

    def _choose_nearby_method(self) -> None:
        self.select_step("nearby")
        if self._on_start_nearby is not None:
            self._on_start_nearby()

    def _cancel_nearby_clicked(self) -> None:
        self.step = "choose"
        self._on_cancel_nearby()
        self._apply_step()

    def select_step(self, step: str) -> None:
        self.step = step
        if step == "code":
            self.address.clear()
        elif step == "address":
            checked = self.group.checkedButton()
            if checked is not None:
                self.group.setExclusive(False)
                checked.setChecked(False)
                self.group.setExclusive(True)
                self._on_pick(None)
        self._apply_step()
        self._refresh_pair_button()
        self.updateGeometry()
        self.layout_changed.emit(None)
        self.settled.emit()

    def back_to_methods(self) -> None:
        if self._nearby_state != "inactive":
            self._on_cancel_nearby()
        if self.code_showing:
            self._on_cancel()
            self.hide_code()
        self.address.clear()
        self.clear_code()
        checked = self.group.checkedButton()
        if checked is not None:
            self.group.setExclusive(False)
            checked.setChecked(False)
            self.group.setExclusive(True)
            self._on_pick(None)
        self.say_pair("", "note")
        self.say_host("", "note")
        self.select_step("choose")

    def _back_or_close(self) -> None:
        if self.step == "choose":
            self._on_close()
        else:
            self.back_to_methods()

    def _apply_step(self) -> None:
        step = getattr(self, "step", "choose")
        active = self._nearby_state in {"searching", "choosing", "exchanging", "confirm", "waiting"}
        choosing = step == "choose"
        self.choose_box.setVisible(choosing)
        self.back_button.setVisible(True)
        self.back_button.setText(tr("Cancel") if choosing else tr("Back"))
        self.back_button.setAccessibleName(tr("Close pairing") if choosing else tr("Back to pairing methods"))
        self.nearby_back_button.setVisible(False)
        self.code_host_box.setVisible(step == "code" and not active)
        self.entry_rule.setVisible(step == "code" and not active)
        self.code_entry_box.setVisible(step in {"code", "address"} and not active)
        self.entry_heading.setVisible(step == "code")
        self.network_box.setVisible(step == "code")
        self.address_box.setVisible(step == "address")
        self.nearby_box.setVisible(step == "nearby" and (self._nearby_state != "inactive" or bool(self.nearby_note.text())))

    def step_span(self, fits) -> tuple:
        """The first and last widgets the current step must keep in view: Back down to its action.
        `fits(top, bottom)` says whether a pair of widgets fit the viewport together."""
        top = self.back_button
        if self.step == "choose":
            return top, self.nearby_method_button
        if self.step == "nearby":
            if self.nearby_actions.isVisibleTo(self):
                return top, self.nearby_actions
            return top, self.nearby_note
        action = next((note for note in (self.pair_note, self.pair_prompt, self.pair_button)
                       if not note.isHidden()), self.pair_button)
        if self.step == "code" and self.code_showing and not fits(top, action):
            return top, next((part for part in (self.qr_caption, self.qr) if not part.isHidden()), self.drain)
        return top, action

    def fit_qr(self, view_height: int) -> None:
        """Scales the QR so the code, its caption and Back fit one view when the sheet's own layout allows."""
        if self.qr.isHidden():
            return
        self.qr.set_limit(0)
        self.layout().activate()
        above = self.qr.mapTo(self, QPoint()).y() - self.back_button.mapTo(self, QPoint()).y()
        caption = 0
        if not self.qr_caption.isHidden():
            caption = self.qr_caption.heightForWidth(max(self.qr_caption.width(), self.qr.width())) + self.body.spacing()
        self.qr.set_limit(view_height - above - caption - 2 * QR_VIEW_MARGIN)

    def _toggle_network_help(self) -> None:
        self.step = "address"
        self._apply_step()
        self.network_help.setText(self._network_help_text())
        self.network_help.setVisible(self.network_help.isHidden())
        self.network_help_button.setAccessibleDescription(tr("Network setup help is open") if not self.network_help.isHidden() else tr("Network setup help is closed"))
        self.settled.emit()

    def _sync_nearby_action_sizes(self) -> None:
        buttons = (self.nearby_confirm, self.nearby_cancel)
        for button in buttons:
            button.ensurePolished()
        width = max(button.sizeHint().width() for button in buttons)
        height = max(widgets.MIN_TARGET, *(button.sizeHint().height() for button in buttons))
        for button in buttons:
            button.setFixedSize(width, height)
        self.nearby_action_row._fit_direction()
        self.nearby_action_row.updateGeometry()

    @theme.qt_override
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            if hasattr(self, "nearby_digits"):
                self.nearby_digits.setFixedSize(self.nearby_digits.sizeHint())
            if hasattr(self, "nearby_confirm") and hasattr(self, "nearby_cancel"):
                self._sync_nearby_action_sizes()

    def _confirm_nearby(self) -> None:
        if self._nearby_state == "confirm" and self.nearby_digits.text():
            sas = self.nearby_digits.text().replace(" ", "")
            self._on_confirm_nearby(sas, self._nearby_attempt)

    def set_nearby(self, status: dict, shown: Callable[[str], str] = lambda text: text) -> None:
        """Render the nearby exchange without exposing addresses or turning Enter into approval."""
        status = status or {}
        state = status.get("state", "inactive")
        had_choices = self._nearby_state == "choosing" and bool(self.nearby_group.buttons())
        state_changed = state != self._nearby_state
        self._nearby_state = state
        if state != "inactive":
            self.step = "nearby"
        active = state in {"searching", "choosing", "exchanging", "confirm", "waiting"}
        if active and not self.code_entry_box.isHidden():
            self.clear_code()
            self.code.clearFocus()
        self._refresh_pair_button()
        self._nearby_attempt = status.get("attempt")
        self._apply_step()
        if state == "inactive":
            self.nearby_note.setText(self.host_note.text() if self._host_text else "")
            self._apply_step()
            return
        hide = self._hide_addresses()

        text = peerlist.nearby_pairing_message(state)
        if state == "searching" and status.get("outdated"):
            name = tr("Another computer") if hide else shown(", ".join(status["outdated"]))
            text = tr("{name} needs Beamer 1.6 to pair nearby.").format(name=name)
        note_changed = self.nearby_note.text() != text
        self.nearby_note.setText(text)
        self.nearby_box.setVisible(True)
        widgets.set_role(self.nearby_note, "note-fault" if state in {"refused", "expired", "not_saved"} else "note")
        seconds_left = max(0, int(status.get("seconds_left", 0)))
        self.nearby_count.setText(tr("Expires in {n} s").format(n=seconds_left))
        self.nearby_count.setVisible(state in {"searching", "choosing", "exchanging", "confirm", "waiting"})
        self.nearby_count_row.setVisible(state in {"searching", "choosing", "exchanging", "confirm", "waiting"})
        self.nearby_actions.setVisible(state == "confirm")

        peers = status.get("peers") or []
        peer = status.get("peer")
        labels = []
        nearby_order = sorted((pairing.discovery_endpoint(candidate) for candidate in peers), key=repr)
        for candidate in peers:
            index = nearby_order.index(pairing.discovery_endpoint(candidate)) + 1
            name, address = display_identity.present(
                candidate.get("name") or tr("Another computer"), candidate.get("address") or "",
                hide=hide, neutral=tr("Nearby device {number}").format(number=index))
            name = name.replace("-", "\u2011")
            detail = " · ".join(filter(None, (name, peers_view.platform_name(candidate), address)))
            labels.append(detail if hide else shown(detail))
        signature = (
            state,
            tuple((item.get("id"), item.get("identity"), item.get("nearby"), item.get("name"),
                   item.get("platform"), item.get("address"), detail)
                  for item, detail in zip(peers, labels)),
            tuple(sorted((key, str(value)) for key, value in peer.items())) if isinstance(peer, dict) else None,
        )
        rows_changed = signature != self._nearby_rows
        if rows_changed:
            self._nearby_rows = signature
            for button in list(self.nearby_group.buttons()):
                self.nearby_group.removeButton(button)
                self.nearby_choices_layout.removeWidget(button)
                button.hide()
                button.setParent(None)
                button.deleteLater()
            for candidate, detail in zip(peers, labels):
                name, *metadata = detail.split(" · ")
                metadata_line = " · ".join(metadata).replace(" · ", "\u00a0·\u00a0")
                display = "\n".join(part for part in (name, metadata_line) if part)
                button = widgets.ActionButton(display)
                button.setProperty("vernier", "choice")
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setAccessibleName(detail)
                button.setMinimumHeight(widgets.MIN_TARGET)
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                button.setMaximumWidth(16777215)
                button.setCheckable(True)
                button.setProperty("nearby_peer", candidate)
                button.clicked.connect(lambda _checked=False, selected=candidate: self._on_choose_nearby(selected))
                self.nearby_group.addButton(button)
                self.nearby_choices_layout.addWidget(button)
                # addWidget defers showing replacements; the layout-change consumer needs their styled heights now.
                button.show()
        self.nearby_choices.setVisible(state == "choosing")
        selected_endpoint = pairing.discovery_endpoint(peer) if peer else None
        selected_index = nearby_order.index(selected_endpoint) + 1 if selected_endpoint in nearby_order else 1
        selected_name = display_identity.present(
            (peer.get("name") or tr("Another computer")) if peer else "",
            (peer.get("address") or "") if peer else "", hide=hide,
            neutral=tr("Nearby device {number}").format(number=selected_index))[0] if peer else ""
        selected_platform = peers_view.platform_name(peer) if peer else ""
        selected = tr("Selected: {name}\u00a0·\u00a0{platform}").format(name=selected_name, platform=selected_platform) if selected_name else ""
        self.nearby_peer.setText(selected if hide else shown(selected))
        self.nearby_peer.setVisible(bool(self.nearby_peer.text()))
        sas = status.get("sas") if state in {"confirm", "waiting"} else None
        grouped = f"{sas[:3]} {sas[3:]}" if isinstance(sas, str) and len(sas) == SAS_DIGITS and sas.isascii() and sas.isdigit() else ""
        self.nearby_digits.setText(grouped)
        self.nearby_digits.setAccessibleName(tr("Pairing digits {digits}").format(digits=" ".join(sas)) if grouped else tr("Pairing digits"))
        self.nearby_digits.setVisible(bool(grouped))
        self.nearby_confirm.setVisible(state == "confirm")
        self.nearby_confirm.setEnabled(state == "confirm" and bool(grouped) and bool(self._nearby_attempt))
        self.nearby_cancel.setText(tr("Numbers differ") if state == "confirm" else tr("Cancel"))
        self.nearby_cancel.setVisible(state == "confirm")
        self._sync_nearby_action_sizes()
        if rows_changed or note_changed:
            self.nearby_choices.updateGeometry()
            self.nearby_note.updateGeometry()
            self.nearby_box.updateGeometry()
            self.updateGeometry()
            reveal = state == "choosing" and peers and not had_choices
            self.layout_changed.emit(self._nearby_reveal_target if reveal else None)
        if state_changed and not (rows_changed and state == "choosing" and peers and not had_choices):
            self.settled.emit()

    def _nearby_reveal_target(self):
        import shiboken6
        # A discovery burst can replace every button before the deferred reveal runs.
        if shiboken6.isValid(self) and self._nearby_state == "choosing":
            return next(iter(self.nearby_group.buttons()), None)
        return None

    # The host half.

    def show_code(self, code: str, seconds: int, address: str, qr_rows: Optional[list], qr_note: str) -> None:
        self._code_active = True
        if self.step == "choose":
            self.step = "code"
        self._apply_step()
        shown = f"{code[:3]} {code[3:]}"
        if self.code_label.text() != shown:
            self.code_label.setText(shown)
            self.code_label.setAccessibleName(tr("Pairing code {digits}").format(digits=" ".join(code)))
        self.count_label.setText(tr("Expires in {n} s").format(n=seconds))
        self.drain.set_remaining(seconds)
        if self.address_note.text() != address:
            self.address_note.setText(address)
        self.address_note.setVisible(bool(address))
        if not feature_flags.PHONE_FEATURES or not feature_flags.PAIRING_QR_VISIBLE:
            qr_rows, qr_note = None, ""
        self.qr.setVisible(qr_rows is not None)
        if qr_rows is not None:
            self.qr.set_rows(qr_rows)
            self.qr_caption.setMinimumWidth(self.qr.width())
        else:
            self.qr_caption.setMinimumWidth(0)
        caption = tr("The same code as a QR, for a phone to scan.") if qr_rows is not None else qr_note
        if self.qr_caption.text() != caption:
            self.qr_caption.setText(caption)
        self.qr_caption.setVisible(bool(caption))
        self.cancel_button.setVisible(False)
        self.show_button.setVisible(False)
        was_hidden = self.code_box.isHidden()
        self.code_box.setVisible(True)
        shape = (qr_rows is not None, bool(caption), bool(address))
        if was_hidden or shape != getattr(self, "_code_shape", None):
            self._code_shape = shape
            self.updateGeometry()
            self.layout_changed.emit(self.back_button if qr_rows is not None else None)
            self.settled.emit()

    def hide_code(self) -> None:
        self._code_active = False
        self.show_button.setVisible(True)
        self.drain.set_remaining(0)
        self.code_label.setAccessibleName(tr("Pairing code"))
        self.code_box.setVisible(False)
        self.settled.emit()

    @property
    def code_showing(self) -> bool:
        return self._code_active

    def say_host(self, text: str, tone: str, *, private: Optional[str] = None) -> None:
        self._host_text = text
        self._private_host_text = private
        self.show_button.setEnabled(not text.startswith(tr("Pairing is not available")))
        shown = _keep_hostnames_together(self._pairing_note(text, private))
        changed = self.host_note.text() != shown
        if changed:
            self.host_note.setText(shown)
        self.host_note.setVisible(bool(text))
        widgets.set_role(self.host_note, tone)
        if changed:
            self.settled.emit()
        if text and self.step == "choose":
            self.step = "code"
            self._apply_step()
        elif text and self.step == "nearby" and self._nearby_state == "inactive":
            self.nearby_note.setText(shown)
            widgets.set_role(self.nearby_note, tone)
            self._apply_step()

    def refresh_privacy(self) -> None:
        self.address.setEchoMode(QLineEdit.EchoMode.Password if self._hide_addresses() else QLineEdit.EchoMode.Normal)
        for note, text, private in (
                (self.host_note, self._host_text, getattr(self, "_private_host_text", None)),
                (self.pair_note, self._pair_text, getattr(self, "_private_pair_text", None))):
            shown = _keep_hostnames_together(self._pairing_note(text, private))
            if note.text() != shown:
                note.setText(shown)
        if self.step == "nearby" and self._nearby_state == "inactive" and self._host_text:
            self.nearby_note.setText(self.host_note.text())

    def _pairing_note(self, text: str, private: Optional[str]) -> str:
        return self._shown(private if self._hide_addresses() and private is not None else text)

    # The requester half.

    def set_machines(self, machines: list, shown: Callable[[str], str] = lambda text: text) -> None:
        """What discovery hears: dicts with name, address, platform and pairing, and `pair_id` while a
        code is up. Only a machine showing a code is worth choosing, but one that speaks the old exchange
        is listed too, as Older Beamer, so it is not mistaken for missing. A machine heard on two
        interfaces is two rows of one name, so where names are shared each row says its address, as
        `shown` (the window's Hide addresses) lets it."""
        listed = [item for item in machines if item.get("pair_id") or item.get("pairing") != pairing.PAIRING_V3]
        hide = self._hide_addresses()
        identities = [display_identity.present(
            shown(item["name"]) if not hide else "", shown(item["address"]) if shared and not hide else "",
                hide=hide, neutral=tr("Nearby device {number}").format(number=index))
            for index, (item, shared) in enumerate(zip(listed, peerlist.sharing_a_name(listed)), 1)]
        identities = [(name.replace("-", "\u2011"), where) for name, where in identities]
        key = tuple((pairing.discovery_endpoint(item), name, item.get("platform"), item.get("pairing"), item.get("pair_id"), where)
                    for item, (name, where) in zip(listed, identities))
        if key == self._listed:
            return
        self._listed = key
        chosen = pairing.refreshed_discovery(self.chosen_machine(), listed)
        self._machines = listed
        for button in list(self.group.buttons()):
            self.group.removeButton(button)
            self.heard_layout.removeWidget(button)
            button.hide()
            button.setParent(None)
            button.deleteLater()
        for item, (name, where) in zip(listed, identities):
            version = item.get("pairing") == pairing.PAIRING_V3
            parts = (name, peers_view.platform_name(item), where, tr("Code ready") if version else tr("Update Beamer on this computer"))
            metadata_line = " · ".join(part for part in parts[1:] if part).replace(" · ", "\u00a0·\u00a0")
            text = "\n".join(part for part in (name.replace("-", "\u2011"), metadata_line) if part)
            button = widgets.ActionButton(text)
            button.setProperty("vernier", "choice")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setCheckable(True)
            button.setMinimumHeight(widgets.MIN_TARGET)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            button.setMaximumWidth(16777215)
            # A list of machines reads down its left edge; the theme centres a choice.
            button.setStyleSheet("text-align: left; padding-left: 12px;")
            button.setAccessibleName(" · ".join(part for part in parts if part))
            button.setProperty("address", item["address"])
            button.setProperty("reply_port", pairing.discovery_endpoint(item)[1])
            button.clicked.connect(lambda _checked=False, address=item["address"],
                                   port=pairing.discovery_endpoint(item)[1]: self._pick(address, port))
            self.group.addButton(button)
            self.heard_layout.addWidget(button)
            if chosen is not None and pairing.discovery_endpoint(chosen) == pairing.discovery_endpoint(item):
                button.setChecked(True)
        if chosen is not None and not any(b.isChecked() for b in self.group.buttons()):
            self._on_pick(None)
        self.none_heard.setVisible(not listed)
        self._refresh_pair_button()
        self.updateGeometry()
        self.layout_changed.emit(None)

    def chosen_machine(self) -> Optional[dict]:
        for button in self.group.buttons():
            if button.isChecked():
                return next((item for item in self._machines if pairing.discovery_endpoint(item) ==
                             (button.property("address"), button.property("reply_port"))), None)
        return None

    def _pick(self, address: str, reply_port=None) -> None:
        self.step = "code"
        self._apply_step()
        button = next((candidate for candidate in self.group.buttons()
                       if candidate.property("address") == address
                       and (reply_port is None or candidate.property("reply_port") == reply_port)), None)
        self.group.setExclusive(False)
        for candidate in self.group.buttons():
            candidate.setChecked(False)
        self.group.setExclusive(True)
        if button is not None:
            button.setChecked(True)
        self.address.clear()
        self._on_pick(self.chosen_machine())
        self._refresh_pair_button()

    def _typed_address(self, _text: str) -> None:
        if self.address.text().strip():
            self.step = "address"
            self._apply_step()
        checked = self.group.checkedButton()
        if checked is not None:
            self.group.setExclusive(False)
            checked.setChecked(False)
            self.group.setExclusive(True)
            self._on_pick(None)
        self._refresh_pair_button()

    def _typed_code(self, text: str) -> None:
        digits = "".join(char for char in text if char.isdigit())
        if len(digits) > CODE_DIGITS:
            digits = ""
        if digits != text:
            cursor = self.code.cursorPosition()
            target = min(sum(1 for char in text[:cursor] if char.isdigit()), len(digits))
            self.code.setText(digits)
            self.code.setCursorPosition(target)
        self._refresh_pair_button()

    def _refresh_pair_button(self) -> None:
        chosen = self.chosen_machine()
        address = self.address.text().strip()
        usable = valid_pairing_address(address) if address else (
            chosen is not None and chosen.get("pairing") == pairing.PAIRING_V3)
        active = self._nearby_state in {"searching", "choosing", "exchanging", "confirm", "waiting"}
        valid_code = pairing._code_ok(self.code.text())
        self.pair_button.setEnabled(usable and valid_code and not self._working and not active)
        prompt = (tr("Enter a valid IPv4 address or host name.") if address
                  else tr("Choose a computer above, or choose IP address first."))
        address_phrase = tr("IP address")
        self.pair_prompt.setText(prompt.replace(address_phrase, address_phrase.replace(" ", "\u00a0")))
        self.pair_prompt.setVisible(valid_code and not usable)

    def _pair(self) -> None:
        if self.pair_button.isEnabled():
            self._on_pair(self.chosen_machine(), self.address.text().strip(), self.code.text())

    def say_pair(self, text: str, tone: str, *, private: Optional[str] = None) -> None:
        self._pair_text = text
        self._private_pair_text = private
        shown = self._pairing_note(text, private)
        changed = self.pair_note.text() != shown
        if changed:
            self.pair_note.setText(shown)
        self.pair_note.setVisible(bool(text))
        widgets.set_role(self.pair_note, tone)
        if changed:
            self.settled.emit()

    def busy(self, working: bool) -> None:
        self._working = working
        self.pair_button.setText(tr("Pairing…") if working else tr("Pair"))
        self._refresh_pair_button()

    def clear_code(self) -> None:
        self.code.clear()
        self._refresh_pair_button()
