"""Shared Qt interaction-state paint geometry, colours and native field highlights."""

from PySide6.QtCore import QEvent, QObject, QRect, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QComboBox, QLineEdit, QStyleOptionViewItem,
                               QWidget)

import theme
import tokens


INSET = tokens.STATE_PADDING[1]
STATES = frozenset(("hover", "pressed", "focus", "selected"))
EMPHASIS_VERNIERS = frozenset(("primary", "live"))
EMPHASIS_FILLS = {"hover": "ink_2", "pressed": "ink_3", "selected": "ink"}
CHECKED_INK_VERNIERS = frozenset(("choice", "map_action"))
_NATIVE_OUTLINES = {"hover": "ink_3", "pressed": "ink", "focus": "signal", "selected": "edge"}
_KEYBOARD_FOCUS_REASONS = frozenset((Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason))
_ITEM_EVENT_FILTER = None


def content_rect(rect):
    horizontal, vertical = tokens.STATE_PADDING
    return QRectF(rect).adjusted(horizontal, vertical, -horizontal, -vertical)


def frame(content_frame):
    """Return the inset highlight frame for a control's bounding frame."""
    return QRectF(content_frame).adjusted(INSET, INSET, -INSET, -INSET)


def register(control):
    control.setProperty("shared_highlight", True)
    return control


def resolved_state(control, state):
    if hasattr(control, "isEnabled") and not control.isEnabled():
        return None
    forced = control.property("highlight_test_state")
    return str(forced) if forced is not None else state


def on_ink_fill(control):
    """Whether the control's resting fill is the ink colour, so its label uses the light ink."""
    if hasattr(control, "isEnabled") and not control.isEnabled():
        return False
    vernier = control.property("vernier")
    if vernier in EMPHASIS_VERNIERS:
        return True
    checked = (hasattr(control, "isCheckable") and control.isCheckable() and control.isChecked())
    return checked and vernier in CHECKED_INK_VERNIERS


def paint(painter, control, state, *, fill=None, outline=None, radius=4):
    register(control)
    state = resolved_state(control, state)
    rests_on_ink = on_ink_fill(control)
    if fill is None and rests_on_ink:
        # A button resting on the ink fill keeps its light label, so its state fills stay in the ink
        # family; the pale hover and pressed fills left that label unreadable.
        fill = EMPHASIS_FILLS.get(state)
    if outline is None and state == "selected" and rests_on_ink:
        # The ink already marks the choice. Keep the signal outline for keyboard focus.
        outline = False
    if outline is None and state == "focus":
        outline = "signal"
    return paint_rect(painter, control.rect(), state, radius=radius, fill=fill, outline=outline,
                      inset=INSET, pen_width=1)


def paint_rect(painter, rect, state, *, radius=5, fill=None, outline=None, extra=0,
               inset=None, pen_width=2):
    if state not in STATES and state is not None:
        raise ValueError(f"Unknown highlight state: {state}")
    base = QRectF(rect).adjusted(inset, inset, -inset, -inset) if inset is not None else content_rect(rect)
    target = base.adjusted(extra, extra, -extra, -extra)
    if target.width() <= 0 or target.height() <= 0 or state is None:
        return target
    if fill is None:
        fill = {"hover": theme.hover_fill(), "pressed": theme.pressed_fill(),
                "focus": None, "selected": theme.colour("signal_dim")}[state]
    if outline is None and state in ("focus", "selected"):
        outline = "signal" if state == "selected" else "ink"
    fill_colour = (theme.colour(fill) if fill in theme.P else fill) if fill else None
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(theme.colour(outline)), pen_width) if outline else QPen(Qt.PenStyle.NoPen))
    painter.setBrush(QBrush(QColor(fill_colour)) if fill_colour else QBrush(Qt.BrushStyle.NoBrush))
    painter.drawRoundedRect(target, radius, radius)
    painter.restore()
    return target


