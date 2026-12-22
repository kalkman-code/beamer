"""The Vernier components the receiver window draws that a stylesheet cannot: module, eyebrow,
LED, the 60-segment countdown and the switch."""

from __future__ import annotations

import math
from contextlib import contextmanager

from shiboken6 import delete, isValid

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QAccessible, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QTextLayout, QTextOption, QTransform, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QAccessibleWidget,
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStyledItemDelegate,
    QSystemTrayIcon,
    QToolTip,
    QTreeWidget,
    QStyle,
    QStyleOptionComboBox,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStyleOptionFrame,
    QStylePainter,
    QVBoxLayout,
    QWidget,
)

# Resolve lazy Qt wrappers before application event filters run: lazy conversion
# during widget construction triggers the Windows heap-corruption regression.
# Shiboken's cached-module hook only recognises a positional star-import fromlist.
for _qt_module in ("PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"):
    __import__(_qt_module, globals(), locals(), ("*",))
del _qt_module

import motion
import theme
import tokens
from core import i18n
from core.i18n import N_, tr
from core import alpha as core_alpha
from core import peerlist
from core import ways as core_ways

LEFT_CTRL_VK = 0xA2
# The smallest a Segmented cell or small button is drawn, so each is a fair target.
MIN_TARGET = 30


@contextmanager
def transient(widget):
    try:
        yield widget
    finally:
        widget.deleteLater()


def delete_layout_item(item):
    if item is None:
        return
    if item.layout() is not None:
        raise ValueError("Transfer or clear nested layouts explicitly")
    # takeAt() leaves native QWidgetItems without a Python owner on Qt 6.12.
    delete(item)


def take_widget(layout, index=0):
    item = layout.itemAt(index)
    if item is None:
        return None
    if item.layout() is not None:
        raise ValueError("Transfer or clear nested layouts explicitly")
    item = layout.takeAt(index)
    widget = item.widget()
    delete_layout_item(item)
    return widget


def take_layout(layout, index=0):
    item = layout.itemAt(index)
    if item is None:
        return None
    nested = item.layout()
    if nested is None:
        raise ValueError("Transfer widgets with take_widget")
    # PySide can leave unretained leaf wrappers registered after a filled
    # sub-layout moves. Keep them alive for native destruction to invalidate.
    items, pending = [], [nested]
    while pending:
        current = pending.pop()
        for child_index in range(current.count()):
            child = current.itemAt(child_index)
            items.append(child)
            child_layout = child.layout()
            if child_layout is not None:
                pending.append(child_layout)
    nested._transferred_items = tuple(items)
    layout.takeAt(index)
    nested.setParent(None)
    return nested


CHOICE_CAP = 320
"""The widest a menu grows, as every capped settings menu (setMaximumWidth(320)) and the
settings layout acceptance test hold it; a longer item elides rather than widening the menu."""


class _ChoiceCap(QObject):
    """Caps a choice at its longest item, or at `floor` when that is wider, and never past
    CHOICE_CAP. Laid out with a large stretch, the choice grows to fit its longest item when there
    is room (no clipped computer names or translations) and no further (full screen, no choice
    spanning the card). A 48-character group name or a member marked unavailable reached 442 to
    594 px before the ceiling; the placeholder is an item, so it always fits.
    Its minimum stays its own, so a narrow window still fits. Refits as items change and whenever
    the style sheet polishes it: measured unpolished, the chrome was about 10 px short.
    Qt clips a caption longer than its field mid-letter. Show an ellipsis and keep the full
    caption in the tooltip. Use middle elision when the suffix identifies a screen edge."""

    _EVENTS = (QEvent.Type.Polish, QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.Show)

    def __init__(self, combo: QComboBox, floor: int, elide: Qt.TextElideMode) -> None:
        super().__init__(combo)
        self.combo, self.floor = combo, floor
        self.elide = elide
        model = combo.model()
        for signal in (model.dataChanged, model.rowsInserted, model.rowsRemoved, model.modelReset):
            signal.connect(self.fit)
        combo.installEventFilter(self)
        self.fit()

    @theme.qt_override
    def eventFilter(self, watched, event) -> bool:
        if watched is self.combo and event.type() in self._EVENTS:
            self.fit()
        if watched is self.combo and event.type() == QEvent.Type.Paint and not self.combo.isEditable():
            return paint_elided_choice(self.combo, self.elide)
        return False

    def fit(self, *_args) -> None:
        combo = self.combo
        metrics = combo.fontMetrics()
        text = max((metrics.horizontalAdvance(combo.itemText(index)) for index in range(combo.count())), default=0)
        option = QStyleOptionComboBox()
        combo.initStyleOption(option)
        # The chrome around the text field as the style draws it (arrow, frame, padding).
        field = combo.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
        chrome = combo.width() - field.width() if field.width() > 0 else combo.style().sizeFromContents(
            QStyle.ContentsType.CT_ComboBox, option, QSize(0, metrics.height()), combo).width()
        combo.setMaximumWidth(min(CHOICE_CAP, max(self.floor, text + chrome + 2)))


def cap_choice_to_contents(combo: QComboBox, floor: int, *, elide=Qt.TextElideMode.ElideRight) -> None:
    combo._choice_cap = _ChoiceCap(combo, floor, elide)


def paint_elided_choice(combo: QComboBox, elide=Qt.TextElideMode.ElideRight) -> bool:
    """Paint a fitting caption when Qt would clip it. Return false for Qt's normal paint."""
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    field = combo.style().subControlRect(
        QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
    # Qt's caption has a 1 px margin each side and a 4 px gap after any item icon.
    room = field.width() - 2
    if not option.currentIcon.isNull():
        room -= option.iconSize.width() + 4
    displayed = combo.fontMetrics().elidedText(option.currentText, elide, max(0, room))
    _elision_tooltip(combo, option.currentText, displayed)
    if displayed == option.currentText:
        return False
    painter = QStylePainter(combo)
    try:
        painter.setPen(combo.palette().color(QPalette.ColorRole.Text))
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        option.currentText = displayed
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
    finally:
        painter.end()
    return True


def layout_slot(layout, control):
    if layout is None:
        return None
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item.widget() is control and isinstance(layout, (QBoxLayout, QGridLayout)):
            return layout, index
        result = layout_slot(item.layout(), control)
        if result is not None:
            return result
    return None


def detach_widget(widget):
    parent = widget.parentWidget()
    if parent is not None:
        for layout in parent.findChildren(QLayout):
            index = layout.indexOf(widget)
            if index >= 0:
                take_widget(layout, index)
                layout.invalidate()
                break
    return widget


def reparent(widget, parent):
    """setParent that first takes the widget out of its layout when the parent really changes.

    A same-parent setParent is a no-op in Qt and keeps the layout slot, so it is left that way."""
    if widget.parentWidget() is not parent:
        detach_widget(widget)
    widget.setParent(parent)
    return widget


_parking_lot = None


def park(widget):
    """Give a widget held outside every layout a hidden owner.

    A widget with no parent is a window, so setVisible(True) on one that is built, retained or
    refreshed before a layout adopts it opens it on the desktop until that layout takes it: the
    tiny Beamer windows seen at launch and at each Crossing profile change.
    Under a holder that is never shown the same call only records it as shown, and the layout
    that adopts it later shows it with its page, as it would an unparented widget. A widget made
    as a dialog, tool, popup or other window type is left alone: parking would make it a child
    that never appears. (Qt gives every parentless widget the plain Window type, so that type alone
    cannot mark a real window.)

    Every parked widget shares one module-held holder. A holder kept only by the parked widget's
    own wrapper crashed Beamer with an access violation: deleting the widget freed its wrapper
    first, that freed the holder, and the holder deleted the half-destroyed widget a second time."""
    global _parking_lot
    if (widget.parentWidget() is None
            and widget.windowType() in (Qt.WindowType.Widget, Qt.WindowType.Window)):
        if _parking_lot is None or not isValid(_parking_lot):
            _parking_lot = QWidget()
            _parking_lot.setObjectName("beamer_parked")
        widget.setParent(_parking_lot)
    return widget


def set_visible(widget, visible):
    """setVisible for a widget that may not be in a layout yet: shown, it never opens a window."""
    if visible:
        park(widget)
    widget.setVisible(bool(visible))


def dispose_layout_items_on_destroy(layout, items):
    def dispose(*_):
        while items:
            item = items.pop()
            # Nested QLayouts are QObjects destroyed by their parent, unlike leaf items.
            if isValid(item) and item.layout() is None:
                delete_layout_item(item)
    layout.destroyed.connect(dispose)


class _AccessibleCanvas(QAccessibleWidget):
    def __init__(self, widget):
        super().__init__(widget, QAccessible.Role.Canvas)

    @theme.qt_override
    def state(self):
        state = super().state()
        state.readOnly = getattr(self.object(), "read_only", False)
        return state


def _accessible_canvas(_name, obj):
    if isinstance(obj, QWidget) and obj.property("accessible_canvas"):
        obj._accessible_canvas = _AccessibleCanvas(obj)
        return obj._accessible_canvas


_canvas_factory_installed = False


def canvas_accessibility(widget):
    global _canvas_factory_installed
    widget.setProperty("accessible_canvas", True)
    # Qt registers its built-in factory on the first QWidget, so install ours after construction.
    if not _canvas_factory_installed:
        QAccessible.installFactory(_accessible_canvas)
        _canvas_factory_installed = True


def order_tab_groups(groups, *, child_order=None):
    """Reparented controls retain creation order; follow their layouts and keep nested groups together."""
    ordered = []
    focus_orders = {}

    def visit_layout(layout):
        indexes = range(layout.count())
        if isinstance(layout, QGridLayout):
            indexes = sorted(indexes, key=lambda index: layout.getItemPosition(index)[:2])
        for index in indexes:
            item = layout.itemAt(index)
            if item.widget() is not None:
                visit(item.widget())
            elif item.layout() is not None:
                visit_layout(item.layout())

    def visit(group):
        if group is None:
            return
        if group.focusPolicy() & Qt.FocusPolicy.TabFocus:
            ordered.append(group)
        if isinstance(group, QScrollArea):
            visit(group.widget())
            return
        if child_order is not None and group in child_order:
            for child in child_order[group]:
                visit(child)
            return
        if group.layout() is not None:
            visit_layout(group.layout())
            return
        remaining = {child for child in group.findChildren(QWidget)
                     if child.focusPolicy() & Qt.FocusPolicy.TabFocus}
        if not remaining:
            return
        window = group.window()
        if window not in focus_orders:
            positions = {window: 0}
            control = window.nextInFocusChain()
            while control not in positions:
                positions[control] = len(positions)
                control = control.nextInFocusChain()
            focus_orders[window] = positions
        positions = focus_orders[window]
        start = positions.get(group, 0)
        # Read each window's focus chain once, instead of scanning the entire chain
        # separately for every layoutless compound control on a settings page.
        ordered.extend(sorted((control for control in remaining if control in positions),
                              key=lambda control: (positions[control] - start) % len(positions)))

    for group in groups:
        visit(group)
    ordered = list(dict.fromkeys(ordered))
    for before, after in zip(ordered, ordered[1:]):
        QWidget.setTabOrder(before, after)


DIM_OPACITY = 0.45


def prepare_dim(view: QWidget) -> None:
    """Builds `view`'s dim effect now, switched off, for a view that set_dimmed will dim later.

    The 13:30 crash recurs (about 1 run in 28 of test_polish16w, before and after set_dimmed kept
    its effect) at one place: the first dim of the Design colour strip, built inside the
    Crossing/Switch/Shake click slot just after that slot rebuilt other widgets. PySide hands a
    new QObject the wrapper still registered at its address, and a stale one there (from an
    object Qt deleted while Python still held its wrapper) has no PySide type data. Building the
    effect with the view keeps object construction out of that slot."""
    if isValid(view) and view.graphicsEffect() is None:
        effect = QGraphicsOpacityEffect(view)
        effect.setOpacity(DIM_OPACITY)
        effect.setEnabled(False)
        view.setGraphicsEffect(effect)


def set_dimmed(view: QWidget, dimmed: bool) -> None:
    """Dims `view` with one opacity effect it keeps for its whole life.

    Undimming switches the effect off rather than removing it: setGraphicsEffect(None) deletes
    the effect, and the next dim built a new one, so every lock, follow or refresh tick freed one
    C++ effect and allocated another, often at the same address. PySide finds a new object's
    wrapper by address, and the 13:30 crash (08-12-2026) was QGraphicsOpacityEffect's constructor
    reading a stale wrapper there (SignalManager::retrieveMetaObject on null type data). A
    disabled effect costs nothing: Qt paints the widget directly. A view already deleted, or a
    view whose C++ side is gone, is left alone."""
    if not isValid(view):
        return
    current = view.graphicsEffect()
    if current is not None and not isValid(current):
        current = None
    mine = isinstance(current, QGraphicsOpacityEffect) and not motion.is_fade(current)
    if not dimmed:
        # A motion fade is motion's own: it drops it when the animation lands.
        if mine and current.isEnabled():
            current.setEnabled(False)
        return
    if mine:
        if current.opacity() != DIM_OPACITY:
            current.setOpacity(DIM_OPACITY)
        if not current.isEnabled():
            current.setEnabled(True)
        return
    effect = QGraphicsOpacityEffect(view)
    effect.setOpacity(DIM_OPACITY)
    view.setGraphicsEffect(effect)

_NAVIGATION_KEYS = {Qt.Key.Key_Tab, Qt.Key.Key_Backtab, Qt.Key.Key_Left, Qt.Key.Key_Right,
                    Qt.Key.Key_Up, Qt.Key.Key_Down}
_SHORTCUT_MODIFIERS = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
                       | Qt.KeyboardModifier.MetaModifier)
class _ScrollFocus(QObject):
    @theme.qt_override
    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Wheel:
            return False
        tree = watched if isinstance(watched, QTreeWidget) else watched.parent()
        if isinstance(tree, QTreeWidget):
            delta = event.pixelDelta().y() or event.angleDelta().y()
            bar = tree.verticalScrollBar()
            if ((delta > 0 and bar.value() == bar.minimum())
                    or (delta < 0 and bar.value() == bar.maximum())):
                return self._pass_wheel(tree, event)
        return False

    def _pass_wheel(self, widget, event):
        event.ignore()
        # Qt bubbles native wheel events only; sendEvent needs an explicit parent walk.
        if event.spontaneous():
            return True
        parent = widget.parentWidget()
        while parent is not None:
            forwarded = QWheelEvent(parent.mapFromGlobal(event.globalPosition()), event.globalPosition(),
                                    event.pixelDelta(), event.angleDelta(), event.buttons(), event.modifiers(),
                                    event.phase(), event.inverted(), event.source(), event.pointingDevice())
            forwarded.setTimestamp(event.timestamp())
            forwarded.ignore()
            QApplication.sendEvent(parent, forwarded)
            if forwarded.isAccepted():
                event.accept()
                break
            if parent.isWindow() or parent.testAttribute(Qt.WidgetAttribute.WA_NoMousePropagation):
                break
            parent = parent.parentWidget()
        return True


_WHEEL_CONTROLS = (QSlider, QAbstractSpinBox, QComboBox)


class _PopupRowDelegate(QStyledItemDelegate):
    """Paints combo popup rows from the stylesheet's item rules.

    Qt's menu-style combo delegate draws each row as a menu item and ignores item padding and
    hover rules, and the Windows 11 style never moves the current row under the pointer, so a
    pointed-at row showed no change at all."""


def style_popup_rows(combo) -> None:
    """Give one combo's popup the shared row padding and hover, current and focus states."""
    # Only Qt's own menu and list delegates are replaced; a styled delegate a control already
    # chose keeps painting its rows.
    if not isinstance(combo.itemDelegate(), QStyledItemDelegate):
        combo.setItemDelegate(_PopupRowDelegate(combo))
    view = combo.view()
    view.setMouseTracking(True)
    view.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)


def is_navigation_key(key, modifiers) -> bool:
    """Tab, Shift-Tab and the arrows turn focus rings on (spec section 6), as on the Mac. Any
    other key, a shortcut included, leaves them as the last click left them: off."""
    return key in _NAVIGATION_KEYS and not modifiers & _SHORTCUT_MODIFIERS


