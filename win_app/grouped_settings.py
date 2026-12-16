"""Windows SettingsCards and attached SettingsExpander bodies."""

from PySide6.QtCore import Qt, QSize, QEvent, QRect, QRectF
from PySide6.QtGui import (QAccessible, QAccessibleStateChangeEvent, QColor,
                           QKeySequence, QPainter, QPen, QShortcut)
from PySide6.QtWidgets import (QAccessibleWidget, QWidget, QFrame, QVBoxLayout, QHBoxLayout,
                               QBoxLayout, QToolButton, QScrollArea, QSizePolicy, QComboBox,
                               QLabel, QStyle, QStyleOption)
from shiboken6 import isValid
import weakref
import widgets
import theme
import tokens
from core.row_descriptions import (SETTINGS_CAPTION_MINIMUM, SETTINGS_CHEVRON_GAP, SETTINGS_CHEVRON_WIDTH,
                                   SETTINGS_GROUPED_CONTROL_GAP, SETTINGS_ROW_HEIGHT, STATE_PILL_SIZE,
                                   setting_header_width)
import importlib
import importlib.util
import time

G = tokens.GROUPED
SCOPE_CHIP_CHARACTERS = 24


def _option_row_event(row, watched, event):
    # Share the Python handler without looking up a Qt class inside a native filter callback.
    if event.type() == QEvent.Type.ParentChange and not row.isAncestorOf(watched):
        watched.removeEventFilter(row)
        if watched is row.control:
            if isinstance(watched, QComboBox):
                watched.currentTextChanged.disconnect(row.reflow)
                watched.model().rowsInserted.disconnect(row.reflow)
                watched.model().modelReset.disconnect(row.reflow)
            row.control = None
        if watched is row.content_only:
            row.content_only = None
            row.hide()
        return False
    if watched is row.content_only and event.type() in (
            QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
        row.refresh_visibility()
    if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.Show):
        row.reflow()
    return False


def apply_page_adapters(owner):
    groups = {
        "grouped_crossing_pages": ("crossing",),
        "grouped_input_pages": ("features", "app-beam"),
        "grouped_design_pages": ("design",),
        "grouped_remaining_pages": ("mobile", "transfers", "audio", "computers", "app", "parity"),
    }
    for module, pages in groups.items():
        if importlib.util.find_spec(module) is not None:
            adapter = importlib.import_module(module)
            for key in pages:
                if key in owner._page_indexes:
                    page = owner.stack.widget(owner._page_indexes[key])
                    if hasattr(page, 'column_fit'):
                        page.column_fit.column.setProperty('grouped_page', True)
                    adapter.apply(owner, key, page)


