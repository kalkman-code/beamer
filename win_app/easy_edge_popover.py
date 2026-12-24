"""Compact Easy Crossing click-an-edge popover and tile lock context menu for Qt."""

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea, QStyle, QVBoxLayout, QWidget,
)

import action_gate
import theme
import tokens
import widgets
from core import desk_zones, edge_segments, feature_flags, return_edge, ui_zoom
from core.i18n import N_, tr
from core import i18n


_SIDE_TITLES = {
    "left": N_("Left edge"),
    "right": N_("Right edge"),
    "top": N_("Top edge"),
    "bottom": N_("Bottom edge"),
}
_CORNER_TITLES = {
    "top_left": N_("Top-left corner"),
    "top_right": N_("Top-right corner"),
    "bottom_left": N_("Bottom-left corner"),
    "bottom_right": N_("Bottom-right corner"),
}
_VERTICAL_SCOPES = (
    ("whole", N_("Whole")),
    ("start", N_("Top")),
    ("middle", N_("Middle")),
    ("end", N_("Bottom")),
)
_HORIZONTAL_SCOPES = (
    ("whole", N_("Whole")),
    ("start", N_("Left")),
    ("middle", N_("Middle")),
    ("end", N_("Right")),
)


# Logical pixels; Window size (ui_zoom) scales the whole popover, as it does the settings window.
_WIDTH = 336
_INSET = 8        # popover edge to a row's highlight
_PAD = 8          # row highlight to its content
_MARK = 16        # the tick column, reserved on every row so the names line up
_ROW_HEIGHT = 30