class _KeyboardNavigation(QObject):
    """The one app-wide answer to "is the user moving focus by keyboard": on for a navigation
    key, off for any mouse press. The stylesheet's :focus rings match only a widget whose
    `keyboard_ring` property is true, which is kept in step on the focused widget alone, so a
    change repolishes one widget rather than the window. Scrollable settings require focus
    before their controls can take the wheel."""

    input_event = Signal(object, object)
    _EVENTS = frozenset((QEvent.Type.Polish, QEvent.Type.Wheel, QEvent.Type.KeyPress,
                        QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                        QEvent.Type.FocusIn))

    def __init__(self, app) -> None:
        super().__init__(app)
        self.active = False
        self.scroll_focus = _ScrollFocus(self)
        app.installEventFilter(self)

    @theme.qt_override
    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind not in self._EVENTS:
            return False
        if kind in (QEvent.Type.Polish, QEvent.Type.Wheel):
            if kind == QEvent.Type.Wheel and self.scroll_focus.eventFilter(watched, event):
                return True
            return self._scroll_wheel(watched, event)
        if kind == QEvent.Type.KeyPress and is_navigation_key(event.key(), event.modifiers()):
            self.set(True)
        elif kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self.set(False)
        elif kind == QEvent.Type.FocusIn and isinstance(watched, QWidget):
            self._mark(watched)
        if kind in (QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress):
            self.input_event.emit(watched, event)
        return False

    def _scroll_wheel(self, watched, event) -> bool:
        control = watched
        if not isinstance(control, QWidget):
            return False
        if event.type() == QEvent.Type.Polish:
            # WheelFocus acquires focus before application filters see a real wheel event. A control
            # is often polished before it is parented into its page, so this cannot wait for a scroll area.
            if isinstance(control, _WHEEL_CONTROLS) and control.focusPolicy() == Qt.FocusPolicy.WheelFocus:
                control.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            if isinstance(control, QComboBox):
                style_popup_rows(control)
            return False
        while not isinstance(control, _WHEEL_CONTROLS):
            if control.isWindow() or isinstance(control, QScrollArea):
                return False
            control = control.parentWidget()
            if control is None:
                return False
        area = control.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            if area.isWindow():
                return False
            area = area.parentWidget()
        if control.hasFocus():
            return False
        if area is None:
            # Nothing to scroll instead: an unfocused control still must not take the wheel.
            event.ignore()
            return True
        if control.hasFocus():
            return False
        viewport = area.viewport()
        forwarded = QWheelEvent(
            QPointF(viewport.mapFromGlobal(event.globalPosition().toPoint())),
            event.globalPosition(), event.pixelDelta(), event.angleDelta(),
            event.buttons(), event.modifiers(), event.phase(), event.inverted(),
            event.source(), event.pointingDevice())
        forwarded.setTimestamp(event.timestamp())
        # Explicit forwarding also handles synthetic wheels, which Qt does not propagate.
        QApplication.sendEvent(viewport, forwarded)
        event.setAccepted(forwarded.isAccepted())
        return True

    def set(self, active: bool) -> None:
        if active == self.active:
            return
        self.active = active
        focused = QApplication.focusWidget()
        if focused is not None:
            self._mark(focused)

    def _mark(self, widget) -> None:
        # Qt's own focus rectangle keys off this window attribute, which Tab sets and only a
        # click that moves focus clears; a click on a label left it set, so it follows the state.
        widget.window().setAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange, self.active)
        if bool(widget.property("keyboard_ring")) != self.active:
            widget.setProperty("keyboard_ring", self.active)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        widget.update()
        for child in widget.findChildren(QWidget):
            child.update()


def keyboard_navigation() -> _KeyboardNavigation:
    app = QApplication.instance()
    navigation = app.findChild(_KeyboardNavigation)
    return navigation if navigation is not None else _KeyboardNavigation(app)


@contextmanager
def keyboard_navigation_deferred():
    """Keep the app-wide keyboard/wheel filter off while a window builds its widgets.

    The filter's only effect on a widget that is not yet in use is the Polish rule that turns a
    wheel-focus control into a strong-focus one. On exit that rule is applied once to every
    existing widget and the filter is installed, so no widget misses it."""
    app = QApplication.instance()
    navigation = keyboard_navigation()
    app.removeEventFilter(navigation)
    try:
        yield
    finally:
        app.installEventFilter(navigation)
        for widget in app.allWidgets():
            if isinstance(widget, _WHEEL_CONTROLS) and widget.focusPolicy() == Qt.FocusPolicy.WheelFocus:
                widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            if isinstance(widget, QComboBox):
                style_popup_rows(widget)


def focus_ring_visible(widget) -> bool:
    return widget.hasFocus() and keyboard_navigation().active


class _ReadingLabel(QLabel):
    # Settling one page asks the same labels for the same widths thousands of times, and Qt
    # lays the text out again on every call: 15,000 calls and 40% of Crossing's first show
    # The answer depends only on what the invalidating setters and events cover.
    _HFW_EVENTS = (QEvent.Type.FontChange, QEvent.Type.StyleChange,
                   QEvent.Type.ContentsRectChange, QEvent.Type.LayoutDirectionChange,
                   QEvent.Type.Polish)

    @theme.qt_override
    def setVisible(self, visible):
        self._hidden_for_empty = False
        super().setVisible(visible)

    def _forget_heights(self):
        self.__dict__.pop("_hfw", None)

    @theme.qt_override
    def event(self, event):
        if event.type() in self._HFW_EVENTS:
            self._forget_heights()
        return super().event(event)

    def clear(self):
        self._forget_heights()
        super().clear()

    def setWordWrap(self, on):
        self._forget_heights()
        super().setWordWrap(on)

    def setTextFormat(self, text_format):
        self._forget_heights()
        super().setTextFormat(text_format)

    def setIndent(self, indent):
        if indent != self.indent():
            self._forget_heights()
        super().setIndent(indent)

    def setMargin(self, margin):
        self._forget_heights()
        super().setMargin(margin)

    def setPixmap(self, pixmap):
        self._forget_heights()
        super().setPixmap(pixmap)

    def setText(self, text):
        if self.text() != text:
            self._forget_heights()
            super().setText(text)
        if self.property('hide_empty_note'):
            if not text:
                if not self.isHidden() or getattr(self, '_hidden_for_empty', False):
                    self._hidden_for_empty = True
                    super().setVisible(False)
            elif getattr(self, '_hidden_for_empty', False):
                self._hidden_for_empty = False
                # Unparented, a shown label is a window on the desktop until a layout adopts it.
                park(self)
                super().setVisible(True)

    @theme.qt_override
    def sizeHint(self):
        hint = super().sizeHint()
        if getattr(self, "one_line_hint", False) and self.wordWrap():
            # Qt sizes a word-wrapped label to a guessed shape, which broke short section headings
            # onto two lines beside an empty stretch; ask for one line and wrap only when squeezed.
            margins = self.contentsMargins()
            line = self.fontMetrics().horizontalAdvance(self.text()) + 2 * self.margin()
            hint.setWidth(line + margins.left() + margins.right() + 1)
        return hint

    @theme.qt_override
    def heightForWidth(self, width):
        # Qt queries the full layout width even when the label's reading measure is capped.
        width = min(width, self.maximumWidth())
        # Qt includes size constraints without emitting a style event.
        key = (width, self.minimumWidth(), self.minimumHeight(), self.maximumHeight())
        heights = self.__dict__.get("_hfw")
        if heights is None:
            heights = self.__dict__["_hfw"] = {}
        height = heights.get(key)
        if height is None:
            if len(heights) > 64:
                heights.clear()
            height = heights[key] = super().heightForWidth(width)
        return height


def label(text: str, role: str, wrap: bool = False) -> QLabel:
    item = _ReadingLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setProperty("vernier", role)
    item.setProperty('hide_empty_note', role in ('note', 'note-quiet'))
    if role in ('note', 'note-quiet') and not text:
        item._hidden_for_empty = True
        QWidget.setVisible(item, False)
    item.setWordWrap(wrap)
    if wrap and role in {"note", "note-quiet", "note-amber"}:
        item.setMaximumWidth(tokens.READING_WIDTH)
    return item


def reveal(widget: QWidget) -> None:
    """Scrolls the page holding `widget` far enough to show all of it, or its top when it is taller
    than the view, for a sheet mounted at the foot of its page."""
    area = widget.parentWidget()
    while area is not None and not isinstance(area, QScrollArea):
        # A sheet shown a moment ago has no height until its layouts run; measured early, the
        # scroll stops with only its top in view.
        if area.layout() is not None:
            area.layout().activate()
        area = area.parentWidget()
    if area is not None:
        if area.widget() is not None and area.widget().layout() is not None:
            area.widget().layout().activate()
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        area.ensureWidgetVisible(widget, 0, 0)


_measuring_hidden = 0


def measure_hidden(on: bool) -> None:
    """Count the settles of hidden pages in progress: their fits measure content that
    is only hidden with the page."""
    global _measuring_hidden
    _measuring_hidden += 1 if on else -1


def shown_tree(root: QWidget, shown) -> list:
    """`root` and the widgets under it for which `shown` holds, level by level, so each comes after
    its parent. `shown` must fail for everything under a widget it fails for: a hidden branch is
    never walked. Crossing holds about 1,900 widgets, about 230 of them showing."""
    tree, level = [root], [root]
    while level:
        level = [child for widget in level
                 for child in widget.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
                 if shown(child)]
        tree.extend(level)
    return tree


def retire_fit_minima(branch: QWidget) -> None:
    """Restore authored minimum heights so the branch can be measured afresh."""
    for child in (branch, *branch.findChildren(QWidget)):
        marks = child.__dict__
        applied = marks.get("_column_fit_applied_height")
        if applied is None:
            continue
        base = marks.get("_column_fit_base_height")
        if base is None or child.minimumHeight() != applied:
            base = child.minimumHeight()
            child._column_fit_base_height = base
        if child.minimumHeight() != base:
            child.setMinimumHeight(base)
            parent = child.parentWidget()
            if parent is not None and parent.layout() is not None:
                parent.layout().invalidate()
        child._column_fit_applied_height = base


def _live(widget: QWidget, root: QWidget) -> bool:
    # A page settled while hidden measures as it will when shown; otherwise hidden content
    # stays unmeasured, as periodic refreshes of pages not showing rely on.
    return widget.isVisible() or bool(_measuring_hidden and widget.isVisibleTo(root))


def activate_layouts(root: QWidget) -> None:
    """Lay out every showing widget under `root` now, as a fit does while it measures. A layout
    request climbs one widget per pass of the event loop (Qt holds back events posted while it
    delivers), so a changed row would reach the page's column only after the fit: children first,
    so each parent reads its children's new hints, then parents first, so each child takes the
    place its parent gives it."""
    layouts = [widget.layout() for widget in shown_tree(root, lambda widget: _live(widget, root))
               if widget.layout() is not None]
    for layout in (*reversed(layouts), *layouts):
        layout.activate()


def fit_height_for_width(root: QWidget) -> None:
    hidden = []

    def live(widget):
        if _live(widget, root):
            return True
        hidden.append(widget)
        return False

    # Hidden branches are neither laid out nor measured: showing a widget activates its layouts,
    # and the fit after its slide measures it.
    tree = shown_tree(root, live)
    # The marks below are plain instance attributes; read through __dict__, since a miss through
    # getattr takes PySide's slow path.
    for widget in tree:
        widget.__dict__.pop("_column_fit_dormant", None)
        if widget.layout() is not None:
            widget.layout().activate()
    # A collapsed branch must still retire the minima fitted inside it, once each time it hides.
    for branch in hidden:
        if not branch.__dict__.get("_column_fit_dormant"):
            retire_fit_minima(branch)
            branch._column_fit_dormant = True
    # Segments own their button geometry.
    children = [child for child in tree[1:] if
                (child.hasHeightForWidth() or "_column_fit_applied_height" in child.__dict__)
                and not (isinstance(child.parentWidget(), _SegmentedView)
                         and child in child.parentWidget().buttons)]
    bases = {}
    for child in children:
        marks = child.__dict__
        base_height = marks.get("_column_fit_base_height")
        applied_height = marks.get("_column_fit_applied_height")
        if base_height is None or (applied_height is not None and child.minimumHeight() != applied_height):
            base_height = child.minimumHeight()
            child._column_fit_base_height = base_height
        bases[child] = base_height
    raised = False
    for child in reversed(children):
        layout = child.layout()
        if layout is not None:
            layout.activate()
            child.minimumSizeHint()
        required = bases[child]
        if child.width() > 0:
            natural = None
            if isinstance(child, _ReadingLabel):
                key = (min(child.width(), child.maximumWidth()), child.minimumWidth(),
                       bases[child], child.maximumHeight())
                natural = child.__dict__.get('_hfw', {}).get(key)
            if natural is None:
                # QLabel includes its current floor; its existing cache retains the
                # natural measurement at the authored floor until text/style/width changes.
                if isinstance(child, QLabel) and child.minimumHeight() != bases[child]:
                    child.setMinimumHeight(bases[child])
                natural = child.heightForWidth(child.width())
            required = max(required, natural)
            # A wrapping label's minimum hint measures its narrowest word, not its allocated width.
            if not isinstance(child, QLabel):
                required = max(required, child.minimumSizeHint().height())
                # Layout hints retain labels' preferred wrapping width; their current HFW is authoritative.
                if layout is None and not child.property("ledger_role"):
                    required = max(required, child.sizeHint().height())
        if child.minimumHeight() != required:
            child.setMinimumHeight(required)
            parent = child.parentWidget()
            if parent is not None and parent.layout() is not None:
                parent.layout().invalidate()
        child._column_fit_applied_height = required
        raised = raised or required != bases[child]
    if raised:
        # A root inside a retired branch (a hidden deck fitted on its own) raises minima the
        # branch's mark would otherwise keep from being retired.
        ancestor = root.parentWidget()
        while ancestor is not None:
            ancestor.__dict__.pop("_column_fit_dormant", None)
            ancestor = ancestor.parentWidget()
    for widget in tree:
        if widget.layout() is not None:
            widget.layout().activate()


def set_role(widget: QWidget, role: str) -> None:
    if widget.property("vernier") != role:
        widget.setProperty("vernier", role)
        theme.repolish(widget)


def _elide_lines(text: str, metrics: QFontMetrics, width: int) -> str:
    """Elide each painted line independently, preserving line structure and the source string."""
    return "\n".join(metrics.elidedText(line, Qt.TextElideMode.ElideRight, max(0, width))
                     for line in text.split("\n"))


def _elide_with_suffix(text: str, suffix: str, metrics: QFontMetrics, width: int) -> str:
    """Keep a machine row's platform/status suffix visible while its leading name is elided."""
    suffix_width = metrics.horizontalAdvance(suffix)
    if not suffix or not text.endswith(suffix) or suffix_width >= width:
        return _elide_lines(text, metrics, width)
    leading = text[:-len(suffix)]
    return _elide_lines(leading, metrics, width - suffix_width) + suffix


def _elision_tooltip(widget: QWidget, source: str, displayed: str) -> None:
    """Expose the complete text on hover when this widget has to elide it, without replacing a
    deliberate tooltip supplied by its caller."""
    previous = getattr(widget, "_elision_tooltip", None)
    current = widget.toolTip()
    if current and current != previous:
        return
    tooltip = source if displayed != source else ""
    if current != tooltip:
        widget.setToolTip(tooltip)
    widget._elision_tooltip = tooltip or None


class ElidingButton(QPushButton):
    """A native QPushButton that paints an end ellipsis while retaining its complete Qt text."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._elision_suffix = ""
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Preferred)
        self.setSizePolicy(policy)

    def set_elision_suffix(self, suffix: str) -> None:
        if suffix != self._elision_suffix:
            self._elision_suffix = suffix
            self.updateGeometry()
            self.update()

    def displayed_text(self) -> str:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        content = self.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, self)
        displayed = _elide_with_suffix(self.text(), self._elision_suffix,
                                        self.fontMetrics(), content.width())
        _elision_tooltip(self, self.text(), displayed)
        return displayed

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        size = super().minimumSizeHint()
        metrics = self.fontMetrics()
        text_width = max((metrics.horizontalAdvance(line.replace("&", ""))
                          for line in self.text().split("\n")), default=0)
        ellipsis_width = metrics.horizontalAdvance("…")
        size.setWidth(max(ellipsis_width, size.width() - text_width + ellipsis_width))
        return size

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QStylePainter(self)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = self.displayed_text()
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)


class ElidingLabel(QLabel):
    """A single-line label that paints an end ellipsis while retaining its complete Qt text."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)

    def displayed_text(self) -> str:
        content = self.contentsRect().adjusted(self.margin(), self.margin(),
                                               -self.margin(), -self.margin())
        indent = self.indent()
        if indent > 0:
            content.adjust(indent, 0, 0, 0)
        displayed = _elide_lines(self.text(), self.fontMetrics(), content.width())
        _elision_tooltip(self, self.text(), displayed)
        return displayed

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        size = super().minimumSizeHint()
        metrics = self.fontMetrics()
        text_width = max((metrics.horizontalAdvance(line) for line in self.text().split("\n")),
                         default=0)
        ellipsis_width = metrics.horizontalAdvance("…")
        size.setWidth(max(ellipsis_width, size.width() - text_width + ellipsis_width))
        return size

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        option = QStyleOptionFrame()
        self.initStyleOption(option)
        painter = QStylePainter(self)
        painter.drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option)
        content = self.contentsRect().adjusted(self.margin(), self.margin(),
                                               -self.margin(), -self.margin())
        indent = self.indent()
        if indent > 0:
            content.adjust(indent, 0, 0, 0)
        alignment = QStyle.visualAlignment(self.layoutDirection(), self.alignment())
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(content, alignment, self.displayed_text())


def refresh_colours(root: QWidget) -> None:
    """Re-paints every colour under `root` after theme.set_dark() swaps the palette: `update()`
    for a widget that reads theme.colour() at paint time (nearly all of them), plus that widget's
    own `refresh_colours()` for one that instead baked a colour into a stylesheet or rich text at
    construction."""
    for widget in (root, *root.findChildren(QWidget)):
        own_refresh = getattr(widget, "refresh_colours", None)
        if callable(own_refresh):
            own_refresh()
        widget.update()