class SectionPanel(QWidget):
    def __init__(self, title, scope="", *, heading_width=0, inline_width=0, compact=False):
        super().__init__()
        self.setProperty("vernier", "plain")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(round(G["title_gap"]) if not compact else 3)
        outer.setAlignment(Qt.AlignmentFlag.AlignTop)
        heading = QHBoxLayout()
        heading.setSpacing(8)
        self.heading = heading
        self.title = widgets.label(title, "grouped-section", wrap=True)
        self.title.one_line_hint = True
        self.title.setFont(theme.font(tokens.TYPE["section"], 600))
        heading.addWidget(self.title)
        # A chip names a scope in a word or two ("This PC"); a sentence wrapped into a grey block
        # beside the heading, so it reads as fine print under the heading instead.
        sentence = len(scope) > SCOPE_CHIP_CHARACTERS
        self.scope = widgets.label(scope, "grouped-fine" if sentence else "grouped-scope", wrap=True)
        self.scope.setFont(theme.font(tokens.TYPE["small"]))
        self.scope_chip = QFrame()
        self.scope_chip.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.scope_chip.setProperty('grouped', 'scope')
        chip = QHBoxLayout(self.scope_chip)
        chip.setContentsMargins(6, 2, 6, 2)
        if not sentence:
            widgets.centre_badge_text(self.scope)
            chip.addWidget(self.scope)
        heading.addWidget(self.scope_chip)
        heading.addStretch(1)
        self._heading_width, self._inline_width = heading_width, inline_width
        self._compact = compact
        if heading_width:
            self._heading_host = QWidget()
            self._heading_host.setProperty('vernier', 'plain')
            self._heading_host.setLayout(heading)
            heading.setContentsMargins(0, 8 if not compact else 2, 0, 0)
            outer.setSpacing(12 if not compact else 3)
            outer.addWidget(self._heading_host, 0, Qt.AlignmentFlag.AlignTop)
        else:
            outer.addLayout(heading)
        # Only once its layout is in the section: shown parentless, the chip opened as a window.
        self.scope_chip.setVisible(bool(scope) and not sentence)
        if sentence:
            outer.addWidget(self.scope)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(round(G["card_gap_win"]) if not compact else 1)
        outer.addLayout(self.body)
        self.rows = []

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._heading_width:
            return
        beside = self.width() >= self._inline_width
        direction = QBoxLayout.Direction.LeftToRight if beside else QBoxLayout.Direction.TopToBottom
        outer = self.layout()
        spacing = (6 if self._compact else 12) if beside else 4
        width = min(self._heading_width, max(84, self.width() // 5)) if self._compact else self._heading_width
        maximum = width if beside else 16777215
        minimum = width if beside else 0
        if outer.direction() == direction and outer.spacing() == spacing and self._heading_host.maximumWidth() == maximum:
            return
        self._heading_host.setMaximumWidth(maximum)
        self._heading_host.setMinimumWidth(minimum)
        outer.setDirection(direction)
        outer.setSpacing(spacing)

    def add(self, row):
        widgets.detach_widget(row)
        self.body.addWidget(row)
        self.rows.append(row)
        return row


class OptionRow(QFrame):
    def __init__(self, title="", control=None, description="", *, content=None, child=False, full_caption=False,
                 row_height=SETTINGS_ROW_HEIGHT, padding=None, reading_minimum=SETTINGS_CAPTION_MINIMUM,
                 inline_spacing=SETTINGS_GROUPED_CONTROL_GAP, stacked_spacing=None, compact=False, caption=None,
                 disclosure=None, header=None):
        super().__init__()
        for view in (control, content):
            if view is not None:
                widgets.detach_widget(view)
        self.content_only = content if not title and not description and control is None else None
        self.control = control
        self._disclosure = disclosure is not None
        self._full_caption = full_caption
        self._reading_minimum = reading_minimum
        self.inline_spacing = min(inline_spacing, 8) if compact else inline_spacing
        self._stacked_spacing = self.inline_spacing if stacked_spacing is None else stacked_spacing
        self._control_inset = 8 if isinstance(control, QComboBox) else 10
        self._control_room = STATE_PILL_SIZE[0] - 2 * self._control_inset - 2
        if (isinstance(control, QComboBox) and control.property("setting_caption")
                and control.maximumWidth() < 1000):
            self._control_room = max(self._control_room, control.maximumWidth())
        # A closed popup is never under 120 wide, however short its choices ("Off").
        floor = 120 if isinstance(control, QComboBox) else 0
        self._control_minimum_width = (min(max(control.minimumWidth(), floor), self._control_room)
                                       if control is not None else 0)
        self._reflowing = False
        self.setProperty("vernier", "plain" if child else "module")
        self.setProperty("grouped", "child" if child else "card")
        # The grouped row owns its content as well as its header. Legacy balancing
        # must not wrap retained sliders or choices in a second labelled row.
        self.setProperty("balanced_value_well", True)
        self.setMinimumWidth(0)
        # The 120 px floor is for setting rows, which have a title, description or control.
        # A row that only holds a note or a lone switch keeps its own height, as on the Mac,
        # rather than a mostly empty card.
        if self.content_only is None:
            self.setMinimumHeight(row_height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(0)
        self.header = QWidget() if header is None else header
        self.header.setProperty("vernier", "plain")
        self.header.setProperty("balanced_value_well", True)
        self.line = QHBoxLayout(self.header)
        vertical = (G["child_padding_win"] if child else G["option_padding_win"]) if padding is None else padding
        side = G["child_inset_win"] if child else G["option_inset"]
        compact_inset = round(tokens.CARD_PADDING)
        self.line.setContentsMargins(compact_inset if compact else round(side), round(vertical),
                                     compact_inset if compact else 16, round(vertical))
        self.line.setSpacing(self.inline_spacing)
        self.reading = QVBoxLayout()
        self.reading.setSpacing(round(G["description_gap"]))
        self.title = widgets.label(title, "grouped-child" if child else "grouped-option")
        self.title.setFont(theme.font(tokens.TYPE["child" if child else "option"], 500 if child else 600))
        self.description = widgets.label(description, "grouped-fine" if child else "grouped-description", wrap=True)
        self.caption = caption
        if disclosure is not None:
            self.title.setSizePolicy(QSizePolicy.Policy.Maximum, self.title.sizePolicy().verticalPolicy())
            self.caption = QWidget(self.header)
            self.caption.setProperty("vernier", "plain")
            line = QHBoxLayout(self.caption)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(SETTINGS_CHEVRON_GAP)
            line.addWidget(self.title)
            disclosure.setFixedWidth(SETTINGS_CHEVRON_WIDTH)
            line.addWidget(disclosure)
            line.addStretch()
        elif self.caption is not None:
            self.title.setParent(self.header)
        self.reading.addWidget(self.caption if self.caption is not None else self.title)
        self.reading.addWidget(self.description)
        self.line.addLayout(self.reading, 1)
        # After the reading column joins the header: shown parentless, each label opened a window.
        self.title.setVisible(bool(title))
        self.description.setVisible(bool(description))
        if control is not None:
            if isinstance(control, QComboBox):
                control.setProperty('grouped_choice', True)
                control.style().unpolish(control)
                control.style().polish(control)
                # Ignored gives Qt a zero-width layout hint; right alignment then places
                # the combo's enforced minimum width beyond the header's trailing edge.
                policy = control.sizePolicy()
                if policy.horizontalPolicy() == QSizePolicy.Policy.Ignored:
                    policy.setHorizontalPolicy(QSizePolicy.Policy.Preferred)
                    control.setSizePolicy(policy)
            # A single control sits bare at the row's edge; the 264 x 48 value pill belongs to folded
            # rows' values only.
            # Menus and read-only values keep the pill's width as their ceiling so the title keeps
            # its room, and a value hugs its words instead of spreading across the row. Choices
            # and switches keep their natural width: a cap stacked Frame rate's three segments.
            if control.property("form_row_fill"):
                self.line.setDirection(QBoxLayout.Direction.TopToBottom)
                self.line.setSpacing(self._stacked_spacing)
                self.line.setStretch(0, 0)
                self.line.addWidget(control)
            else:
                control.setMinimumWidth(min(control.minimumWidth(), self._control_room))
                if isinstance(control, (QComboBox, QLabel)):
                    control.setMaximumWidth(self._control_room)
                if isinstance(control, QLabel):
                    policy = control.sizePolicy()
                    policy.setHorizontalPolicy(QSizePolicy.Policy.Maximum)
                    control.setSizePolicy(policy)
                self.line.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.body.addWidget(self.header)
        self.header.setVisible(bool(title or description or control is not None or self.caption is not None))
        self.header.setMinimumHeight(row_height)
        if content is not None:
            holder = QWidget()
            holder.setProperty("vernier", "plain")
            layout = QVBoxLayout(holder)
            layout.setContentsMargins(compact_inset if compact else round(side),
                                      0 if title or description or control is not None else round(vertical),
                                      compact_inset if compact else 16, round(vertical))
            if content.layout() is None:
                layout.addWidget(content, 0, Qt.AlignmentFlag.AlignTop)
            else:
                layout.addWidget(content)
            self.body.addWidget(holder)
        if isinstance(control, QComboBox):
            control.currentTextChanged.connect(self.reflow)
            control.model().rowsInserted.connect(self.reflow)
            control.model().modelReset.connect(self.reflow)
            control.installEventFilter(self)
        if self.content_only is not None:
            self.content_only.installEventFilter(self)
            if (self.content_only.isHidden() and self.content_only.testAttribute(
                    Qt.WidgetAttribute.WA_WState_ExplicitShowHide)):
                self.hide()

    def add_well(self, well):
        self.body.addWidget(well)
        return well

    def _forget_destroyed(self):
        # A part destroyed elsewhere leaves only its wrapper. Touching it raises inside a Qt
        # override, and an exception that escapes an override corrupts Shiboken's reference to
        # the next override it looks up, which later crashes the process.
        if self.control is not None and not isValid(self.control):
            self.control = None
        if self.content_only is not None and not isValid(self.content_only):
            self.content_only = None
            self.hide()

    def refresh_visibility(self):
        self._forget_destroyed()
        if self.content_only is not None:
            visible = not (self.content_only.isHidden() and self.content_only.testAttribute(
                Qt.WidgetAttribute.WA_WState_ExplicitShowHide))
            if visible and self.content_only.property('grouped_layout_holder'):
                visible = any(not child.isHidden() for child in self.content_only.findChildren(
                    QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly))
            if not visible or self.parentWidget() is not None:
                self.setVisible(visible)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow()

    @theme.qt_override
    def eventFilter(self, watched, event):
        return _option_row_event(self, watched, event)

    def refresh_fonts(self):
        # The title's wrap decision and the header's stacking were measured in the old face and
        # only re-ran on resize, so a wider face left a one-line title clipped (#82, #48).
        # A control that measures its own floor from its text gives it again (windows-82).
        self._forget_destroyed()
        measure = getattr(self.control, "font_minimum_width", None) if self.control is not None else None
        if callable(measure):
            floor = 120 if isinstance(self.control, QComboBox) else 0
            self._control_minimum_width = min(max(measure(), floor), self._control_room)
        self.reflow()

    def reflow(self, *_args):
        self._forget_destroyed()
        if self._reflowing:
            return
        margins = self.line.contentsMargins()
        insets = margins.left() + margins.right()
        available = self.contentsRect().width()
        if self.caption is None or self._disclosure:
            caption_width = self.title.fontMetrics().horizontalAdvance(self.title.text()) + 1
            arrow_width = SETTINGS_CHEVRON_GAP + SETTINGS_CHEVRON_WIDTH if self._disclosure else 0
            wrap = caption_width > available - insets - arrow_width
            if self.title.wordWrap() != wrap:
                self.title.setWordWrap(wrap)
        else:
            caption_width = self.caption.sizeHint().width()
        if self.control is not None:
            self._reflowing = True
            if isinstance(self.control, QComboBox):
                room = min(self._control_room, max(self._control_minimum_width, available - insets))
                # "large-text" menus keep their usual cap until text is enlarged past it.
                large_only = self._full_caption == "large-text"
                enlarged = self.control.fontInfo().pixelSize() > 1.25 * tokens.TYPE["body"]
                if self._full_caption and (enlarged or not large_only):
                    room = max(self._control_minimum_width, available - insets)
                    self.control.setMaximumWidth(room)
                elif large_only and self.control.maximumWidth() > self._control_room:
                    self.control.setMaximumWidth(self._control_room)
                widgets.fit_combo_caption(self.control, room, self._control_minimum_width)
            fill = getattr(self, "fill_control", False) and isinstance(self.control, QComboBox)
            row_fill = bool(self.control.property("form_row_fill"))
            control_width = (self._control_minimum_width if fill else
                             min(self.control.maximumWidth(),
                                 max(self.control.minimumWidth(), self.control.sizeHint().width())))
            reading_width = self._reading_minimum if fill else caption_width
            required = setting_header_width(reading_width, control_width,
                                            insets, self.inline_spacing, self._reading_minimum)
            narrow = row_fill or available < required
            direction = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
            if self.line.direction() != direction:
                self.line.setDirection(direction)
                self.line.setSpacing(self._stacked_spacing if narrow else self.inline_spacing)
                # Reading takes spare width in a horizontal row, but no spare height when stacked.
                self.line.setStretch(0, 0 if narrow else 1)
                self.updateGeometry()
            if fill:
                room = max(self._control_minimum_width, self.width() - insets -
                           (0 if narrow else self._reading_minimum + self.inline_spacing))
                self.control.setMinimumWidth(room)
                self.control.setMaximumWidth(room)
            stacked_fill = narrow and fill
            alignment = (Qt.AlignmentFlag(0) if row_fill else
                         ((Qt.AlignmentFlag.AlignLeft if stacked_fill else Qt.AlignmentFlag.AlignRight)
                          | Qt.AlignmentFlag.AlignVCenter))
            item = self.line.itemAt(self.line.indexOf(self.control))
            if item is not None and item.alignment() != alignment:
                self.line.setAlignment(self.control, alignment)
            self._reflowing = False


class ChildWell(QFrame):
    def __init__(self, *, nested=False):
        super().__init__()
        self.setProperty("vernier", "plain")
        self.setProperty("grouped", "nested-well" if nested else "well")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 0, 0, 0)
        self.body.setSpacing(0)
        self.rows = []

    def add(self, row):
        if self.rows:
            holder = QWidget()
            holder.setProperty('vernier', 'plain')
            layout = QHBoxLayout(holder)
            layout.setContentsMargins(24, 0, 0, 0)
            layout.addWidget(widgets.rule(vertical=False))
            self.body.addWidget(holder)
        self.body.addWidget(row)
        self.rows.append(row)
        return row

    def set_enabled(self, enabled):
        self.setEnabled(enabled)


class GroupCaption(QWidget):
    def __init__(self, text):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, round(G["caption_gap"]), 16, 8)
        self.label = widgets.Eyebrow(text)
        layout.addWidget(self.label)


class _AccessibleDisclosure(QAccessibleWidget):
    def __init__(self, widget):
        super().__init__(widget, QAccessible.Role.Button)

    def _disclosure_row(self):
        widget = self.object()
        if widget is None or not isValid(widget):
            return None
        row_ref = getattr(widget, "_row", None)
        if row_ref is not None:
            row = row_ref()
            return row if row is not None and isValid(row) else None
        parent = widget.parentWidget()
        while parent is not None and isValid(parent):
            if isinstance(parent, DisclosureRow):
                return parent
            parent = parent.parentWidget()
        return None

    @theme.qt_override
    def text(self, which):
        if which == QAccessible.Text.Name:
            row = self._disclosure_row()
            if row is not None and isValid(row.button):
                name = row.button.accessibleName() or row.title.text()
                if name:
                    return name
        return super().text(which)

    @theme.qt_override
    def state(self):
        state = super().state()
        row = self._disclosure_row()
        if row is not None and isValid(row.button):
            opened = bool(row.is_open)
            enabled = bool(row.isEnabled() and row.button.isEnabled())
            state.expandable = True
            state.expanded = opened
            state.collapsed = not opened
            state.disabled = not enabled
            state.focusable = enabled
        return state


def _accessible_disclosure(_name, obj):
    if isinstance(obj, QWidget) and obj.property("accessible_disclosure"):
        obj._accessible_disclosure = _AccessibleDisclosure(obj)
        return obj._accessible_disclosure


_disclosure_factory_installed = False


def _install_disclosure_accessibility(widget):
    global _disclosure_factory_installed
    widget.setProperty("accessible_disclosure", True)
    if not _disclosure_factory_installed:
        QAccessible.installFactory(_accessible_disclosure)
        _disclosure_factory_installed = True


class _DisclosureHeader(QWidget):
    def __init__(self, row):
        super().__init__()
        self._row = weakref.ref(row)
        self._pressing = False
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("grouped", "disclosure-header")
        self.setProperty("hovered", False)
        self.setProperty("pressed", False)

    def _interactive(self):
        row = self._row()
        return (row is not None and isValid(row) and isValid(row.button)
                and self.isEnabled() and row.button.isEnabled())

    def sync_interactive(self):
        active = self._interactive()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if active else Qt.FocusPolicy.NoFocus)
        cursor = Qt.CursorShape.PointingHandCursor if active else Qt.CursorShape.ArrowCursor
        self.setCursor(cursor)
        row = self._row()
        if row is not None and isValid(row) and isValid(row.button):
            row.button.setCursor(cursor)
        if not active:
            self._pressing = False
            self.set_hovered(False)
            self.set_pressed(False)

    def _repolish_row(self):
        theme.repolish(self)
        row = self._row()
        if row is not None and isValid(row):
            for child in (row.title, row.button):
                if child is not None and isValid(child):
                    theme.repolish(child)

    def set_hovered(self, hovered):
        hovered = bool(hovered) and self._interactive()
        if bool(self.property("hovered")) != hovered:
            self.setProperty("hovered", hovered)
            self._repolish_row()

    def set_pressed(self, pressed):
        pressed = bool(pressed) and self._interactive()
        if bool(self.property("pressed")) != pressed:
            self.setProperty("pressed", pressed)
            self._repolish_row()

    @theme.qt_override
    def enterEvent(self, event):
        self.set_hovered(True)
        super().enterEvent(event)

    @theme.qt_override
    def leaveEvent(self, event):
        self._pressing = False
        self.set_pressed(False)
        self.set_hovered(False)
        super().leaveEvent(event)

    @theme.qt_override
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._interactive():
            self._pressing = True
            self.set_pressed(True)
            event.accept()
            return
        super().mousePressEvent(event)

    @theme.qt_override
    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)

    @theme.qt_override
    def mouseMoveEvent(self, event):
        if self._pressing:
            self.set_pressed(self.rect().contains(event.position().toPoint()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    @theme.qt_override
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._pressing:
            self._pressing = False
            inside = self.rect().contains(event.position().toPoint())
            self.set_pressed(False)
            if inside and self._interactive():
                self._row().button.click()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @theme.qt_override
    def keyPressEvent(self, event):
        if (event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and not event.isAutoRepeat() and self._interactive()):
            self._row().button.click()
            event.accept()
            return
        super().keyPressEvent(event)

    @theme.qt_override
    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self.sync_interactive()

    @theme.qt_override
    def paintEvent(self, event):
        option = QStyleOption()
        option.initFrom(self)
        painter = QPainter(self)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option, painter, self)
        if self.hasFocus() and self.property("keyboard_ring"):
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(QColor(theme.colour("signal")), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 3, 3)


class DisclosureRow(OptionRow):
    def __init__(self, title, content, *, opened=False, nested=False):
        self._frame_pressing = False
        self.button = QToolButton()
        self.button.setAutoRaise(True)
        self.button.setCheckable(True)
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setAccessibleName(title)
        self.button.setProperty("grouped", "disclosure")
        self.has_content = content is not None
        self.button.setEnabled(self.has_content)
        header = _DisclosureHeader(self)
        super().__init__(title, disclosure=self.button, header=header)
        self.header.setAccessibleName(title)
        self.header.sync_interactive()
        _install_disclosure_accessibility(self.header)
        _install_disclosure_accessibility(self.button)
        self.button.installEventFilter(self)
        self.title.setProperty("vernier", "grouped-disclosure")
        self.title.setFont(theme.font(tokens.TYPE["option"], 500))
        self.well = content if isinstance(content, ChildWell) else ChildWell(nested=nested)
        if self.has_content and self.well is not content:
            self.well.add(OptionRow(content=content, child=True))
        self.add_well(self.well)
        self.button.toggled.connect(self.set_open)
        self.set_open(opened)

    @property
    def is_open(self):
        return self.button.isChecked()

    def _header_hit_rect(self):
        return QRect(0, 0, self.width(), self.header.geometry().bottom() + 2)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if isValid(self.button) and watched is self.button:
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.header.set_pressed(True)
            elif kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.Leave):
                self.header.set_pressed(False)
            elif kind == QEvent.Type.EnabledChange:
                self.header.sync_interactive()
            return False
        return super().eventFilter(watched, event)

    @theme.qt_override
    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton and self.header._interactive()
                and self._header_hit_rect().contains(event.position().toPoint())):
            self._frame_pressing = True
            self.header.set_pressed(True)
            event.accept()
            return
        super().mousePressEvent(event)

    @theme.qt_override
    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)

    @theme.qt_override
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._frame_pressing:
            self._frame_pressing = False
            inside = self._header_hit_rect().contains(event.position().toPoint())
            self.header.set_pressed(False)
            if inside and self.header._interactive():
                self.button.click()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def set_open(self, opened):
        started_at = time.monotonic()
        opened = bool(opened) and self.has_content
        arrow = Qt.ArrowType.UpArrow if opened else Qt.ArrowType.DownArrow
        if (self.button.isChecked() == opened and self.button.arrowType() == arrow
                and self.well.isHidden() != opened):
            return
        self.button.setChecked(bool(opened))
        self.button.setArrowType(arrow)
        import motion
        motion.set_shown(self.well, opened, fade=False, started_at=started_at)
        if QAccessible.isActive():
            change = QAccessible.State()
            change.expanded = True
            change.collapsed = True
            QAccessible.updateAccessibility(QAccessibleStateChangeEvent(self.header, change))
        self.updateGeometry()

    def toggle(self):
        self.set_open(not self.is_open)


