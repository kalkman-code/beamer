"""Ten responsive colour packs and a directly available custom editor."""

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QColorDialog, QComboBox, QDialog, QGridLayout, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from core import alpha as core_alpha
from core import colour_choices, colour_catalogue, custom_colours
from core.i18n import tr
import app_config
import theme
import tokens
import widgets


class _Swatch(QPushButton):
    def __init__(self, owner, value, title):
        super().__init__()
        self.owner, self.value, self.title = owner, value, title
        self.setCheckable(True)
        self.setMinimumSize(64, 84)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        accessible = core_alpha.titled(title) if value in core_alpha.PACKS else title
        self.setAccessibleName(accessible)
        self.setToolTip(accessible)
        self.clicked.connect(lambda: owner.choose(value))

    @theme.qt_override
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.owner.cycle(-1 if event.key() == Qt.Key.Key_Left else 1, self.value)
            event.accept()
            return
        super().keyPressEvent(event)

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        chip = QRectF(8, 5, max(1, self.width() - 16), 28)
        value = self.value
        colours = app_config.palette_colours(value)
        spec = custom_colours.parse(value) if value else None
        if spec is not None:
            x0, y0, x1, y1 = custom_colours.endpoints(chip.width(), chip.height(), spec["angle"])
            gradient = QLinearGradient(chip.x() + x0, chip.y() + y0, chip.x() + x1, chip.y() + y1)
        else:
            gradient = QLinearGradient(chip.left(), chip.top(), chip.right(), chip.top())
        for index, colour in enumerate(colours):
            gradient.setColorAt(index / max(1, len(colours) - 1), QColor(colour))
        if len(colours) == 1:
            gradient.setColorAt(1, QColor(colours[0]))
        painter.setBrush(gradient)
        painter.setPen(QPen(QColor(theme.colour("rule")), 1))
        painter.drawRoundedRect(chip, tokens.RADIUS["field"], tokens.RADIUS["field"])
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.isChecked():
            painter.setPen(QPen(QColor(theme.colour("ink")), 2))
            painter.drawRoundedRect(chip.adjusted(-3, -3, 3, 3), 6, 6)
        if widgets.focus_ring_visible(self):
            painter.setPen(QPen(QColor(theme.colour("signal")), 2))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)
        painter.setPen(QColor(theme.colour("ink" if self.isChecked() else "ink_2")))
        painter.setFont(theme.font(tokens.TYPE["small"], 600 if self.isChecked() else 400))
        painter.drawText(QRectF(0, 40, self.width(), 44),
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                         self.title)




def _gradient(rect, stops, angle):
    x0, y0, x1, y1 = custom_colours.endpoints(rect.width(), rect.height(), angle)
    gradient = QLinearGradient(rect.x() + x0, rect.y() + y0, rect.x() + x1, rect.y() + y1)
    for index, colour in enumerate(stops):
        gradient.setColorAt(index / max(1, len(stops) - 1), QColor(colour))
    if len(stops) == 1:
        gradient.setColorAt(1, QColor(stops[0]))
    return gradient


def pick_colour(parent, initial, title, on_change):
    """Open Qt's colour picker; `on_change` follows every colour shown. Returns hex or None."""
    start = QColor(initial) if QColor.isValidColorName(initial or "") else QColor("#ffffff")
    dialog = QColorDialog(start, parent)
    dialog.setWindowTitle(title)
    # Qt's own picker reports colours as they change, so the preview follows the pointer.
    dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
    dialog.currentColorChanged.connect(lambda colour: on_change(colour.name()))
    try:
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        return dialog.selectedColor().name() if accepted else None
    finally:
        dialog.deleteLater()