class Eyebrow(_ReadingLabel):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(i18n.upper(text) if i18n.turkic() else text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("vernier", "eyebrow")
        self.setFont(theme.eyebrow_font())
        self.setWordWrap(True)
        self.setMinimumWidth(0)


def paint_badge_text(painter, box, text, wrap=False):
    # Font ascent/leading centres the line box, leaving capitals visibly above the pill's centre.
    if not text:
        return
    layout = QTextLayout(text, painter.font())
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere if wrap else QTextOption.WrapMode.NoWrap)
    layout.setTextOption(option)
    layout.beginLayout()
    height = 0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(box.width())
        line.setPosition(QPointF(0, height))
        height += line.height()
    layout.endLayout()
    # Glyph runs retain shaping, font fallback and bidi order, including wrapped status phrases.
    runs = layout.glyphRuns()
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    ink = QRectF()
    outlined = True
    for run in runs:
        raw = run.rawFont()
        for glyph, position in zip(run.glyphIndexes(), run.positions()):
            bounds = raw.boundingRect(glyph).translated(position)
            glyph_path = raw.pathForGlyph(glyph)
            if not bounds.isEmpty():
                ink = ink.united(bounds)
                outlined = outlined and not glyph_path.isEmpty()
            path.addPath(glyph_path.translated(position))
    if not outlined or path.isEmpty():
        layout.draw(painter, box.center() - ink.center())
        return
    # Centre the physical pixel envelope so fractional glyph edges retain balanced antialiasing.
    scale = painter.device().devicePixelRatioF()
    pixels = QTransform.fromScale(scale, scale).mapRect(path.boundingRect()).toAlignedRect()
    centre = QRectF(pixels).center()
    path.translate(box.center() - QPointF(centre.x() / scale, centre.y() / scale))
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillPath(path, painter.pen().brush())
    painter.restore()


class _BadgeTextPainter(QObject):
    @theme.qt_override
    def eventFilter(self, label, event):
        if event.type() != QEvent.Type.Paint:
            return False
        painter = QPainter(label)
        painter.setFont(label.font())
        painter.setPen(label.palette().color(QPalette.ColorRole.WindowText))
        paint_badge_text(painter, QRectF(label.contentsRect()), label.text(), label.wordWrap())
        painter.end()
        return True


def centre_badge_text(label):
    label._badge_painter = _BadgeTextPainter(label)
    label.installEventFilter(label._badge_painter)


def paint_alpha(painter: QPainter, box: QRectF, surface: str | None = None) -> None:
    """The Alpha mark in `box`: the eyebrow's tracked capitals in amber inside a hairline amber
    outline. Amber, not signal, because signal means live; the outline, not a fill, so it stays
    quieter than the title it sits beside."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(theme.colour("amber")), 1))
    painter.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), tokens.RADIUS["field"], tokens.RADIUS["field"])
    painter.setFont(theme.eyebrow_font("readout_key"))
    paint_badge_text(painter, box, i18n.upper(tr(core_alpha.label(surface))))
    painter.restore()


def paint_alpha_ring(painter: QPainter, centre: QPointF) -> None:
    """The mark where a row cannot fit the word: the same amber hairline, closed to a 7 px ring."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(theme.colour("amber")), 1.25))
    painter.drawEllipse(centre, 3.5, 3.5)
    painter.restore()


def alpha_size(surface: str | None = None) -> QSize:
    metrics = QFontMetrics(theme.eyebrow_font("readout_key"))
    return QSize(metrics.horizontalAdvance(i18n.upper(tr(core_alpha.label(surface)))) + 12, metrics.height() + 4)


class AlphaBadge(QWidget):
    """Marks one surface new in Beamer 1.6 (`surface` is its core.alpha id). Takes no focus."""

    def __init__(self, surface: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.surface = surface
        self.setProperty("alpha_surface", surface)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedSize(alpha_size(surface))
        self.setToolTip(tr(core_alpha.tip(surface)))
        self.setAccessibleName(tr(core_alpha.label(surface)))
        self.setAccessibleDescription(tr(core_alpha.tip(surface)))

    def refresh_fonts(self) -> None:
        # theme.refresh_fonts hook: the fixed size was measured in the old face, so a wider face
        # painted the word past the outline until a fresh start (windows-82).
        size = alpha_size(self.surface)
        if self.size() != size or self.minimumSize() != size:
            self.setFixedSize(size)

    @theme.qt_override
    def paintEvent(self, event) -> None:
        paint_alpha(QPainter(self), QRectF(self.rect()), self.surface)


class _AlphaLine(QWidget):
    """A title and its mark on one line, or the mark under the title when the line is too narrow
    for both at the title's own width, as FormRow drops its control under its label."""

    def __init__(self, widget: QWidget, surface: str) -> None:
        super().__init__()
        self.setProperty("vernier", "plain")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.title = widget
        self.badge = AlphaBadge(surface, self)
        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(8)
        self._box.addWidget(widget, 0)
        self._box.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self._box.addStretch(1)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if isinstance(self.title, QLabel):
            required = self.title.fontMetrics().horizontalAdvance(self.title.text())
            wraps = self.width() < required + 8 + self.badge.width()
            if self.title.wordWrap() != wraps:
                self.title.setWordWrap(wraps)
        # A wrapping label can always narrow, so only a title with a fixed one-line width drops it.
        wraps = isinstance(self.title, QLabel) and self.title.wordWrap()
        stacked = not wraps and self.width() < self.title.sizeHint().width() + 8 + self.badge.width()
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        if self._box.direction() != direction:
            self._box.setDirection(direction)
            self._box.setAlignment(self.badge, Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignVCenter)


def with_alpha(widget: QWidget, surface: str | None) -> QWidget:
    """`widget` with the Alpha mark 8 px after it on one line, in an alpha build; `widget` itself
    otherwise. The mark follows the title's own text, not the line's far end, so the two read as
    one; a wrapping title wraps before the mark is ever squeezed at the narrowest window."""
    if not core_alpha.marked(surface):
        return widget
    return _AlphaLine(widget, surface)


class CardLayout(QVBoxLayout):
    """Card padding cannot be removed by a page's composition margins."""

    def setContentsMargins(self, *margins):
        if len(margins) == 1:
            value = margins[0]
            margins = (value.left(), value.top(), value.right(), value.bottom())
        super().setContentsMargins(*(max(round(tokens.CARD_PADDING), value) for value in margins))


class Card(QFrame):
    def __init__(self, role="module", parent=None):
        super().__init__(parent)
        self.setProperty("vernier", role)
        self.body = CardLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(round(tokens.MODULE_CONTENT_GAP))


def embed_card(card):
    """The enclosing section owns the inset and panel of an embedded card."""
    set_role(card, 'plain')
    QVBoxLayout.setContentsMargins(card.body, 0, 0, 0, 0)


class Module(Card):
    """One `panel` cell in the rack, eyebrow first."""

    def __init__(self, title: str, parent: QWidget | None = None, *, heading=False, alpha: str | None = None,
                 trailing: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        self.eyebrow = label(title, "body", wrap=True) if heading else Eyebrow(title)
        if heading:
            self.eyebrow.setFont(theme.font(tokens.TYPE["body"], 600))
        heading = with_alpha(self.eyebrow, alpha) if alpha else self.eyebrow
        if trailing is None:
            self.body.addWidget(heading)
        else:
            self.header = QWidget(self)
            self.header.setProperty("vernier", "plain")
            row = QHBoxLayout(self.header)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(12)
            row.addWidget(heading, 1)
            row.addWidget(trailing, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.body.addWidget(self.header)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        adapt = getattr(self, 'adapt_to_width', None)
        if callable(adapt):
            adapt(event.size().width())


class SameDot(QWidget):
    def __init__(self, role: str, parent=None) -> None:
        super().__init__(parent)
        self.role = role
        self.setFixedSize(8, 8)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.colour(self.role)))
        painter.drawEllipse(self.rect())


class SameMarker(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setProperty("vernier", "plain")
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(8)
        self.chip = QFrame(self)
        self.chip.setObjectName("sameChip")
        self.chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.chip_row = QHBoxLayout(self.chip)
        self.chip_row.setContentsMargins(8, 2, 8, 2)
        self.chip_row.setSpacing(5)
        self.dot = SameDot("signal", self.chip)
        self.chip_text = label("", "small")
        self.chip_text.setFont(theme.font(tokens.TYPE["small"], 600))
        self.chip_row.addWidget(self.dot)
        self.chip_row.addWidget(self.chip_text)
        self.row.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.detail = label("", "note", wrap=True)
        self.detail.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        # No alignment flag: one would size the wrapping label to its narrow hint instead of its cell.
        self.row.addWidget(self.detail, 100)
        # The note fills first and stops at the reading width; only the room past it goes here, so
        # a wide card keeps the note at the card's text edge instead of centring it.
        self.row.addStretch(1)
        self.undo = ActionButton(tr("Undo"), self)
        self.undo.setProperty("vernier", "small")
        self._undo_callback = None
        self.undo.clicked.connect(self._undo)
        self.undo.hide()
        self.row.addWidget(self.undo, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.set_state("", "", "off")

    def set_state(self, chip: str, detail: str, state: str, undo=None) -> None:
        self.chip_text.setText(chip)
        self.detail.setText(detail)
        self.chip.setVisible(bool(chip))
        self.undo.setVisible(bool(chip) and callable(undo))
        self._undo_callback = undo if callable(undo) else None
        following = state == "following"
        self.dot.setVisible(following)
        border = theme.colour("rule")
        ground = theme.colour("signal_dim") if following else theme.colour("panel")
        ink = theme.colour("ink")
        # By name: a bare QFrame rule would also box the QLabel inside, which is a QFrame too.
        chip_style = f"QFrame#sameChip {{ border: 1px solid {border}; border-radius: 10px; background: {ground}; }}"
        text_style = f"color: {ink}; background: transparent; border: none;"
        if self.chip.styleSheet() != chip_style:
            self.chip.setStyleSheet(chip_style)
        if self.chip_text.styleSheet() != text_style:
            self.chip_text.setStyleSheet(text_style)

    def _undo(self) -> None:
        if self._undo_callback is not None:
            self._undo_callback()


class WayTile(QAbstractButton):
    """A checkable way with its destination detail inside the same keyboard target."""

    def __init__(self, title: str, detail: str, parent=None) -> None:
        super().__init__(parent)
        self.setFont(theme.font(theme.TYPE["body"]))  # the active face at construction, like ActionButton
        self.setText(title)
        self.setAccessibleName(title)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("vernier", "plain")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        column = QVBoxLayout(self)
        column.setContentsMargins(34, 8, 12, 8)
        column.setSpacing(2)
        self.title = label(title, "body", wrap=True)
        self.title.setFont(theme.font(tokens.TYPE["body"], 600))
        self.detail = label(detail, "small", wrap=True)
        for item in (self.title, self.detail):
            item.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            column.addWidget(item)
        self.set_detail(detail)
        self.toggled.connect(self.update)

    def set_detail(self, text: str) -> None:
        if self.detail.text() != text:
            self.detail.setText(text)
        if self.accessibleDescription() != text:
            self.setAccessibleDescription(text)

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        return QSize(100, 52)

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.45)
        painter.fillRect(self.rect(), QColor(theme.colour("ground")))
        painter.setPen(QColor(theme.colour("signal" if focus_ring_visible(self) else "rule")))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        box = QRectF(12, 11, 14, 14)
        painter.setPen(QColor(theme.colour("signal" if self.isChecked() else "edge")))
        painter.setBrush(QColor(theme.colour("signal" if self.isChecked() else "well")))
        painter.drawRoundedRect(box, 3, 3)
        if self.isChecked():
            painter.setPen(QPen(QColor(theme.colour("ground")), 2))
            painter.drawLine(QPointF(15, 18), QPointF(18, 21))
            painter.drawLine(QPointF(18, 21), QPointF(24, 14))


class Figure(QLabel):
    """A ruler value with a large numeral and a small unit on the same baseline."""

    NATURAL_HEIGHT = 64

    def __init__(self, text: str, parent=None) -> None:
        super().__init__(text, parent)
        self.setProperty("vernier", "plain")
        self.setMinimumWidth(0)
        self.setFixedHeight(self.NATURAL_HEIGHT)

    def _fonts(self):
        """A row's value pill is shorter than a numeral line; there the value reads at body size,
        like the other row readouts, instead of being cut off at the pill's edge."""
        if self.height() >= self.NATURAL_HEIGHT:
            return theme.mono_font(tokens.TYPE["numeral"]), theme.font(tokens.TYPE["small"]), False
        body = theme.font(tokens.TYPE["body"])
        return body, body, True

    @theme.qt_override
    def sizeHint(self) -> QSize:
        number, _, unit = self.text().partition(" ")
        number_font, unit_font, _compact = self._fonts()
        width = QFontMetrics(number_font).horizontalAdvance(number)
        width += 6 + QFontMetrics(unit_font).horizontalAdvance(unit)
        return QSize(width, self.height() if self.minimumHeight() == self.maximumHeight() else self.NATURAL_HEIGHT)

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        number, _, unit = self.text().partition(" ")
        number_font, unit_font, compact = self._fonts()
        painter = QPainter(self)
        metrics = QFontMetrics(number_font)
        width = metrics.horizontalAdvance(number) + 6 + QFontMetrics(unit_font).horizontalAdvance(unit)
        left = max(0, self.width() - width) if compact else 0
        baseline = (self.height() - metrics.height()) // 2 + metrics.ascent() if compact else metrics.ascent()
        painter.setFont(number_font)
        painter.setPen(QColor(theme.colour("ink")))
        painter.drawText(left, baseline, number)
        painter.setFont(unit_font)
        painter.setPen(QColor(theme.colour("ink_3")))
        painter.drawText(left + metrics.horizontalAdvance(number) + 6, baseline, unit)


class ActionButton(QPushButton):
    """An intrinsic action whose full label remains readable in a narrow column."""

    def __init__(self, text="", parent=None):
        if isinstance(text, QWidget) and parent is None:
            parent, text = text, ""
        if text is None:
            text = ""
        super().__init__(text, parent)
        # The active face at construction, as other widgets take it: inherited, a fresh start with a
        # saved "readable" or "system" choice left every ActionButton in Hanken Grotesk. Set
        # explicitly, theme.refresh_fonts retargets it on a live switch; the stylesheet keeps size and weight.
        self.setFont(theme.font(theme.TYPE["body"]))
        self.setMaximumWidth(240)
        self.setMinimumHeight(28)
        policy = QSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    # Style sheets set chrome by `vernier` kind; they reach the widget through these events.
    _CHROME_EVENTS = (QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.Polish,
                      QEvent.Type.DynamicPropertyChange, QEvent.Type.LayoutDirectionChange,
                      QEvent.Type.ApplicationFontChange, QEvent.Type.ScreenChangeInternal,
                      QEvent.Type.DevicePixelRatioChange)

    @theme.qt_override
    def event(self, event):
        if event.type() in self._CHROME_EVENTS:
            self.__dict__.pop("_chrome_cache", None)
            self.__dict__.pop("_text_measurements", None)
        result = super().event(event)
        # A role property changes before its stylesheet is repolished; do not cache old chrome.
        if (event.type() != QEvent.Type.DynamicPropertyChange
                and event.type() in (*self._CHROME_EVENTS, QEvent.Type.Show, QEvent.Type.ParentChange)):
            self._fit_action_width()
        return result

    def _fit_action_width(self):
        # Equal-width choices and editable recorders own their own sizing contracts.
        if type(self) is ActionButton and self.property("vernier") != "choice":
            # Composite actions can put wrapping text in a child label and request
            # the available width. Their empty native caption is not their measure.
            expanding = self.sizePolicy().horizontalPolicy() in (
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
            self.setMaximumWidth(16777215 if expanding else self.sizeHint().width())

    def setText(self, text):
        super().setText(text)
        self._fit_action_width()

    def setFlat(self, flat):
        self.__dict__.pop("_chrome_cache", None)
        self.__dict__.pop("_text_measurements", None)
        super().setFlat(flat)

    def _chrome_axes(self):
        """Style border and padding differ by `vernier` kind. Measure both axes so the label's
        measured bounds fit the content rectangle used to paint it. Settling Crossing asks
        10,000 times on its first show, so the answer is kept until the style changes."""
        cached = self.__dict__.get("_chrome_cache")
        if cached is not None:
            return cached
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.rect = QRect(0, 0, 100, 100)
        content = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, self)
        cached = self.__dict__["_chrome_cache"] = (option.rect.width() - content.width(),
                                                    option.rect.height() - content.height())
        return cached

    def _chrome(self, vertical=False):
        return self._chrome_axes()[1 if vertical else 0]

    @theme.qt_override
    def heightForWidth(self, width):
        width = min(width, self.maximumWidth())
        minimum = self.minimumHeight()
        if minimum == getattr(self, '_column_fit_applied_height', None):
            minimum = self._column_fit_base_height
        horizontal_chrome, vertical_chrome = self._chrome_axes()
        room = max(1, width - horizontal_chrome)
        vertical_chrome = max(10, vertical_chrome)
        text = self.text()
        cached = getattr(self, '_text_measurements', None)
        if cached is None or cached[0] != text:
            metrics = self.fontMetrics()
            cached = self._text_measurements = (text, metrics, metrics.horizontalAdvance(text), {}, metrics.height())
        metrics = cached[1]
        heights = cached[3]
        if room not in heights:
            if len(heights) >= 16:
                heights.clear()
            heights[room] = metrics.boundingRect(
                QRect(0, 0, room, 10000), int(Qt.TextFlag.TextWordWrap), text).height()
        height = heights[room]
        if cached[2] < room:
            # boundingRect wraps a label that exactly fills its room, so a button at its own
            # sizeHint asked for two lines.
            return max(28, minimum, max(cached[4], height) + vertical_chrome)
        return max(28, minimum, height + vertical_chrome)

    @theme.qt_override
    def sizeHint(self):
        chrome = self._chrome()
        metrics = self.fontMetrics()
        natural = max(64, metrics.horizontalAdvance(self.text()) + chrome + 2)
        if self.property("settings_link"):
            # A settings link reads as one line of text: ask for its whole caption plus the padding it
            # needs in every state. Its zero minimum still lets a narrow column shorten it.
            return QSize(natural, self.heightForWidth(natural))
        width = natural
        if width > 240:
            # Break between words when a translated compound needs more than the usual cap.
            widest_word = max((metrics.horizontalAdvance(word) for word in self.text().split()), default=0)
            width = min(natural, max(240, widest_word + chrome + 2))
        return QSize(width, self.heightForWidth(width))

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, 28)

    def displayed_text(self):
        return self.text()

    @theme.qt_override
    def paintEvent(self, event):
        painter = QStylePainter(self)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        content = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, self)
        link = self.property("vernier") == "small-link"
        if link:
            painter.setPen(option.palette.color(QPalette.ColorRole.ButtonText))
            font = QFont(self.font())
            font.setUnderline(True)
            painter.setFont(font)
        elif self.property("vernier") in ("choice", "map_action") and self.isChecked() and self.isEnabled():
            painter.setPen(QColor(theme.selected_ink()))
        elif self.property("vernier") in ("primary", "live") and self.isEnabled():
            painter.setPen(QColor(theme.colour("ground")))
        else:
            painter.setPen(option.palette.color(QPalette.ColorRole.ButtonText))
        painter.drawText(content, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.text())