def paint_box(painter, rect, *, fill, border, dashed, pressed=False, focused=False):
    """Paint the frame of a boxed control around its already inset content."""
    box = QRectF(rect).adjusted(.5, .5, -.5, -.5)
    pen = QPen(border, 1)
    if dashed:
        pen.setDashPattern([3.0, 3.0])
    painter.save()
    painter.setPen(pen)
    painter.setBrush(fill if fill is not None else Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(box, 5, 5)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if pressed:
        painter.setPen(QPen(QColor(0, 0, 0, 90), 1))
        painter.drawRoundedRect(box.adjusted(1, 1, -1, -1), 4, 4)
    if focused:
        painter.setOpacity(1)
        painter.setPen(QPen(QColor(theme.colour("signal")), 2))
        painter.drawRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), 5, 5)
    painter.restore()


def control_state(control):
    if hasattr(control, "isEnabled") and not control.isEnabled():
        return None
    forced = control.property("highlight_test_state")
    if forced is not None:
        return str(forced)
    if hasattr(control, "isDown") and control.isDown():
        return "pressed"
    if hasattr(control, "isChecked") and control.isChecked():
        return "selected"
    if control.underMouse():
        return "hover"
    return None


def set_test_state(control, state):
    if state not in STATES and state is not None:
        raise ValueError(f"Unknown highlight state: {state}")
    control.setProperty("highlight_test_state", state)
    control.update()
    overlay = getattr(control, "_shared_native_highlight", None)
    if overlay is not None:
        overlay.update()


def _native_focus_visible(control, focus_reason):
    if not control.hasFocus():
        return False
    # PairCodeEdit paints its own signal focus border around the active digit cell.
    if control.property("vernier") == "pair-code":
        return False
    if isinstance(control, QLineEdit):
        return True
    keyboard_ring = control.property("keyboard_ring")
    if keyboard_ring is not None:
        return bool(keyboard_ring)
    return focus_reason in _KEYBOARD_FOCUS_REASONS


class _NativeHighlightObserver(QObject):
    """Forwards a control's state events to its child highlight overlay."""

    def __init__(self, control, overlay):
        super().__init__(overlay)
        self._overlay = overlay
        control.installEventFilter(self)

    @theme.qt_override
    def eventFilter(self, control, event):
        return self._overlay._handle_control_event(control, event)


class _NativeHighlight(QWidget):
    """Inset outline over native chrome. Qt still paints the text, icons and editing caret."""

    def __init__(self, control):
        super().__init__(control)
        self.pressed = False
        self.hovered = control.underMouse()
        self.focus_reason = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setGeometry(control.rect())
        self._observer = _NativeHighlightObserver(control, self)
        self.show()

    def _handle_control_event(self, control, event):
        kind = event.type()
        if kind == QEvent.Type.Resize:
            self.setGeometry(control.rect())
        elif kind == QEvent.Type.Enter:
            self.hovered = True
        elif kind in (QEvent.Type.Leave, QEvent.Type.Hide):
            self.hovered = self.pressed = False
        elif kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self.pressed = True
        elif kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.UngrabMouse, QEvent.Type.WindowDeactivate):
            self.pressed = False
        elif kind == QEvent.Type.FocusIn:
            self.focus_reason = event.reason()
        elif kind == QEvent.Type.FocusOut:
            self.focus_reason = None
        elif (kind == QEvent.Type.DynamicPropertyChange
              and event.propertyName() not in (b"highlight_test_state", b"keyboard_ring")):
            return False
        elif kind not in (QEvent.Type.EnabledChange, QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
                          QEvent.Type.DynamicPropertyChange):
            return False
        control.update()
        self.update()
        return False

    @theme.qt_override
    def eventFilter(self, control, event):
        return self._handle_control_event(control, event)

    @theme.qt_override
    def paintEvent(self, _event):
        control = self.parentWidget()
        if control is None:
            return
        state = ("pressed" if self.pressed or getattr(control, "isDown", lambda: False)() else
                 "hover" if self.hovered else
                 "focus" if _native_focus_visible(control, self.focus_reason) else
                 control_state(control))
        state = resolved_state(control, state)
        if state is None:
            return
        outline = "ground" if state == "pressed" and on_ink_fill(control) else _NATIVE_OUTLINES[state]
        painter = QPainter(self)
        try:
            paint_rect(painter, self.rect(), state, radius=4, fill=False, outline=outline,
                       inset=INSET, pen_width=1)
        finally:
            painter.end()


def _eligible_line_edit(control):
    return (isinstance(control, QLineEdit)
            and not isinstance(control.parentWidget(), QComboBox)
            and control.property("vernier") != "path-note")


