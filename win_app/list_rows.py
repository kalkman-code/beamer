"""Apply shared setting rows to legacy controls on list pages."""

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QPainter, QColor
from PySide6.QtWidgets import (QBoxLayout, QCheckBox, QComboBox, QGridLayout, QLabel, QLayout, QLineEdit, QPlainTextEdit,
                               QScrollBar, QSlider, QStyle, QStyleOptionSlider, QTextEdit, QWidget)

import app_settings
import feature_ledger
import machines_win
import widgets
import theme


class QuietScrollBar(QScrollBar):
    """Keep the page edge quiet until the reader scrolls or points at its scroll bar."""

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Vertical, parent)
        self._active = False
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(450)
        self._idle.timeout.connect(self._rest)
        self.valueChanged.connect(self._moving)

    def _moving(self, _value):
        self._active = True
        self._idle.start()
        self.update()

    def _rest(self):
        self._active = False
        self.update()

    @theme.qt_override
    def paintEvent(self, event):
        if self.property("visible_at_rest") or self._active or self.underMouse():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor(theme.colour("ground")))
            if self.property("overview_scroll_cue") and self.maximum() > self.minimum():
                option = QStyleOptionSlider()
                self.initStyleOption(option)
                handle = self.style().subControlRect(
                    QStyle.ComplexControl.CC_ScrollBar, option, QStyle.SubControl.SC_ScrollBarSlider, self)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(theme.colour("edge")))
                painter.drawRoundedRect(QRectF(self.width() - 6, handle.top() + 2, 3,
                                               max(8, handle.height() - 4)), 1.5, 1.5)
        finally:
            painter.end()

    @theme.qt_override
    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    @theme.qt_override
    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)


def balance_switches(root):
    for control in root.findChildren(QWidget):
        if not isinstance(control, (widgets.Switch, QCheckBox, QComboBox, QSlider)):
            continue
        if control.isHidden():
            continue
        parent = control.parentWidget()
        managed = False
        while parent is not None:
            # Computer cards own their action groups; a second form-row pass splits them apart.
            if isinstance(parent, machines_win.PeerRow) and not parent._phone:
                groups = (getattr(parent, '_computer_primary', None),
                          getattr(parent, '_computer_secondary', None),
                          getattr(parent, '_computer_actions', None))
                if any(group is not None and group.isAncestorOf(control) for group in groups):
                    managed = True
                    break
            if isinstance(parent, (widgets.FormRow, app_settings.PropertyRow,
                                   widgets.SettingValuePill, feature_ledger._InlineCapabilityRow)) or parent.property("balanced_value_well"):
                managed = True
                break
            parent = parent.parentWidget()
        if managed:
            continue
        parent = control.parentWidget()
        layout = parent.layout() if parent is not None else None
        slot = widgets.layout_slot(layout, control)
        if slot is None:
            continue
        owner, index = slot
        previous = owner.itemAt(index - 1).widget() if index else None
        if (isinstance(control, QSlider) and isinstance(previous, widgets.FormRow)
                and isinstance(previous.control, widgets.Figure)
                and previous.heading.text() == control.accessibleName()):
            widgets.delete_layout_item(owner.takeAt(index))
            previous._adapt()
            previous.holder.details.layout().addWidget(control)
            control.valueChanged.connect(previous.holder.refresh_value)
            continue
        label = _caption_label(root, control, owner, index)
        caption = (control.text() if isinstance(control, (widgets.Switch, QCheckBox)) else
                   label.text() if label is not None else control.accessibleName())
        if not caption:
            continue
        heading = label or widgets.label(caption, "body", wrap=True)
        if label is not None:
            label_slot = widgets.layout_slot(parent.layout(), label)
            if label_slot is not None:
                widgets.delete_layout_item(label_slot[0].takeAt(label_slot[1]))
            slot = widgets.layout_slot(parent.layout(), control)
            if slot is None:
                continue
            owner, index = slot
        position = owner.getItemPosition(index) if isinstance(owner, QGridLayout) else None
        stretch = owner.stretch(index) if isinstance(owner, QBoxLayout) else 0
        notes = ()
        following = owner.itemAt(index + 1).widget() if index + 1 < owner.count() else None
        next_control = owner.itemAt(index + 2).widget() if index + 2 < owner.count() else None
        if (isinstance(following, QLabel) and not following.isHidden()
                and not isinstance(next_control, (QComboBox, QLineEdit, QPlainTextEdit, QSlider, QTextEdit))
                and following.property("vernier") in {"note", "note-quiet"}):
            widgets.delete_layout_item(owner.takeAt(index + 1))
            notes = (following,)
        widgets.delete_layout_item(owner.takeAt(index))
        control.setAccessibleName(control.accessibleName() or caption)
        row = widgets.FormRow(heading, control, notes)
        row.setProperty("balanced_setting_rows", True)
        if position is not None:
            owner.addWidget(row, *position)
        else:
            owner.insertWidget(index, row, stretch)
        row._adapt()
        if isinstance(control, QSlider) and isinstance(owner, QBoxLayout):
            readout = owner.itemAt(index + 1).widget() if index + 1 < owner.count() else None
            if isinstance(readout, QLabel) and readout.property("vernier") == "readout":
                widgets.delete_layout_item(owner.takeAt(index + 1))
                row.holder.layout().addWidget(readout)
    for pill in root.findChildren(widgets.SettingValuePill):
        pill.refresh_value()


def _caption_label(root, control, layout, index):
    if isinstance(control, (widgets.Switch, QCheckBox)):
        return None
    for label in root.findChildren(QLabel):
        if label.buddy() is control:
            return label
    if index:
        previous = layout.itemAt(index - 1).widget()
        if isinstance(previous, QLabel) and previous.property("vernier") in {"body", "key", "note-quiet"}:
            return previous
    parent = layout.parent()
    if isinstance(parent, QLayout):
        for slot in range(1, parent.count()):
            if parent.itemAt(slot).layout() is layout:
                previous = parent.itemAt(slot - 1).widget()
                if isinstance(previous, QLabel):
                    return previous
    return None