class HighlightButton(QPushButton):
    """A button whose words are child widgets in its own row, such as a caption and a chevron.

    The hover, pressed and focus fills paint the button's whole box, and style sheet padding never
    reaches child widgets. So the row itself keeps tokens.LINK_PADDING inside every edge, and the
    button asks for its content's width: a fill never touches the words, and never spans the spare
    width of the row it sits in. theme.py holds the one set of state rules, matched on `state_fill`."""

    def __init__(self, parent=None):
        super().__init__(parent)
        # Not flat: a flat button skips the style sheet background, which is the fill.
        self.setFlat(False)
        self.setProperty("state_fill", True)
        self.setProperty("hovered", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.content = QHBoxLayout(self)
        horizontal, vertical = tokens.LINK_PADDING
        self.content.setContentsMargins(horizontal, vertical, horizontal, vertical)
        self.content.setSpacing(4)

    def set_hovered(self, hovered):
        # A property, not :hover, so a pointer resting on a child label still marks the button.
        if bool(self.property("hovered")) != bool(hovered):
            self.setProperty("hovered", bool(hovered))
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    @theme.qt_override
    def enterEvent(self, event):
        self.set_hovered(True)
        super().enterEvent(event)

    @theme.qt_override
    def leaveEvent(self, event):
        self.set_hovered(False)
        super().leaveEvent(event)

    @theme.qt_override
    def sizeHint(self):
        return self.content.totalSizeHint().expandedTo(self.minimumSize())

    @theme.qt_override
    def minimumSizeHint(self):
        return self.content.totalMinimumSize()


class ElidingActionButton(ActionButton):
    """An ActionButton whose label names something of any length (a machine): one line, elided to
    the width it has, the whole label in its tooltip."""

    def __init__(self, text="", parent=None, *, tooltip=None):
        super().__init__(text, parent)
        self.full_text = text
        self.setAccessibleName(text)
        self._full_tooltip = tooltip

    def set_full_text(self, text):
        self.full_text = text
        self.setAccessibleName(text)
        self._elide()
        self.updateGeometry()

    def _elide(self):
        room = max(1, self.width() - self._chrome() - 2)
        metrics = QFontMetrics(self.font())
        # sizeHint measures with the integer advance; elidedText with the fractional one, so a
        # button at its own hint cut its label ("Send input acro…"). Same metric both ways.
        shown = (self.full_text if metrics.horizontalAdvance(self.full_text) <= room
                 else metrics.elidedText(self.full_text, Qt.TextElideMode.ElideRight, room))
        if shown != self.text():
            self.setText(shown)
        self.setToolTip(self._full_tooltip if self._full_tooltip is not None else
                        self.full_text if shown != self.full_text else "")

    @theme.qt_override
    def sizeHint(self):
        width = min(self.maximumWidth(), max(64, self.fontMetrics().horizontalAdvance(self.full_text) + self._chrome() + 2))
        return QSize(width, max(30, self.fontMetrics().height() + 12))

    @theme.qt_override
    def heightForWidth(self, width):
        return max(30, self.fontMetrics().height() + 12)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()


def balanced_setting_row(widget):
    parent = widget
    while parent is not None:
        flag = parent.property("balanced_setting_rows")
        if flag is not None:
            return bool(flag)
        parent = parent.parentWidget()
    return False


class SettingValuePill(QFrame):
    """Content-sized actions and switches; larger editors keep a summary and details."""

    def __init__(self, control, value=None):
        super().__init__()
        detach_widget(control)
        self._control_retired = False
        from core.row_descriptions import STATE_PILL_SIZE
        self.setProperty("vernier", "plain")
        compact = isinstance(control, QAbstractButton)
        if compact:
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
            self.setMaximumWidth(STATE_PILL_SIZE[0])
        self.details = QWidget(self)
        self.details.setProperty("vernier", "plain")
        details = QVBoxLayout(self.details)
        details.setContentsMargins(0, 0, 0, 0)
        self.details.hide()
        self.control = control
        self._value = value
        self._control_minimum_width = control.minimumWidth()
        self._control_maximum_width = control.maximumWidth()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        if compact:
            layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        self.summary = None
        rich = (isinstance(control, _SegmentedView)
                and (control.required > 244 or control.columns))
        natural_height = max(control.minimumSizeHint().height(), control.sizeHint().height(),
                             control.heightForWidth(244) if control.hasHeightForWidth() else 0,
                             control.minimumHeight())
        rich = rich or (not isinstance(control, QLineEdit) and natural_height > 40)
        rich = rich or control.minimumWidth() > 244
        if rich:
            layout.setSizeConstraint(QLayout.SizeConstraint.SetDefaultConstraint)
            self.setFixedSize(*STATE_PILL_SIZE)
            details.addWidget(control)
            self.summary = label("", "body", wrap=True)
            self.summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.summary.setAccessibleName(control.accessibleName())
            self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            layout.addWidget(self.summary)
            self._value = value
            self.details.installEventFilter(self)
            for button in control.findChildren(QAbstractButton):
                button.toggled.connect(self.refresh_value)
            if isinstance(control, (QSlider, QAbstractSpinBox)):
                control.valueChanged.connect(self.refresh_value)
            elif isinstance(control, QComboBox):
                control.currentTextChanged.connect(self.refresh_value)
            self.refresh_value()
            self._show_details()
        else:
            control.setMinimumWidth(min(244, control.minimumWidth()))
            control.setMaximumWidth(min(244, control.maximumWidth()))
            policy = control.sizePolicy()
            if policy.horizontalPolicy() == QSizePolicy.Policy.Ignored:
                policy.setHorizontalPolicy(QSizePolicy.Policy.Preferred)
                control.setSizePolicy(policy)
            if isinstance(control, _SegmentedView):
                # A cap wider than the segments would leave the bar short of the row's trailing edge.
                control.set_cap(min(244, control.cap))
            layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        if isinstance(control, QComboBox):
            self._combo_fit_timer = QTimer(self)
            self._combo_fit_timer.setSingleShot(True)
            self._combo_fit_timer.timeout.connect(self._fit_combo)
            control.installEventFilter(self)
            control.currentTextChanged.connect(self._fit_combo)
            for signal in (control.model().rowsInserted, control.model().rowsRemoved,
                           control.model().dataChanged, control.model().modelReset):
                signal.connect(self._fit_combo)
            self._fit_combo()

    @theme.qt_override
    def sizeHint(self):
        # Rich summaries have a fixed frame; its label can have a much smaller layout hint.
        return super().sizeHint().expandedTo(self.minimumSize())

    def _fit_combo(self, *_args):
        if self._control_retired:
            return
        control = self.control
        if not isValid(control) or not (self.isAncestorOf(control) or self.details.isAncestorOf(control)):
            return
        option = QStyleOptionComboBox()
        control.initStyleOption(option)
        option.rect = QRect(0, 0, 100, 100)
        content = control.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option,
            QStyle.SubControl.SC_ComboBoxEditField, control)
        metrics = control.fontMetrics()
        required = max((max(metrics.horizontalAdvance(control.itemText(index)),
                            metrics.boundingRect(control.itemText(index)).width())
                        for index in range(control.count())), default=0) + 100 - content.width() + 2
        if required <= 244:
            if self.summary is None:
                minimum = min(control.maximumWidth(), max(required, min(244, self._control_minimum_width)))
                if control.minimumWidth() != minimum:
                    control.setMinimumWidth(minimum)
            if self.summary is not None:
                QTimer.singleShot(0, self, self.refresh_value)
            return
        focused = control.hasFocus()
        if self.summary is None:
            from core.row_descriptions import STATE_PILL_SIZE
            self.setFixedSize(*STATE_PILL_SIZE)
            self.layout().removeWidget(control)
            self.details.layout().addWidget(control)
            self.summary = label("", "body", wrap=True)
            self.summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.summary.setAccessibleName(control.accessibleName())
            self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.layout().addWidget(self.summary)
            self.details.installEventFilter(self)
            self._show_details()
        control.setMinimumWidth(0)
        control.setMaximumWidth(max(self._control_maximum_width, required))
        self.refresh_value()
        QTimer.singleShot(0, self, self.refresh_value)
        if focused:
            control.setFocus()

    def _show_details(self):
        self.details.show()
        self.details.updateGeometry()
        from feature_ledger import CapabilityLedgerPage
        parent = self.parentWidget()
        while parent is not None:
            parent.updateGeometry()
            if isinstance(parent, CapabilityLedgerPage):
                parent._schedule_adapt()
                break
            parent = parent.parentWidget()

    def refresh_value(self, *_args):
        if self._control_retired:
            return
        if self.summary is None:
            return
        text = self._value() if self._value else None
        if text is None:
            if isinstance(self.control, QComboBox):
                text = self.control.currentText()
            elif isinstance(self.control, (QSlider, QAbstractSpinBox)):
                text = str(self.control.value())
            elif isinstance(self.control, QLabel):
                text = self.control.text()
            elif isinstance(self.control, InputRecorder):
                text = self.control.title
            else:
                checked = [button.text() for button in self.control.findChildren(QAbstractButton)
                           if button.isChecked()]
                text = ", ".join(checked) or self.control.accessibleName()
        shown = str(text)
        if isinstance(self.control, QComboBox):
            margins = self.layout().contentsMargins()
            room = self.contentsRect().height() - margins.top() - margins.bottom()
            width = self.contentsRect().width() - margins.left() - margins.right()
            metrics = self.summary.fontMetrics()
            required = metrics.boundingRect(0, 0, max(1, width), 16777215,
                                            int(Qt.TextFlag.TextWordWrap), shown).height()
            if metrics.horizontalAdvance(shown) > width or required > room:
                shown = tr("Selected") if self.control.currentIndex() >= 0 else tr("Choose")
            if self.summary.toolTip() != str(text):
                self.summary.setToolTip(str(text))
            if self.summary.accessibleDescription() != str(text):
                self.summary.setAccessibleDescription(str(text))
        if self.summary.text() != shown:
            self.summary.setText(shown)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if (watched is self.control and event.type() == QEvent.Type.ParentChange
                and not self.isAncestorOf(watched) and not self.details.isAncestorOf(watched)):
            watched.removeEventFilter(self)
            self._control_retired = True
            if hasattr(self, '_combo_fit_timer'):
                self._combo_fit_timer.stop()
            self.hide()
            return False
        if watched is self.details and event.type() == QEvent.Type.LayoutRequest:
            self.refresh_value()
        if watched is self.control and isinstance(watched, QComboBox) and event.type() in (
                QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._combo_fit_timer.start(0)
        return False


def field_text_width(control, characters, count):
    metrics = control.fontMetrics()
    widest_digit = max(metrics.horizontalAdvance(char) for char in characters)
    return count * widest_digit + 2 * (tokens.STATE_PADDING[0] + 1) + 4


def combo_caption_width(control, captions):
    option = QStyleOptionComboBox()
    control.initStyleOption(option)
    option.rect = QRect(0, 0, 100, 100)
    content = control.style().subControlRect(
        QStyle.ComplexControl.CC_ComboBox, option,
        QStyle.SubControl.SC_ComboBoxEditField, control)
    metrics = control.fontMetrics()
    text_width = max((metrics.horizontalAdvance(caption) for caption in captions), default=0)
    return text_width + 100 - content.width() + 2


def fit_combo_caption(control, available_width, minimum_width=0):
    if not control.currentText():
        control.setMinimumWidth(minimum_width)
        return
    width = combo_caption_width(control, (control.itemText(index) for index in range(control.count())))
    required = min(control.maximumWidth(), available_width, width)
    control.setMinimumWidth(max(minimum_width, required))


class FormRow(QWidget):
    """The shared label track stacks before it would compress a setting's control."""

    def __init__(self, heading, control, notes=(), parent=None):
        super().__init__(parent)
        self.setProperty("vernier", "plain")
        self.setMinimumHeight(24)
        self.heading = heading
        self.control = control
        control.setProperty("setting_caption", heading.text())
        self._control_minimum_width = control.minimumWidth()
        self._notes = tuple(notes)
        targets = self._name_controls(control, heading.text())
        if targets:
            heading.setBuddy(targets[0])
        description = " ".join(note.text() for note in self._notes if isinstance(note, QLabel))
        for target in targets:
            if description and not target.accessibleDescription():
                target.setAccessibleDescription(description)
        heading.setProperty("form_label", True)
        heading.setWordWrap(False)
        heading.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self._outer.setSpacing(0)
        self._header = QWidget()
        self._header.setProperty("vernier", "plain")
        self._box = QBoxLayout(QBoxLayout.Direction.TopToBottom, self._header)
        self._outer.addWidget(self._header)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(8)
        self.reading = heading
        if self._notes:
            self.reading = QWidget()
            self.reading.setProperty("vernier", "plain")
            reading = QVBoxLayout(self.reading)
            reading.setContentsMargins(0, 0, 0, 0)
            reading.setSpacing(8)
            reading.addWidget(heading)
            for note in self._notes:
                reading.addWidget(note)
        self._box.addWidget(self.reading, 0, Qt.AlignmentFlag.AlignVCenter)
        holder = QWidget()
        self.holder = holder
        holder.setProperty("vernier", "plain")
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        # A wrapping label as an aligned item would get its size hint's width, narrower than the
        # height the row reserved for it (InputRecorder's hint); its text is left-aligned anyway.
        self._wraps = isinstance(control, QLabel) and control.wordWrap()
        column.addWidget(control, 0, Qt.AlignmentFlag(0) if self._wraps else Qt.AlignmentFlag.AlignRight)
        self._box.addWidget(holder, 1)
        self._inline = None
        if isinstance(control, QComboBox):
            control.currentTextChanged.connect(self._adapt)

    @staticmethod
    def _name_controls(control, title):
        targets = []

        def visit(widget):
            if isinstance(widget, (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QSlider)):
                if not widget.accessibleName():
                    text = widget.text() if isinstance(widget, QAbstractButton) else ""
                    widget.setAccessibleName(tr("{name}, {choice}").format(name=title, choice=text)
                                             if text and text != title else title)
                targets.append(widget)
                return
            for child in widget.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
                visit(child)

        visit(control)
        return targets

    def _fit_combo(self, *_args):
        if not isinstance(self.control, QComboBox) or not self.holder.isAncestorOf(self.control):
            return
        fit_combo_caption(self.control, self.width(), self._control_minimum_width)

    def _adapt(self, *_args):
        if not self.isAncestorOf(self.control):
            return
        if balanced_setting_row(self) and not self.control.property("form_row_fill"):
            if not isinstance(self.holder, SettingValuePill):
                if isinstance(self.control, Switch):
                    self.control.setText("")
                self._box.removeWidget(self.holder)
                previous = self.holder
                self.holder = SettingValuePill(self.control)
                previous.hide()
                previous.deleteLater()
                self._box.addWidget(self.holder, 0, Qt.AlignmentFlag.AlignLeft)
                self._outer.addWidget(self.holder.details)
                self.setMinimumHeight(24)
                self._header.setMinimumHeight(24)
                self.heading.setWordWrap(True)
            simple_button = isinstance(self.control, QAbstractButton) and self.holder.summary is None
            inline = simple_button or self.width() >= 80 + self.holder.sizeHint().width() + 24
            self._inline = inline
            self._box.setContentsMargins(0, 0, 0, 0)
            self._box.setDirection(QBoxLayout.Direction.LeftToRight if inline else QBoxLayout.Direction.TopToBottom)
            self._box.setSpacing(24 if inline else 8)
            self._box.setStretch(0, 1 if inline else 0)
            self._box.setAlignment(self.holder, Qt.AlignmentFlag.AlignRight if inline else Qt.AlignmentFlag.AlignLeft)
            return
        self._fit_combo()
        control_width = max(self.control.minimumWidth(), min(252, self.control.sizeHint().width()))
        required = self.heading.fontMetrics().horizontalAdvance(self.heading.text()) + control_width + 16
        inline = self.width() >= required
        if inline != self._inline:
            self._inline = inline
            self._box.setDirection(QBoxLayout.Direction.LeftToRight if inline else QBoxLayout.Direction.TopToBottom)
            self._box.setSpacing(16 if inline else 8)
            self._box.setAlignment(
                self.reading, Qt.AlignmentFlag.AlignVCenter,
            )
            if not self._wraps:
                alignment = Qt.AlignmentFlag.AlignVCenter
                if not self.control.property("form_row_fill"):
                    alignment |= Qt.AlignmentFlag.AlignRight
                self.holder.layout().setAlignment(self.control, alignment)
            self.heading.setWordWrap(not inline)
            self.heading.setMinimumWidth(0)
            self.heading.setMaximumWidth(16777215)

    def refresh_fonts(self):
        # theme.refresh_fonts hook: the combo's caption width and the inline decision were
        # measured in the old face and only re-ran on resize (windows-82).
        self._adapt()

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._adapt()

    @theme.qt_override
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.fillRect(0, self.height() - 1, self.width(), 1, QColor(theme.colour("rule")))
        painter.end()


class _SegmentedView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("vernier", "plain")
        self.setProperty("segmented_choice", True)
        self.buttons = []
        self.cap = 360
        self.required = 0
        self.columns = 0
        self._cell_key = None
        self._cell_width = 0
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def set_cap(self, width):
        if self.cap == width and self.maximumWidth() == width:
            return
        self.cap = width
        self.setProperty("segment_cap", width)
        self.setMaximumWidth(width)
        self.updateGeometry()


    def cell_width(self):
        key = (tuple(button.text() for button in self.buttons), theme.sans(), theme.text_px(theme.TYPE["small"]))
        if key == getattr(self, "_cell_key", None):
            return self._cell_width
        widths = []
        for weight in (400, 600):
            metrics = QFontMetrics(theme.font(theme.TYPE["small"], weight))
            for button in self.buttons:
                widths.append(max(metrics.horizontalAdvance(button.text()),
                                  metrics.boundingRect(button.text()).width()) + 24)
        self._cell_key = key
        self._cell_width = max(widths, default=0)
        return self._cell_width

    def refresh_metrics(self):
        width = self.cell_width()
        # Hidden controls may not receive a resize before their geometry is queried.
        for button in self.buttons:
            button.setMaximumWidth(width)
        # The segments of one row touch, so the row reads as one control, as it does on macOS.
        self.required = width * len(self.buttons)
        columns = self.columns or len(self.buttons)
        self.set_cap(width * columns)

    def refresh_fonts(self):
        # theme.refresh_fonts hook. cell_width re-measures in the new face, but the cap and the
        # segments' widths stayed the old face's, so a wider face stacked System / Light / Dark in
        # a column and a narrower one left the row wide, unlike a fresh start (windows-82).
        if not self.buttons:
            return
        self.refresh_metrics()
        self.updateGeometry()
        self._place_buttons()

    def row_columns(self, width):
        columns = self.columns or max(1, len(self.buttons))
        return next((count for count in range(columns, 0, -1)
                     if len(self.buttons) % count == 0
                     and width >= self.cell_width() * count), 1)

    @theme.qt_override
    def heightForWidth(self, width):
        if not self.buttons:
            return 0
        width = min(width, self.cap)
        columns = self.row_columns(width)
        segment_width = min(self.cell_width(), max(1, width // columns))
        height = max(max(button.minimumHeight(), button.heightForWidth(segment_width)) for button in self.buttons)
        rows = (len(self.buttons) + columns - 1) // columns
        return rows * height + 4 * (rows - 1)

    @theme.qt_override
    def sizeHint(self):
        return QSize(self.cap, self.heightForWidth(self.cap))

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, 30 if self.buttons else 0)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_buttons()

    def _place_buttons(self):
        # The machine choice is empty with fewer than two machines. An exception raised
        # here during a layout pass segfaults PySide6 6.11 at the next Python override.
        if not self.buttons:
            return
        columns = self.row_columns(self.width())
        segment_width = min(self.cell_width(), max(1, self.width() // columns))
        row_height = max((max(button.minimumHeight(), button.heightForWidth(segment_width))
                          for button in self.buttons), default=MIN_TARGET)
        for index, button in enumerate(self.buttons):
            col, row = index % columns, index // columns
            # The style sheet squares the corners and drops the doubled border where two segments meet.
            place = ("only" if columns == 1 else "first" if col == 0
                     else "last" if col == columns - 1 else "middle")
            if button.property("segment") != place:
                button.setProperty("segment", place)
                button.style().unpolish(button)
                button.style().polish(button)
            button.setGeometry(col * segment_width, row * (row_height + 4), segment_width, row_height)


class Led(QWidget):
    def __init__(self, tone: str = "off", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tone = tone
        self.setFixedSize(QSize(8, 8))

    def set_tone(self, tone: str) -> None:
        if tone != self.tone:
            self.tone = tone
            self.update()

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.colour(self.tone)))
        painter.drawEllipse(0, 0, 8, 8)


class Drain(QWidget):
    """Sixty segments, one per second of the code's life, emptying left to right in `rule`."""

    SEGMENTS = 60

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.remaining = 0
        self.setFixedHeight(12)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_remaining(self, seconds: int) -> None:
        seconds = max(0, min(self.SEGMENTS, int(seconds)))
        if seconds != self.remaining:
            self.remaining = seconds
            self.update()

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        gap = 1.0
        width = (self.width() - gap * (self.SEGMENTS - 1)) / self.SEGMENTS
        lit, spent = QColor(theme.colour("signal")), QColor(theme.colour("rule"))
        for index in range(self.SEGMENTS):
            painter.fillRect(
                QRectF(index * (width + gap), 0, width, self.height()),
                lit if index < self.remaining else spent,
            )


def rule(vertical: bool = True) -> QWidget:
    """A one-pixel divider in `rule`, the sidebar/content seam or a horizontal seam under it."""
    widget = QWidget()
    widget.setProperty("vernier", "rule")
    if vertical:
        widget.setFixedWidth(1)
    else:
        widget.setFixedHeight(1)
    return widget


class SideBySide(QWidget):
    """Two blocks beside each other once the width holds both at their minimums, one above the other
    below that. Only the direction of one box layout changes, so the widgets never re-parent."""

    def __init__(self, first: QWidget, second: QWidget, gap: int = 24, parent: QWidget | None = None,
                 *, beside_threshold: int = 0) -> None:
        super().__init__(parent)
        self.setProperty("vernier", "plain")
        self._box = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(gap)
        self._box.addWidget(detach_widget(first), 1)
        self._box.addWidget(detach_widget(second), 1)
        self.first = first
        self.second = second
        self.gap = gap
        self._beside_threshold = beside_threshold
        self._beside = False
        policy = self.sizePolicy()
        # A horizontal layout's minimum must not prevent the resize that stacks it.
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    @theme.qt_override
    def heightForWidth(self, width: int) -> int:
        beside = width >= self.needed()
        room = max(1, (width - self.gap) // 2 if beside else width)
        heights = [child.heightForWidth(room) if child.hasHeightForWidth() else child.sizeHint().height()
                   for child in (self.first, self.second)]
        return max(heights) if beside else sum(heights) + self.gap

    def needed(self) -> int:
        children = sum(max(child.minimumWidth(), child.minimumSizeHint().width())
                       for child in (self.first, self.second))
        return max(self._beside_threshold, children + self.gap)

    def beside(self) -> bool:
        return self._beside

    @theme.qt_override
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_direction()

    def _fit_direction(self) -> None:
        beside = self.width() >= self.needed()
        if beside != self._beside:
            self._beside = beside
            self._box.setDirection(QBoxLayout.Direction.LeftToRight if beside else QBoxLayout.Direction.TopToBottom)


class Choice:
    """A row of exclusive Vernier choice buttons, `columns` wide. Pick a divisor of
    `len(items)` so a wrap never orphans one. `on_change(value)` fires only on a real
    click -- never on `set_value`, so refreshing from an incoming setting cannot loop back."""

    def __init__(self, items, columns: int, current: str, on_change=None, parent: QWidget | None = None,
                 exclusive=True) -> None:
        self.view = _SegmentedView(parent)
        prepare_dim(self.view)  # set_enabled dims it from click and refresh slots
        self._buttons: dict = {}
        self._names: dict = {}
        for index, (value, text) in enumerate(items):
            self._names[value] = text
            button = ActionButton(text, self.view)
            button.setMaximumWidth(16777215)
            button.setProperty("vernier", "choice")
            button.setCheckable(True)
            button.setAutoExclusive(exclusive)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMinimumHeight(MIN_TARGET)
            button.setChecked(value == current)
            if on_change is not None:
                button.clicked.connect(lambda _checked=False, v=value: on_change(v))
            self.view.buttons.append(button)
            self._buttons[value] = button
        self.view.columns = columns if columns < len(self.view.buttons) else 0
        self.view.refresh_metrics()

    def set_width(self, width):
        self.view.refresh_metrics()

    @property
    def value(self):
        return next((value for value, button in self._buttons.items() if button.isChecked()), None)

    def set_value(self, value) -> None:
        """A value that is not a choice selects nothing."""
        button = self._buttons.get(value)
        if button is None:
            for other in self._buttons.values():
                if other.isChecked():
                    other.setAutoExclusive(False)
                    other.setChecked(False)
                    other.setAutoExclusive(True)
        elif not button.isChecked():
            button.setChecked(True)

    def set_enabled(self, enabled: bool) -> None:
        for button in self._buttons.values():
            button.setEnabled(enabled)
        set_dimmed(self.view, not enabled)

    def set_names(self, prefix: str) -> None:
        """Each cell's accessible name leads with what the row chooses: "Where your Mac is, Left"."""
        for value, button in self._buttons.items():
            button.setAccessibleName(tr("{name}, {choice}").format(
                name=prefix, choice=button.text()))


class _TileOutline(QWidget):
    CHECK_ROOM = 22
    BADGE_SIZE = 16

    def __init__(self, tile):
        super().__init__(tile)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setProperty("vernier", "plain")

    @theme.qt_override
    def paintEvent(self, event):
        tile = self.parentWidget()
        selected = tile.isChecked()
        focused = focus_ring_visible(tile)
        if not selected and not focused:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if selected:
            signal = QColor(theme.colour("signal"))
            painter.setPen(QPen(signal, 2))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1),
                                    tokens.RADIUS["button"], tokens.RADIUS["button"])
            name = getattr(tile, "name_label", None)
            if name is not None:
                box = name.geometry()
                metrics = name.fontMetrics()
                text_top = box.y() + (box.height() - metrics.height()) / 2.0
                middle = text_top + metrics.ascent() - metrics.xHeight() / 2.0
                left = box.x()
                badge = QRectF(left, middle - self.BADGE_SIZE / 2, self.BADGE_SIZE, self.BADGE_SIZE)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(signal)
                painter.drawEllipse(badge)
                painter.setPen(QPen(QColor(theme.colour("ground")), 2, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawPolyline([QPointF(left + 3.5, middle), QPointF(left + 6.5, middle + 3),
                                      QPointF(left + 12.5, middle - 4)])
        if focused:
            painter.setPen(QPen(QColor(theme.colour("ink")), 2))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(5, 5, -5, -5), 2, 2)


class _Tile(QPushButton):
    """One tile of ChoiceTiles: the whole tile is the control, by click or by Space from Tab."""

    def __init__(self, choose, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._choose = choose
        self._hovered = False
        self.setCheckable(True)
        self.toggled.connect(lambda _checked=False: choose())
        self.setProperty("vernier", "tile")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.outline = _TileOutline(self)

    @theme.qt_override
    def paintEvent(self, event):
        painter = QStylePainter(self)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        if self._hovered:
            option.state |= QStyle.StateFlag.State_MouseOver
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)

    @theme.qt_override
    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    @theme.qt_override
    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    @theme.qt_override
    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.outline.update()

    @theme.qt_override
    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.outline.update()

    @theme.qt_override
    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._choose()
            return
        super().keyPressEvent(event)

    @theme.qt_override
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.outline.setGeometry(self.rect())
        self.outline.raise_()

    @theme.qt_override
    def hasHeightForWidth(self) -> bool:
        layout = self.layout()
        return layout is not None and layout.hasHeightForWidth()

    @theme.qt_override
    def heightForWidth(self, width: int) -> int:
        layout = self.layout()
        return layout.totalHeightForWidth(width) if layout is not None else self.sizeHint().height()


class ChoiceTiles:
    """One of several, as tiles side by side: each a live preview over its name and a line saying
    what it is. The chosen tile is ringed by the TileGroups it sits in, in ink, outside the tile, so
    the signal focus border inside it still shows. `on_change(value)` fires only on a real choice,
    never on `set_value`."""

    def __init__(self, items, current, on_change=None, parent: QWidget | None = None,
                 tile_width: int | None = None, vertical: bool = False, responsive: bool = False) -> None:
        self.on_change = on_change
        self.value = None
        self.view = _FamilyChoices("style", parent) if responsive else QWidget(parent)
        self.view.setProperty("vernier", "plain")
        prepare_dim(self.view)  # set_enabled dims it on refresh ticks, inside slots
        row = None
        if not responsive:
            row = (QVBoxLayout if vertical else QHBoxLayout)(self.view)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8 if vertical else 10)
            if tile_width is not None:
                row.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._tiles: dict = {}
        self._titles: dict = {}
        self._details: dict = {}
        for value, title, detail, preview in items:
            tile = _Tile(lambda v=value: self._chosen(v))
            if vertical:
                policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                policy.setHeightForWidth(True)
                tile.setSizePolicy(policy)
            if tile_width is not None:
                tile.setFixedWidth(tile_width)
            self._titles[value] = title
            self._details[value] = label(detail, "small", wrap=True)
            tile.setAccessibleName(title)
            tile.setAccessibleDescription(detail)
            column = QVBoxLayout(tile)
            column.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
            column.setContentsMargins(8, 8, 8, 12)
            column.setSpacing(6)
            column.addWidget(preview)
            if not vertical:
                column.addSpacing(4)
            tile.name_label = label(title, "tile-name", wrap=tile_width is not None)
            column.addWidget(tile.name_label)
            tile.detail_label = self._details[value]
            column.addWidget(tile.detail_label)
            if vertical:
                column.setSpacing(6)
                column.insertSpacing(1, 4)
            else:
                column.addStretch(1)
            if responsive:
                self.view.add_cell(tile)
            else:
                row.addWidget(tile, 0 if vertical or tile_width is not None else 1)
            self._tiles[value] = tile
            tile.outline.raise_()
        self.set_value(current)

    def set_value(self, value) -> None:
        self.value = value
        for candidate, tile in self._tiles.items():
            with QSignalBlocker(tile):
                tile.setChecked(candidate == value)
            set_role(tile, "tile-on" if candidate == value else "tile")
            tile.name_label.setIndent(_TileOutline.CHECK_ROOM if candidate == value else 0)
            tile.outline.update()
            title = self._titles[candidate]
            tile.setAccessibleName(tr("{name}, selected").format(name=title) if candidate == value else title)

    def tile(self, value):
        return self._tiles.get(value)

    def set_detail(self, value, detail: str) -> None:
        if value in self._details and self._details[value].text() != detail:
            self._details[value].setText(detail)
            self._tiles[value].setAccessibleDescription(detail)

    def set_enabled(self, enabled: bool) -> None:
        # This runs on every refresh tick: set_dimmed keeps one effect for the view's life and
        # switches it on and off, instead of building and deleting one per change.
        set_dimmed(self.view, not enabled)
        for tile in self._tiles.values():
            tile.setEnabled(enabled)

    def _chosen(self, value) -> None:
        if value == self.value:
            self.set_value(value)
            return
        self.set_value(value)
        if self.on_change is not None:
            self.on_change(value)


class _FamilyChoices(QWidget):
    """A family's logical tracks; height measurement never mutates its children."""

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.cells = []
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def add_cell(self, cell):
        cell.setParent(self)
        self.cells.append(cell)

    def _tracks(self, width):
        outer = width + 32
        columns = ((3 if outer >= 600 else 2 if outer >= 400 else 1) if self.kind == "style"
                   else (5 if outer >= 600 else 3 if outer >= 400 else 2))
        gap = 12 if self.kind == "style" else 8
        cell_width = max(1, (width - gap * (columns - 1) + columns - 1) // columns)
        # A lone style tile keeps the track its family's neighbours have: shrunk to 152 px it was the
        # one tile on the page drawn at another size (the Aperture switch, alone in Light).
        if len(self.cells) == 1 and self.kind != "style":
            columns, cell_width = 1, min(width, 152)
        if self.kind == "style":
            height = max(round(cell_width * 116 / 152), round((cell_width - 16) / 2) + 64)
        else:
            height = max((cell.heightForWidth(cell_width) for cell in self.cells), default=60)
            height = max(60, height)
        return columns, gap, cell_width, height

    @theme.qt_override
    def heightForWidth(self, width):
        columns, gap, _, height = self._tracks(width)
        rows = (len(self.cells) + columns - 1) // columns
        return rows * height + max(0, rows - 1) * gap

    @theme.qt_override
    def sizeHint(self):
        return QSize(600, self.heightForWidth(600))

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, 0)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        columns, gap, width, height = self._tracks(self.width())
        for index, cell in enumerate(self.cells):
            track = index % columns
            room = self.width() - gap * (columns - 1)
            left = round(track * room / columns) + track * gap
            right = round((track + 1) * room / columns) + track * gap
            if len(self.cells) == 1 and self.kind != "style":
                left, right = 0, width
            cell.setGeometry(left, (index // columns) * (height + gap), right - left, height)
            if self.kind == "style":
                cell.layout().itemAt(0).widget().setFixedHeight(
                    max(1, round((cell.contentsRect().width() - 16) / 2)))

class _Swatch(QPushButton):
    """A colour chip over its name. The name wraps onto a second line rather than widen the grid:
    at the window's minimum width five chips a row have about 65px each."""

    CHIP = 28
    MIN_WIDTH = 44
    NAME_GAP = 4

    def __init__(self, colours, title: str, parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self.colours = list(colours) * (2 if len(colours) == 1 else 1)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _face(self, chosen: bool):
        return theme.font(tokens.TYPE["small"], 600 if chosen else 400)

    def _name_height(self, width: int) -> int:
        # Measured at the heavier weight so choosing a colour never re-wraps its name.
        metrics = QFontMetrics(self._face(True))
        return metrics.boundingRect(QRect(0, 0, max(1, width), 1000), int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignHCenter),
                                    self.text()).height()

    @theme.qt_override
    def hasHeightForWidth(self) -> bool:
        return True

    @theme.qt_override
    def heightForWidth(self, width: int) -> int:
        return 3 + self.CHIP + self.NAME_GAP + self._name_height(width) + 2

    @theme.qt_override
    def sizeHint(self) -> QSize:
        width = max(56, QFontMetrics(self._face(True)).horizontalAdvance(self.text()) + 8)
        return QSize(width, self.heightForWidth(width))

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        return QSize(self.MIN_WIDTH, self.heightForWidth(self.MIN_WIDTH))

    def chip_rect(self) -> QRectF:
        return QRectF(3, 3, self.width() - 6, self.CHIP)

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        chosen = self.isChecked()
        enabled = self.isEnabled()
        chip = self.chip_rect()
        gradient = QLinearGradient(chip.left(), 0, chip.right(), 0)
        for index, value in enumerate(self.colours):
            gradient.setColorAt(index / (len(self.colours) - 1), QColor(value))
        painter.setOpacity(1.0 if enabled else 0.45)
        painter.setBrush(gradient)
        radius = tokens.RADIUS["field"]
        # The chosen chip's ink ring is SwatchGroups', outside the chip; focus is this signal
        # border on the chip itself, so the two can be told apart when they fall on one chip.
        if focus_ring_visible(self):
            painter.setPen(QPen(QColor(theme.colour("signal")), 2))
            painter.drawRoundedRect(chip.adjusted(1, 1, -1, -1), radius, radius)
        else:
            painter.setPen(QPen(QColor(theme.colour("rule")), 1))
            painter.drawRoundedRect(chip.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        painter.setPen(QColor(theme.colour("ink" if chosen else "ink_2")))
        painter.setFont(self._face(chosen))
        painter.drawText(
            QRectF(0, chip.bottom() + self.NAME_GAP, self.width(), self.height() - chip.bottom() - self.NAME_GAP),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
            self.text(),
        )
        if chosen:
            painter.setPen(QPen(QColor("#161714"), 4))
            x, y = round(chip.right() - 16), round(chip.center().y() - 3)
            painter.drawLine(x, y + 3, x + 3, y + 6)
            painter.drawLine(x + 3, y + 6, x + 9, y)
            painter.setPen(QPen(QColor("#ffffff"), 2))
            painter.drawLine(x, y + 3, x + 3, y + 6)
            painter.drawLine(x + 3, y + 6, x + 9, y)


class TileGroups:
    """ChoiceTiles in titled groups with one value across all of them: `groups` is (title, items)
    with ChoiceTiles' items. `on_change(value)` fires only on a real choice. Each selected tile
    draws its own accent border."""

    def __init__(self, groups, current, on_change=None, parent: QWidget | None = None) -> None:
        self.on_change = on_change
        self.value = current
        self.view = QWidget(parent)
        self.view.setProperty("vernier", "plain")
        column = QVBoxLayout(self.view)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(20)
        self.groups: dict = {}
        self.group_views: dict = {}
        group_views = []
        for index, (title, items) in enumerate(groups):
            group_view = QWidget()
            group_view.setProperty("vernier", "plain")
            group_column = QVBoxLayout(group_view)
            group_column.setContentsMargins(0, 0, 0, 0)
            group_column.setSpacing(6)
            group_column.addWidget(label(title, "key"))
            tiles = ChoiceTiles(items, current, on_change=self._chosen, responsive=True)
            group_column.addWidget(tiles.view)
            self.groups[title] = tiles
            self.group_views[title] = group_view
            group_views.append((title, group_view))
            column.addWidget(group_view)
        self.grid = self.view
        self.grid._rows = [view for _, view in group_views]
        self.ring = None

    def tile(self, value):
        return next((tile for tiles in self.groups.values() if (tile := tiles.tile(value)) is not None), None)

    def set_detail(self, value, detail: str) -> None:
        for tiles in self.groups.values():
            tiles.set_detail(value, detail)

    def set_value(self, value) -> None:
        self.value = value
        for tiles in self.groups.values():
            tiles.set_value(value)
        if self.ring is not None:
            self.ring.follow(self.tile(value))

    def set_enabled(self, enabled: bool) -> None:
        for tiles in self.groups.values():
            tiles.set_enabled(enabled)

    def _chosen(self, value) -> None:
        self.set_value(value)
        if self.on_change is not None:
            self.on_change(value)


class SwatchGroups:
    """One colour of several in titled rows, each group's name over its chips as the style tiles'
    are: `groups` is (title, ((value, name, colours), ...)). The chips share one exclusive group
    across the rows and line up in equal columns, so a row of three sits under the first three of
    a row of five. One ink ring marks the chosen chip and slides to the next.

    The names sit over the chips, not in a column beside them: beside, the widest name plus five
    chips outgrew the page at the window's minimum width and clipped the whole Design page."""

    def __init__(self, groups, current, on_change=None, parent: QWidget | None = None) -> None:
        self.view = QWidget(parent)
        self.view.setProperty("vernier", "plain")
        prepare_dim(self.view)  # set_enabled dims it from click and refresh slots
        column = QVBoxLayout(self.view)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(20)
        self._group = QButtonGroup(self.view)
        self._group.setExclusive(True)
        self._swatches: dict = {}
        self.group_views = {}
        for row, (title, items) in enumerate(groups):
            family = QWidget()
            family.setProperty("vernier", "plain")
            body = QVBoxLayout(family)
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(8)
            heading = label(title, "key")
            body.addWidget(heading)
            choices = _FamilyChoices("colour")
            choices.setProperty("vernier", "plain")
            body.addWidget(choices)
            self.group_views[title] = choices
            column.addWidget(family)
            for index, (value, name, colours) in enumerate(items):
                swatch = _Swatch(colours, name)
                swatch.setAutoExclusive(False)
                self._group.addButton(swatch)
                swatch.setChecked(value == current)
                swatch.toggled.connect(lambda on, s=swatch: on and self.ring.follow(s))
                if on_change is not None:
                    swatch.toggled.connect(lambda on, v=value: on and on_change(v))
                choices.add_cell(swatch)
                self._swatches[value] = swatch
        self.ring = motion.Ring(
            self.view,
            lambda swatch: swatch.chip_rect().adjusted(-2.5, -2.5, 2.5, 2.5),
            lambda: theme.colour("ink"),
            tokens.RADIUS["field"] + 2.5,
        )
        self.ring.follow(self._swatches.get(current))

    @property
    def value(self):
        return next((value for value, swatch in self._swatches.items() if swatch.isChecked()), None)

    def set_value(self, value) -> None:
        swatch = self._swatches.get(value)
        if swatch is None:
            # Qt refuses to uncheck an exclusive group's current button, even programmatically.
            self._group.setExclusive(False)
            try:
                for selected in self._swatches.values():
                    if selected.isChecked():
                        with QSignalBlocker(selected):
                            selected.setChecked(False)
            finally:
                self._group.setExclusive(True)
            self.ring.follow(None)
        elif not swatch.isChecked():
            with QSignalBlocker(swatch):
                swatch.setChecked(True)
            self.ring.follow(swatch)

    def set_enabled(self, enabled: bool) -> None:
        for swatch in self._swatches.values():
            swatch.setEnabled(enabled)
        set_dimmed(self.view, not enabled)


class InputRecorder(ActionButton):
    """A keycap that records the next key or mouse button pressed. Clicking arms it; while armed an
    application-wide filter takes the next key or non-left button and hands `on_record` a
    ("key", virtual key) or ("button", name) pair, and a left click anywhere disarms it. The key is
    read as the low-level hook will report it, so what is recorded is what the hook matches."""

    HINT = N_("Click, then press it")
    RECORDING_HINT = N_("Click again to cancel")
    BUTTONS = {
        Qt.MouseButton.RightButton: "right",
        Qt.MouseButton.MiddleButton: "middle",
        Qt.MouseButton.BackButton: "back",
        Qt.MouseButton.ForwardButton: "forward",
    }

    def __init__(self, title: str, on_record, hook_vk, parent: QWidget | None = None, keys_only: bool = False,
                 name: str = "", mono: bool = True, hint: str = HINT,
                 recording_hint: str = RECORDING_HINT) -> None:
        super().__init__(parent)
        # What the recorder is, before what it shows: "Shortcut key, Right Ctrl".
        self.name = name
        self.title = title
        self.on_record = on_record
        self.hook_vk = hook_vk
        # The trigger is a key: a mouse button while it records cancels, as on the Mac.
        self.keys_only = keys_only
        self.armed = False
        self.left_ctrl_held = False
        self.setProperty("vernier", "keycap")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(self._spoken(title))
        self.setMaximumWidth(16777215)
        self.setMinimumHeight(42 if mono else 36)
        row = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self._content = row
        # Vertical margins matter: a layout-owning widget is sized from its layout's own height for
        # width, not from heightForWidth below, so with none the key sat on the top border and the
        # hint's last pixels were cut by the bottom one.
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(10)
        self.key = label(title, "keycap", wrap=True)
        self.key.setFont(theme.mono_font(tokens.TYPE["field_mono"]) if mono else theme.font(tokens.TYPE["body"]))
        self.hint = label(hint, "small", wrap=True)
        self.hint_text = hint
        self.recording_hint = recording_hint
        self.setAccessibleDescription(hint)
        for part in (self.key, self.hint):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.key, 1)
        # Right-aligned as text, never as a layout item: an aligned item is given its size hint's
        # width, which for a wrapping label is about 20 average characters, so "Click, then press
        # the key" wrapped there on Windows' fonts while the box had reserved one line at full width.
        self.hint.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.hint)
        self.clicked.connect(self._toggle)

    @theme.qt_override
    def heightForWidth(self, width):
        room = max(1, width - 24)
        minimum = self.minimumHeight()
        if minimum == getattr(self, '_column_fit_applied_height', None):
            minimum = self._column_fit_base_height
        return max(minimum, sum(item.heightForWidth(room) for item in (self.key, self.hint)) + 16 + 10)

    @theme.qt_override
    def sizeHint(self):
        return QSize(280, self.heightForWidth(280))

    def set_title(self, title: str) -> None:
        """What the keycap says while it is not recording: the trigger recorder shows its key."""
        self.title = title
        self.setAccessibleName(self._spoken(title))
        if not self.armed:
            self.key.setText(title)

    @theme.qt_override
    def hideEvent(self, event):
        self.cancel()
        super().hideEvent(event)

    def _spoken(self, title: str) -> str:
        return tr("{name}, {key}").format(name=self.name, key=title) if self.name else title

    def cancel(self) -> None:
        self.left_ctrl_held = False
        if not self.armed:
            return
        self.armed = False
        QApplication.instance().removeEventFilter(self)
        self.key.setText(self.title)
        set_role(self.key, "keycap")
        self.hint.setText(self.hint_text)
        self.setAccessibleDescription(self.hint_text)
        set_role(self, "keycap")

    def _toggle(self) -> None:
        if self.armed:
            self.cancel()
            return
        self.armed = True
        self.key.setText(tr("Press a key or button…"))
        set_role(self.key, "keycap-live")
        self.hint.setText(self.recording_hint)
        self.setAccessibleDescription(tr("Recording. Escape cancels; Tab moves to the next control."))
        set_role(self, "keycap-live")
        QApplication.instance().installEventFilter(self)

    @theme.qt_override
    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.MouseButtonPress):
            return False
        if not self.armed:
            return False
        if kind == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and not event.modifiers() & _SHORTCUT_MODIFIERS:
                self.cancel()
                return event.key() == Qt.Key.Key_Escape
            vk = self.hook_vk(event.nativeVirtualKey(), event.nativeScanCode())
            if not vk:
                return True
            if vk == LEFT_CTRL_VK:
                # AltGr arrives as a Left Ctrl Windows makes up, then the Right Alt pressed, so a
                # Left Ctrl waits: let go, it is what was pressed; followed by another key, that
                # key is what was pressed (without this wait, AltGr records as Left Ctrl).
                self.left_ctrl_held = True
                return True
            self.cancel()
            self.on_record("key", vk)
            return True
        if kind == QEvent.Type.KeyRelease:
            if self.left_ctrl_held and self.hook_vk(event.nativeVirtualKey(), event.nativeScanCode()) == LEFT_CTRL_VK:
                self.cancel()
                self.on_record("key", LEFT_CTRL_VK)
            return True
        if kind == QEvent.Type.MouseButtonPress:
            name = self.BUTTONS.get(event.button())
            if name is None or self.keys_only:
                # The left button disarms, and the press goes where it was aimed -- except onto
                # this keycap, where it would arm it again.
                inside = isinstance(watched, QWidget) and (watched is self or self.isAncestorOf(watched))
                self.cancel()
                return inside
            self.cancel()
            self.on_record("button", name)
            return True
        return False


class JumpKeyRecorder(ActionButton):
    """Records a modifier chord and keeps its local spelling for one peer."""

    def __init__(self, on_record, on_arm=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.on_record = on_record
        self.setMaximumWidth(16777215)
        self.on_arm = on_arm
        self.value = ""
        self.armed = False
        self.setProperty("vernier", "keycap")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(52)
        row = QVBoxLayout(self)
        row.setContentsMargins(12, 5, 12, 5)
        row.setSpacing(2)
        self.key = label(tr("Choose a key combination"), "body", wrap=True)
        self.hint = label(tr("Click, then press a key combination"), "small", wrap=True)
        self.setAccessibleDescription(tr("Press Space or Enter, then a key combination. Escape cancels; Tab moves to the next control."))
        self.key.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.key)
        row.addWidget(self.hint)
        self.clicked.connect(self._toggle)
        self._names = {"ctrl": "Win", "cmd": "Ctrl", "alt": "Alt", "shift": "Shift"}

    @theme.qt_override
    def heightForWidth(self, width):
        room = max(1, width - 24)
        return max(52, sum(item.heightForWidth(room) for item in (self.key, self.hint)) + 12)

    @theme.qt_override
    def sizeHint(self):
        return QSize(280, self.heightForWidth(280))

    def chord_title(self, value: str) -> str:
        return " ".join(self._names.get(part, part.upper() if len(part) == 1 else part.replace("_", " ").title())
                        for part in value.split("+")) if value else tr("Choose a key combination")

    def set_value(self, value: str) -> None:
        self.value = value or ""
        shown = self.chord_title(self.value)
        name = tr("Jump straight here key, {key}").format(key=shown)
        if self.accessibleName() != name:
            self.setAccessibleName(name)
        if not self.armed:
            if self.key.text() != shown:
                self.key.setText(shown)
            set_role(self.key, "keycap" if self.value else "body")

    def cancel(self) -> None:
        if not self.armed:
            return
        self.armed = False
        QApplication.instance().removeEventFilter(self)
        if self.on_arm is not None:
            self.on_arm(False)
        self.set_value(self.value)
        set_role(self.key, "keycap" if self.value else "body")
        self.hint.setText(tr("Click, then press a key combination"))
        self.setAccessibleDescription(tr("Press Space or Enter, then a key combination. Escape cancels; Tab moves to the next control."))
        set_role(self, "keycap")

    @theme.qt_override
    def hideEvent(self, event):
        self.cancel()
        super().hideEvent(event)

    def _toggle(self) -> None:
        if self.armed:
            self.cancel()
            return
        self.armed = True
        self.key.setText(tr("Press a key combination…"))
        set_role(self.key, "keycap-live")
        self.hint.setText(tr("Click again to cancel"))
        self.setAccessibleDescription(tr("Recording. Escape cancels; Tab moves to the next control."))
        set_role(self, "keycap-live")
        QApplication.instance().installEventFilter(self)
        if self.on_arm is not None:
            self.on_arm(True)

    @theme.qt_override
    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.MouseButtonPress):
            return False
        if not self.armed:
            return False
        if kind == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and not event.modifiers() & _SHORTCUT_MODIFIERS:
                self.cancel()
                return event.key() == Qt.Key.Key_Escape
            modifiers = event.modifiers()
            held = []
            for flag, name in ((Qt.KeyboardModifier.ControlModifier, "cmd"),
                               (Qt.KeyboardModifier.AltModifier, "alt"),
                               (Qt.KeyboardModifier.ShiftModifier, "shift"),
                               (Qt.KeyboardModifier.MetaModifier, "ctrl")):
                if modifiers & flag:
                    held.append(name)
            key = event.text().lower()
            if not key or len(key) != 1 or not key.isprintable() or key == " ":
                value = event.key()
                # Ctrl-letter text can be a control character; Qt's key still names the letter.
                key = chr(value).lower() if 0x21 <= value <= 0x10FFFF and chr(value).isprintable() else ""
                key = key or next((f"f{i}" for i in range(1, 25) if value == getattr(Qt.Key, f"Key_F{i}")), "")
                names = {Qt.Key.Key_Backspace: "backspace", Qt.Key.Key_Delete: "delete", Qt.Key.Key_Left: "left",
                         Qt.Key.Key_Right: "right", Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down",
                         Qt.Key.Key_Home: "home", Qt.Key.Key_End: "end", Qt.Key.Key_PageUp: "page_up",
                         Qt.Key.Key_PageDown: "page_down", Qt.Key.Key_Insert: "insert", Qt.Key.Key_Tab: "tab",
                         Qt.Key.Key_Return: "enter", Qt.Key.Key_Enter: "enter", Qt.Key.Key_Escape: "esc",
                         Qt.Key.Key_Space: "space"}
                key = key or names.get(value, "")
            chord = core_ways.jump_chord(held, key)
            if chord:
                self.cancel()
                self.set_value(chord)
                self.on_record(chord)
            return True
        if kind == QEvent.Type.KeyRelease:
            return True
        if kind == QEvent.Type.MouseButtonPress:
            inside = isinstance(watched, QWidget) and (watched is self or self.isAncestorOf(watched))
            self.cancel()
            return inside
        return False


def _icon_features(painter):
    painter.drawRoundedRect(QRectF(1.5, 4, 15, 10), 2, 2)
    for x in (4.5, 7.5, 10.5, 13.5):
        painter.drawPoint(QPointF(x, 7.2))
        painter.drawPoint(QPointF(x, 9.5))
    painter.drawLine(QPointF(5.5, 11.8), QPointF(12.5, 11.8))


def _icon_audio(painter):
    path = QPainterPath()
    path.moveTo(3, 11)
    path.lineTo(3, 9)
    path.arcTo(QRectF(3, 2.5, 12, 12), 180, -180)
    path.lineTo(15, 11)
    painter.drawPath(path)
    painter.drawRoundedRect(QRectF(2, 10, 3.2, 5.2), 1.4, 1.4)
    painter.drawRoundedRect(QRectF(12.8, 10, 3.2, 5.2), 1.4, 1.4)


def _icon_design(painter):
    painter.translate(-1, -1)  # The pair of sparkles spans 2 to 18; centre it in the box.
    path = QPainterPath()
    path.moveTo(8, 2)
    path.lineTo(9.5, 6.5)
    path.lineTo(14, 8)
    path.lineTo(9.5, 9.5)
    path.lineTo(8, 14)
    path.lineTo(6.5, 9.5)
    path.lineTo(2, 8)
    path.lineTo(6.5, 6.5)
    path.closeSubpath()
    path.moveTo(15, 12)
    path.lineTo(15.8, 14.2)
    path.lineTo(18, 15)
    path.lineTo(15.8, 15.8)
    path.lineTo(15, 18)
    path.lineTo(14.2, 15.8)
    path.lineTo(12, 15)
    path.lineTo(14.2, 14.2)
    path.closeSubpath()
    painter.drawPath(path)


def _icon_mobile(painter):
    painter.drawRoundedRect(QRectF(5, 1.5, 9, 15), 2, 2)
    painter.drawLine(8, 3.5, 11, 3.5)
    painter.drawLine(8, 14.5, 11, 14.5)


def _icon_transfers(painter):
    painter.translate(-0.5, -1.5)  # The folder spans 5 to 16 down; centre it in the box.
    path = QPainterPath()
    path.moveTo(2, 5)
    path.lineTo(7, 5)
    path.lineTo(9, 7)
    path.lineTo(16, 7)
    path.quadTo(17, 7, 17, 8)
    path.lineTo(17, 15)
    path.quadTo(17, 16, 16, 16)
    path.lineTo(3, 16)
    path.quadTo(2, 16, 2, 15)
    path.closeSubpath()
    path.moveTo(2, 8)
    path.lineTo(16, 8)
    painter.drawPath(path)


def _icon_computers(painter):
    painter.drawRoundedRect(QRectF(2, 2, 14, 10), 1, 1)
    painter.drawLine(9, 12, 9, 16)
    painter.drawLine(5, 16, 13, 16)


def _icon_readiness(painter):
    path = QPainterPath()
    path.moveTo(9, 1.5)
    path.lineTo(16, 4)
    path.lineTo(15.5, 10)
    path.quadTo(14.8, 13.5, 9, 17)
    path.quadTo(3.2, 13.5, 2.5, 10)
    path.lineTo(2, 4)
    path.closeSubpath()
    path.moveTo(6, 9)
    path.lineTo(8, 11)
    path.lineTo(12.3, 6.5)
    painter.drawPath(path)


def _icon_app(painter):
    for row, knob in ((4, 12), (9, 6), (14, 13)):
        painter.drawLine(2, row, 16, row)
        painter.drawEllipse(QRectF(knob - 1.7, row - 1.7, 3.4, 3.4))


def _icon_overview(painter):
    for x in (2, 10):
        for y in (2, 10):
            painter.drawRoundedRect(QRectF(x, y, 6, 6), 1, 1)


def _icon_app_beam(painter):
    painter.drawRoundedRect(QRectF(1.5, 2.5, 12, 9), 1.2, 1.2)
    painter.drawLine(1.5, 5, 13.5, 5)
    painter.drawRoundedRect(QRectF(5, 7, 11.5, 9), 1.2, 1.2)
    painter.drawLine(5, 9.5, 16.5, 9.5)


def _icon_crossing(painter):
    path = QPainterPath()
    path.moveTo(3, 6)
    path.lineTo(15, 6)
    path.moveTo(12, 3)
    path.lineTo(15, 6)
    path.lineTo(12, 9)
    path.moveTo(15, 13)
    path.lineTo(3, 13)
    path.moveTo(6, 10)
    path.lineTo(3, 13)
    path.lineTo(6, 16)
    painter.drawPath(path)


# One drawing for each page key, in an 18 by 18 box with the pen already set.
PAGE_ICONS = {
    "overview": _icon_overview,
    "features": _icon_features, "design": _icon_design, "mobile": _icon_mobile,
    "transfers": _icon_transfers, "audio": _icon_audio, "computers": _icon_computers,
    "readiness": _icon_readiness,
    "app": _icon_app, "app-beam": _icon_app_beam, "crossing": _icon_crossing,
}


class PageButton(QPushButton):
    """One entry in the sidebar's page list, with an optional tone dot for a page that
    needs attention."""

    _DOT_SIZE = 6

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setProperty("vernier", "page")
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._dot = None
        self._rail = False
        self._compact = False
        self._keyboard_ring = False
        self._page_key = ""
        self.alpha = None
        self.setMinimumHeight(32)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setAccessibleName(text)

    def _text_rect(self, width: int | None = None, height: int | None = None) -> QRect:
        w = self.width() if width is None else width
        h = self.height() if height is None else height
        # The 18 pt icon ends at 30; 8 pt keeps the label clear of it (it was 2 pt and looked jammed).
        left = 25 if self._compact else 38
        right = 2 if self._compact else 6
        if self._dot is not None:
            right = self._dot_inset() + self._DOT_SIZE + (2 if self._compact else 3)
        return QRect(left, 6, max(1, w - left - right), max(1, h - 12))

    def _dot_inset(self) -> int:
        return 3 if self._compact else 6

    def _caption_font(self) -> QFont:
        font = QFont(self.font())
        if self._compact:
            font.setPixelSize(theme.text_px(theme.TYPE["small"] - 0.5))
        return font

    def _caption_layout(self, width: int) -> QTextLayout:
        text, font = self.text(), self._caption_font()
        key = (text, font.key(), width)
        if getattr(self, '_caption_key', None) == key:
            return self._caption_cache
        layout = QTextLayout(text, font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        height = 0
        while (line := layout.createLine()).isValid():
            line.setLineWidth(width)
            line.setPosition(QPointF(0, height))
            height += line.height()
        layout.endLayout()
        self._caption_key, self._caption_cache = key, layout
        return layout

    @theme.qt_override
    def heightForWidth(self, width: int) -> int:
        if self._rail:
            return 32
        room = self._text_rect(width=width).width()
        return max(32, math.ceil(self._caption_layout(room).boundingRect().height()) + 12)

    @theme.qt_override
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_minimum_height()

    @theme.qt_override
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange) and hasattr(self, "_rail"):
            self._update_minimum_height()

    def _update_minimum_height(self, width=None) -> None:
        target = 32
        required = max(target, self.heightForWidth(self.width() if width is None else width))
        if self.minimumHeight() != required:
            self.setMinimumHeight(required)
            self.updateGeometry()

    def set_alpha(self, surface: str | None) -> None:
        """The Alpha mark at the row's trailing end, for a page new in 1.6; none on the narrow rail,
        where the page's own heading still carries it."""
        self.alpha = surface if core_alpha.marked(surface) else None
        self.setAccessibleDescription(tr(core_alpha.tip(self.alpha)) if self.alpha else "")
        self.update()

    def alpha_rect(self, caption: QTextLayout | None = None) -> QRectF | None:
        """Where the mark goes, or None where it would crowd the caption."""
        if self.alpha is None or self._rail:
            return None
        size = alpha_size(self.alpha)
        right = self.width() - 10 - (12 if self._dot is not None else 0)
        rect = self._text_rect()
        if caption is None:
            caption = self._caption_layout(rect.width())
        if caption.lineCount() != 1:
            return None
        if rect.x() + caption.lineAt(0).naturalTextWidth() + 6 > right - size.width():
            return None
        return QRectF(right - size.width(), (self.height() - size.height()) / 2, size.width(), size.height())

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, self.minimumHeight())

    @theme.qt_override
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right):
            direction = -1 if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Left) else 1
            self._sidebar.navigate(self._page_key, direction)
            return
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._sidebar.navigate(self._page_key, 0)
            return
        super().keyPressEvent(event)

    def _icon(self, painter):
        compact = self._compact and not self._rail
        size = 14 if compact else 18
        x = (self.width() - size) / 2 if self._rail else 5 if compact else 12
        y = (self.height() - size) / 2
        painter.save()
        painter.translate(x, y)
        if compact:
            painter.scale(size / 18, size / 18)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        tone = "ink" if self.isChecked() or self.underMouse() else "ink_3"
        painter.setPen(QPen(QColor(theme.colour(tone)), 1.55, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        draw = PAGE_ICONS.get(self._page_key)
        if draw is not None:
            draw(painter)
        painter.restore()

    def set_dot(self, tone: str | None) -> None:
        if tone != self._dot:
            self._dot = tone
            self._update_minimum_height()
            self.update()

    @theme.qt_override
    def paintEvent(self, event) -> None:
        native = QStylePainter(self)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        label_text = "" if self._rail else option.text
        option.text = ""
        native.drawControl(QStyle.ControlElement.CE_PushButton, option)
        native.end()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        layout = None
        if label_text:
            painter.setPen(option.palette.color(QPalette.ColorRole.ButtonText))
            box = self._text_rect()
            layout = self._caption_layout(box.width())
            top = box.y() + (box.height() - layout.boundingRect().height()) / 2
            layout.draw(painter, QPointF(box.x(), top))
        self._icon(painter)
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.colour("signal")))
            painter.drawRect(QRectF(0, 7, 2, self.height() - 14))
        if self._keyboard_ring and self.isChecked() and self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(theme.colour("signal")), 2))
            right = 1 if self._compact else 2
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -right, -2), 4, 4)
        mark = self.alpha_rect(layout)
        if mark is not None:
            paint_alpha(painter, mark, self.alpha)
        if self._dot is None:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.colour(self._dot)))
        size = self._DOT_SIZE
        inset = self._dot_inset()
        painter.drawEllipse(QRectF(self.width() - size - inset, (self.height() - size) / 2, size, size))