def _text(text, size, weight, zoom, parent, role):
    label = QLabel(text, parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setFont(theme.font(size * zoom, weight))
    label.setProperty("easy_text", role)
    label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return label


def _row_button(label, value="", *, selected=False, submenu=False, spoken=None, parent=None, zoom=1.0):
    """One choice as a full-width menu row: tick, name, value on the right, then a submenu chevron.
    `spoken` is the state Narrator reads after the name, where the row shows a tick instead."""
    spoken = value if spoken is None else spoken
    z = lambda pixels: round(pixels * zoom)
    button = QPushButton(parent)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setProperty("easy_item", "selected" if selected else "normal")
    button.setAccessibleName(f"{label} ({spoken})" if spoken else label)
    row = QHBoxLayout(button)
    # The 2 px are the focus ring's, which every row reserves so nothing moves when it appears.
    row.setContentsMargins(z(_PAD - 2) + 2, z(4) + 2, z(_PAD - 2) + 2, z(4) + 2)
    row.setSpacing(0)
    mark = _text("✓" if selected else "", tokens.TYPE["body"], 700, zoom, button, "mark")
    mark.setFixedWidth(z(_MARK))
    row.addWidget(mark)
    row.addSpacing(z(4))
    inner = z(_WIDTH - 2 * _INSET - 2 * _PAD - _MARK - 4)
    name = _text(label, tokens.TYPE["body"], 700 if selected else 500, zoom, button, "name")
    name.setWordWrap(True)
    value_width = 0
    side = None
    if value:
        side = _text(value, tokens.TYPE["small"], 600, zoom, button,
                     "value_selected" if selected else "value")
        side.setWordWrap(True)
        side.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        side.ensurePolished()
        # The value takes what it needs up to 45% of the row, and the name wraps in the rest.
        value_width = min(side.fontMetrics().horizontalAdvance(value) + z(4), int(inner * 0.45))
        side.setFixedWidth(value_width)
    chevron_width = z(16) if submenu else 0
    name.setFixedWidth(inner - chevron_width - (value_width + z(8) if value else 0))
    row.addWidget(name)
    row.addStretch(1)
    if side is not None:
        row.addWidget(side)
    if submenu:
        chevron = _text("›", tokens.TYPE["section"], 500, zoom, button, "value")
        chevron.setFixedWidth(chevron_width)
        chevron.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(chevron)
    height = z(_ROW_HEIGHT)
    for part, width in ((name, name.width()), (side, value_width)):
        if part is not None:
            part.ensurePolished()
            height = max(height, part.heightForWidth(width) + z(8) + 4)
    button.setFixedHeight(height)
    return button


class EasyEdgePopover(QFrame):
    """Compact popover opened by clicking an edge, segment, third, or corner on the Crossing map."""

    def __init__(self, parent, *, kind, target_id, display, display_label, computer_label,
                 initial_scope="whole", peers=(), touching_for_scope=None, can_cross=None,
                 current_for_scope=None, shell_options=(), locked=False,
                 multi_screen=False, on_pick_automatic=None, on_pick_job=None,
                 on_toggle_lock=None, on_scope_changed=None, on_closed=None,
                 segment_index=None, segment_count=1, segment_span=None,
                 on_split_segment=None, on_merge_segment=None, on_reset_edge=None,
                 zoom=1.0):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.zoom = ui_zoom.normalise(zoom)
        self._max_height = None
        self.kind = kind
        self.target_id = target_id
        self.display = display
        self.display_label = display_label
        self.computer_label = computer_label
        self.scope = initial_scope if kind == "edge" else None
        self.segment_index = segment_index
        self.segment_count = max(1, int(segment_count or 1))
        self.segment_span = list(segment_span) if segment_span is not None else [0.0, 1.0]
        self.peers = list(peers)
        self.can_cross = can_cross or (lambda _scope: True)
        self.touching_for_scope = touching_for_scope or (lambda _scope: None)
        self.current_for_scope = current_for_scope or (lambda _scope: {"status": "automatic"})
        self.shell_options = list(shell_options)
        self.locked = bool(locked)
        self.multi_screen = bool(multi_screen)
        self.on_pick_automatic = on_pick_automatic
        self.on_pick_job = on_pick_job
        self.on_toggle_lock = on_toggle_lock
        self.on_scope_changed = on_scope_changed
        self.on_closed = on_closed
        self.on_split_segment = on_split_segment
        self.on_merge_segment = on_merge_segment
        self.on_reset_edge = on_reset_edge
        self.scope_buttons = {}
        self.item_buttons = {}
        self._apply_palette()
        z = self._z
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)  # the stylesheet border already insets by its 1 px
        # A large Window size can make the popover taller than the screen, so it scrolls.
        self._scroll = QScrollArea(self)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        outer.addWidget(self._scroll)
        self._body = QWidget()
        self._body.setProperty("easy_body", "1")
        self._root = QVBoxLayout(self._body)
        self._root.setContentsMargins(z(_INSET), z(14), z(_INSET), z(_INSET))
        self._root.setSpacing(z(8))
        self._build_header()
        self._items_host = QWidget(self._body)
        self._items_host.setProperty("easy_body", "1")
        self._items_layout = QVBoxLayout(self._items_host)
        self._items_layout.setContentsMargins(0, 0, 0, 0)
        self._items_layout.setSpacing(z(2))
        self._root.addWidget(self._items_host)
        self._root.addStretch(1)
        self._scroll.setWidget(self._body)
        self._rebuild_items()
        self._fit()

    def _z(self, pixels):
        return round(pixels * self.zoom)

    def _fit(self):
        """Sizes the popover to its rows, no taller than the screen it opens on."""
        self.ensurePolished()
        for widget in self._body.findChildren(QWidget):
            widget.ensurePolished()
        self._items_layout.invalidate()
        self._root.invalidate()
        width = self._z(_WIDTH)
        full = self._root.totalSizeHint().height()
        height = full + 2
        extra = 0
        if self._max_height is not None and height > self._max_height:
            height = self._max_height
            extra = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        self._scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if extra else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedSize(width + 2 + extra, height)

    def _apply_palette(self):
        c = theme.P
        panel = c["panel"]
        edge = c["edge"]
        ground = c["ground"]
        rule = c["rule"]
        ink = c["ink"]
        ink_2 = c["ink_2"]
        ink_3 = c["ink_3"]
        signal = c["signal"]
        signal_dim = c.get("signal_dim", c["well"])
        # Said here as well as with setFont: the app stylesheet's QPushButton size would win.
        scope_size = theme.text_px(tokens.TYPE["small"] * self.zoom)
        on_signal = ground
        well = c["well"]
        self.setStyleSheet(
            f"EasyEdgePopover {{ background: {panel}; border: 1px solid {edge}; border-radius: 10px; }}"
            f"QScrollArea, QWidget[easy_body='1'] {{ background: transparent; border: none; }}"
            f"QLabel[easy_text] {{ background: transparent; }}"
            f"QLabel[easy_text='title'], QLabel[easy_text='name'] {{ color: {ink}; }}"
            f"QLabel[easy_text='group'], QLabel[easy_text='value'] {{ color: {ink_3}; }}"
            f"QLabel[easy_text='value_selected'] {{ color: {ink_2}; }}"
            f"QLabel[easy_text='mark'] {{ color: {signal}; }}"
            f"QFrame[easy_sep='1'] {{ background: {rule}; border: none; }}"
            f"QWidget[easy_scope_bar='1'] {{ background: {ground}; border: 1px solid {rule}; border-radius: 7px; }}"
            f"QPushButton[easy_scope] {{ background: transparent; color: {ink_3}; border: 2px solid transparent; border-radius: 5px; padding: 2px; font-size: {scope_size}px; font-weight: 600; }}"
            f"QPushButton[easy_scope='normal']:hover {{ background: {well}; color: {ink}; }}"
            f"QPushButton[easy_scope='active'] {{ background: {signal}; color: {on_signal}; font-weight: 700; }}"
            f"QPushButton[easy_item] {{ background: transparent; border: 2px solid transparent; border-radius: 6px; padding: 0; }}"
            f"QPushButton[easy_item='normal']:hover {{ background: {well}; }}"
            f"QPushButton[easy_item='selected'] {{ background: {signal_dim}; }}"
            f"QPushButton[easy_item][keyboard_ring=\"true\"]:focus {{ border: 2px solid {signal}; padding: 0; }}"
            f"QPushButton[easy_scope][keyboard_ring=\"true\"]:focus {{ border: 2px solid {ink}; padding: 2px; }}"
        )

    def _build_header(self):
        if self.kind == "edge":
            where = tr(_SIDE_TITLES[self.target_id])
        elif self.kind == "segment":
            edge_name = tr(_SIDE_TITLES[self.target_id])
            span_text = edge_segments.format_span_percent(self.segment_span)
            where = tr("{edge} · {index}/{count} ({span})").format(
                edge=edge_name,
                index=(self.segment_index or 0) + 1,
                count=self.segment_count,
                span=span_text,
            )
        elif self.kind == "corner":
            where = tr(_CORNER_TITLES[self.target_id])
        else:
            where = tr("Notch")
        if self.display_label:
            title_text = tr("{where} · {computer} ({screen})").format(
                where=where, computer=self.computer_label, screen=self.display_label)
        else:
            title_text = tr("{where} · {computer}").format(where=where, computer=self.computer_label)
        z = self._z
        self.title_label = _text(title_text, tokens.TYPE["section"], 700, self.zoom, self._body, "title")
        self.title_label.setWordWrap(True)
        self.title_label.setContentsMargins(z(_PAD), 0, z(_PAD), 0)
        self.title_label.setFixedWidth(z(_WIDTH - 2 * _INSET))
        self._root.addWidget(self.title_label)
        if self.kind == "edge":
            caption = _text(tr("Part of this edge"), tokens.TYPE["small"], 600, self.zoom, self._body, "group")
            caption.setContentsMargins(z(_PAD), 0, z(_PAD), 0)
            self._root.addWidget(caption)
            bar = QWidget(self._body)
            bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            bar.setProperty("easy_scope_bar", "1")
            layout = QHBoxLayout(bar)
            layout.setContentsMargins(3, 3, 3, 3)
            layout.setSpacing(z(4))
            choices = _VERTICAL_SCOPES if self.target_id in ("left", "right") else _HORIZONTAL_SCOPES
            for part_key, text in choices:
                btn = QPushButton(tr(text), bar)
                btn.setFont(theme.font(tokens.TYPE["small"] * self.zoom, 600))
                btn.setMinimumHeight(z(26))
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _=False, p=part_key: self.set_scope(p))
                layout.addWidget(btn, 1)
                self.scope_buttons[part_key] = btn
            holder = QHBoxLayout()
            holder.setContentsMargins(z(_PAD), 0, z(_PAD), 0)
            holder.addWidget(bar)
            self._root.addLayout(holder)
            self._refresh_scope_buttons()
        elif self.kind == "segment":
            actions = QWidget(self._body)
            actions.setProperty("easy_body", "1")
            layout = QHBoxLayout(actions)
            layout.setContentsMargins(z(_PAD), 0, z(_PAD), 0)
            layout.setSpacing(z(6))
            can_split = (callable(self.on_split_segment)
                         and (self.segment_span[1] - self.segment_span[0]) >= 2 * edge_segments.MIN_SEGMENT_SPAN - 1e-6
                         and self.segment_count < edge_segments.MAX_SEGMENTS)
            self.split_button = widgets.ActionButton(tr("Split"))
            self.split_button.setProperty("vernier", "small")
            self.split_button.setEnabled(can_split)
            self.split_button.clicked.connect(lambda _=False: self._choose_split())
            layout.addWidget(self.split_button)
            if self.segment_count > 1 and callable(self.on_merge_segment):
                self.merge_button = widgets.ActionButton(tr("Merge"))
                self.merge_button.setProperty("vernier", "small")
                self.merge_button.clicked.connect(lambda _=False: self._choose_merge())
                layout.addWidget(self.merge_button)
            if callable(self.on_reset_edge):
                self.reset_edge_button = widgets.ActionButton(tr("Reset"))
                self.reset_edge_button.setProperty("vernier", "small")
                self.reset_edge_button.clicked.connect(lambda _=False: self._choose_reset_edge())
                layout.addWidget(self.reset_edge_button)
            layout.addStretch(1)
            self._root.addWidget(actions)

    def _refresh_scope_buttons(self):
        for key, btn in self.scope_buttons.items():
            btn.setProperty("easy_scope", "active" if key == self.scope else "normal")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def set_scope(self, scope):
        if self.kind != "edge" or scope not in desk_zones.EASY_SPANS or scope == self.scope:
            return
        self.scope = scope
        self._refresh_scope_buttons()
        self._rebuild_items()
        if callable(self.on_scope_changed):
            self.on_scope_changed(scope)
        self._fit()

    def _clear_items(self):
        self.item_buttons.clear()
        while self._items_layout.count():
            # take_widget deletes the taken layout item as well, which a bare takeAt leaves behind.
            widget = widgets.take_widget(self._items_layout)
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _add_group_label(self, text):
        z = self._z
        label = _text(i18n.upper(text), tokens.TYPE["eyebrow"], 700, self.zoom, self._items_host, "group")
        label.setWordWrap(True)
        label.setContentsMargins(z(_PAD), 0, z(_PAD), z(3))
        label.setFixedWidth(z(_WIDTH - 2 * _INSET))
        self._items_layout.addWidget(label)

    def _add_sep(self):
        z = self._z
        holder = QWidget(self._items_host)
        holder.setProperty("easy_body", "1")
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(z(_PAD), z(5), z(_PAD), z(7))
        sep = QFrame(holder)
        sep.setProperty("easy_sep", "1")
        sep.setFixedHeight(1)
        layout.addWidget(sep)
        self._items_layout.addWidget(holder)

    def _row(self, label, value="", **options):
        return _row_button(label, value, parent=self._items_host, zoom=self.zoom, **options)

    def _rebuild_items(self):
        self._clear_items()
        state = self.current_for_scope(self.scope)
        status = state.get("status", "automatic")
        job = state.get("job") if status == "override" else False
        # A saved action job reads as Blocked while actions are off.
        job = action_gate.shown_job(job)
        available = self.can_cross(self.scope)
        touching = self.touching_for_scope(self.scope) if available else None

        if available and self.peers:
            self._add_group_label(tr("Cross to"))
            ordered = []
            if touching is not None:
                for peer_id, name in self.peers:
                    if peer_id == touching:
                        ordered.append((peer_id, name, True))
            for peer_id, name in self.peers:
                if peer_id != touching:
                    ordered.append((peer_id, name, False))
            for peer_id, name, is_touching in ordered:
                if is_touching:
                    selected = (status == "automatic"
                                or (status == "override" and job == {"kind": "cross", "target": peer_id}))
                    tag = tr("Touching · Active") if selected else tr("Touching")
                    btn = self._row(name, tr("Touching"), spoken=tag, selected=selected)
                    btn.clicked.connect(lambda _=False: self._choose_automatic())
                else:
                    selected = status == "override" and job == {"kind": "cross", "target": peer_id}
                    tag = tr("Active") if selected else tr("Swap target")
                    btn = self._row(name, "" if selected else tag, spoken=tag, selected=selected)
                    btn.clicked.connect(
                        lambda _=False, target=peer_id: self._choose_job({"kind": "cross", "target": target}))
                self._items_layout.addWidget(btn)
                self.item_buttons[f"peer:{peer_id}"] = btn
            self._add_sep()

        actions_on = available and feature_flags.edge_actions_enabled()
        self._add_group_label(tr("Stop or other action") if actions_on else tr("Stop"))

        hold_selected = status == "override" and job is None
        hold_btn = self._row(tr("Keep pointer here"),
                             "" if hold_selected else tr("Block"),
                             spoken=tr("Active") if hold_selected else tr("Block"),
                             selected=hold_selected)
        hold_btn.clicked.connect(lambda _=False: self._choose_job(None))
        self._items_layout.addWidget(hold_btn)
        self.item_buttons["hold"] = hold_btn

        if actions_on:
            if self.kind in ("edge", "segment"):
                wrap_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "wrap"
                wrap_btn = self._row(tr("Wrap round to opposite side"),
                                     "" if wrap_selected else tr("Wrap"),
                                     spoken=tr("Active") if wrap_selected else tr("Wrap"),
                                     selected=wrap_selected)
                wrap_btn.clicked.connect(lambda _=False: self._choose_job({"kind": "wrap"}))
                self._items_layout.addWidget(wrap_btn)
                self.item_buttons["wrap"] = wrap_btn

            if self.kind in ("edge", "segment", "corner"):
                next_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "next"
                next_btn = self._row(tr("Next desktop"),
                                     spoken=tr("Active") if next_selected else "",
                                     selected=next_selected)
                next_btn.clicked.connect(lambda _=False: self._choose_job({"kind": "next"}))
                self._items_layout.addWidget(next_btn)
                self.item_buttons["next"] = next_btn

                prev_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "previous"
                prev_btn = self._row(tr("Previous desktop"),
                                     spoken=tr("Active") if prev_selected else "",
                                     selected=prev_selected)
                prev_btn.clicked.connect(lambda _=False: self._choose_job({"kind": "previous"}))
                self._items_layout.addWidget(prev_btn)
                self.item_buttons["previous"] = prev_btn

                desk_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "desktop"
                desk_tag = (tr("Desktop {number}").format(number=job["number"])
                            if desk_selected else tr("1–16 ›"))
                # The catalogue's range carries its own chevron; the row draws that in the chevron column.
                desk_btn = self._row(tr("Go to desktop…"), desk_tag.rstrip(" ›"), spoken=desk_tag,
                                     selected=desk_selected, submenu=True)
                desk_btn.clicked.connect(lambda _=False, b=desk_btn: self._open_desktop_menu(b))
                self._items_layout.addWidget(desk_btn)
                self.item_buttons["desktop"] = desk_btn

                if self.shell_options:
                    shell_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "shell"
                    shell_btn = self._row(tr("Switch to an open terminal…"),
                                          spoken=tr("Active") if shell_selected else "›",
                                          selected=shell_selected, submenu=True)
                    shell_btn.clicked.connect(lambda _=False, b=shell_btn: self._open_shell_menu(b))
                    self._items_layout.addWidget(shell_btn)
                    self.item_buttons["shell"] = shell_btn

        if touching is None and status in ("override", "mixed"):
            clear_btn = self._row(tr("Use automatic crossing here"))
            clear_btn.clicked.connect(lambda _=False: self._choose_automatic())
            self._items_layout.addWidget(clear_btn)
            self.item_buttons["clear"] = clear_btn

        self._add_sep()
        if self.display_label:
            lock_label = (tr("Unlock position of {screen}").format(screen=self.display_label) if self.locked
                          else tr("Lock position of {screen}").format(screen=self.display_label))
        else:
            lock_label = tr("Unlock this screen’s position") if self.locked else tr("Lock this screen’s position")
        lock_btn = self._row(lock_label,
                             tr("Locked") if self.locked else tr("Unlocked"),
                             selected=self.locked)
        lock_btn.clicked.connect(lambda _=False: self._choose_lock())
        self._items_layout.addWidget(lock_btn)
        self.item_buttons["lock"] = lock_btn

    def _choose_split(self):
        self.close()
        if callable(self.on_split_segment):
            self.on_split_segment()

    def _choose_merge(self):
        self.close()
        if callable(self.on_merge_segment):
            self.on_merge_segment()

    def _choose_reset_edge(self):
        self.close()
        if callable(self.on_reset_edge):
            self.on_reset_edge()

    def _open_desktop_menu(self, anchor):
        menu = QMenu(self)
        for number in range(1, 17):
            action = QAction(tr("Desktop {number}").format(number=number), menu)
            action.triggered.connect(
                lambda _=False, n=number: self._choose_job({"kind": "desktop", "number": n}))
            menu.addAction(action)
        menu.exec(anchor.mapToGlobal(QPoint(anchor.width(), 0)))

    def _open_shell_menu(self, anchor):
        menu = QMenu(self)
        for label, shell_target in self.shell_options:
            action = QAction(label, menu)
            action.triggered.connect(
                lambda _=False, st=shell_target: self._choose_job({"kind": "shell", "shell": dict(st)}))
            menu.addAction(action)
        menu.exec(anchor.mapToGlobal(QPoint(anchor.width(), 0)))

    def _choose_automatic(self):
        scope = self.scope
        self.close()
        if callable(self.on_pick_automatic):
            self.on_pick_automatic(scope)

    def _choose_job(self, job):
        scope = self.scope
        self.close()
        if callable(self.on_pick_job):
            self.on_pick_job(scope, job)

    def _choose_lock(self):
        self.close()
        if callable(self.on_toggle_lock):
            self.on_toggle_lock()

    def show_beside(self, global_point):
        screen = self.screen() or (self.parentWidget().screen() if self.parentWidget() else None)
        if screen is not None:
            self._max_height = screen.availableGeometry().height() - 16
        self._fit()
        pos = QPoint(global_point.x() + 14, global_point.y() - 24)
        if screen is not None:
            avail = screen.availableGeometry()
            x = min(max(pos.x(), avail.left() + 8), avail.right() - self.width() - 8)
            y = min(max(pos.y(), avail.top() + 8), avail.bottom() - self.height() - 8)
            pos = QPoint(x, y)
        self.move(pos)
        self.show()

    @theme.qt_override
    def hideEvent(self, event):
        super().hideEvent(event)
        if callable(self.on_closed):
            cb, self.on_closed = self.on_closed, None
            QTimer.singleShot(0, cb)


