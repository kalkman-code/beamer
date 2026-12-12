"""Crossing scopes laid out in wrapping rows, with no elided selection."""

from PySide6.QtCore import QSize, Signal
from PySide6.QtWidgets import QSizePolicy

import theme
import widgets


class TargetChoice(widgets._SegmentedView):
    changed = Signal(object)
    gap = 8

    def __init__(self):
        super().__init__()
        self.choices = []
        self._buttons = {}
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
        policy.setVerticalPolicy(QSizePolicy.Policy.Fixed)
        self.setSizePolicy(policy)

    def _choose(self, value):
        self.set_value(value)
        self.changed.emit(value)

    @property
    def value(self):
        return next((value for value, button in self._buttons.items() if button.isChecked()), "default")

    def set_value(self, value):
        if value not in self._buttons:
            value = "default"
        for key, button in self._buttons.items():
            button.setChecked(key == value)

    def set_choices(self, choices):
        if choices == self.choices:
            return
        selected = self.value
        for button in self.buttons:
            button.hide()
            button.deleteLater()
        self.choices = list(choices)
        self._buttons = {}
        for value, title in choices:
            button = widgets.ActionButton(title, self)
            button.setMinimumHeight(widgets.MIN_TARGET)
            button.setProperty("vernier", "choice")
            button.setCheckable(True)
            button.setAccessibleName(title)
            button.clicked.connect(lambda _checked=False, target=value: self._choose(target))
            self._buttons[value] = button
            button.show()
        self.buttons = list(self._buttons.values())
        self.set_value(selected)
        self.refresh_fonts()

    def refresh_fonts(self):
        self.updateGeometry()
        self._place_buttons()

    def _rows(self, width):
        row = []
        used = 0
        for button in self.buttons:
            button_width = min(width, max(1, button.sizeHint().width()))
            if row and used + self.gap + button_width > width:
                yield row
                row, used = [], 0
            used += (self.gap if row else 0) + button_width
            row.append((button, button_width, max(widgets.MIN_TARGET, button.heightForWidth(button_width))))
        if row:
            yield row

    @theme.qt_override
    def heightForWidth(self, width):
        heights = [max(item[2] for item in row) for row in self._rows(max(1, width))]
        return sum(heights) + self.gap * max(0, len(heights) - 1)

    @theme.qt_override
    def sizeHint(self):
        return QSize(360, widgets.MIN_TARGET)

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, widgets.MIN_TARGET)

    def _place_buttons(self):
        top = 0
        for row in self._rows(max(1, self.width())):
            height = max(item[2] for item in row)
            left = 0
            for button, width, _height in row:
                button.setGeometry(left, top, width, height)
                left += width + self.gap
            top += height + self.gap
