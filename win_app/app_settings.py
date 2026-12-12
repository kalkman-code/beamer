"""Compact App properties, retaining the ledger's search and availability records."""

from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QAbstractButton, QComboBox, QLabel, QSizePolicy, QBoxLayout

import feature_ledger
import widgets
import theme
import tokens
from core.i18n import tr
from core.row_descriptions import SETTINGS_CAPTION_MINIMUM, SETTINGS_CONTROL_GAP, SETTINGS_ROW_HEIGHT, setting_header_width


class PropertyRow(QWidget):
    def __init__(self, title, control, help_text=""):
        super().__init__()
        self.setProperty("vernier", "plain")
        self.heading = widgets.label(tr(title), "body")
        self.heading.setFont(theme.font(theme.TYPE["body"], 600))
        self.help = help_text if isinstance(help_text, (QLabel, widgets.SameMarker)) else widgets.label(tr(help_text), "note", wrap=True)
        self.control = control
        self.reading = QWidget()
        self.reading.setProperty("vernier", "plain")
        words = QVBoxLayout(self.reading)
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(8)
        words.addWidget(self.heading)
        words.addWidget(widgets.detach_widget(self.help))
        if isinstance(self.help, QLabel):
            self.help.setVisible(bool(self.help.text()))
        self.reading.setMinimumWidth(SETTINGS_CAPTION_MINIMUM)
        reading_policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        reading_policy.setHeightForWidth(True)
        self.reading.setSizePolicy(reading_policy)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.header = QWidget()
        self.header.setProperty("vernier", "plain")
        self.header.setMinimumHeight(SETTINGS_ROW_HEIGHT)
        outer.addWidget(self.header)
        line = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.header)
        self.line = line
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(SETTINGS_CONTROL_GAP)
        line.addWidget(self.reading, 1, Qt.AlignmentFlag.AlignVCenter)
        self.holder = widgets.SettingValuePill(control)
        line.addWidget(self.holder, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        outer.addWidget(self.holder.details)
        self.setMinimumHeight(SETTINGS_ROW_HEIGHT)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        if isinstance(control, widgets.Switch):
            control.setText("")
            control.setFixedWidth(44)
        elif isinstance(control, QComboBox):
            control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            control.setMinimumWidth(88)
            control.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        control.setAccessibleName(tr(title))
        if self.holder.summary is not None:
            self.holder.summary.setAccessibleName(tr(title))
        control.setAccessibleDescription(self.help.text() if isinstance(self.help, QLabel) else '')
        self.heading.setBuddy(control)

    @theme.qt_override
    def heightForWidth(self, width):
        pill = self.holder.sizeHint()
        narrow = self._stacks(width, pill.width())
        available = max(SETTINGS_CAPTION_MINIMUM, width if narrow else width - pill.width() - SETTINGS_CONTROL_GAP)
        heights = [(label.heightForWidth(min(available, label.maximumWidth())) if label.hasHeightForWidth() else label.sizeHint().height())
                   for label in (self.heading, self.help) if not label.isHidden()]
        words = sum(heights) + 8 * max(0, len(heights) - 1)
        header = max(SETTINGS_ROW_HEIGHT, words + self.line.spacing() + pill.height() if narrow
                     else max(words, pill.height()))
        details = self.holder.details
        extra = (details.heightForWidth(width) if details.hasHeightForWidth() else details.sizeHint().height()
                 ) if not details.isHidden() else 0
        return header + extra

    def _stacks(self, width, control_width):
        caption_width = self.heading.fontMetrics().horizontalAdvance(self.heading.text())
        return width < setting_header_width(caption_width, control_width)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self._stacks(event.size().width(), self.holder.sizeHint().width())
        self.line.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        self.line.setAlignment(self.holder, Qt.AlignmentFlag.AlignRight)

    @theme.qt_override
    def sizeHint(self):
        return QSize(0, self.heightForWidth(max(320, self.width())))

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, 30)


class UpdateStatus(widgets._ReadingLabel):
    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("vernier", "note")
        self.setWordWrap(True)
        self.setMaximumWidth(tokens.READING_WIDTH)
        self.hide()

    def setText(self, text):
        super().setText(text)
        self.setVisible(bool(text))


def block(rows, extras=()):
    result = QWidget()
    result.setProperty("vernier", "plain")
    result.rows = rows
    layout = QVBoxLayout(result)
    layout.setContentsMargins(round(tokens.CARD_PADDING), 0, round(tokens.CARD_PADDING), 0)
    layout.setSpacing(4)
    for row in rows:
        layout.addWidget(row)
    for extra in extras:
        layout.addWidget(widgets.detach_widget(extra), 0, Qt.AlignmentFlag.AlignLeft if isinstance(extra, QLabel) else Qt.AlignmentFlag.AlignRight)
    return result


class AppSettingsPage(feature_ledger.CapabilityLedgerPage):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.register.setItemDelegate(_AppDelegate(self.register))

    def _shape_row(self, item, capability):
        if self.register.itemWidget(item, 0) is capability.controls:
            return
        detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
        if detail is not None:
            self._inline_detail_containers.pop(detail, None)
            item.removeChild(detail)
            item.setData(0, Qt.ItemDataRole.UserRole + 3, None)
        self.register.setItemWidget(item, 0, capability.controls)
        item.setData(0, Qt.ItemDataRole.UserRole + 4, True)
        capability.controls.show()

    def _fit_register(self):
        width = max(1, self.register.viewport().width())
        self.register.setColumnWidth(0, width)
        total = 8
        for root, records in self._group_roots:
            root.setHidden(all(item.isHidden() for item, _capability in records))
            if not root.isHidden():
                total += 36
        groups = []
        for item, capability in self._records:
            if item.isHidden():
                continue
            view = capability.controls
            view.resize(width, view.height())
            view.layout().activate()
            for row in getattr(view, 'rows', ()):
                widgets.fit_height_for_width(row.reading)
                row.setFixedHeight(row.heightForWidth(max(1, row.width())))
            view.layout().activate()
            height = max(view.layout().totalHeightForWidth(width), view.layout().sizeHint().height(), 48)
            view.setFixedHeight(height)
            item.setSizeHint(0, QSize(width, height))
            total += height
            groups.append(view)
        self.register.doItemsLayout()
        self._register_height = max(140, total)
        widgets.order_tab_groups(groups)


class _AppDelegate(feature_ledger._DisclosureDelegate):
    @theme.qt_override
    def sizeHint(self, option, index):
        hint = index.data(Qt.ItemDataRole.SizeHintRole)
        return hint if isinstance(hint, QSize) else super().sizeHint(option, index)