class Sidebar(QWidget):
    """The page list, with the link state pinned above it. `on_select(key)` fires on a
    click; the window drives `select`/`set_link`/`set_dots` the rest of the time."""

    def __init__(self, pages, on_select, foot: str = "", on_foot=None, foot_tip: str = "",
                 parent: QWidget | None = None, *, rail_foot=None) -> None:
        super().__init__(parent)
        self.setProperty("vernier", "sidebar")
        self._on_select = on_select
        self._selected = ""
        navigation = keyboard_navigation()
        self._last_keyboard_mode = navigation.active
        app = QApplication.instance()
        input_connection = navigation.input_event.connect(self.eventFilter)
        focus_connection = app.focusChanged.connect(self._focus_changed)

        def detach(destroyed):
            if isValid(app):
                QObject.disconnect(input_connection)
                QObject.disconnect(focus_connection)

        self.destroyed.connect(detach)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        link = QWidget()
        self.link_header = link
        link.setProperty("vernier", "plain")
        self._link_layout = QHBoxLayout(link)
        # The words start where the page names do, and the lamp sits in the icons' column.
        self._link_layout.setContentsMargins(21, 12, 12, 12)
        self._link_layout.setSpacing(13)
        self.link_led = Led()
        # The lamp centres on the state word, not on the whole block under it.
        self._led_column = QVBoxLayout()
        self._led_column.setContentsMargins(0, 0, 0, 0)
        self._led_column.setSpacing(0)
        self._led_column.addWidget(self.link_led)
        self._led_column.addStretch(1)
        self._link_layout.addLayout(self._led_column)
        self.link_word = label("", "sidebar-link")
        self.link_peer = label("", "note")
        self.link_peer.setFont(theme.font(theme.TYPE["note"]))
        self.link_peer.setMinimumWidth(0)
        self._link_details = QWidget()
        self._link_details.setProperty("vernier", "plain")
        details_layout = QVBoxLayout(self._link_details)
        details_layout.setContentsMargins(0, 0, 0, 0)
        details_layout.setSpacing(2)
        details_layout.addWidget(self.link_word)
        details_layout.addWidget(self.link_peer)
        self._link_layout.addWidget(self._link_details, 1)
        self.response_time = label("", "note")
        self._response_has_room = True
        self.response_time.setAccessibleName(tr("Response time: no fresh measurement"))
        self.response_time.hide()
        outer.addWidget(link)
        response_row = QHBoxLayout()
        response_row.setContentsMargins(42, 0, 12, 0)
        # The gap under it is the label's own, so it goes when the label is hidden.
        self.response_time.setContentsMargins(0, 0, 0, 6)
        response_row.addWidget(self.response_time)
        self._response_row = response_row
        outer.addLayout(response_row)
        self.link_rule = rule(vertical=False)
        outer.addWidget(self.link_rule)

        list_layout = QVBoxLayout()
        self._list_layout = list_layout
        list_layout.setContentsMargins(8, 8, 8, 8)
        list_layout.setSpacing(1)
        self._buttons: dict = {}
        for key, name, _purpose in pages:
            shown_name = tr(name)
            button = PageButton(shown_name)
            button._sidebar = self
            button._page_key = key
            button.set_alpha(core_alpha.page_mark(key, sidebar=True))
            button.setToolTip(shown_name)
            button.clicked.connect(lambda _checked=False, k=key: self._pointer_select(k))
            list_layout.addWidget(button)
            self._buttons[key] = button
        self._feature_order = tuple(self._buttons)
        self._task_headings = []
        self.by_task = False
        list_layout.addStretch(1)
        navigation = QWidget()
        self._navigation_widget = navigation
        navigation.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        navigation.setLayout(list_layout)
        self.navigation_scroll = QScrollArea()
        self.navigation_scroll.setAccessibleName(tr("Settings sections"))
        self.navigation_scroll.setWidgetResizable(True)
        self.navigation_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.navigation_scroll.setMinimumHeight(0)
        self.navigation_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.navigation_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.navigation_scroll.setWidget(navigation)
        self.navigation_scroll.verticalScrollBar().setAccessibleName(tr("Settings page"))
        self.navigation_scroll.viewport().installEventFilter(self)
        outer.addWidget(self.navigation_scroll, 1)
        if foot:
            version, sep, link = foot.rpartition("\n")
            if not sep:
                version = ""
            footer = QWidget()
            footer.setProperty("vernier", "plain")
            footer_layout = QVBoxLayout(footer)
            footer_layout.setContentsMargins(0, 0, 0, 0)
            footer_layout.setSpacing(0)
            self.foot_version = ElidingLabel(version)
            self.foot_version.setProperty("vernier", "note-quiet")
            self.foot_version.setContentsMargins(16, 0, 4, 0)
            footer_layout.addWidget(self.foot_version)
            self.foot = ElidingButton(link or version)
            self.foot.setObjectName("beamer_website_link")
            self.foot.setProperty("vernier", "foot")
            self.foot.setCursor(Qt.CursorShape.PointingHandCursor)
            self._foot_tip = foot_tip or tr("Open in your browser")
            self.foot.setToolTip(self._foot_tip)
            self.foot.setAccessibleName(foot.replace("\n", ", "))
            self.foot.setAccessibleDescription(self._foot_tip)
            self._foot_text = link or version
            self._foot_description = foot.replace("\n", ", ")
            self._rail_foot = rail_foot

            def open_footer():
                action = rail_foot[1] if rail_foot and self._rail else on_foot
                if action is not None:
                    action()

            self.foot.clicked.connect(open_footer)
            footer_layout.addWidget(self.foot)
            outer.addWidget(footer)

    @property
    def keys(self):
        return tuple(self._buttons)

    def set_by_task(self, enabled: bool) -> None:
        """Reorder existing controls so selection, attention dots and focus survive."""
        from core.settings_catalogue import sidebar_groups

        if enabled == self.by_task:
            return
        self.by_task = enabled
        layout = self._list_layout
        for heading in self._task_headings:
            layout.removeWidget(heading)
            heading.hide()
            heading.deleteLater()
        self._task_headings.clear()
        for button in self._buttons.values():
            layout.removeWidget(button)
        ordered = {}
        for title, keys in sidebar_groups(self._feature_order, enabled):
            if title:
                heading = label(tr(title), "note", wrap=True)
                heading.setFont(theme.font(theme.TYPE["note"], 600))
                heading.setContentsMargins(8, 6, 6, 2)
                heading.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                layout.insertWidget(layout.count() - 1, heading)
                self._task_headings.append(heading)
            for key in keys:
                ordered[key] = self._buttons[key]
                layout.insertWidget(layout.count() - 1, ordered[key])
        self._buttons = ordered
        self._fit_headings()
        QTimer.singleShot(0, self, self._fit_navigation)

    def _fit_headings(self):
        target = getattr(self, "_width_tier", theme.SIDEBAR_WIDTH)
        margins = self._list_layout.contentsMargins()
        room = target - margins.left() - margins.right()
        for heading in self._task_headings:
            heading.setVisible(target != 56)
            if target != 56:
                # Qt includes the old minimum when measuring a wrapped label.
                heading.setMinimumHeight(0)
                heading.setMinimumHeight(heading.heightForWidth(room))
        navigation_height = (sum(button.minimumHeight() for button in self._buttons.values())
                             + sum(heading.minimumHeight() for heading in self._task_headings)
                             + self._list_layout.spacing() * max(0, self._list_layout.count() - 2)
                             + margins.top() + margins.bottom())
        self._navigation_widget.setMinimumHeight(navigation_height if target == 144 else 0)

    @property
    def keyboard_mode(self) -> bool:
        return keyboard_navigation().active

    @keyboard_mode.setter
    def keyboard_mode(self, active: bool) -> None:
        keyboard_navigation().set(active)

    def select(self, key: str) -> None:
        self._selected = key
        button = self._buttons.get(key)
        if button is not None and not button.isChecked():
            button.setChecked(True)
        if button is not None:
            self.navigation_scroll.ensureWidgetVisible(button, 0, 0)
        focused = QApplication.focusWidget()
        if button is not None and self.keyboard_mode and focused in self._buttons.values():
            button.setFocus(Qt.FocusReason.ShortcutFocusReason)
        elif not self.keyboard_mode:
            for other in self._buttons.values():
                other.clearFocus()
        self._update_rings()

    def _update_rings(self):
        if not isValid(self):
            return
        keyboard_mode = self.keyboard_mode
        for key, button in self._buttons.items():
            if not isValid(button):
                continue
            ring = keyboard_mode and key == self._selected
            if button._keyboard_ring != ring:
                button._keyboard_ring = ring
                button.update()
        if keyboard_mode != self._last_keyboard_mode:
            for tile in self.window().findChildren(_Tile):
                tile.outline.update()
            self._last_keyboard_mode = keyboard_mode
        focused = QApplication.focusWidget()
        tiles = (getattr(self, "_ring_focus", None), focused)
        self._ring_focus = focused
        for tile in tiles:
            if tile is not None and isValid(tile) and isinstance(tile, _Tile):
                tile.outline.update()

    def _focus_changed(self, old, new):
        if not isValid(self):
            return
        if new in self._buttons.values():
            selected = self._buttons.get(self._selected)
            if not self.keyboard_mode:
                new.clearFocus()
            elif selected is not None and isValid(selected) and new is not selected:
                selected.setFocus(Qt.FocusReason.TabFocusReason)
        for widget in (old, new):
            if isinstance(widget, _Tile) and isValid(widget):
                widget.outline.update()
        self._update_rings()

    def _pointer_select(self, key):
        self.keyboard_mode = False
        self._on_select(key)
        if self._selected != key:
            self.select(key)

    def navigate(self, key, direction):
        keys = self.keys
        self.keyboard_mode = True
        target = keys[(keys.index(key) + direction) % len(keys)]
        self._on_select(target)
        self._buttons[target].setFocus(Qt.FocusReason.ShortcutFocusReason)
        if self._selected != target:
            self.select(target)

    @theme.qt_override
    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.Resize and watched is self.navigation_scroll.viewport():
            QTimer.singleShot(0, self, self._fit_navigation)
            return False
        if kind not in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress):
            return False
        if isValid(self) and isinstance(watched, QWidget) and watched.window() is self.window():
            if kind == QEvent.Type.MouseButtonPress:
                self.keyboard_mode = False
                for button in self._buttons.values():
                    if isValid(button):
                        button.clearFocus()
                self._update_rings()
            elif kind == QEvent.Type.KeyPress and is_navigation_key(event.key(), event.modifiers()):
                self.keyboard_mode = True
                self._update_rings()
        return False

    def _fit_navigation(self):
        if not self.isVisible():
            return
        target = getattr(self, "_width_tier", None)
        scroll = self.navigation_scroll
        if target is not None:
            # A visible scrollbar needs its own space so the page captions keep the same width.
            target += max(0, scroll.contentsRect().width() - scroll.viewport().width())
            if self.minimumWidth() != target or self.maximumWidth() != target:
                self.setFixedWidth(target)
        if self._selected in self._buttons:
            scroll.ensureWidgetVisible(self._buttons[self._selected], 0, 0)

    def set_window_width(self, width):
        rail = width < 680
        compact = not rail and width < 800
        target = 56 if rail else 144 if compact else 176
        response_has_room = width >= tokens.MIN_WINDOW["windows"][0]
        if target == getattr(self, "_width_tier", None):
            if self._response_has_room != response_has_room:
                self._response_has_room = response_has_room
                self._update_response_time()
            return
        self._width_tier = target
        self._response_has_room = response_has_room
        self.navigation_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if rail else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if self.minimumWidth() != target or self.maximumWidth() != target:
            self.setFixedWidth(target)
        self._link_details.setVisible(not rail)
        self._rail = rail
        # Where the page names start: see PageButton._text_rect.
        text_left, text_right = (29, 8) if compact else (42, 12)
        self._response_row.setContentsMargins(0 if rail else text_left, 0, 0 if rail else text_right, 0)
        self.response_time.setContentsMargins(0, 0, 0, 3 if rail else 6)
        self.response_time.setAlignment(Qt.AlignmentFlag.AlignCenter if rail else
                                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        link_left, link_right = (24, 24) if rail else (12, 8) if compact else (21, 12)
        link_vertical = 4 if rail else 10 if compact else 12
        self._link_layout.setContentsMargins(link_left, link_vertical, link_right, link_vertical)
        self._link_layout.setSpacing(0 if rail else text_left - link_left - self.link_led.width())
        self._place_led()
        self._fit_peer()
        self._update_response_time()
        list_left, list_right = (6, 6) if rail else (4, 2) if compact else (4, 4)
        list_vertical = 3 if rail else 6 if compact else 8
        self._list_layout.setContentsMargins(list_left, list_vertical, list_right, list_vertical)
        room = target - list_left - list_right
        for button in self._buttons.values():
            button._rail = rail
            if button._compact != compact:
                button._compact = compact
                button.setProperty("compact", compact)
                theme.repolish(button)
            button._update_minimum_height(room)
            button.updateGeometry()
            button.update()
        self._fit_headings()
        if hasattr(self, "foot"):
            self.foot_version.setVisible(not rail and bool(self.foot_version.text()))
            self.foot.setProperty("rail", rail)
            rail_action = self._rail_foot if rail else None
            rail_text = tr("About") if rail_action else ""
            self.foot.setText(rail_text if rail else self._foot_text)
            name = rail_action[0] if rail_action else self._foot_description
            description = f"{self._foot_description}\n{self._foot_tip}" if rail else self._foot_tip
            tip = f"{name}\n{description}" if rail_action else description
            self.foot.setToolTip(tip)
            self.foot.setAccessibleDescription(description)
            self.foot.setAccessibleName(name)
            self.foot.setFixedHeight(32)
            if rail and not rail_action:
                from pathlib import Path
                from PySide6.QtGui import QIcon
                self.foot.setIcon(QIcon(str(Path(__file__).resolve().parent / "Beamer.ico")))
            else:
                from PySide6.QtGui import QIcon
                self.foot.setIcon(QIcon())
            theme.repolish(self.foot)

    @theme.qt_override
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if getattr(self, "_response_peer", ""):
            self._fit_peer()

    def _fit_peer(self) -> None:
        peer = getattr(self, "_response_peer", "") or ""
        rail = getattr(self, "_rail", False)
        if not peer or rail:
            self.link_peer.setText(peer)
        else:
            sidebar_width = getattr(self, "_width_tier", None) or self.width() or theme.SIDEBAR_WIDTH
            # The child still has its old geometry during a sidebar width change.
            margins = self._link_layout.contentsMargins()
            chrome = margins.left() + margins.right() + self._link_layout.spacing() + self.link_led.width()
            available = max(1, sidebar_width - chrome - 4)
            metrics = self.link_peer.fontMetrics()
            fit = peerlist.wrap_peer_name if any(letter.isspace() for letter in peer) else peerlist.elide_peer_name
            self.link_peer.setText(fit(peer, available, metrics.horizontalAdvance))
        metrics = self.link_peer.fontMetrics()
        self.link_peer.setMinimumHeight(
            max(0, metrics.lineSpacing() * len(self.link_peer.text().splitlines()) - metrics.leading()))
        self.link_peer.setAccessibleName(peer)
        self.link_peer.setToolTip(peer)
        self.link_peer.setVisible(bool(peer) and not rail)

    def refresh_fonts(self) -> None:
        # theme font hook: the light is centred on the status word's line, and the name is broken
        # to the sidebar's width, whenever either changes; neither does when only the face does.
        self._place_led()
        self._fit_peer()
        self._fit_headings()

    def _place_led(self) -> None:
        self.link_word.ensurePolished()
        line = 0 if getattr(self, "_rail", False) else self.link_word.fontMetrics().height()
        top = max(0, (line - self.link_led.height()) // 2)
        self._led_column.setContentsMargins(0, top, 0, 0)

    def set_window_height(self, height):
        short_rail = self._rail and height < 360
        if short_rail == getattr(self, "_short_rail", None):
            return
        self._short_rail = short_rail

    def set_link(self, tone: str, word: str, peer: str = "", response_time_ms=None, connected=False,
                 detail: str = "") -> None:
        peer = detail or peer
        seen = (tone, word, peer, response_time_ms, connected, getattr(self, "_rail", False))
        if seen == getattr(self, "_link_seen", None):
            return
        self._link_seen = seen
        self.link_led.set_tone(tone)
        if self.link_word.text() != word:
            self.link_word.setText(word)
        self._response_peer = peer
        self._fit_peer()
        self._place_led()
        summary = f"{word} — {peer}" if peer else word
        self.link_led.setToolTip(summary)
        self.link_led.setAccessibleName(summary)
        if self.link_led.parentWidget() is not None:
            self.link_led.parentWidget().setToolTip(summary)
        self._response_time_ms = response_time_ms
        self._response_connected = connected
        self._update_response_time()

    def _update_response_time(self) -> None:
        connected = getattr(self, "_response_connected", False)
        value = getattr(self, "_response_time_ms", None)
        if not connected:
            self.response_time.hide()
            self.response_time.setText("")
            self.response_time.setAccessibleName(tr("Response time: disconnected"))
            self.response_time.setToolTip("")
            return
        peer = getattr(self, "_response_peer", "")
        if peer:
            detail = (tr("Response time to {computer}: {value} ms").format(computer=peer, value=value)
                      if value is not None else
                      tr("Response time to {computer}: no fresh measurement").format(computer=peer))
        else:
            detail = (tr("Response time: {value} ms").format(value=value) if value is not None else
                      tr("Response time: no fresh measurement"))
        rail = getattr(self, "_rail", False)
        if rail:
            visible = f"{value} ms" if value is not None else "—"
        elif value is None:
            visible = tr("Response: —")
        else:
            visible = tr("Response: {value} ms").format(value=value)
        self.response_time.setText(visible)
        self.response_time.setAccessibleName(detail)
        self.response_time.setToolTip(detail)
        self.response_time.setVisible(self._response_has_room)

    def set_dots(self, marks: dict) -> None:
        for key, button in self._buttons.items():
            if key == 'audio':
                continue
            tone = marks.get(key)
            button.set_dot(tone)
            if key == "readiness":
                tip = tr("Readiness needs review. Open this page to see why.") if tone else button.text()
                button.setToolTip(tip)

    def set_audio_pending(self, pending):
        button = self._buttons.get('audio')
        tone = 'signal' if pending else None
        if button is not None and button._dot != tone:
            button.set_dot(tone)
            button.setAccessibleDescription(tr('Waiting for your answer') if pending else
                                            tr(core_alpha.tip(button.alpha)) if button.alpha else '')


class Ruler(QSlider):
    """A horizontal ruler, named for screen readers, stepping 10 on the arrow keys and 1 with Alt
    held, as the Mac's steps 1 with Option."""

    STEP = 10

    def __init__(self, name: str, maximum: int, minimum: int = 0, parent: QWidget | None = None,
                 step: int = STEP, page_step: int | None = None, ticks=(), scale="linear") -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.ticks = ticks
        self.scale = scale
        self.setRange(minimum, maximum)
        self.setSingleStep(step)
        self.setPageStep(page_step if page_step is not None else step * 5)
        self.setAccessibleName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if ticks:
            self.setMinimumHeight(54)

    def _fraction(self, value):
        transform = math.sqrt if self.scale == "sqrt" else float
        low, high = transform(self.minimum()), transform(self.maximum())
        return (transform(value) - low) / (high - low)

    def _point_value(self, x):
        fraction = max(0, min(1, (x - 6) / max(1, self.width() - 12)))
        if self.scale == "sqrt":
            value = (math.sqrt(self.minimum()) + fraction * (math.sqrt(self.maximum()) - math.sqrt(self.minimum()))) ** 2
        else:
            value = self.minimum() + fraction * (self.maximum() - self.minimum())
        return round(value / self.singleStep()) * self.singleStep()

    @theme.qt_override
    def mousePressEvent(self, event) -> None:
        if self.ticks and event.button() == Qt.MouseButton.LeftButton:
            self.setValue(self._point_value(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    @theme.qt_override
    def mouseMoveEvent(self, event) -> None:
        if self.ticks and event.buttons() & Qt.MouseButton.LeftButton:
            self.setValue(self._point_value(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    @theme.qt_override
    def paintEvent(self, event) -> None:
        if not self.ticks:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(theme.colour("edge")))
        painter.drawLine(6, 30, self.width() - 6, 30)
        painter.setFont(theme.mono_font(tokens.TYPE["small"]))
        for division in range(21):
            x = round(6 + division * (self.width() - 12) / 20)
            painter.drawLine(x, 24, x, 30)
        previous_right = -4
        metrics = painter.fontMetrics()
        last_width = metrics.horizontalAdvance(str(self.ticks[-1]))
        for value in self.ticks:
            x = round(6 + self._fraction(value) * (self.width() - 12))
            painter.drawLine(x, 22, x, 30)
            text = str(value)
            width = metrics.horizontalAdvance(text)
            left = max(0, min(self.width() - width, x - width // 2))
            if value != self.ticks[-1] and (left < previous_right + 4 or left + width + 4 > self.width() - last_width):
                continue
            painter.drawText(QRect(left, 33, width, 20), Qt.AlignmentFlag.AlignCenter, text)
            previous_right = left + width
        x = round(6 + self._fraction(self.value()) * (self.width() - 12))
        painter.setPen(QColor(theme.colour("ink_2")))
        painter.drawLine(6, 30, x, 30)
        painter.setPen(QPen(QColor(theme.colour("signal" if focus_ring_visible(self) else "ink")), 3))
        painter.drawLine(x, 2, x, 31)

    @theme.qt_override
    def keyPressEvent(self, event) -> None:
        steps = {Qt.Key.Key_Left: -1, Qt.Key.Key_Down: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: 1}
        if event.modifiers() & Qt.KeyboardModifier.AltModifier and event.key() in steps:
            self.setValue(self.value() + steps[event.key()])
            return
        super().keyPressEvent(event)


class Switch(QCheckBox):
    """A QCheckBox drawn as Vernier's switch: label left, track right."""

    TRACK = QSize(36, 20)

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        # The active face at construction, like ActionButton: inherited, a fresh start with a saved
        # "readable" or "system" choice left it in Hanken Grotesk.
        self.setFont(theme.font(theme.TYPE["body"]))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(30)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    @theme.qt_override
    def sizeHint(self) -> QSize:
        text = self.fontMetrics().horizontalAdvance(self.text())
        return QSize(text + 12 + self.TRACK.width() + 4, 30)

    @theme.qt_override
    def minimumSizeHint(self) -> QSize:
        return QSize(44, 30)

    @theme.qt_override
    def heightForWidth(self, width):
        bounds = self.fontMetrics().boundingRect(
            QRect(0, 0, max(1, width - 50), 10000), int(Qt.TextFlag.TextWordWrap), self.text())
        return max(30, bounds.height())

    @theme.qt_override
    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    @theme.qt_override
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.45)
        on = self.isChecked()
        track = QRectF(
            self.width() - self.TRACK.width() - 2.5,
            (self.height() - self.TRACK.height()) / 2 + 0.5,
            self.TRACK.width(),
            self.TRACK.height() - 1,
        )
        if focus_ring_visible(self):
            painter.setPen(QColor(theme.colour("signal")))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-2, -2, 2, 2), 11, 11)
        # Off is a light, outlined track with a dark knob, as the Mac shell draws it: a solid grey
        # track with a black knob read as a different state from the Mac's.
        painter.setPen(QColor(theme.colour("signal" if on else "edge")))
        painter.setBrush(QColor(theme.colour("signal" if on else "well")))
        painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.colour("ground" if on else "ink_2")))
        knob = 14.0
        x = track.right() - knob - 2.5 if on else track.left() + 2.5
        painter.drawEllipse(QRectF(x, track.center().y() - knob / 2, knob, knob))
        painter.setPen(QColor(theme.colour("ink")))
        painter.setFont(self.font())
        text_rect = QRectF(0, 0, track.left() - 12, self.height())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft |
                         Qt.TextFlag.TextWordWrap, self.text())
