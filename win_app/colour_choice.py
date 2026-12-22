"""Ten responsive colour packs and a directly available custom editor."""

import math

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QBoxLayout, QColorDialog, QComboBox, QDialog, QGridLayout, QPushButton,
                               QSizePolicy, QSpinBox, QStyle, QStyleOptionFrame, QStyleOptionSpinBox,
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


class FittedSpinBox(QSpinBox):
    """Spin box sized from active font metrics, suffix, and style chrome so text never clips."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fitting = False

    def widest_text(self) -> str:
        prefix, suffix = self.prefix(), self.suffix()
        low, high = self.minimum(), self.maximum()
        line_edit = self.lineEdit()
        metrics = QFontMetrics(line_edit.font() if line_edit is not None else self.font())
        digits = max(len(str(abs(low))), len(str(abs(high))))
        candidates = [self.textFromValue(low), self.textFromValue(high)]
        if high - low <= 20:
            candidates.extend(self.textFromValue(value) for value in range(low, high + 1))
        else:
            widest_digit = max("0123456789", key=metrics.horizontalAdvance)
            sign = "-" if low < 0 else ""
            candidates.append(f"{sign}{widest_digit * digits}")
        return max((f"{prefix}{text}{suffix}" for text in candidates), key=metrics.horizontalAdvance)

    def fit_to_metrics(self) -> QSize:
        if self._fitting:
            return self.size()
        self._fitting = True
        try:
            self.ensurePolished()
            line_edit = self.lineEdit()
            if line_edit is not None:
                line_edit.ensurePolished()
            face = line_edit.font() if line_edit is not None else self.font()
            metrics = QFontMetrics(face)
            widest = self.widest_text()
            text_width = max(metrics.horizontalAdvance(widest), metrics.boundingRect(widest).width())
            text_height = metrics.height()

            edit_margin_w = 0
            edit_margin_h = 0
            if line_edit is not None:
                frame_option = QStyleOptionFrame()
                line_edit.initStyleOption(frame_option)
                frame_option.rect = QRect(0, 0, 200, 100)
                edit_contents = line_edit.style().subElementRect(
                    QStyle.SubElement.SE_LineEditContents, frame_option, line_edit)
                edit_margin_w = max(0, 200 - edit_contents.width())
                edit_margin_h = max(0, 100 - edit_contents.height())
                margins = line_edit.textMargins()
                edit_margin_w += margins.left() + margins.right()
                edit_margin_h += margins.top() + margins.bottom()

            base_hint = QSpinBox.sizeHint(self)
            probe_h = max(base_hint.height(), text_height + edit_margin_h + 10)
            height_option = QStyleOptionSpinBox()
            self.initStyleOption(height_option)
            height_option.rect = QRect(0, 0, 240, probe_h)
            edit_field_h = self.style().subControlRect(
                QStyle.ComplexControl.CC_SpinBox, height_option,
                QStyle.SubControl.SC_SpinBoxEditField, self)
            chrome_h = max(0, probe_h - edit_field_h.height())
            target_h = max(base_hint.height(), text_height + edit_margin_h + chrome_h + 4, theme.grow_with_text(24))

            # Measure button and frame width at target_h: Windows 11 scales side-by-side spin buttons with height.
            width_option = QStyleOptionSpinBox()
            self.initStyleOption(width_option)
            width_option.rect = QRect(0, 0, 240, target_h)
            edit_field_w = self.style().subControlRect(
                QStyle.ComplexControl.CC_SpinBox, width_option,
                QStyle.SubControl.SC_SpinBoxEditField, self)
            chrome_w = max(0, 240 - edit_field_w.width())

            # Extra horizontal slack covers QLineEdit's internal caret margin (2 px each side)
            # plus fractional DPI rounding at 125%/150%/200%.
            target_w = text_width + edit_margin_w + chrome_w + 8
            size = QSize(target_w, target_h)
            if self.minimumSize() != size or self.maximumSize() != size:
                self.setFixedSize(size)
            return size
        finally:
            self._fitting = False

    def refresh_fonts(self) -> None:
        self.fit_to_metrics()

    def setRange(self, minimum: int, maximum: int) -> None:
        super().setRange(minimum, maximum)
        self.fit_to_metrics()

    def setMinimum(self, minimum: int) -> None:
        super().setMinimum(minimum)
        self.fit_to_metrics()

    def setMaximum(self, maximum: int) -> None:
        super().setMaximum(maximum)
        self.fit_to_metrics()

    def setPrefix(self, prefix: str) -> None:
        super().setPrefix(prefix)
        self.fit_to_metrics()

    def setSuffix(self, suffix: str) -> None:
        super().setSuffix(suffix)
        self.fit_to_metrics()

    @theme.qt_override
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.ApplicationFontChange,
            QEvent.Type.StyleChange,
            QEvent.Type.Polish,
        ):
            self.fit_to_metrics()

    @theme.qt_override
    def showEvent(self, event) -> None:
        self.fit_to_metrics()
        super().showEvent(event)


class GradientShapeRow(QWidget):
    """Holds the Stops and Angle controls on one row when they fit, stacking cleanly if narrower."""

    def __init__(self, first: QWidget, second: QWidget, gap: int = 12, stack_gap: int = 6, parent=None):
        super().__init__(parent)
        self.setProperty("vernier", "plain")
        self.first = first
        self.second = second
        self._gap = gap
        self._stack_gap = stack_gap
        self._stacked = False
        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(gap)
        self._box.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for child in (first, second):
            child.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            self._box.addWidget(child, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def needed_width(self) -> int:
        return self.first.sizeHint().width() + self._gap + self.second.sizeHint().width()

    def _fit_direction(self, width: int | None = None) -> None:
        available = self.width() if width is None else width
        stacked = available > 0 and available < self.needed_width()
        if stacked != self._stacked:
            self._stacked = stacked
            self._box.setDirection(
                QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
            self._box.setSpacing(self._stack_gap if stacked else self._gap)
            self.updateGeometry()

    def refresh_fonts(self) -> None:
        self._fit_direction()
        self.updateGeometry()

    @theme.qt_override
    def hasHeightForWidth(self) -> bool:
        return True

    @theme.qt_override
    def heightForWidth(self, width: int) -> int:
        first_h = self.first.sizeHint().height()
        second_h = self.second.sizeHint().height()
        if width > 0 and width < self.needed_width():
            return first_h + self._stack_gap + second_h
        return max(first_h, second_h)

    @theme.qt_override
    def sizeHint(self) -> QSize:
        first_sz = self.first.sizeHint()
        second_sz = self.second.sizeHint()
        if self._stacked:
            return QSize(max(first_sz.width(), second_sz.width()),
                         first_sz.height() + self._stack_gap + second_sz.height())
        return QSize(first_sz.width() + self._gap + second_sz.width(),
                     max(first_sz.height(), second_sz.height()))

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        first_sz = self.first.sizeHint()
        second_sz = self.second.sizeHint()
        height = self.heightForWidth(self.width()) if self.width() > 0 else max(first_sz.height(), second_sz.height())
        return QSize(max(first_sz.width(), second_sz.width()), height)

    @theme.qt_override
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_direction(event.size().width())


class AngleDial(QWidget):
    """Shows the gradient's direction; click or drag to point it. The spin box beside it is the
    keyboard and screen-reader control, so the dial takes no focus."""

    def __init__(self, spin):
        super().__init__()
        self.spin = spin
        self.refresh_fonts()
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr("Drag to set the gradient direction"))
        self.setAccessibleName(tr("Gradient direction"))
        spin.valueChanged.connect(lambda *_: self.update())

    def refresh_fonts(self):
        size = theme.grow_with_text(32)
        if self.width() != size or self.height() != size:
            self.setFixedSize(size, size)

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