def mark_native(control):
    if isinstance(control, QLineEdit) and not _eligible_line_edit(control):
        return control
    if getattr(control, "_shared_native_highlight", None) is None:
        control._shared_native_highlight = _NativeHighlight(control)
        register(control)
    return control


def fit_combo_popup(combo):
    """Size the popup so every padded row shows its whole label inside the viewport."""
    view = combo.view()
    previous = getattr(view, "_popup_fit_minimum", (0, 0))
    if getattr(combo, "_fitting_popup", False):
        return previous
    combo._fitting_popup = True
    try:
        rows = view.model().rowCount(view.rootIndex())
        minimum = (0, 0)
        if rows:
            visible_rows = min(rows, max(1, combo.maxVisibleItems()))
            option = QStyleOptionViewItem()
            view.initViewItemOption(option)
            metrics = view.fontMetrics()
            model, root, column = combo.model(), combo.rootModelIndex(), combo.modelColumn()
            content_width = 0
            for row in range(rows):
                text = combo.itemText(row)
                advance = max(metrics.horizontalAdvance(text), metrics.boundingRect(text).right() + 1)
                option.rect = QRect(0, 0, advance, metrics.height())
                hint = view.itemDelegate().sizeHint(option, model.index(row, column, root))
                content_width = max(content_width, hint.width())
            margins = view.contentsMargins()
            width = content_width + margins.left() + margins.right() + tokens.STATE_PADDING[0]
            if visible_rows < rows:
                width += view.verticalScrollBar().sizeHint().width()
            screen = combo.screen() or QApplication.primaryScreen()
            max_width = screen.availableGeometry().width() if screen is not None else max(combo.width(), width)
            width = min(max(combo.width(), width), max_width)
            content_height = sum(max(0, view.sizeHintForRow(row)) for row in range(visible_rows))
            minimum = (width, content_height + 2 * view.frameWidth())
        # Only the size this function set before is replaced, so a page's own larger minimum survives.
        own_width = view.minimumWidth() if view.minimumWidth() != previous[0] else 0
        own_height = view.minimumHeight() if view.minimumHeight() != previous[1] else 0
        fitted = (max(own_width, minimum[0]), max(own_height, minimum[1]))
        if fitted != previous:
            view._popup_fit_minimum = fitted
            view.setMinimumSize(*fitted)
            view.doItemsLayout()
        return fitted
    finally:
        combo._fitting_popup = False


def mark_combo(combo):
    mark_native(combo)
    view = combo.view()
    view.setMouseTracking(True)
    view.setProperty("shared_highlight", True)
    model = combo.model()
    # Pages fill most pickers after they are first shown, so the popup is refitted whenever its rows
    # change; QComboBox::showPopup honours the view's minimum size but not the padded row width.
    if getattr(combo, "_popup_fit_model", None) is not model:
        from shiboken6 import isValid

        combo._popup_fit_model = model
        refit = lambda *_args, combo=combo: fit_combo_popup(combo) if isValid(combo) else None
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset, model.dataChanged,
                       model.layoutChanged):
            signal.connect(refit)
    fit_combo_popup(combo)
    return combo


class _NativeHighlightEventFilter(QObject):
    @theme.qt_override
    def eventFilter(self, watched, event):
        if event.type() not in (QEvent.Type.Show, QEvent.Type.Polish):
            return False
        if isinstance(watched, QComboBox):
            if (getattr(watched, "_shared_native_highlight", None) is None
                    or getattr(watched, "_popup_fit_model", None) is not watched.model()):
                mark_combo(watched)
        elif _eligible_line_edit(watched):
            if getattr(watched, "_shared_native_highlight", None) is None:
                mark_native(watched)
        return False


def install(app):
    global _ITEM_EVENT_FILTER
    if not isinstance(app, QObject):
        return
    if _ITEM_EVENT_FILTER is None:
        _ITEM_EVENT_FILTER = _NativeHighlightEventFilter(app)
        app.installEventFilter(_ITEM_EVENT_FILTER)
    all_widgets = getattr(app, "allWidgets", None)
    for widget in all_widgets() if callable(all_widgets) else ():
        if isinstance(widget, QComboBox):
            mark_combo(widget)
        elif _eligible_line_edit(widget):
            mark_native(widget)