FINE_PRINT_LIMIT = 300


def fine_print_labels(content):
    """The labels a details row would hide, when they are only short static text; else None."""
    from PySide6.QtWidgets import QLabel
    if content.isHidden() and content.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide):
        return None  # Shown and hidden by its owner's own toggle, which must stay a disclosure.
    labels = []
    for view in (content, *content.findChildren(QWidget)):
        if view.isHidden() and view.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide):
            continue
        if isinstance(view, QLabel):
            if view.text().strip():
                labels.append(view)
        elif type(view) is not QWidget and not isinstance(view, QFrame) or view.focusPolicy() != Qt.FocusPolicy.NoFocus:
            return None
    if not labels or sum(len(label.text()) for label in labels) > FINE_PRINT_LIMIT:
        return None
    return labels


def details(title, content, *, after=None, **kwargs):
    """A details row, unless the toggle would take more space than the text it hides.
    In that case, show the sentence or two as fine print below the row it explains."""
    labels = fine_print_labels(content)
    if labels is None:
        return DisclosureRow(title, content, **kwargs)
    for label in labels:
        label.setProperty("vernier", "grouped-fine")
        label.style().unpolish(label)
        label.style().polish(label)
    if isinstance(after, OptionRow) and not isinstance(after, DisclosureRow):
        widgets.detach_widget(content)
        holder = QWidget()
        holder.setProperty("vernier", "plain")
        layout = QVBoxLayout(holder)
        margins = after.line.contentsMargins()
        layout.setContentsMargins(margins.left(), _gap_under_well(after), margins.right(), margins.bottom())
        layout.addWidget(content)
        after.body.addWidget(holder)
        after.fine_print = content
        return after
    row = OptionRow(content=content)
    row.fine_print = True
    row.setAccessibleName(title)
    return row


