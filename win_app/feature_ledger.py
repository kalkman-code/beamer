"""Native capability register and detail well for Beamer settings pages."""

from __future__ import annotations

import re
import sys
import time

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QEvent, Qt, QMargins, QRectF, QSignalBlocker, QSize, QTimer
from PySide6.QtGui import QAccessible, QAccessibleActionInterface, QColor, QFontMetrics, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QAccessibleWidget,
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QGridLayout,
    QBoxLayout,
    QLineEdit,
    QLabel,
    QScrollArea,
    QSlider,
    QPlainTextEdit,
    QTextEdit,
    QSplitter,
    QSizePolicy,
    QStyledItemDelegate,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import theme
import tokens
import widgets
import motion
import feature_previews
from core.i18n import tr
from core import i18n
from core.feature_panels import is_repeated_row_label
from core.row_descriptions import (SETTINGS_CHEVRON_GAP, SETTINGS_CHEVRON_WIDTH, SETTINGS_ROW_HEIGHT,
                                   STATE_PILL_SIZE, description_for)


def state_text(state: Callable[[], str], localised: bool = False) -> str:
    """Formatted display values and authored names are not catalogue message IDs."""
    text = state()
    return text if localised else tr(text)


@dataclass
class Capability:
    key: str
    title: str
    controls: QWidget
    state: Callable[[], str]
    scope: str
    outcome: str
    specimen: str
    sample: Callable[[], str]
    specimen_values: Callable[[], dict] = lambda: {}
    toggle: QWidget | None = None
    localised_state: bool = False

    def state_text(self) -> str:
        return state_text(self.state, self.localised_state)

    @property
    def description(self):
        return tr(description_for(self.key, self.outcome))


AVAILABLE = "ledger_available"
ROOMY_ROW_HEIGHT = SETTINGS_ROW_HEIGHT
PILL_SIZE = STATE_PILL_SIZE
NARROW_TEXT_GAP = 3
APP_SETTINGS_KEYS = {"appearance", "window-size", "startup", "tray", "updates", "support", "language"}


def is_available(controls: QWidget) -> bool:
    return controls.property(AVAILABLE) is not False


def set_available(controls: QWidget, available: bool) -> None:
    """Record whether retained controls apply here; the owning ledger decides their visibility.

    Legacy builders and refreshes used setVisible for platform or remote availability. Once a
    ledger retains the controls, showing them while inactive leaves a stray child painted over
    the register, so availability is stored and applied only to the attached capability.
    """
    controls.setProperty(AVAILABLE, bool(available))
    ledger = controls.parentWidget()
    while ledger is not None and not isinstance(ledger, CapabilityLedgerPage):
        ledger = ledger.parentWidget()
    if ledger is None:
        widgets.set_visible(controls, available)
    else:
        ledger.refresh_availability(controls)


def hide_repeated_row_labels(controls: QWidget, capability: Capability) -> None:
    for label in controls.findChildren(QLabel):
        text = label.text()
        repeated = is_repeated_row_label(text, tr(capability.title), capability.description)
        filtered = label.property("row_repeat_hidden")
        if repeated:
            if not filtered:
                label.setProperty("row_repeat_was_hidden", label.isHidden())
            label.setProperty("row_repeat_hidden", True)
            buddy = label.buddy()
            if buddy is not None and not buddy.accessibleName():
                buddy.setAccessibleName(text)
            label.hide()
            continue
        if filtered:
            label.setHidden(bool(label.property("row_repeat_was_hidden")))
            label.setProperty("row_repeat_hidden", None)
            label.setProperty("row_repeat_was_hidden", None)


def row_controls(root: QWidget) -> list[QWidget]:
    """Count user choices, without counting a composite control's implementation children."""
    import shiboken6

    result = []
    kinds = (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QSlider,
             QAbstractItemView, QPlainTextEdit, QTextEdit, widgets._SegmentedView)

    def visit(widget):
        if not shiboken6.isValid(widget):
            return
        if isinstance(widget, QLineEdit) and widget.isReadOnly() and widget.property('vernier') == 'path-note':
            return
        if widget is not root and not widget.isVisibleTo(root):
            return
        if isinstance(widget, kinds) or widget.property("ledger_control_group"):
            result.append(widget)
            return
        for child in widget.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            visit(child)

    visit(root)
    return result


def _slot_retained(inline):
    marker = inline[4]
    if marker is None:
        return True
    import shiboken6
    return (shiboken6.isValid(marker) and shiboken6.isValid(inline[2])
            and inline[2].indexOf(marker) >= 0)


def _short_scope(capability) -> str:
    key = getattr(capability, "key", "")
    scope = str(getattr(capability, "scope", "") or "").casefold()
    if key == "appearance" or "window" in scope:
        return tr("This window")
    if key in {"computers", "groups", "settings-sharing", "animation-styles", "colour-palette",
               "effect-depth", "effect-pace", "live-portal", "beam", "beam-library", "beam-draft"} or any(
                   token in scope for token in ("paired", "sync", "group", "follow", "customised")):
        return tr("Shared desk")
    return tr("This PC")