def build_tile_context_menu(parent, *, machine_label, screen_label="", locked=False,
                            multi_screen=False, has_custom_name=False, can_toggle_lock=True,
                            on_toggle_lock=None, can_rename=True, on_rename=None):
    """Build a right-click context menu to rename or lock/unlock a screen on the Crossing map."""
    menu = QMenu(parent)
    if has_custom_name and screen_label and not multi_screen:
        text = (tr("Unlock position of {screen}").format(screen=screen_label)
                if locked else tr("Lock position of {screen}").format(screen=screen_label))
    elif (multi_screen or has_custom_name) and screen_label:
        text = (tr("Unlock position of {screen} on {computer}").format(screen=screen_label, computer=machine_label)
                if locked else tr("Lock position of {screen} on {computer}").format(screen=screen_label, computer=machine_label))
    else:
        text = (tr("Unlock position of {computer}").format(computer=machine_label)
                if locked else tr("Lock position of {computer}").format(computer=machine_label))
    action = QAction(text, menu)
    action.setEnabled(bool(can_toggle_lock))
    if callable(on_toggle_lock):
        action.triggered.connect(lambda _=False: on_toggle_lock())
    menu.addAction(action)
    if callable(on_rename):
        rename_action = QAction(tr("Rename…"), menu)
        rename_action.setEnabled(bool(can_rename))
        rename_action.triggered.connect(lambda _=False: on_rename())
        menu.addAction(rename_action)
    return menu