def _gap_under_well(row):
    """Room above a note that follows a row's child well: the well ends flush with its last child,
    so a note straight after it would touch the well's edge."""
    last = row.body.itemAt(row.body.count() - 1) if row.body.count() else None
    return 10 if last is not None and isinstance(last.widget(), ChildWell) else 0


class _NoteHolder(QWidget):
    """A note's place inside its row's card; it takes no room while the note is hidden."""

    def __init__(self, note, margins, top=0):
        super().__init__()
        self.setProperty("vernier", "plain")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(margins.left(), top, margins.right(), margins.bottom())
        layout.addWidget(note)
        self.note = note
        note.installEventFilter(self)
        # Never shown here: it has no parent yet, and showing a parentless widget opens a window.
        if note.isHidden():
            self.hide()

    @theme.qt_override
    def eventFilter(self, watched, event):
        if watched is self.note and event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.setVisible(event.type() == QEvent.Type.ShowToParent)
        return False


def attach_note(after, note, *, above_content=False):
    """`note` inside the card of `after`, the row it explains, as the Mac shows it: a note never
    gets a card of its own. `above_content` puts it between the row's title and its content."""
    widgets.detach_widget(note)
    holder = _NoteHolder(note, after.line.contentsMargins(), 0 if above_content else _gap_under_well(after))
    if above_content:
        after.body.insertWidget(after.body.indexOf(after.header) + 1, holder)
    else:
        after.body.addWidget(holder)
    after.notes = [*getattr(after, "notes", ()), note]
    return after