class _InlineCapabilityRow(QWidget):
    def __init__(self, capability, control):
        super().__init__()
        self._preferred_height = ROOMY_ROW_HEIGHT
        row_balance = capability.controls.property("balanced_setting_rows")
        if row_balance is not None:
            self.setProperty("balanced_setting_rows", row_balance)
        self.setProperty("vernier", "panel")
        self.words = QWidget()
        self.words.setProperty("vernier", "plain")
        words = QVBoxLayout(self.words)
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(3)
        words.setAlignment(Qt.AlignmentFlag.AlignTop)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(12)
        title = widgets.label(tr(capability.title), "body")
        title.setFont(theme.font(tokens.TYPE["body"], 600))
        title_row.addWidget(title, 1)
        self.scope_badge = widgets.Eyebrow(_short_scope(capability))
        self.title_row = title_row
        words.addLayout(title_row)
        self.description = widgets.label(capability.description, "note", wrap=True)
        words.addWidget(self.description)
        self.notes = QWidget()
        notes = QVBoxLayout(self.notes)
        notes.setContentsMargins(0, 0, 0, 0)
        notes.setSpacing(3)
        self.extra_notes = []
        repeated = {tr(capability.title).casefold(), tr(capability.outcome).casefold(), capability.description.casefold(),
                    capability.state_text().casefold(), "beta", ""}
        for source in capability.controls.findChildren(QLabel):
            if (source.isVisibleTo(capability.controls)
                    and source is not control and not control.isAncestorOf(source)
                    and source.property("vernier") not in {"key", "eyebrow", "body", "heading", "readout"}
                    and source.text().strip().casefold() not in repeated):
                copy = widgets.label(source.text(), "note", wrap=True)
                notes.addWidget(copy)
                self.extra_notes.append((source, copy))
        self.control = control
        self.capability = capability
        self.original_minimum_width = control.minimumWidth()
        self.original_maximum_width = control.maximumWidth()
        self.original_tooltip = control.toolTip()
        self.original_segment_cap = control.cap if isinstance(control, widgets._SegmentedView) else None
        self.value = widgets.label("", "note") if isinstance(control, QSlider) and capability.toggle is None else None
        self.control_well = QWidget()
        self.control_well.setProperty("vernier", "plain")
        control_layout = QHBoxLayout(self.control_well)
        control_layout.setContentsMargins(0, 0, 0, 0)
        control_layout.setSpacing(8)
        if self.value is not None:
            self.value.setAlignment(Qt.AlignmentFlag.AlignRight)
            control_layout.addWidget(self.value)
        control_layout.addWidget(widgets.detach_widget(control))
        self.compact_appearance = capability.key == "appearance" and bool(control.property("design_appearance"))
        if self.compact_appearance:
            self.title_row.addWidget(self.control_well, 0, Qt.AlignmentFlag.AlignVCenter)
            control.setFixedSize(control.sizeHint().width(), widgets.MIN_TARGET)
        outer = widgets.CardLayout(self)
        outer.setContentsMargins(12, 8, 36, 8)
        outer.setSpacing(6)
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(8)
        self.box.addWidget(self.words, 1)
        self.box.addWidget(self.scope_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        if not self.compact_appearance:
            self.box.addWidget(self.control_well, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.header = QWidget()
        self.header.setProperty("vernier", "plain")
        self.header.setLayout(self.box)
        outer.addWidget(self.header)
        outer.addWidget(self.notes)
        self.picture = feature_previews.picture(capability.key)
        if self.picture is not None:
            outer.addWidget(self.picture)
        if capability.toggle is None or capability.toggle is control:
            control.setAccessibleName(tr(capability.title))
        self.switch_text = control.text() if isinstance(control, widgets.Switch) else None
        if self.switch_text is not None and (capability.toggle is None or capability.toggle is control):
            control.setText("")
            control.setFixedWidth(44)
        self.setAccessibleName(tr(capability.title))
        self.setAccessibleDescription(capability.description)
        self.refresh_value(capability)

    @theme.qt_override
    def sizeHint(self):
        # QTreeView also reads its index widget's hint when choosing the item height.
        return QSize(0, self._preferred_height)

    def refresh_value(self, capability):
        if isinstance(self.control_well, widgets.SettingValuePill):
            self.control_well.refresh_value()
        before = (self.value.text() if self.value is not None else None,
                  [(copy.text(), copy.isHidden()) for _source, copy in self.extra_notes])
        if self.value is not None:
            self.value.setText(capability.state_text())
        if isinstance(self.control, QComboBox):
            text = self.control.currentText()
            self.control.setToolTip(self.original_tooltip + ("\n" if self.original_tooltip else "") + text)
        repeated = {tr(capability.title).casefold(), tr(capability.outcome).casefold(), capability.description.casefold(),
                    capability.state_text().casefold(), ""}
        for source, copy in self.extra_notes:
            copy.setText(source.text())
            copy.setVisible(source.isVisibleTo(capability.controls) and
                            source.text().strip().casefold() not in repeated)
        self.notes.setVisible(any(not copy.isHidden() for _source, copy in self.extra_notes))
        return before != (self.value.text() if self.value is not None else None,
                          [(copy.text(), copy.isHidden()) for _source, copy in self.extra_notes])

    def row_height(self, width):
        if widgets.balanced_setting_row(self) and not self.compact_appearance:
            self.layout().setAlignment(Qt.AlignmentFlag(0))
            if not isinstance(self.control_well, widgets.SettingValuePill):
                old = self.control_well
                if self.layout().indexOf(self.title_row) >= 0:
                    self.layout().removeItem(self.title_row)
                    self.title_row.setParent(None)
                    self.words.layout().insertLayout(0, self.title_row)
                self.control_well = widgets.SettingValuePill(self.control, self.capability.state_text)
                if self.value is not None:
                    widgets.detach_widget(self.value)
                    self.control_well.layout().insertWidget(0, self.value)
                self.box.replaceWidget(old, self.control_well)
                self.layout().insertWidget(self.layout().indexOf(self.header) + 1, self.control_well.details)
                old.hide()
                old.deleteLater()
            self.control_well.refresh_value()
            self.layout().setSpacing(0)
            control_width = self.control_well.sizeHint().width()
            control_height = self.control_well.sizeHint().height()
            narrow = width < 80 + control_width + 24
            self.box.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
            self.box.setAlignment(self.control_well, Qt.AlignmentFlag.AlignLeft if narrow else Qt.AlignmentFlag.AlignRight)
            self.words.setMinimumWidth(0)
            self.header.setMinimumHeight(ROOMY_ROW_HEIGHT)
            margins = self.layout().contentsMargins()
            inner_width = max(1, width - margins.left() - margins.right())
            self.header.resize(inner_width, self.header.height())
            self.box.activate()
            widgets.fit_height_for_width(self.words)
            room = max(1, inner_width - (0 if narrow else control_width + 24))
            height = self.words.heightForWidth(room) if self.words.hasHeightForWidth() else self.words.sizeHint().height()
            details = self.control_well.details
            extra = (details.heightForWidth(inner_width) if details.hasHeightForWidth()
                     else details.sizeHint().height()) if not details.isHidden() else 0
            header_height = max(self.header.minimumHeight(), self.header.minimumSizeHint().height(),
                                self.header.heightForWidth(inner_width),
                                height + 8 + control_height if narrow else max(height, control_height))
            self._preferred_height = max(ROOMY_ROW_HEIGHT, margins.top() + margins.bottom() + header_height) + extra
            if not self.notes.isHidden():
                self._preferred_height += max(0, self.notes.heightForWidth(inner_width)
                                              if self.notes.hasHeightForWidth() else self.notes.sizeHint().height())
            if self.picture is not None:
                self._preferred_height += self.picture.heightForWidth(inner_width)
            return self._preferred_height
        for label in self.findChildren(QLabel):
            if label.wordWrap():
                label.setMinimumHeight(0)
        option_width = 252 if getattr(self, "capability_key", "") == "appearance" else 240
        if isinstance(self.control, QSlider):
            option_width = 160
        elif isinstance(self.control, widgets.Switch):
            option_width = 44
        if isinstance(self.control, widgets._SegmentedView):
            if getattr(self, "capability_key", "") != "appearance":
                option_width = min(self.original_segment_cap, max(240, width - 240))
            option_width = min(option_width, self.original_segment_cap)
        elif isinstance(self.control, QComboBox):
            option_width = max(160, self.control.sizeHint().width())
            self.control.setMaximumWidth(option_width)
            self.control.setMinimumWidth(min(option_width, self.control.sizeHint().width(), max(1, width - 48)))
        self.scope_badge.setVisible((self.property("always_open") or width >= 640)
                                    and not self.property("module_scope"))
        if not isinstance(self.control, widgets._SegmentedView):
            option_width = min(option_width, self.control.sizeHint().width())
        if isinstance(self.control, QSlider):
            self.control.setMinimumWidth(min(160, max(80, width // 3)))
            self.control.setMaximumWidth(160)
            option_width = self.control.minimumWidth()
        extra_width = (self.value.sizeHint().width() + 8 if self.value is not None else 0)
        extra_width += sum(child.sizeHint().width() + 8 for child in self.control_well.findChildren(
            widgets.Switch, options=Qt.FindChildOption.FindDirectChildrenOnly) if child is not self.control)
        margins = self.layout().contentsMargins()
        content_width = max(1, width - margins.left() - margins.right())
        scope_width = (self.scope_badge.sizeHint().width() + 8
                       if self.scope_badge.isVisibleTo(self) and self.box.indexOf(self.scope_badge) >= 0 else 0)
        narrow = not self.compact_appearance and content_width < option_width + extra_width + scope_width + 220 + 8
        self.box.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        self.box.setAlignment(self.words, Qt.AlignmentFlag.AlignTop if self.property("always_open")
                              else Qt.AlignmentFlag.AlignVCenter)
        text_width = max(1, content_width - (0 if narrow or self.compact_appearance else option_width + extra_width + scope_width + 8))
        words_height = self.words.heightForWidth(text_width) if self.words.hasHeightForWidth() else self.words.sizeHint().height()
        control_width = max(1, content_width - extra_width if narrow else min(option_width, content_width - extra_width))
        if isinstance(self.control, widgets._SegmentedView):
            # Changing the cap twice in one fit leaves Qt's parent layout sized for the first cap.
            self.control.set_cap(min(self.original_segment_cap, control_width))
        if not isinstance(self.control, (widgets._SegmentedView, widgets.ElidingActionButton)):
            self.control.setMaximumWidth(control_width)
        self.control_well.setMaximumWidth(control_width + extra_width)
        adapt = getattr(self.control, "adapt_to_width", None)
        if callable(adapt):
            adapt(control_width)
        control_height = (self.control_well.heightForWidth(control_width) if self.control_well.hasHeightForWidth()
                          else self.control_well.sizeHint().height())
        note_heights = [copy.heightForWidth(content_width) for _source, copy in self.extra_notes
                        if not copy.isHidden()]
        notes_height = sum(note_heights) + max(0, len(note_heights) - 1) * 3 + (6 if note_heights else 0)
        picture_height = 6 + self.picture.heightForWidth(content_width) if self.picture is not None else 0
        header_height = (max(self.title_row.minimumSize().height(), self.title_row.heightForWidth(content_width)) + 6
                         if self.property("always_open") else 0)
        height = max(ROOMY_ROW_HEIGHT, self.minimumSizeHint().height(),
                     margins.top() + margins.bottom() + header_height + notes_height + picture_height + (words_height + 8 + control_height if narrow
                                                          else max(words_height, control_height)))
        if height != self._preferred_height:
            self._preferred_height = height
            self.updateGeometry()
        return height

    @theme.qt_override
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.fillRect(0, self.height() - 1, self.width(), 1, QColor(theme.colour("rule")))


class _FlatCapabilityHeader(QWidget):
    def __init__(self, capability):
        super().__init__()
        self.capability = capability
        self.setProperty("vernier", "panel")
        layout = widgets.CardLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(3)
        self.words = QWidget()
        words = QVBoxLayout(self.words)
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(8)
        title_row = QHBoxLayout()
        title = widgets.label(tr(capability.title), "body")
        title.setFont(theme.font(tokens.TYPE["body"], 600))
        title_row.addWidget(title, 1)
        if not capability.controls.property("module_scope"):
            title_row.addWidget(widgets.Eyebrow(_short_scope(capability)))
        words.addLayout(title_row)
        words.addWidget(widgets.label(capability.description, "note", wrap=True))
        self.line = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.line.addWidget(self.words, 1)
        self.state_pill = QFrame()
        self.state_pill.setProperty("vernier", "well")
        self.state_pill.setFixedSize(*STATE_PILL_SIZE)
        pill = QHBoxLayout(self.state_pill)
        pill.setContentsMargins(10, 4, 10, 4)
        self.state_label = widgets.label(capability.state_text(), "note", wrap=True)
        pill.addWidget(self.state_label)
        self.line.addWidget(self.state_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.state_pill.hide()
        layout.addLayout(self.line)
        self.picture = feature_previews.picture(capability.key)
        if self.picture is not None:
            layout.addWidget(self.picture)

    def row_height(self, width):
        balanced = widgets.balanced_setting_row(self)
        self.state_pill.setVisible(balanced)
        self.state_label.setText(self.capability.state_text())
        self.line.setDirection(QBoxLayout.Direction.TopToBottom if balanced and width < 640
                               else QBoxLayout.Direction.LeftToRight)
        self.line.setAlignment(self.state_pill, Qt.AlignmentFlag.AlignLeft if width < 640
                               else Qt.AlignmentFlag.AlignRight)
        return max(ROOMY_ROW_HEIGHT if balanced else 54, self.heightForWidth(width))

    @theme.qt_override
    def sizeHint(self):
        # The register's row takes the larger of the item's height and this hint. A wrapped
        # label's plain hint guesses a narrow width and so several lines, which left a long title
        # ("Pointer speed and scrolling") with a blank band under its description.
        hint = super().sizeHint()
        width = self.width() if self.width() > 0 else hint.width()
        return QSize(hint.width(), self.heightForWidth(width)) if self.hasHeightForWidth() else hint


class CapabilitySpecimen(QWidget):
    """A compact native diagram whose accent tracks the capability's actual state."""

    def __init__(self, kind: str, state: Callable[[], str], sample: Callable[[], str], parent=None):
        super().__init__(parent)
        self.kind = kind
        self.state = state
        self.sample = sample
        self.values = lambda: {}
        self.setMinimumHeight(78)
        self.setMaximumHeight(88)
        self.setAccessibleName(tr("Capability specimen"))
        self.setAccessibleDescription(sample())

    def refresh(self):
        self.setAccessibleDescription(self.sample())
        self.update()

    @staticmethod
    def _design_frame_rect(rect, left):
        return QRectF(left, rect.top() + 13, rect.width() - 40, rect.height() - 34)

    @theme.qt_override
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor(theme.colour("rule")), 1))
        painter.setBrush(QColor(theme.colour("panel")))
        painter.drawRoundedRect(rect, 5, 5)
        active = _DisclosureDelegate._active(self.state())
        accent = QColor(theme.colour("signal" if active else "ink_2"))
        quiet = QColor(theme.colour("ink_2"))
        ink = QColor(theme.colour("ink"))
        painter.setPen(QPen(quiet, 1.4))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        left, right = rect.left() + 20, rect.right() - 20
        mid = rect.center().y()

        if self.kind in {"phone", "device"}:
            values = self.values()
            target_width = max(1, int(values.get("width", 2)))
            target_height = max(1, int(values.get("height", 3)))
            available_width = max(1, min(rect.width() - 48, 86))
            available_height = max(1, rect.height() - 24)
            scale = min(0.48, available_width / target_width, available_height / target_height)
            phone_width = max(1, target_width * scale)
            phone_height = max(1, target_height * scale)
            phone = QRectF(rect.center().x() - phone_width / 2, mid - phone_height / 2,
                           phone_width, phone_height)
            painter.drawRoundedRect(phone, 4, 4)
            painter.setPen(QPen(accent, 2))
            inset = min(4, phone_width / 5, phone_height / 5)
            painter.drawRoundedRect(phone.adjusted(inset, inset * 1.5, -inset, -inset * 1.5), 2, 2)
            painter.setBrush(accent)
            painter.drawEllipse(phone.center().x() - 1, phone.bottom() - 3, 2, 2)
        elif self.kind == "design":
            depth = max(2.0, min(16.0, float(self.values().get("depth_percent", 4.5))))
            painter.setBrush(accent)
            painter.setPen(Qt.PenStyle.NoPen)
            frame = self._design_frame_rect(rect, left)
            painter.drawRoundedRect(frame, 4, 4)
            painter.setBrush(QColor(theme.colour("panel")))
            inset = max(2, min(frame.height() / 2 - 1, frame.height() * depth / 100))
            painter.drawRoundedRect(frame.adjusted(inset, inset, -inset, -inset), 2, 2)
        elif self.kind == "return":
            values = self.values()
            source = QRectF(left, mid - 12, 32, 24)
            home = QRectF(right - 32, mid - 16, 32, 32)
            painter.drawRoundedRect(source, 4, 4)
            painter.drawRoundedRect(home, 4, 4)
            route_pen = QPen(accent if values.get("shake") else quiet, 2.2)
            painter.setPen(route_pen)
            painter.drawLine(source.right() + 8, mid, home.left() - 10, mid)
            painter.drawLine(home.left() - 15, mid - 5, home.left() - 10, mid)
            painter.drawLine(home.left() - 15, mid + 5, home.left() - 10, mid)
            painter.setPen(ink)
            painter.setFont(theme.font(theme.TYPE["note"], 500))
            painter.drawText(source, Qt.AlignmentFlag.AlignCenter, tr("Away"))
            painter.drawText(home, Qt.AlignmentFlag.AlignCenter, tr("Home"))
            if not values.get("shake"):
                painter.setPen(quiet)
                painter.drawLine(source.right() + 7, mid - 7, home.left() - 8, mid + 7)
        painter.setPen(ink)
        painter.setFont(theme.font(theme.TYPE["note"], 500))
        painter.drawText(rect.adjusted(10, 0, -10, -4), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
                         self.sample())


class _DetailHeader(QWidget):
    def __init__(self):
        super().__init__()
        self.setProperty("vernier", "plain")


class CapabilityRegister(QTreeWidget):
    """The register owns scrolling, so inspecting a row never moves its controls away."""

    @theme.qt_override
    def keyPressEvent(self, event):
        focus = QApplication.focusWidget()
        # Unhandled keys from inline controls must not navigate the outer register.
        if focus is not None and focus is not self and self.isAncestorOf(focus):
            event.ignore()
            return
        item = self.currentItem()
        if (item is not None and isinstance(item.data(0, Qt.ItemDataRole.UserRole), Capability)
                and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            capability = item.data(0, Qt.ItemDataRole.UserRole)
            if event.key() == Qt.Key.Key_Space and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                if capability.toggle is not None and capability.toggle.isEnabled():
                    capability.toggle.click()
                event.accept()
                return
            self.on_toggle(item, 0)
            event.accept()
            return
        super().keyPressEvent(event)
        self._reveal_current_row()

    def _reveal_current_row(self):
        item = self.currentItem()
        if item is None:
            return
        rect = self.visualItemRect(item)
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea) and parent.widget() is not None:
                point = self.viewport().mapTo(parent.widget(), rect.center())
                parent.ensureVisible(point.x(), point.y(), 0, rect.height() // 2)
                break
            parent = parent.parentWidget()

    @theme.qt_override
    def keyboardSearch(self, search):
        now = time.monotonic()
        prior = getattr(self, "_search_text", "")
        continuing = now - getattr(self, "_search_at", 0) <= QApplication.keyboardInputInterval() / 1000
        query = prior + search if continuing and len(search) == 1 and prior != search else search
        self._search_text, self._search_at = query, now
        for index in range(self.topLevelItemCount()):
            item = self.topLevelItem(index)
            capability = item.data(0, Qt.ItemDataRole.UserRole)
            searchable = f"{tr(capability.title)} {tr(capability.outcome)} {capability.description}" \
                if isinstance(capability, Capability) else ""
            if (not item.isHidden() and isinstance(capability, Capability)
                    and query.casefold() in searchable.casefold()):
                self.setCurrentItem(item)
                self.scrollToItem(item)
                self._reveal_current_row()
                break

    @theme.qt_override
    def mousePressEvent(self, event):
        self._toggle_press = False
        item = self.itemAt(event.position().toPoint())
        capability = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        # A row drawn by its own widget (UserRole + 4, or an open card's header) paints no chip, so
        # it has no chip hit area; without this, a click on blank space in an App property row
        # flipped its switch, and a fitted open-card header put the hidden chip under its words.
        if (isinstance(capability, Capability) and capability.toggle is not None
                and not item.data(0, Qt.ItemDataRole.UserRole + 5)
                and not item.data(0, Qt.ItemDataRole.UserRole + 4)
                and not isinstance(self.itemWidget(item, 0), _FlatCapabilityHeader)):
            chip = _DisclosureDelegate.chip_rect(self.visualItemRect(item),
                                                  CapabilityLedgerPage._state_text(capability))
            if event.button() == Qt.MouseButton.LeftButton and chip.contains(event.position()):
                self._toggle_press = True
                if capability.toggle.isEnabled():
                    capability.toggle.click()
                    self.viewport().update()
                event.accept()
                return
        self._mouse_selection = True
        super().mousePressEvent(event)

    @theme.qt_override
    def mouseDoubleClickEvent(self, event):
        # A double-click must not expand the tree behind the ledger's open/closed state.
        self.mousePressEvent(event)

    @theme.qt_override
    def mouseReleaseEvent(self, event):
        if getattr(self, "_toggle_press", False):
            self._toggle_press = False
            event.accept()
            return
        try:
            super().mouseReleaseEvent(event)
        finally:
            self._mouse_selection = False


class _AccessibleComboBox(QAccessibleWidget):
    def __init__(self, combo):
        super().__init__(combo, QAccessible.Role.ComboBox)

    @theme.qt_override
    def childCount(self):
        return 1

    @theme.qt_override
    def child(self, index):
        return QAccessible.queryAccessibleInterface(self.widget().view()) if index == 0 else None

    @theme.qt_override
    def indexOfChild(self, child):
        return 0 if child is not None and child.object() is self.widget().view() else -1

    @theme.qt_override
    def text(self, kind):
        return self.widget().currentText() if kind == QAccessible.Text.Value else super().text(kind)

    @theme.qt_override
    def setText(self, kind, text):
        if kind != QAccessible.Text.Value:
            return super().setText(kind, text)
        combo = self.widget()
        if not combo.isEnabled():
            return
        index = combo.findText(text, Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchCaseSensitive)
        flags = combo.model().index(index, combo.modelColumn(), combo.rootModelIndex()).flags()
        if index >= 0 and flags & Qt.ItemFlag.ItemIsEnabled and flags & Qt.ItemFlag.ItemIsSelectable:
            combo.setCurrentIndex(index)

    @theme.qt_override
    def state(self):
        state = super().state()
        state.expandable = True
        state.expanded = self.widget().view().isVisible()
        state.readOnly = False
        return state

    @theme.qt_override
    def actionNames(self):
        return [QAccessibleActionInterface.showMenuAction(), QAccessibleActionInterface.pressAction()]

    @theme.qt_override
    def doAction(self, action):
        combo = self.widget()
        if not combo.isEnabled():
            return
        if action in self.actionNames():
            combo.hidePopup() if combo.view().isVisible() else combo.showPopup()
        else:
            super().doAction(action)


def _accessible_control(_class_name, widget):
    # Qt's model-cell provider omits index widgets; open ledgers contain real widget rows.
    if isinstance(widget, CapabilityRegister) and getattr(widget, 'widget_rows', False):
        widget._accessible_rows = QAccessibleWidget(widget, QAccessible.Role.Pane)
        return widget._accessible_rows
    # Qt's Windows popup selection only highlights a row; Value must commit the enum itself.
    if (sys.platform == 'win32' and _class_name == 'QComboBox'
            and isinstance(widget, QComboBox) and not widget.isEditable()):
        widget._accessible_combo = _AccessibleComboBox(widget)
        return widget._accessible_combo
    return None


_accessibility_installed = False


def install_accessibility():
    global _accessibility_installed
    if not _accessibility_installed:
        # The first QWidget installs Qt's built-in factory; ours must take precedence afterwards.
        QAccessible.installFactory(_accessible_control)
        _accessibility_installed = True


class _DisclosureDelegate(QStyledItemDelegate):
    @staticmethod
    def title_text(metrics, title, width, shows_arrow):
        reserve = SETTINGS_CHEVRON_WIDTH + SETTINGS_CHEVRON_GAP if shows_arrow else 0
        return metrics.elidedText(tr(title), Qt.TextElideMode.ElideRight, max(0, int(width) - reserve))

    @staticmethod
    def chip_rect(rect, state):
        width = min(PILL_SIZE[0], max(44, rect.width() - 48))
        height = PILL_SIZE[1]
        top = rect.bottom() - 8 - height if rect.width() < 640 else rect.center().y() - height / 2
        return QRectF(rect.right() - 36 - width, top, width, height)

    @staticmethod
    def toggle_needs_line(rect, capability):
        state = CapabilityLedgerPage._state_text(capability)
        return (capability.toggle is not None and state not in (tr("On"), tr("Off"))
                and _DisclosureDelegate.chip_rect(rect, state).left() - 52 < rect.left() + 12)

    @staticmethod
    def reading_rect(rect, capability):
        state = CapabilityLedgerPage._state_text(capability)
        chip = _DisclosureDelegate.chip_rect(rect, state)
        has_toggle = capability.toggle is not None
        only_toggle = has_toggle and state in (tr("On"), tr("Off"))
        if rect.width() < 640 and not only_toggle:
            toggle_height = 38 if _DisclosureDelegate.toggle_needs_line(rect, capability) else 0
            return QRectF(rect.left() + 12, rect.top() + 8, max(1, rect.width() - 48),
                          max(1, chip.top() - rect.top() - 24 - toggle_height))
        right = rect.right() - 36 - 44 if only_toggle else chip.left()
        if has_toggle and not only_toggle:
            right -= 52
        if rect.width() >= 640 and not capability.controls.property("module_scope"):
            right -= QFontMetrics(theme.eyebrow_font()).horizontalAdvance(i18n.upper(_short_scope(capability))) + 16
        return QRectF(rect.left() + 12, rect.top() + 8, max(1, right - rect.left() - 20), rect.height() - 16)

    @theme.qt_override
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if isinstance(index.data(Qt.ItemDataRole.UserRole), Capability):
            option.text = ""


    @staticmethod
    def _active(state: str) -> bool:
        value = state.casefold().strip()
        inactive = (tr("Off").casefold(), tr("Unavailable").casefold(),
                    tr("Not applicable").casefold(), tr("Not paired").casefold(),
                    tr("Not connected").casefold(), tr("Not shared").casefold(),
                    tr("Not allowed").casefold(), tr("No ").casefold())
        if any(re.search(r"(?<!\w)" + re.escape(token.strip()) + r"(?!\w)", value)
               for token in inactive):
            return False
        active = (tr("On"), tr("on"), tr("Ready"), tr("ready"), tr("Paired"), tr("paired"),
                  tr("Available"), tr("available"), tr("Enabled"), tr("enabled"), tr("Active"),
                  tr("active"), tr("Sending"), tr("sending"), tr("Receiving"), tr("receiving"),
                  tr("Shared"), tr("shared"), tr("allowed"), tr("Connected"), tr("connected"))
        if re.match(r"^0(?:\b|[.,])", value):
            return False
        return any(re.search(r"(?<!\w)" + re.escape(token.casefold()) + r"(?!\w)", value)
                   for token in active)


    @theme.qt_override
    def paint(self, painter, option, index):
        register = self.parent()
        if isinstance(register, CapabilityRegister) and register.indexWidget(index) is not None:
            painter.fillRect(option.rect, QColor(theme.colour("panel")))
            return
        capability = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(capability, Capability):
            super().paint(painter, option, index)
            return
        if index.data(Qt.ItemDataRole.UserRole + 4):
            return
        state = CapabilityLedgerPage._state_text(capability)
        rect = option.rect
        focused = (isinstance(register, CapabilityRegister) and widgets.focus_ring_visible(register)
                   and index == register.currentIndex())
        ink, secondary, tertiary = theme.paint_row_state(painter, option, focused=focused)
        if index.data(Qt.ItemDataRole.UserRole + 2):
            active = self._active(state)
            if capability.toggle is not None and not capability.toggle.isEnabled():
                active = False
            chip_font = theme.font(tokens.TYPE["note"], 500)
            chip = self.chip_rect(rect, state)
            narrow = rect.width() < 640
            reading = self.reading_rect(rect, capability)
            text_width = reading.width()
            scope_text = i18n.upper(_short_scope(capability))
            scope_font = theme.eyebrow_font()
            scope_width = QFontMetrics(scope_font).horizontalAdvance(scope_text)
            title_width = text_width
            title_font = theme.font(tokens.TYPE["body"], 600)
            title_metrics = QFontMetrics(title_font)
            summary_font = theme.font(tokens.TYPE["note"], 400)
            shows_arrow = index.data(Qt.ItemDataRole.UserRole + 3) is not None
            caption = self.title_text(title_metrics, capability.title, title_width, shows_arrow)
            title_height = title_metrics.height()
            title_rect = QRectF(reading.left(), rect.top() + 8, title_width, title_height)
            painter.save()
            painter.setFont(title_font)
            painter.setPen(QColor(ink))
            painter.drawText(title_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), caption)
            if not narrow and scope_width > 0 and not capability.controls.property("module_scope"):
                scope_rect = QRectF(reading.right() + 8, rect.center().y() - title_height / 2,
                                    scope_width, title_height)
                painter.setFont(scope_font)
                painter.setPen(QColor(tertiary))
                painter.drawText(scope_rect, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                                 scope_text)
            painter.setFont(summary_font)
            painter.setPen(QColor(secondary))
            summary_top = title_rect.bottom() + NARROW_TEXT_GAP
            summary_rect = QRectF(reading.left(), summary_top, text_width,
                                 max(0, reading.bottom() - summary_top))
            painter.drawText(summary_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                             capability.description)
            if not index.data(Qt.ItemDataRole.UserRole + 5):
                painter.setPen(QPen(QColor(theme.colour("signal" if active else "rule")), 1))
                painter.setBrush(QColor(theme.colour("panel")))
                painter.drawRoundedRect(chip, 5, 5)
                painter.setPen(QColor(theme.colour("signal" if active else "ink_2")))
                painter.setFont(chip_font)
                painter.drawText(chip.adjusted(10, 5, -10, -5),
                                 int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), state)
            if not shows_arrow:
                painter.restore()
                return
            x = round(title_rect.left() + title_metrics.horizontalAdvance(caption)
                      + SETTINGS_CHEVRON_GAP + SETTINGS_CHEVRON_WIDTH / 2)
            y = round(title_rect.center().y())
            pen = QPen(QColor(secondary), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            if index.data(Qt.ItemDataRole.UserRole + 1):
                painter.drawLine(x - 4, y - 2, x, y + 2)
                painter.drawLine(x, y + 2, x + 4, y - 2)
            else:
                painter.drawLine(x - 2, y - 4, x + 2, y)
                painter.drawLine(x + 2, y, x - 2, y + 4)
            painter.restore()
            return
        font = option.font
        painter.save()
        painter.setFont(font)
        painter.setPen(QColor(ink))
        metrics = QFontMetrics(font)
        chip_width = min(126, max(42, metrics.horizontalAdvance(state) + 16))
        chip_right = rect.right() - 26
        chip = QRectF(chip_right - chip_width, rect.top() + 6, chip_width, 20)
        label_rect = QRectF(rect.left() + 12, rect.top() + 6,
                            max(0, chip.left() - rect.left() - 20), metrics.height())
        title = self.title_text(metrics, capability.title, label_rect.width(), True)
        painter.drawText(label_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                         title)
        painter.setFont(theme.font(tokens.TYPE["note"], 400))
        painter.setPen(QColor(secondary))
        summary_rect = QRectF(label_rect.left(), max(label_rect.bottom() + 3, chip.bottom() + 3),
                              max(0, rect.right() - label_rect.left() - 26),
                              max(0, rect.bottom() - label_rect.bottom() - 8))
        summary_metrics = QFontMetrics(painter.font())
        painter.drawText(summary_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                         summary_metrics.elidedText(capability.description, Qt.TextElideMode.ElideRight,
                                                    max(0, round(summary_rect.width()))))
        active = self._active(state)
        painter.setPen(QPen(QColor(theme.colour("signal" if active else "rule")), 1))
        painter.setBrush(QColor(theme.colour("panel")))
        painter.drawRoundedRect(chip, 7, 7)
        painter.setPen(QColor(theme.colour("signal" if active else "ink_2")))
        painter.setFont(theme.font(tokens.TYPE["note"], 500))
        text = QFontMetrics(painter.font()).elidedText(state, Qt.TextElideMode.ElideRight,
                                                       max(0, round(chip.width() - 12)))
        painter.drawText(chip, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()
        expanded = bool(index.data(Qt.ItemDataRole.UserRole + 1))
        x = round(label_rect.left() + metrics.horizontalAdvance(title) + SETTINGS_CHEVRON_GAP + SETTINGS_CHEVRON_WIDTH / 2)
        y = round(label_rect.center().y())
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(secondary), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        if expanded:
            painter.drawLine(x - 4, y - 2, x, y + 2)
            painter.drawLine(x, y + 2, x + 4, y - 2)
        else:
            painter.drawLine(x - 2, y - 4, x + 2, y)
            painter.drawLine(x + 2, y, x - 2, y + 4)
        painter.restore()

    @theme.qt_override
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        # A list row is at least the roomy height; an always-open card's header is fitted to its
        # own words (`_fit_register`), and the clamp left a blank band under short headers.
        view = self.parent()
        flat = view is not None and isinstance(view.indexWidget(index), _FlatCapabilityHeader)
        if isinstance(index.data(Qt.ItemDataRole.UserRole), Capability) and not flat:
            size.setHeight(max(ROOMY_ROW_HEIGHT, size.height()))
        return size


class _DetailScrollArea(QScrollArea):
    """Forwards visibility requests to the page scroll area when stacked in one column."""

    def ensureWidgetVisible(self, childWidget, xmargin=50, ymargin=50):
        super().ensureWidgetVisible(childWidget, xmargin, ymargin)
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(childWidget, xmargin, ymargin)
                break
            parent = parent.parentWidget()


class CapabilityLedgerPage(QWidget):
    """Show every capability by name and open its controls in the page's register."""

    def __init__(self, page_title: str | None, groups,
                 on_select: Callable[[str], None] | None = None, parent=None, *, sized_to_content=False,
                 group_scopes=None, group_header_controls=None, group_header_details=None, always_open=False):
        super().__init__(parent)
        install_accessibility()
        self.sized_to_content = sized_to_content
        self.inline_rows = True
        self.always_open = bool(always_open)
        self._on_select = on_select or (lambda _key: None)
        self.setProperty("vernier", "plain")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._records = []
        self._feature_pictures = {}
        self._group_roots = []
        self._inline_detail_containers = {}
        self._inline_controls = {}
        self._header_toggles = {}
        self._flat_headers = {}
        self._narrow = False
        self._sheet_open = False
        self._selection_changed = False
        self._drawer_key = None
        self._register_height = 200
        self._selection_reveal = None
        self._visible_keys = None
        self._fitting_controls = False
        self._adapting = False
        self._adapt_dirty = True
        self._column_content_dirty = True
        self._fitting_content_changed = False
        self._register_layout_dirty = True
        self._register_fit_width = None
        self._register_fit_drawer = None
        self._adapted_width = None
        self._settling = False
        self._adapt_timer = QTimer(self)
        self._adapt_timer.setSingleShot(True)
        self._adapt_timer.timeout.connect(self._adapt_active_controls)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        outer.setAlignment(Qt.AlignmentFlag.AlignTop)
        if page_title:
            title = widgets.label(tr(page_title), "heading")
            title.setFont(theme.font(theme.HEADING, 700))
            outer.addWidget(title)
        self.intro_note = widgets.label(
            tr("Choose a capability to inspect its current state and controls. Selection does not change settings."),
            "note", wrap=True,
        )
        outer.addWidget(self.intro_note)

        self.splitter = QSplitter(Qt.Orientation.Vertical, self)
        self.splitter.hide()
        self.register = CapabilityRegister()
        self.register.widget_rows = self.always_open
        self.register._mouse_selection = False
        self.register.setColumnCount(1)
        self.register.setHeaderHidden(True)
        self.register.setAccessibleName(tr("Settings sections"))
        self.register.setMinimumWidth(0)
        self.register.setWordWrap(True)
        self.register.setMouseTracking(True)
        self.register.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.register.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.register.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.register.setFrameShape(QFrame.Shape.NoFrame)
        self.register.setIndentation(0)
        self.register.setRootIsDecorated(False)
        self.register.setItemsExpandable(False)
        self.register.setExpandsOnDoubleClick(False)
        self.register.setAnimated(False)
        self.register.setStyleSheet("widget-animation-duration: 120;")
        self.register.setUniformRowHeights(False)
        self.register.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.register.header().setStretchLastSection(True)
        self.register.setItemDelegate(_DisclosureDelegate(self.register))
        self.register.on_toggle = self._open_item

        self.detail = QFrame(self)
        self.detail.hide()
        self.detail.installEventFilter(self)
        self.detail.setMinimumWidth(0)
        self.detail.setProperty("vernier", "module")
        detail_layout = QVBoxLayout(self.detail)
        detail_layout.setContentsMargins(24, 8, 24, 10)
        detail_layout.setSpacing(9)
        detail_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.detail_header = _DetailHeader()
        header_layout = QVBoxLayout(self.detail_header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(6)
        detail_layout.addWidget(self.detail_header)
        self.detail_heading = widgets.label(tr("Choose a capability"), "body", wrap=True)
        self.detail_heading.setFont(theme.font(tokens.TYPE["body"], 600))
        self.detail_heading.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        header_layout.addWidget(self.detail_heading)
        self.detail_hint = widgets.label(
            tr("The saved setting stays as it is until you change a control."), "note", wrap=True)
        self.detail_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        header_layout.addWidget(self.detail_hint)
        self.state_line = self._detail_line(tr("State"))
        self.scope_line = self._detail_line(tr("Scope"))
        self.outcome_line = self._detail_line(tr("Outcome"))
        for line in self._detail_rows:
            line.hide()
        self.specimen = CapabilitySpecimen("app", lambda: "off", lambda: "")
        self.specimen.hide()
        detail_layout.addWidget(self.specimen)
        self.unavailable_note = widgets.label(
            tr("These controls do not apply to this PC or session. The saved setting is kept."),
            "note", wrap=True)
        self.unavailable_note.hide()
        detail_layout.addWidget(self.unavailable_note)
        self.detail_content = QWidget()
        self.detail_content.setProperty("vernier", "plain")
        self.detail_content_layout = QVBoxLayout(self.detail_content)
        self.detail_content_layout.setContentsMargins(0, 0, 0, 0)
        self.detail_content_layout.setSpacing(0)
        detail_layout.addWidget(self.detail_content)
        self._active_capability = None
        self._inline_detail_item = None
        self._reveal_detail = False
        self._pending_reveal = None

        self.register_column = QWidget()
        register_layout = QVBoxLayout(self.register_column)
        register_layout.setContentsMargins(0, 0, 0, 0)
        register_layout.addWidget(self.register)
        self.detail_column = _DetailScrollArea(self)
        self.detail_column.setWidgetResizable(True)
        self.detail_column.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_column.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.detail_column.setAccessibleName(tr("Selected capability controls"))
        self.detail_column.hide()
        # Record the viewport's explicit visibility as ChildAdded does for the children: without
        # it, the viewport's first ShowToParent read as a content change on every page's first
        # visit, invalidating the settled column and refitting the register twice.
        self.register.viewport().setProperty("_ledger_explicit_hidden", self.register.viewport().isHidden())
        self.register.viewport().installEventFilter(self)
        self.register_column.setMinimumSize(0, 0)
        self.intro_note.hide()
        self.detail_header.hide()
        self.register.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.register_column, 1)
        self.back_shortcut = QShortcut(QKeySequence("Alt+Left"), self)
        self.back_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.back_shortcut.activated.connect(self._show_register)

        for _group, capabilities in groups:
            group_records = []
            if group_scopes is not None:
                group_item = QTreeWidgetItem([tr(_group)])
                group_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.register.addTopLevelItem(group_item)
                header = QFrame()
                header.setProperty("vernier", "plain")
                column = QVBoxLayout(header)
                column.setContentsMargins(12, 6, 36, 6)
                column.setSpacing(4)
                line = QHBoxLayout()
                line.setContentsMargins(0, 0, 0, 0)
                line.addWidget(widgets.label(tr(_group), "body", wrap=True), 1)
                control = (group_header_controls or {}).get(_group)
                line.addWidget(control if control is not None else widgets.Eyebrow(tr(group_scopes[_group])),
                               0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                column.addLayout(line)
                detail = (group_header_details or {}).get(_group)
                if detail is not None:
                    column.addWidget(detail)
                group_item.setSizeHint(0, QSize(120, 80 if detail is not None else 36))
                self.register.setItemWidget(group_item, 0, header)
                self._group_roots.append((group_item, group_records))
            for capability in capabilities:
                if group_scopes is not None:
                    capability.controls.setProperty("module_scope", True)
                old_parent = capability.controls.parentWidget()
                if old_parent is not None and old_parent.layout() is not None:
                    old_parent.layout().removeWidget(capability.controls)
                capability.controls.setParent(self)
                capability.controls.hide()
                item = QTreeWidgetItem([tr(capability.title)])
                self.register.addTopLevelItem(item)
                if len(row_controls(capability.controls)) != 1 and self._has_controls(capability.controls):
                    detail_item = QTreeWidgetItem(item, [""])
                    detail_item.setFlags(Qt.ItemFlag.NoItemFlags)
                    detail_item.setData(0, Qt.ItemDataRole.AccessibleTextRole,
                                        tr("Controls for {capability}").format(capability=tr(capability.title)))
                    item.setData(0, Qt.ItemDataRole.UserRole + 3, detail_item)
                    container = QWidget()
                    container.setProperty("vernier", "plain")
                    container_layout = QVBoxLayout(container)
                    container_layout.setContentsMargins(4, 0, 4, 0)
                    container_layout.setSpacing(0)
                    self._inline_detail_containers[detail_item] = container
                    detail_item.setFirstColumnSpanned(True)
                    self.register.setItemWidget(detail_item, 0, container)
                item.setFlags(Qt.ItemFlag.NoItemFlags if self.always_open else
                              Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                item.setData(0, Qt.ItemDataRole.UserRole, capability)
                item.setData(0, Qt.ItemDataRole.UserRole + 1, False)
                item.setData(0, Qt.ItemDataRole.UserRole + 2, True)
                item.setToolTip(0, capability.description)
                item.setData(0, Qt.ItemDataRole.AccessibleTextRole,
                             tr("{title}, collapsed. {summary}").format(
                                 title=tr(capability.title), summary=capability.description))
                item.setSizeHint(0, QSize(120, ROOMY_ROW_HEIGHT))
                self._records.append((item, capability))
                group_records.append((item, capability))
                self._bind_live_refresh(capability.controls, item, capability)
                for watched in (capability.controls, *capability.controls.findChildren(QWidget)):
                    watched.setProperty("_ledger_explicit_hidden", watched.isHidden())
                    watched.installEventFilter(self)
        self.register.itemSelectionChanged.connect(self._activate_current)
        self.register.itemClicked.connect(self._open_item)
        self.register.itemActivated.connect(self._open_item)
        self.refresh_colours()
        self.refresh_states()

    def refresh_colours(self) -> None:
        self.register.viewport().update()

    def _detail_line(self, label):
        container = QWidget()
        container.setProperty("vernier", "plain")
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        name = widgets.label(label, "note-quiet")
        theme.keep_width_floor(name, lambda name=name: max(68, name.sizeHint().width()))
        value = widgets.label("", "note", wrap=True)
        row.addWidget(name)
        row.addWidget(value, 1)
        container.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.detail_header.layout().addWidget(container)
        if not hasattr(self, "_detail_rows"):
            self._detail_rows = []
        self._detail_rows.append(container)
        return value

    @staticmethod
    def _has_controls(controls):
        layout = controls.body if isinstance(controls, widgets.Module) else controls.layout()
        if layout is not None and layout.count():
            return True
        return isinstance(controls, QAbstractButton) or isinstance(controls, QLabel) and bool(controls.text())

    def row_controls(self, item):
        capability = item.data(0, Qt.ItemDataRole.UserRole)
        controls = row_controls(capability.controls)
        inline = self._inline_controls.get(item)
        if inline is not None:
            control = inline[0].control
            parent = inline[1]
            parent_visible = (capability.controls is control or parent is capability.controls or
                              parent is not None and parent.isVisibleTo(capability.controls))
            if (_slot_retained(inline) and inline[0].isAncestorOf(control) and control not in controls
                    and not control.isHidden() and parent_visible):
                controls.append(control)
        header = self._header_toggles.get(item)
        if header is not None:
            control, parent = header[:2]
            parent_visible = (capability.controls is control or parent is capability.controls or
                              parent is not None and parent.isVisibleTo(capability.controls))
            if (_slot_retained(header) and control not in controls
                    and (not control.isHidden() or control.property("ledger_header_hidden"))
                    and parent_visible):
                controls.append(control)
        return controls

    def _detach_header_toggle(self, item, header=None):
        slot = self._header_toggles.get(item)
        if slot is None:
            return
        toggle = slot[0]
        if header is not None and not header.isAncestorOf(toggle):
            return
        if toggle.parentWidget() is self.register.viewport():
            return
        shown = not toggle.isHidden() or bool(toggle.property("ledger_header_hidden"))
        parent_layout = toggle.parentWidget().layout()
        if parent_layout is not None:
            parent_layout.removeWidget(toggle)
        toggle.setParent(self.register.viewport())
        toggle.setVisible(shown)

    def _restore_inline(self, item):
        header, parent, layout, position, marker = self._inline_controls.pop(item)
        if header.picture is not None:
            self._feature_pictures.pop(header.capability_key, None)
        self._detach_header_toggle(item, header)
        if marker is not None:
            position = layout.indexOf(marker)
            if isinstance(layout, QGridLayout):
                position = layout.getItemPosition(position)
            layout.removeWidget(marker)
            marker.deleteLater()
        control = header.control
        shown = not control.isHidden()
        if isinstance(header.control_well, widgets.SettingValuePill):
            control.removeEventFilter(header.control_well)
            header.control_well.details.removeEventFilter(header.control_well)
        header.control_well.layout().removeWidget(control)
        control.setParent(parent)
        if position != -1 and isinstance(layout, QGridLayout):
            layout.addWidget(control, *position)
        elif position != -1 and isinstance(layout, QBoxLayout):
            layout.insertWidget(position, control)
        elif position != -1 and layout is not None:
            layout.addWidget(control)
        if header.switch_text is not None:
            control.setText(header.switch_text)
        if header.original_segment_cap is not None:
            control.set_cap(header.original_segment_cap)
        control.setMinimumWidth(header.original_minimum_width)
        control.setMaximumWidth(header.original_maximum_width)
        control.setToolTip(header.original_tooltip)
        control.setVisible(shown)
        header.hide()
        self.register.removeItemWidget(item, 0)
        header.deleteLater()
        item.setData(0, Qt.ItemDataRole.UserRole + 4, False)

    def _prepare_header_toggle(self, item, capability):
        import shiboken6

        if self.always_open:
            return None

        slot = self._header_toggles.get(item)
        if slot is not None:
            toggle = slot[0]
            controls = [control for control in self.row_controls(item) if control is not toggle]
            inline = self._inline_controls.get(item)
            same_body = (len(controls) == 1 and inline is not None
                         and controls[0] is inline[0].control and _slot_retained(inline))
            if not same_body and toggle.parentWidget() is not self.register.viewport():
                self._detach_header_toggle(item)
            if not _slot_retained(slot):
                self._header_toggles.pop(item)
                # A toggle still in a row layout is taken out first, so its layout item goes with it.
                widgets.detach_widget(toggle)
                toggle.hide()
                toggle.deleteLater()
                slot = None
        controls = self.row_controls(item)
        toggle = capability.toggle
        wanted = (isinstance(toggle, widgets.Switch) and shiboken6.isValid(toggle)
                  and toggle in controls and len(controls) > 1)
        if not wanted:
            if slot is not None:
                control, parent, layout, position, marker, caption, minimum, maximum = self._header_toggles.pop(item)
                if marker is not None:
                    position = layout.indexOf(marker)
                    if isinstance(layout, QGridLayout):
                        position = layout.getItemPosition(position)
                    layout.removeWidget(marker)
                    marker.deleteLater()
                shown = not control.isHidden() or bool(control.property("ledger_header_hidden"))
                control.setParent(parent)
                if position != -1 and isinstance(layout, QGridLayout):
                    layout.addWidget(control, *position)
                elif position != -1 and isinstance(layout, QBoxLayout):
                    layout.insertWidget(position, control)
                elif position != -1 and layout is not None:
                    layout.addWidget(control)
                control.setText(caption)
                control.setMinimumWidth(minimum)
                control.setMaximumWidth(maximum)
                control.setProperty("ledger_header_hidden", False)
                control.setVisible(shown)
            item.setData(0, Qt.ItemDataRole.UserRole + 5, False)
            return None
        if slot is None:
            inline = self._inline_controls.get(item)
            if inline is not None and inline[0].control is toggle:
                self._restore_inline(item)
            parent = toggle.parentWidget()
            layout = parent.layout() if parent is not None else None
            position = layout.indexOf(toggle) if layout is not None else -1
            if position != -1 and isinstance(layout, QGridLayout):
                position = layout.getItemPosition(position)
            marker = None
            if layout is not None:
                layout.removeWidget(toggle)
                if position != -1 and isinstance(layout, (QGridLayout, QBoxLayout)):
                    marker = QWidget(parent)
                    marker.hide()
                    if isinstance(layout, QGridLayout):
                        layout.addWidget(marker, *position)
                    else:
                        layout.insertWidget(position, marker)
            self._header_toggles[item] = (toggle, parent, layout, position, marker, toggle.text(),
                                          toggle.minimumWidth(), toggle.maximumWidth())
            toggle.setParent(self.register.viewport())
        toggle.setText("")
        toggle.setAccessibleName(tr(capability.title))
        toggle.setFixedWidth(44)
        toggle.setProperty("ledger_header_hidden", item.isHidden())
        toggle.setVisible(not item.isHidden())
        item.setData(0, Qt.ItemDataRole.UserRole + 5,
                     self._state_text(capability) in (tr("On"), tr("Off")))
        return toggle

    def _place_header_toggles(self):
        for item, slot in self._header_toggles.items():
            toggle = slot[0]
            if item.isHidden():
                toggle.setProperty("ledger_header_hidden", True)
                toggle.hide()
                continue
            inline = self._inline_controls.get(item)
            if inline is not None:
                well = inline[0].control_well
                if toggle.parentWidget() is not well:
                    well.layout().insertWidget(0, toggle, 0, Qt.AlignmentFlag.AlignRight)
            else:
                capability = item.data(0, Qt.ItemDataRole.UserRole)
                row = self.register.visualItemRect(item)
                rect = _DisclosureDelegate.chip_rect(row, self._state_text(capability))
                if _DisclosureDelegate.toggle_needs_line(row, capability):
                    toggle.setGeometry(round(rect.right() - 44), round(rect.top() - 38), 44, 30)
                else:
                    right = row.right() - 36 if item.data(0, Qt.ItemDataRole.UserRole + 5) else rect.left() - 8
                    toggle.setGeometry(round(right - 44), round(rect.center().y() - 15), 44, 30)
            toggle.show()
            toggle.raise_()

    def _shape_row(self, item, capability):
        hide_repeated_row_labels(capability.controls, capability)
        header_toggle = self._prepare_header_toggle(item, capability)
        controls = [control for control in self.row_controls(item) if control is not header_toggle]
        inline = self._inline_controls.get(item)
        if inline is not None and (not _slot_retained(inline) or
                                   not inline[0].isAncestorOf(inline[0].control)):
            retired = self._inline_controls.pop(item)
            header, marker = retired[0], retired[4]
            if header.picture is not None:
                self._feature_pictures.pop(capability.key, None)
            self._detach_header_toggle(item, header)
            if marker is not None:
                import shiboken6
                if shiboken6.isValid(marker):
                    if shiboken6.isValid(retired[2]):
                        retired[2].removeWidget(marker)
                    marker.deleteLater()
            header.hide()
            self.register.removeItemWidget(item, 0)
            header.deleteLater()
            item.setData(0, Qt.ItemDataRole.UserRole + 4, False)
            inline = None
        if len(controls) == 1 and inline is not None and controls[0] is inline[0].control:
            return inline[0].refresh_value(capability)
        if inline is not None:
            self._restore_inline(item)
        if len(controls) == 1:
            previous_header = self._flat_headers.pop(item, None)
            if previous_header is not None:
                previous_header.hide()
                previous_header.deleteLater()
            control = controls[0]
            parent = control.parentWidget()
            layout = parent.layout() if parent is not None else None
            slot = widgets.layout_slot(layout, control)
            if slot is not None:
                layout, position = slot
            else:
                position = layout.indexOf(control) if layout is not None else -1
            if position != -1 and isinstance(layout, QGridLayout):
                position = layout.getItemPosition(position)
            marker = None
            if layout is not None:
                layout.removeWidget(control)
                if isinstance(layout, (QGridLayout, QBoxLayout)) and position != -1:
                    # A source-layout rebuild must also retire the control now living in the header.
                    marker = QWidget(parent)
                    marker.hide()
                    if isinstance(layout, QGridLayout):
                        layout.addWidget(marker, *position)
                    else:
                        layout.insertWidget(position, marker)
            header = _InlineCapabilityRow(capability, control)
            if header.picture is not None:
                self._feature_pictures[capability.key] = header.picture
            header.capability_key = capability.key
            header.setProperty("module_scope", header.compact_appearance or capability.controls.property("module_scope"))
            header.setProperty("always_open", self.always_open)
            if self.always_open:
                header.box.removeWidget(header.scope_badge)
                if not header.compact_appearance:
                    header.words.layout().removeItem(header.title_row)
                    header.title_row.setParent(None)
                    header.title_row.addWidget(header.scope_badge)
                    header.layout().insertLayout(0, header.title_row)
                    header.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
                else:
                    header.scope_badge.hide()
                header.layout().setContentsMargins(12, 8, 12, 8)
            self._inline_controls[item] = (header, parent, layout, position, marker)
            self.register.setItemWidget(item, 0, header)
            header.show()
            control.show()
            capability.controls.setVisible(capability.controls is control)
            item.setData(0, Qt.ItemDataRole.UserRole + 4, True)
            item.setToolTip(0, capability.description)
        detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3)
        if len(controls) == 1 and detail_item is not None:
            if self._inline_detail_item is detail_item:
                self._close_drawer()
                widgets.reparent(self.detail, self)
                self.detail.hide()
                self._inline_detail_item = None
                self._active_capability = None
            container = self._inline_detail_containers.pop(detail_item, None)
            if container is not None and container.isAncestorOf(capability.controls):
                # Removing an index widget also schedules its retained children for deletion.
                widgets.reparent(capability.controls, self)
                capability.controls.hide()
            item.removeChild(detail_item)
            item.setExpanded(False)
            item.setData(0, Qt.ItemDataRole.UserRole + 3, None)
        elif len(controls) != 1 and detail_item is None and self._has_controls(capability.controls):
            detail_item = QTreeWidgetItem(item, [""])
            detail_item.setFlags(Qt.ItemFlag.NoItemFlags)
            detail_item.setFirstColumnSpanned(True)
            container = QWidget()
            container.setProperty("vernier", "plain")
            layout = QVBoxLayout(container)
            layout.setContentsMargins(4, 0, 4, 0)
            layout.setSpacing(0)
            self._inline_detail_containers[detail_item] = container
            self.register.setItemWidget(detail_item, 0, container)
            item.setData(0, Qt.ItemDataRole.UserRole + 3, detail_item)
        if self.always_open and len(controls) != 1:
            if item not in self._flat_headers:
                header = _FlatCapabilityHeader(capability)
                self._flat_headers[item] = header
                if header.picture is not None:
                    self._feature_pictures[capability.key] = header.picture
                self.register.setItemWidget(item, 0, header)
            if detail_item is not None:
                container = self._inline_detail_containers[detail_item]
                for card in (capability.controls, *capability.controls.findChildren(widgets.Card)):
                    if isinstance(card, widgets.Card):
                        widgets.embed_card(card)
                # Count the body's own margins once, including plain compositions and Cards.
                body_layout = capability.controls.layout()
                margins = body_layout.contentsMargins() if body_layout is not None else QMargins()
                inset = round(tokens.CARD_PADDING)
                container.layout().setContentsMargins(max(0, inset - margins.left()), 0,
                                                     max(0, inset - margins.right()), 0)
                if capability.controls.parentWidget() is not container:
                    container.layout().addWidget(capability.controls)
                    widgets.set_role(capability.controls, "plain")
                    if isinstance(capability.controls, widgets.Module):
                        heading = capability.controls.eyebrow
                        if heading.text().rstrip(".").casefold() in {
                                tr(capability.title).rstrip(".").casefold(), _short_scope(capability).casefold()}:
                            heading.hide()
                capability.controls.setVisible(is_available(capability.controls))
                item.setExpanded(True)

    def select(self, key: str, reveal: bool = True) -> None:
        if self.always_open:
            return
        for item, capability in self._records:
            if capability.key == key:
                self._reveal_detail = reveal
                self._selection_reveal = reveal
                try:
                    self.register.setCurrentItem(item)
                finally:
                    self._selection_reveal = None
                if reveal:
                    self._open_sheet()
                self._sync_disclosures()
                self._selection_changed = False
                return

    @staticmethod
    def _state_text(capability) -> str:
        state = capability.state_text()
        unavailable = tr("Unavailable")
        if is_available(capability.controls) or state.startswith(unavailable):
            return state
        return f"{unavailable} · {state}"

    def _set_accessible_text(self, item, capability) -> None:
        expanded = bool(item.data(0, Qt.ItemDataRole.UserRole + 1))
        disclosure = (tr("Expanded") if expanded else tr("Collapsed")) if (
            not self.always_open and item.data(0, Qt.ItemDataRole.UserRole + 3)) else ""
        description = capability.description
        outcome = tr(capability.outcome)
        if outcome.casefold() != description.casefold():
            description += " · " + outcome
        item.setData(0, Qt.ItemDataRole.AccessibleTextRole,
                     f"{tr(capability.title)} · {disclosure}")
        item.setData(0, Qt.ItemDataRole.AccessibleDescriptionRole,
                     f"{description} · {self._state_text(capability)}" +
                     (" · " + tr("Ctrl+Space toggles this setting.") if capability.toggle is not None else ""))

    def refresh_states(self) -> None:
        geometry_changed = False
        for item, capability in self._records:
            before = (item.childCount(), item.isExpanded(), self.register.itemWidget(item, 0))
            changed = self._shape_row(item, capability)
            geometry_changed |= (changed is True or before != (
                item.childCount(), item.isExpanded(), self.register.itemWidget(item, 0)))
            state = self._state_text(capability)
            self._set_accessible_text(item, capability)
            if capability is self._active_capability:
                self.state_line.setText(state)
                self.specimen.refresh()
        self.register.viewport().update()
        with QSignalBlocker(self.register):
            if self.inline_rows:
                for item, capability in self._records:
                    visible = (is_available(capability.controls)
                               and (self._visible_keys is None or capability.key in self._visible_keys))
                    geometry_changed |= item.isHidden() == visible
                    item.setHidden(not visible)
            else:
                for root, records in self._group_roots:
                    for item, capability in records:
                        hidden = not is_available(capability.controls)
                        geometry_changed |= item.isHidden() != hidden
                        item.setHidden(hidden)
            for root, records in self._group_roots:
                hidden = not any(not item.isHidden() for item, _ in records)
                geometry_changed |= root.isHidden() != hidden
                root.setHidden(hidden)
        if geometry_changed:
            self._schedule_adapt()

    def _schedule_adapt(self, *, content_changed=True):
        if self._fitting_controls:
            return
        self._column_content_dirty |= content_changed
        # A width change alone is caught by _fit_register's own width check; marking the
        # register dirty for every child resize fitted it seven times per first visit.
        self._register_layout_dirty |= content_changed
        if self._adapting:
            return
        self._adapt_dirty = True
        if not self.isVisible() or self._adapt_timer.isActive():
            return
        self._adapt_timer.start(0)

    def settle_hidden(self) -> None:
        """Adapt and measure this page while it is hidden, as its first show would.

        The caller has already given the page its geometry. Qt still delivers the deferred resize
        events when the page shows; they carry no old size, and at the adapted width they are
        ignored, so the first visit finds nothing left to do."""
        self._settling = True
        try:
            self._adapt_active_controls()
        finally:
            self._settling = False

    def _first_delivery_at_adapted_width(self, event) -> bool:
        return not event.oldSize().isValid() and self._adapted_width == self.width()

    def set_visible_keys(self, keys: set[str] | None) -> None:
        """Show one view of the register while keeping each capability's controls mounted once."""
        self._visible_keys = None if keys is None else set(keys)
        active = self._active_capability
        if active is not None and self._visible_keys is not None and active.key not in self._visible_keys:
            self._close_drawer()
        self.refresh_states()

    def refresh_availability(self, controls: QWidget) -> None:
        if self.always_open:
            self.refresh_states()
            return
        active = self._active_capability
        inline = next((self._inline_controls.get(item) for item, capability in self._records
                       if capability.controls is controls), None)
        if inline is not None and inline[0].control is controls:
            controls.setVisible(is_available(controls))
        elif active is not None and active.controls is controls:
            self._apply_availability(active)
        else:
            controls.hide()
        self.refresh_states()

    def _apply_availability(self, capability) -> None:
        available = is_available(capability.controls)
        capability.controls.setVisible(available)
        self.unavailable_note.setVisible(not available)

    def _activate_current(self) -> None:
        if self.always_open:
            return
        # Keep the pressed row in place until Qt delivers itemClicked on release.
        if self.register._mouse_selection:
            return
        self.register.setAnimated(motion.should_animate(self.register))
        item = self.register.currentItem()
        capability = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(capability, Capability):
            return
        self._shape_row(item, capability)
        if item.data(0, Qt.ItemDataRole.UserRole + 3) is None:
            self._close_drawer()
            return
        detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3) if self.inline_rows else None
        if self.inline_rows:
            if self._inline_detail_item is not None and self._inline_detail_item is not detail_item:
                old_container = self._inline_detail_containers[self._inline_detail_item]
                old_container.layout().removeWidget(self.detail)
                self.detail.setParent(self)
                self.detail.hide()
            self._inline_detail_item = detail_item
        if capability is not self._active_capability:
            self._selection_changed = self.register._mouse_selection and self._sheet_open
            self._adapt_timer.stop()
            self._pending_reveal = None
            self._drawer_key = None
            self._on_select(capability.key)
        while self.detail_content_layout.count():
            old_widget = self.detail_content_layout.itemAt(0).widget()
            if old_widget is not None:
                self.detail_content_layout.removeWidget(old_widget)
                old_widget.setParent(self)
                old_widget.hide()
            else:
                widgets.take_widget(self.detail_content_layout)
        self.detail_heading.setText(tr(capability.title))
        self.detail_hint.hide()
        self.state_line.setText(self._state_text(capability))
        self.scope_line.setText(tr(capability.scope))
        self.outcome_line.setText(capability.description)
        self.specimen.kind = capability.specimen
        self.specimen.state = lambda capability=capability: self._state_text(capability)
        self.specimen.sample = capability.sample
        self.specimen.values = capability.specimen_values
        self.specimen.setVisible(capability.key in {"phone-zone", "crossing-design", "return-home"})
        self.specimen.refresh()
        if capability.key in feature_previews.PICTURES:
            if capability.key not in self._feature_pictures:
                self._feature_pictures[capability.key] = feature_previews.picture(capability.key)
            picture = self._feature_pictures[capability.key]
            self.detail_content_layout.addWidget(picture)
            picture.show()
        self.detail_content_layout.addWidget(capability.controls)
        self._active_capability = capability
        detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3)
        if detail_item is not None:
            # Index widgets stay owned by one row; only ordinary layouts share the detail.
            self.register.itemWidget(detail_item, 0).layout().addWidget(self.detail)
            self.detail.show()
        for other_item, other in self._records:
            if other is not capability:
                other_item.setExpanded(False)
        item.setExpanded(self._sheet_open)
        if self._sheet_open:
            self._drawer_key = capability.key
        self._apply_availability(capability)
        self._reveal_detail = bool(self._selection_reveal)
        if self._reveal_detail:
            self._open_sheet()
        self.updateGeometry()
        self._schedule_adapt()
        self._bind_live_refresh(capability.controls, item, capability)
        self._sync_disclosures()

    def _bind_live_refresh(self, root, item, capability):
        from PySide6.QtWidgets import QAbstractButton, QComboBox, QLineEdit, QSlider, QSpinBox

        def refresh(*_):
            if not self.isAncestorOf(root):
                return
            geometry_changed = self._shape_row(item, capability)
            state = self._state_text(capability)
            self._set_accessible_text(item, capability)
            if capability is self._active_capability:
                self.state_line.setText(state)
                self.specimen.refresh()
            self.register.viewport().update()
            # LayoutRequest already detects changed content hints. A value-only change
            # (for example Light/Dark) must not refit every retained Design control.
            if geometry_changed is not False:
                self._schedule_adapt()

        for control in (root, *root.findChildren(QWidget)):
            if control.property("ledger_refresh_bound"):
                continue
            if isinstance(control, QAbstractButton):
                control.toggled.connect(refresh)
            elif isinstance(control, QComboBox):
                control.currentIndexChanged.connect(refresh)
            elif isinstance(control, QLineEdit):
                control.textChanged.connect(refresh)
            elif isinstance(control, (QSlider, QSpinBox)):
                control.valueChanged.connect(refresh)
            else:
                continue
            control.setProperty("ledger_refresh_bound", True)

    def _activate_detail_tree(self):
        for widget in (self, self.detail, *self.detail.findChildren(QWidget)):
            if widget is not None and widget.layout() is not None:
                widget.layout().activate()

    def _adapt_active_controls(self):
        if self._adapting or not (self.isVisible() or self._settling):
            return
        self._adapting = True
        self._fitting_controls = True
        self._fitting_content_changed = self._column_content_dirty
        self._column_content_dirty = False
        try:
            self._fit_active_controls()
        finally:
            # Every watched widget, the register's rows included: a row whose hint was never
            # recorded read as new content on its first layout request after each pass, which
            # is what made a first visit adapt two or three times.
            viewport = self.register.viewport()
            for widget in (self, *self.findChildren(QWidget)):
                if widget is not viewport and widget.isVisibleTo(self) and widget.layout() is not None:
                    widget._ledger_layout_hint = self._content_size_hint(widget)
            self._fitting_controls = False
            self._fitting_content_changed = False
            self._adapting = False
            self._adapt_dirty = False
            self._adapted_width = self.width()

    def refit(self):
        """Measure every row again, for a heading whose own content changed (a Same marker)."""
        self._register_layout_dirty = True
        self._fit_register()
        self._fit_active_controls()

    def _fit_active_controls(self):
        capability = self._active_capability
        if capability is None:
            self._fit_document()
            return
        self._fit_register()
        root = capability.controls
        try:
            import shiboken6
            if not shiboken6.isValid(root) or root.parentWidget() is not self.detail_content:
                return
        except ImportError:
            if root.parentWidget() is not self.detail_content:
                return
        self._activate_detail_tree()
        if root.layout() is not None:
            root.layout().activate()
        for control in (root, *root.findChildren(QWidget)):
            if control is not root and not control.isVisibleTo(root):
                continue
            adapt = getattr(control, "adapt_to_width", None)
            if callable(adapt):
                adapt(control.width())
        for control in reversed((self.detail, *self.detail.findChildren(QWidget))):
            if control.layout() is not None:
                control.layout().invalidate()
        self.detail_content.setMinimumHeight(0)
        self._activate_detail_tree()
        # Clear wrapping minima left by a longer or narrower inspector owner.
        widgets.fit_height_for_width(self.detail)
        self._fit_document()
        if self._reveal_detail:
            self._reveal_detail = False
            if self._narrow:
                self._scroll_page_to_detail()
        target, self._pending_reveal = self._pending_reveal, None
        if target is not None:
            QTimer.singleShot(1, lambda widget=target: self._ensure_visible_in_page(widget))

    def _fit_register(self):
        width = max(1, self.register.viewport().width())
        if self._register_fit_width == width and not self._register_layout_dirty:
            return
        self.register.setColumnWidth(0, width)
        total_height = 8
        for root, _records in self._group_roots:
            if root.isHidden():
                continue
            # A group heading carrying a Same marker wraps at narrow widths, so it is measured.
            header = self.register.itemWidget(root, 0)
            height = 36
            if header is not None and header.layout() is not None:
                header.layout().activate()
                # The wrapped height alone under-reports a row that wraps beside a fixed chip.
                height = max(36, header.sizeHint().height(), header.minimumSizeHint().height(),
                             header.heightForWidth(width) if header.hasHeightForWidth() else 0)
            root.setSizeHint(0, QSize(width, height))
            total_height += height
        note_metrics = QFontMetrics(theme.font(tokens.TYPE["note"], 400))
        title_metrics = QFontMetrics(theme.font(tokens.TYPE["body"], 600))
        for item, capability in self._records:
            self._shape_row(item, capability)
            if item.isHidden():
                continue
            inline = self._inline_controls.get(item)
            if inline is not None:
                row_height = max(inline[0].row_height(width), inline[0].sizeHint().height())
                item.setSizeHint(0, QSize(width, row_height))
                total_height += row_height
                continue
            if self.always_open:
                header = self._flat_headers[item]
                header.layout().activate()
                row_height = header.row_height(width)
                item.setSizeHint(0, QSize(width, row_height))
                total_height += row_height
                detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3)
                if detail_item is not None:
                    container = self._inline_detail_containers[detail_item]
                    container.setMaximumHeight(16777215)
                    container.resize(width, max(1, container.height()))
                    container.layout().activate()
                    for control in (capability.controls, *capability.controls.findChildren(QWidget)):
                        adapt = getattr(control, "adapt_to_width", None)
                        if callable(adapt) and control.isVisibleTo(container):
                            adapt(control.width())
                    widgets.fit_height_for_width(container)
                    # Preferred text wrapping can exceed the height at the allocated width.
                    natural = (container.heightForWidth(width) if container.hasHeightForWidth()
                               else container.sizeHint().height())
                    height = max(natural, container.minimumSizeHint().height())
                    container.setFixedHeight(height)
                    detail_item.setSizeHint(0, QSize(width, height))
                    total_height += height
                continue
            text_width = round(_DisclosureDelegate.reading_rect(QRectF(0, 0, width, ROOMY_ROW_HEIGHT), capability).width())
            title_height = title_metrics.height()
            summary_height = note_metrics.boundingRect(
                0, 0, text_width, 10000, int(Qt.TextFlag.TextWordWrap), capability.description).height()
            state = self._state_text(capability)
            stacked_state = width < 640 and not (capability.toggle is not None and state in (tr("On"), tr("Off")))
            toggle_height = 38 if _DisclosureDelegate.toggle_needs_line(
                QRectF(0, 0, width, ROOMY_ROW_HEIGHT), capability) else 0
            text_height = title_height + NARROW_TEXT_GAP + summary_height
            row_height = max(ROOMY_ROW_HEIGHT,
                             16 + text_height + (PILL_SIZE[1] + 16 if stacked_state else 0) + toggle_height,
                             PILL_SIZE[1] + 16)
            item.setText(0, tr(capability.title))
            item.setSizeHint(0, QSize(width, row_height))
            total_height += row_height
            if not item.isExpanded():
                continue
            detail_item = item.data(0, Qt.ItemDataRole.UserRole + 3)
            detail_width = width
            self.detail.resize(detail_width, max(1, self.detail.height()))
            self.detail.layout().activate()
            self._activate_detail_tree()
            detail_height = max(self.detail.sizeHint().height(), self.detail.minimumSizeHint().height())
            if detail_item is not None:
                self.detail.setFixedHeight(detail_height)
                self.register.itemWidget(detail_item, 0).setFixedHeight(detail_height)
                detail_item.setSizeHint(0, QSize(width, detail_height))
                total_height += detail_height
        self.register.doItemsLayout()
        pending = [self.register.topLevelItem(index) for index in range(self.register.topLevelItemCount())]
        content_height = 0
        while pending:
            item = pending.pop()
            if item.isHidden():
                continue
            content_height = max(content_height, self.register.visualItemRect(item).bottom() + 1)
            if item.isExpanded():
                pending.extend(item.child(index) for index in range(item.childCount()))
        content_height += self.register.verticalScrollBar().value() + 2 * self.register.frameWidth()
        self._register_height = max(140, total_height, content_height)
        self._place_header_toggles()
        groups = []
        for item, _capability in self._records:
            groups.append(self.register.itemWidget(item, 0))
            groups.extend(self.register.itemWidget(item.child(index), 0)
                          for index in range(item.childCount()))
        widgets.order_tab_groups(groups)
        # ColumnFit asks for this measurement several times while settling one page.
        # Content/visibility changes invalidate it through the adaptation scheduler.
        self._register_fit_width = width
        self._register_fit_drawer = self._drawer_signature()
        self._register_layout_dirty = False

    def _drawer_signature(self):
        """What the drawer contributes to the register's rows: its owner and its measured heights."""
        active = self._active_capability
        return (active.key if active is not None else None, self.detail.height(),
                self.detail.sizeHint().height(), self.detail.minimumSizeHint().height())

    def _fit_document(self):
        if self.intro_note.hasHeightForWidth() and self.width() > 0:
            note_width = min(self.width(), self.intro_note.maximumWidth())
            note_height = self.intro_note.heightForWidth(max(1, note_width))
            self.intro_note.setMinimumHeight(note_height)
            # A closed drawer leaves the register fixed-height in the narrow layout, so the
            # spare page height would otherwise all go to this wrapped label.
            self.intro_note.setMaximumHeight(note_height)
        self.detail.setMinimumHeight(0)
        self.detail.setMaximumHeight(16777215)
        self.detail.layout().activate()
        natural_height = self.detail.sizeHint().height()
        if self.detail.hasHeightForWidth() and self.detail.width() > 0:
            # Mixed layouts may offer a smaller wrapped height than the preferred height
            # of a non-wrapping child, such as a newly stacked group of transfer actions.
            natural_height = max(natural_height, self.detail.heightForWidth(self.detail.width()))
        detail_height = max(natural_height, self.detail.minimumSizeHint().height())
        self.detail.setFixedHeight(detail_height)
        widgets.fit_height_for_width(self.detail)
        # A drawer's new owner or height changes its row without changing viewport width.
        if self._drawer_signature() != self._register_fit_drawer:
            self._register_layout_dirty = True
        self._fit_register()
        self.register.setFixedHeight(self._register_height)
        self.register_column.setFixedHeight(self._register_height)
        self._notify_column_fit()

    def natural_height(self) -> int:
        layout = self.layout()
        margins = layout.contentsMargins()
        overhead = margins.top() + margins.bottom()
        visible = 0
        width = max(1, self.width())
        for index in range(layout.count()):
            widget = layout.itemAt(index).widget()
            if self.inline_rows and widget is self.register_column:
                continue
            if widget is None or widget.isHidden():
                continue
            visible += 1
            if widget is self.register_column:
                continue
            overhead += (widget.heightForWidth(width) if widget.hasHeightForWidth()
                         else widget.sizeHint().height())
        overhead += max(0, visible - 1) * layout.spacing()
        reg_height = self._register_shown_height()
        return overhead + reg_height

    def _register_shown_height(self) -> int:
        """Stacked pages scroll the whole document rather than a shortened inner list."""
        return self._register_height

    def _notify_column_fit(self) -> None:
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea) and hasattr(parent, "column_fit"):
                if not self._adapting or self._fitting_content_changed:
                    parent.column_fit.invalidate()
                if not self._adapting or not self._fitting_content_changed:
                    parent.column_fit.fit()
                break
            parent = parent.parentWidget()

    def _scroll_page_to_detail(self) -> None:
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea) and parent.widget() is not None:
                top = self.detail.mapTo(parent.widget(), self.detail.rect().topLeft()).y()
                bar = parent.verticalScrollBar()
                bar.setValue(min(bar.maximum(), max(0, top - 16)))
                break
            parent = parent.parentWidget()

    def _open_item(self, item, _column):
        if self.always_open:
            return
        if isinstance(item.data(0, Qt.ItemDataRole.UserRole), Capability):
            capability = item.data(0, Qt.ItemDataRole.UserRole)
            self._shape_row(item, capability)
            if item.data(0, Qt.ItemDataRole.UserRole + 3) is None:
                item.setExpanded(False)
                return
            if capability is not self._active_capability:
                self.register._mouse_selection = False
                self._activate_current()
                self._selection_changed = True
            if self._selection_changed:
                self._selection_changed = False
                self._open_sheet()
                self._sync_disclosures()
                if self._narrow:
                    self._scroll_page_to_detail()
                return
            if self._sheet_open and self._drawer_key == capability.key:
                self._close_drawer()
                return
            for row, other in self._records:
                if other is not capability:
                    self._update_disclosure(row, False)
            self._reveal_detail = True
            self._open_sheet()
            self._update_disclosure(item, self._sheet_open)
            if self._narrow:
                self._scroll_page_to_detail()

    def _update_disclosure(self, item, expanded):
        capability = item.data(0, Qt.ItemDataRole.UserRole)
        item.setData(0, Qt.ItemDataRole.UserRole + 1, bool(expanded))
        self._set_accessible_text(item, capability)

    def _sync_disclosures(self):
        current = self.register.currentItem()
        expanded = current if self._sheet_open else None
        for item, _capability in self._records:
            self._update_disclosure(item, item is expanded)

    def _open_sheet(self):
        if self._active_capability is None:
            return
        self.register.setAnimated(motion.should_animate(self.register))
        if self.register.currentItem().data(0, Qt.ItemDataRole.UserRole + 3) is None:
            self._sheet_open = False
            self._reveal_detail = False
            self._sync_disclosures()
            return
        if not self._sheet_open and self._drawer_key == self._active_capability.key:
            self._on_select(self._active_capability.key)
        self._sheet_open = True
        self._drawer_key = self._active_capability.key
        self._apply_pane_visibility()
        item = self.register.currentItem()
        if item is not None:
            item.setExpanded(True)
        self._schedule_adapt()

    def _apply_pane_visibility(self):
        self.register_column.setVisible(True)
        self.detail_column.hide()
        self.splitter.hide()

    def _close_drawer(self):
        self.register.setAnimated(motion.should_animate(self.register))
        self._on_select(None)
        if self._active_capability is not None:
            item = next((row for row, capability in self._records
                         if capability is self._active_capability), None)
            if item is not None:
                self._update_disclosure(item, False)
        self._sheet_open = False
        for item, _capability in self._records:
            item.setExpanded(False)
        self._schedule_adapt()

    def collapse_all(self):
        if self.always_open:
            return
        if self._sheet_open:
            self._close_drawer()
        elif self._active_capability is not None:
            self._on_select(None)
        self._selection_changed = False
        for item, _capability in self._records:
            self._update_disclosure(item, False)

    def schedule_fit(self, reveal_widget=None):
        if reveal_widget is not None:
            self._pending_reveal = reveal_widget
        self._schedule_adapt()

    def _ensure_visible_in_page(self, widget):
        if callable(widget):
            widget = widget()
        if widget is None:
            return
        try:
            import shiboken6
            if not shiboken6.isValid(widget):
                return
        except ImportError:
            pass
        capability = self._active_capability
        root = self if self.always_open else capability.controls if capability is not None else None
        if root is None or not widget.isVisible():
            return
        if not self.always_open and root.parentWidget() is not self.detail_content:
            return
        child = widget
        while child is not None and child is not root:
            child = child.parentWidget()
        if child is not root:
            return
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                if parent.widget() is not None and parent.widget().layout() is not None:
                    parent.widget().layout().activate()
                QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                parent.ensureWidgetVisible(widget, 0, 0)
            parent = parent.parentWidget()

    def _show_register(self):
        if self._sheet_open:
            self._close_drawer()
        self._apply_pane_visibility()
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.verticalScrollBar().setValue(0)
                break
            parent = parent.parentWidget()
        if self.register.currentItem() is not None:
            self.register.scrollToItem(self.register.currentItem())
        self.register.setFocus()

    @theme.qt_override
    def eventFilter(self, watched, event):
        if getattr(self, '_retired', False):
            return False
        visibility_changed = False
        if (isinstance(watched, QWidget)
                and event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent)):
            hidden = watched.isHidden()
            # Internal Qt widgets can acquire a new Python wrapper between events.
            visibility_changed = watched.property("_ledger_explicit_hidden") != hidden
            watched.setProperty("_ledger_explicit_hidden", hidden)
        if (event.type() == QEvent.Type.FocusIn and self.always_open
                and isinstance(watched, QWidget)):
            QTimer.singleShot(0, self, lambda widget=watched: self._ensure_visible_in_page(widget))
        if event.type() == QEvent.Type.ChildAdded:
            child = event.child()
            if isinstance(child, QWidget):
                child.setProperty("_ledger_explicit_hidden", child.isHidden())
            child.installEventFilter(self)
        if self._fitting_controls:
            return super().eventFilter(watched, event)
        # Height fitting resizes its own controls; only a new width requires another fit.
        if (event.type() == QEvent.Type.Resize
                and event.size().width() != event.oldSize().width()
                and not self._first_delivery_at_adapted_width(event)):
            self._schedule_adapt(content_changed=False)
        if event.type() == QEvent.Type.LayoutRequest:
            if watched is self.register.viewport():
                # Index widgets report their own content changes; the viewport has no layout
                # and rescanning all its rows duplicates those measurements.
                return super().eventFilter(watched, event)
            if isinstance(watched, QWidget) and not watched.isVisibleTo(self):
                return super().eventFilter(watched, event)
            previous = getattr(watched, "_ledger_layout_hint", None)
            hint = self._content_size_hint(watched, previous)
            # Fitting posts layout requests too; only changed content needs another pass.
            if hint != previous:
                watched._ledger_layout_hint = hint
                self._schedule_adapt()
        elif visibility_changed or event.type() in (QEvent.Type.ChildAdded, QEvent.Type.ChildRemoved):
            self._schedule_adapt()
        return super().eventFilter(watched, event)

    @staticmethod
    def _content_size_hint(widget, previous=None):
        children = widget.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
        result = []
        for index, child in enumerate((widget, *children)):
            # A fit can allocate index widgets after its hint snapshot. Compare content
            # at the original width; Resize already schedules fits for changed widths.
            width = previous[index][2] if previous is not None and index < len(previous) else child.width()
            result.append((child.sizeHint(), child.minimumSizeHint(), width,
                           child.heightForWidth(width) if child.hasHeightForWidth() else -1))
        return result

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        # An ancestor becoming visible does not change the retained controls' geometry.
        # Explicit child visibility, content and width changes still mark the page dirty.
        if self._adapt_dirty:
            self._schedule_adapt(content_changed=False)

    @theme.qt_override
    def hideEvent(self, event):
        self._adapt_timer.stop()
        super().hideEvent(event)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() == event.oldSize().width():
            return
        threshold = 760 if not self._narrow else 784
        narrow = self.width() < threshold
        self._narrow = narrow
        self.detail.layout().setContentsMargins(24, 10, 24, 10)
        self._apply_pane_visibility()
        if not self._first_delivery_at_adapted_width(event):
            self._schedule_adapt(content_changed=False)

FeatureLedgerPage = CapabilityLedgerPage