class ColourBand(QWidget):
    """The large live preview: the solid colour or the gradient at its angle, full card width."""

    HEIGHT = 72

    def __init__(self):
        super().__init__()
        self.stops, self.angle = ["#5fd4f4"], 0
        self.setMinimumHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(tr("Custom colour preview"))

    @theme.qt_override
    def sizeHint(self):
        return QSize(320, self.HEIGHT)

    def set_colour(self, stops, angle):
        self.stops, self.angle = list(stops), angle
        if len(self.stops) == 1:
            description = tr("Solid {colour}").format(colour=self.stops[0])
        else:
            description = tr("Gradient of {count} stops at {angle} degrees: {colours}").format(
                count=len(self.stops), angle=angle, colours=", ".join(self.stops))
        self.setAccessibleDescription(description)
        self.setToolTip(description)
        self.update()

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        radius = tokens.RADIUS["well"]
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.fillPath(path, _gradient(rect, self.stops, self.angle))
        painter.setPen(QPen(QColor(custom_colours.accent(self.stops[0], theme.is_dark())), 1))
        painter.drawPath(path)


class StopSwatch(QPushButton):
    """A stop's colour; clicking it, or Space or Enter, opens the colour picker."""

    def __init__(self, on_pick):
        super().__init__()
        self.colour = None
        self.setFixedSize(32, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(tr("Pick a colour"))
        self.clicked.connect(on_pick)

    def set_colour(self, colour):
        self.colour = colour
        self.update()

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        chip = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        if self.colour:
            painter.setBrush(QColor(self.colour))
            painter.setPen(QPen(QColor(theme.colour("edge")), 1))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(theme.colour("fault")), 1))
        painter.drawRoundedRect(chip, 5, 5)
        if not self.colour:
            painter.drawLine(chip.bottomLeft(), chip.topRight())
        if widgets.focus_ring_visible(self):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(theme.colour("signal")), 2))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)