def is_note(view):
    """A bare paragraph of secondary text: something that explains a setting, not a setting."""
    return (isinstance(view, QLabel) and view.wordWrap()
            and view.property("vernier") in ("note", "note-quiet", "grouped-fine", "grouped-description"))


class NotesRow(OptionRow):
    """One card for notes that follow no setting row. It is shown while any of its notes is."""

    def __init__(self, *, child=False):
        column = QWidget()
        column.setProperty("vernier", "plain")
        self.column = QVBoxLayout(column)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(6)
        self.notes = []
        super().__init__(content=column, child=child)

    def add_note(self, note):
        widgets.detach_widget(note)
        self.column.addWidget(note)
        self.notes.append(note)
        note.installEventFilter(self)
        self.refresh_visibility()
        return self

    def refresh_visibility(self):
        self.notes = [note for note in self.notes if isValid(note)]
        visible = any(not note.isHidden() for note in self.notes)
        if not visible or self.parentWidget() is not None:
            self.setVisible(visible)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if (watched is self.content_only and event.type() == QEvent.Type.ParentChange
                and not self.isAncestorOf(watched)):
            for note in self.notes:
                if isValid(note):
                    note.removeEventFilter(self)
            self.notes.clear()
        if (watched in self.notes and event.type() == QEvent.Type.ParentChange
                and not self.isAncestorOf(watched)):
            watched.removeEventFilter(self)
            self.notes.remove(watched)
            self.refresh_visibility()
            return False
        if watched in self.notes and event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.refresh_visibility()
        return _option_row_event(self, watched, event)