class AngleDial(QWidget):
    """Shows the gradient's direction; click or drag to point it. The spin box beside it is the
    keyboard and screen-reader control, so the dial takes no focus."""

    def __init__(self, spin):
        super().__init__()
        self.spin = spin
        self.setFixedSize(32, 32)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr("Drag to set the gradient direction"))
        self.setAccessibleName(tr("Gradient direction"))
        spin.valueChanged.connect(lambda *_: self.update())

    def _point(self, position):
        centre = QRectF(self.rect()).center()
        dx, dy = position.x() - centre.x(), position.y() - centre.y()
        if abs(dx) < 1 and abs(dy) < 1:
            return
        self.spin.setValue(round(math.degrees(math.atan2(dy, dx))) % 360)

    @theme.qt_override
    def mousePressEvent(self, event):
        if self.isEnabled():
            self._point(event.position())
        event.accept()

    @theme.qt_override
    def mouseMoveEvent(self, event):
        if self.isEnabled() and event.buttons() & Qt.MouseButton.LeftButton:
            self._point(event.position())
        event.accept()

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        centre = rect.center()
        painter.setPen(QPen(QColor(theme.colour("rule")), 1.5))
        painter.drawEllipse(rect)
        radians = math.radians(self.spin.value())
        length = rect.width() / 2 - 4
        tip = QPointF(centre.x() + math.cos(radians) * length, centre.y() + math.sin(radians) * length)
        painter.setPen(QPen(QColor(theme.colour("ink")), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(centre, tip)
        painter.setBrush(QColor(theme.colour("ink")))
        painter.drawEllipse(tip, 2.5, 2.5)


class _Strip(QWidget):
    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.owner._layout_swatches()




class PaletteChoice:
    def __init__(self, groups, value, on_change, on_custom=None, on_packs=None):
        self.on_change, self.on_custom, self.on_packs = on_change, on_custom, on_packs
        self.packs = colour_catalogue.packs()
        self.values = tuple(key for _pack, _name, choices in self.packs for key, _title in choices)
        self._value = value
        self._mode = "packs" if value in self.values or not custom_colours.valid(value) else "custom"
        self._columns = None
        self.view = _Strip()
        self.view.owner = self
        self.view.setObjectName("effect_palette")
        widgets.prepare_dim(self.view)  # dimmed by set_enabled from click slots
        self.view.setProperty("vernier", "plain")
        self.view.setAccessibleName(tr("Colour"))
        row = QVBoxLayout(self.view)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.mode = widgets.Choice((("packs", tr("Colour packs")), ("custom", tr("Custom colour"))),
                                   2, self._mode, on_change=self.set_mode)
        self.mode.set_names(tr("Colour source"))
        row.addWidget(self.mode.view)
        self.pack_picker = QComboBox()
        self.pack_picker.setAccessibleName(tr("Colour packs"))
        self.pack_picker.setMaximumWidth(320)
        for key, title, _choices in self.packs:
            self.pack_picker.addItem(tr(title), key)
        self.pack_picker.currentIndexChanged.connect(self._select_pack)
        row.addWidget(self.pack_picker)
        self.canvas = QWidget()
        self.canvas.setProperty("vernier", "plain")
        self.canvas.setAutoFillBackground(False)
        strip = QGridLayout(self.canvas)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(4)
        self._swatches = {}
        for _group, _title, items in self.packs:
            for key, title in items:
                swatch = _Swatch(self, key, tr(title))
                self._swatches[key] = swatch
                swatch.setParent(self.canvas)
                swatch.hide()
        row.addWidget(self.canvas)
        self.view.setMinimumWidth(0)
        self._select_pack(next((index for index, (_key, _title, entries) in enumerate(self.packs)
                                if any(key == value for key, _name in entries)), 0))
        self.set_value(value)

    @property
    def value(self):
        return self._value

    def _select_pack(self, index):
        blocked = self.pack_picker.blockSignals(True)
        self.pack_picker.setCurrentIndex(index)
        self.pack_picker.blockSignals(blocked)
        self._pack = index
        self._columns = None
        self._layout_swatches()

    def _layout_swatches(self):
        entries = self.packs[self._pack][2]
        limit = max(1, min(10, self.view.width() // 76))
        columns = next(count for count in range(limit, 0, -1) if len(entries) % count == 0)
        if columns == self._columns:
            return
        self._columns = columns
        layout = self.canvas.layout()
        visible = {key for key, _name in entries}
        for key, swatch in self._swatches.items():
            layout.removeWidget(swatch)
            if key not in visible:
                swatch.hide()
        for column in range(10):
            layout.setColumnStretch(column, 1 if column < columns else 0)
        for index, (key, _name) in enumerate(entries):
            swatch = self._swatches[key]
            layout.addWidget(swatch, index // columns, index % columns)
            swatch.show()
        self._update_tab_stop()

    def _update_tab_stop(self):
        values = [key for key, _name in self.packs[self._pack][2]]
        target = self.value if self.value in values else values[0]
        for key, swatch in self._swatches.items():
            swatch.setFocusPolicy(Qt.FocusPolicy.StrongFocus if key == target else Qt.FocusPolicy.ClickFocus)

    def set_mode(self, mode):
        self._mode = mode
        self.mode.set_value(mode)
        self.pack_picker.setVisible(mode == "packs")
        self.canvas.setVisible(mode == "packs")
        if mode == "custom" and self.on_custom is not None:
            self.on_custom()
        elif mode == "packs" and self.on_packs is not None:
            self.on_packs()

    def set_value(self, value):
        if value != self._value:
            selected_pack = next((index for index, (_key, _title, entries) in enumerate(self.packs)
                                  if any(key == value for key, _name in entries)), None)
            if selected_pack is not None:
                self._select_pack(selected_pack)
        self._value = value
        selected = value
        for key, swatch in self._swatches.items():
            swatch.setChecked(key == selected)
            swatch.update()
        self._update_tab_stop()
        self.mode.set_value(self._mode)
        self.pack_picker.setVisible(self._mode == "packs")
        self.canvas.setVisible(self._mode == "packs")

    def choose(self, value):
        if not self.view.isEnabled():
            return
        if value == "custom":
            self.set_mode("custom")
            return
        self.set_value(value)
        self.on_change(value)

    def cycle(self, direction, start=None):
        if not self.view.isEnabled():
            return
        value = colour_choices.step(self.values, self.value if start is None else start, direction)
        self.choose(value)
        self._swatches[value].setFocus(Qt.FocusReason.OtherFocusReason)

    def set_enabled(self, enabled):
        self.view.setEnabled(enabled)
        widgets.set_dimmed(self.view, not enabled)