def place_note(previous, note, *, child=False):
    """Puts a bare note where it reads as part of what it explains: inside the card of the setting
    row it follows, or with the notes before it. Returns a new row only when the note starts one."""
    if isinstance(previous, NotesRow):
        previous.add_note(note)
        return None
    if isinstance(previous, OptionRow) and not isinstance(previous, DisclosureRow) and previous.content_only is None:
        attach_note(previous, note)
        return None
    return NotesRow(child=child).add_note(note)


class StatusPill(QFrame):
    def __init__(self, label):
        super().__init__()
        self.setProperty("grouped", "status")
        self.setProperty("status_variant", "required" if label.text() == "Required" else "status")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 3, 8, 3)
        layout.addWidget(widgets.detach_widget(label))
        label.setProperty("vernier", "body")
        widgets.centre_badge_text(label)

    def set_floor(self, width: int) -> None:
        """Keep a column of pills one width without ever going narrower than this pill's own word."""
        self._floor = max(0, int(width))
        # The hints alone let a crowded name line squeeze the pill below its word; an explicit
        # minimum is one the pill's own geometry never goes under. No maximum: the word may grow.
        self.setMinimumWidth(self._floor)
        self.updateGeometry()

    @theme.qt_override
    def sizeHint(self):
        hint = super().sizeHint()
        hint.setWidth(max(hint.width(), getattr(self, "_floor", 0)))
        return hint

    @theme.qt_override
    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setWidth(max(hint.width(), getattr(self, "_floor", 0)))
        return hint

    def set_tone(self, tone: str) -> None:
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            for widget in (self, *self.findChildren(QLabel)):
                theme.repolish(widget)
