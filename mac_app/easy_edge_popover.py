"""Native AppKit Easy Crossing click-an-edge popover (including MacBook notch) and tile lock menu."""

import AppKit
import objc
import Quartz

import highlight_style
import pages
import theme
import widgets
import window_zoom
from core import desk_zones, edge_segments, feature_flags
from core.i18n import N_, tr
from core import i18n, ui_zoom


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
# Logical points; Window size (ui_zoom) scales the whole popover, as it does the settings window.
_WIDTH = 336
_INSET = 8        # popover edge to a row's highlight
_PAD = 8          # row highlight to its content
_MARK = 16        # the tick column, reserved on every row so the names line up
_ROW_HEIGHT = 30


class _RowView(widgets._StatePressable):
    """One choice: a full-width menu row that takes a click, Space, Return and the up/down arrows.

    The shared Pressable keeps "focus came from the keyboard" on its window, and a popover's window
    is AppKit's own, which cannot hold it, so these rows read the event instead."""

    ring_inset = 1.0
    rows = None

    def performClick_(self, _sender):
        self.press()

    def mouseDown_(self, _event):
        self._ring(False)
        self.pressed = True
        self.refresh_colours()

    def keyDown_(self, event):
        key = event.charactersIgnoringModifiers()
        if key in (" ", "\r"):
            self.press()
            return
        step = {AppKit.NSUpArrowFunctionKey: -1, AppKit.NSDownArrowFunctionKey: 1}.get(key)
        if step is None or not self.rows or self.window() is None:
            objc.super(widgets.Pressable, self).keyDown_(event)
            return
        views = [row.view for row in self.rows.values()]
        neighbour = views[(views.index(self) + step) % len(views)]
        self.window().makeFirstResponder_(neighbour)
        neighbour._ring(True, keyboard=True)

    @objc.python_method
    def _ring(self, on, keyboard=False):
        if on and not keyboard:
            event = AppKit.NSApplication.sharedApplication().currentEvent()
            keyboard = event is not None and event.type() == AppKit.NSEventTypeKeyDown
        if self.ring is None:
            if not (on and keyboard):
                return
            ring = Quartz.CALayer.layer()
            ring.setCornerRadius_(self.layer().cornerRadius())
            highlight_style.paint_focus(ring, self.bounds(), self.ring_inset)
            ring.setAutoresizingMask_(Quartz.kCALayerWidthSizable | Quartz.kCALayerHeightSizable)
            self.layer().addSublayer_(ring)
            self.ring = ring
        self.ring.setHidden_(not (on and keyboard))


class _Row:
    def __init__(self, label, value, accessibility_label, *, selected, submenu, callback):
        self.view = widgets.pressable(callback, radius=6, cls=_RowView)
        self.view.selected = bool(selected)
        self.view.refresh_colours()
        self.view.setAccessibilityLabel_(accessibility_label)
        self.view.setAccessibilitySelected_(bool(selected))
        self.mark = widgets.Label("✓" if selected else "", theme.TYPE["body"], 700, ink="signal")
        self.label = widgets.Label(label, theme.TYPE["body"], 600 if selected else 500, ink="ink", wrap=True)
        self.value = widgets.Label(value, theme.TYPE["small"], 500, ink="ink_2" if selected else "ink_3",
                                   wrap=True, align=AppKit.NSTextAlignmentRight)
        self.chevron = widgets.Label("›" if submenu else "", theme.TYPE["section"], 500, ink="ink_3")
        views = [item.view for item in (self.mark, self.label, self.value, self.chevron)]
        for view in views:
            view.setAccessibilityElement_(False)
            self.view.addSubview_(view)
        mark, name, value_view, chevron = views
        # The value takes what it needs up to 45% of the row, and the name wraps in the rest.
        value_width = widgets.text_width(value, theme.TYPE["small"], 500) + 6 if value else 0
        value_width = min(value_width, int((_WIDTH - 2 * _INSET) * 0.45))
        chevron_width = 10 if submenu else 0
        name_width = (_WIDTH - 2 * _INSET - 2 * _PAD - _MARK - 4 - value_width - chevron_width
                      - (8 if value else 0) - (6 if submenu else 0))
        name.setPreferredMaxLayoutWidth_(name_width)
        value_view.setPreferredMaxLayoutWidth_(value_width)
        constraints = [
            self.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(_ROW_HEIGHT),
            mark.leadingAnchor().constraintEqualToAnchor_constant_(self.view.leadingAnchor(), _PAD),
            mark.widthAnchor().constraintEqualToConstant_(_MARK),
            mark.centerYAnchor().constraintEqualToAnchor_(self.view.centerYAnchor()),
            name.leadingAnchor().constraintEqualToAnchor_constant_(mark.trailingAnchor(), 4),
            name.widthAnchor().constraintEqualToConstant_(name_width),
            name.centerYAnchor().constraintEqualToAnchor_(self.view.centerYAnchor()),
            name.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(self.view.topAnchor(), 6),
            value_view.widthAnchor().constraintEqualToConstant_(value_width),
            value_view.centerYAnchor().constraintEqualToAnchor_(self.view.centerYAnchor()),
            value_view.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(self.view.topAnchor(), 6),
            value_view.trailingAnchor().constraintEqualToAnchor_constant_(
                chevron.leadingAnchor(), -6 if submenu else 0),
            chevron.widthAnchor().constraintEqualToConstant_(chevron_width),
            chevron.centerYAnchor().constraintEqualToAnchor_constant_(self.view.centerYAnchor(), -1),
            chevron.trailingAnchor().constraintEqualToAnchor_constant_(self.view.trailingAnchor(), -_PAD),
        ]
        AppKit.NSLayoutConstraint.activateConstraints_(constraints)


def _inset(view, top, leading, bottom, trailing):
    holder = widgets.box()
    holder.addSubview_(view)
    widgets.pin(view, holder, (top, leading, bottom, trailing))
    return holder


class _PopoverDelegate(AppKit.NSObject):
    @objc.python_method
    def init_with_callback(self, callback):
        self = objc.super(_PopoverDelegate, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    def popoverDidClose_(self, _notification):
        if callable(self._callback):
            cb, self._callback = self._callback, None
            cb()


class EasyEdgePopover:
    """Compact AppKit NSPopover opened by clicking an edge, third, corner, or MacBook notch."""

    def __init__(self, *, kind, target_id, display, display_label, computer_label,
                 initial_scope="whole", peers=(), touching_for_scope=None,
                 current_for_scope=None, shell_options=(), locked=False,
                 multi_screen=False, on_pick_automatic=None, on_pick_job=None,
                 on_toggle_lock=None, on_scope_changed=None, on_closed=None,
                 segment_index=None, segment_count=1, segment_span=None,
                 on_split_segment=None, on_merge_segment=None, on_reset_edge=None,
                 zoom=1.0):
        self.zoom = ui_zoom.normalise(zoom)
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
        self._targets = []
        self._menus = []
        self.item_buttons = {}
        self.scope_control = None

        self.root = widgets.stack(spacing=8)
        self.root.setEdgeInsets_(AppKit.NSEdgeInsetsMake(14, _INSET, _INSET, _INSET))
        self._build_header()
        self.items_stack = widgets.stack(spacing=2)
        widgets.add(self.root, self.items_stack)
        self._rebuild_items()

        self.zoom_view = window_zoom.ZoomContentView.alloc().initWithFrame_(((0, 0), (_WIDTH, 10)))
        canvas = self.zoom_view.canvas_view()
        canvas.addSubview_(self.root)
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.root.topAnchor().constraintEqualToAnchor_(canvas.topAnchor()),
            self.root.leadingAnchor().constraintEqualToAnchor_(canvas.leadingAnchor()),
            self.root.widthAnchor().constraintEqualToConstant_(_WIDTH),
        ])
        # A large Window size can make the popover taller than the screen, so it scrolls.
        self.scroll = AppKit.NSScrollView.alloc().initWithFrame_(((0, 0), (_WIDTH, 10)))
        self.scroll.setDrawsBackground_(False)
        self.scroll.setAutohidesScrollers_(True)
        self.scroll.setDocumentView_(self.zoom_view)

        self.controller = AppKit.NSViewController.alloc().init()
        self.controller.setView_(self.scroll)
        self.popover = AppKit.NSPopover.alloc().init()
        self.popover.setBehavior_(AppKit.NSPopoverBehaviorTransient)
        self.popover.setAnimates_(True)
        self.popover.setContentViewController_(self.controller)
        self._delegate = _PopoverDelegate.alloc().init_with_callback(self._handle_closed)
        self.popover.setDelegate_(self._delegate)
        self._max_height = None

    def content_size(self):
        """Lays the popover out and returns its size in screen points, no taller than the screen."""
        self.zoom_view.set_zoom(self.zoom)
        width = _WIDTH * self.zoom
        # Twice: wrapped text settles its height only once it has been given its width.
        for _ in range(2):
            self.zoom_view.setFrameSize_(AppKit.NSMakeSize(width, max(10, self.root.fittingSize().height) * self.zoom))
            self.zoom_view.layoutSubtreeIfNeeded()
        full = self.zoom_view.frame().size.height
        height = full if self._max_height is None else min(full, self._max_height)
        self.scroll.setHasVerticalScroller_(height < full)
        self.scroll.setFrameSize_(AppKit.NSMakeSize(width, height))
        clip = self.scroll.contentView()
        clip.scrollToPoint_(AppKit.NSMakePoint(0, full - height))
        self.scroll.reflectScrolledClipView_(clip)
        return AppKit.NSMakeSize(width, height)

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
        self.title_label = widgets.Label(title_text, theme.TYPE["section"], 700, ink="ink", wrap=True)
        self.title_label.view.setPreferredMaxLayoutWidth_(_WIDTH - 2 * (_INSET + _PAD))
        widgets.add(self.root, _inset(self.title_label.view, 0, _PAD, 0, _PAD))
        if self.kind == "edge":
            caption = widgets.note(tr("Part of this edge"))
            widgets.add(self.root, _inset(caption.view, 0, _PAD, 0, _PAD))
            choices = _VERTICAL_SCOPES if self.target_id in ("left", "right") else _HORIZONTAL_SCOPES
            self.scope_control = widgets.Segmented(
                [(key, tr(label)) for key, label in choices],
                columns=4,
                on_change=self.set_scope,
            )
            self.scope_control.value = self.scope
            # The row highlights' width, so the longest translated part keeps to one line.
            widgets.add(self.root, self.scope_control.view)
        elif self.kind == "segment":
            actions = widgets.stack(vertical=False, spacing=6)
            can_split = (callable(self.on_split_segment)
                         and (self.segment_span[1] - self.segment_span[0]) >= 2 * edge_segments.MIN_SEGMENT_SPAN - 1e-6
                         and self.segment_count < edge_segments.MAX_SEGMENTS)
            self.split_button = widgets.action_button(tr("Split"), self._choose_split, scale="small", single_line=True)
            self.split_button.set_enabled(can_split)
            widgets.hug(self.split_button.view)
            actions.addArrangedSubview_(self.split_button.view)
            if self.segment_count > 1 and callable(self.on_merge_segment):
                self.merge_button = widgets.action_button(tr("Merge"), self._choose_merge, scale="small", single_line=True)
                widgets.hug(self.merge_button.view)
                actions.addArrangedSubview_(self.merge_button.view)
            if callable(self.on_reset_edge):
                self.reset_edge_button = widgets.action_button(tr("Reset"), self._choose_reset_edge, scale="small", single_line=True)
                widgets.hug(self.reset_edge_button.view)
                actions.addArrangedSubview_(self.reset_edge_button.view)
            spacer = AppKit.NSView.alloc().init()
            spacer.setContentHuggingPriority_forOrientation_(1, AppKit.NSLayoutConstraintOrientationHorizontal)
            actions.addArrangedSubview_(spacer)
            widgets.add(self.root, _inset(actions, 0, _PAD, 0, _PAD))

    def set_scope(self, scope):
        if self.kind != "edge" or scope not in desk_zones.EASY_SPANS or scope == self.scope:
            return
        self.scope = scope
        if self.scope_control is not None and self.scope_control.value != scope:
            self.scope_control.value = scope
        self._rebuild_items()
        if callable(self.on_scope_changed):
            self.on_scope_changed(scope)
        self.popover.setContentSize_(self.content_size())

    def _clear_items(self):
        self.item_buttons.clear()
        self._targets.clear()
        self._menus.clear()
        for view in list(self.items_stack.arrangedSubviews()):
            self.items_stack.removeArrangedSubview_(view)
            view.removeFromSuperview()

    def _add_group_label(self, text):
        lbl = widgets.Label(i18n.upper(text), theme.TYPE["eyebrow"], 700, ink="ink_3", wrap=True,
                            tracking=theme.TRACKING["eyebrow"] / 2)
        lbl.view.setPreferredMaxLayoutWidth_(_WIDTH - 2 * (_INSET + _PAD))
        widgets.add(self.items_stack, _inset(lbl.view, 0, _PAD, 3, _PAD))

    def _add_sep(self):
        widgets.add(self.items_stack, _inset(widgets.hairline(), 5, _PAD, 7, _PAD))

    def _add_row_button(self, key, label, value="", *, selected=False, callback=None, submenu=False,
                        spoken=None):
        """`spoken` is the state VoiceOver reads after the name, where the row shows a tick instead."""
        spoken = value if spoken is None else spoken
        row = _Row(label, value, f"{label} ({spoken})" if spoken else label,
                   selected=selected, submenu=submenu, callback=callback or (lambda: None))
        if key in pages.ACTION_JOB_KINDS and not feature_flags.action_runs(key):
            return row
        row.view.rows = self.item_buttons
        widgets.add(self.items_stack, row.view)
        self.item_buttons[key] = row
        return row

    def _rebuild_items(self):
        self._clear_items()
        state = self.current_for_scope(self.scope)
        status = state.get("status", "automatic")
        job = pages.visible_job(state.get("job")) if status == "override" else False
        touching = self.touching_for_scope(self.scope)

        if self.peers:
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
                    self._add_row_button(f"peer:{peer_id}", name, tr("Touching"), spoken=tag, selected=selected,
                                         callback=self._choose_automatic)
                else:
                    selected = status == "override" and job == {"kind": "cross", "target": peer_id}
                    tag = tr("Active") if selected else tr("Swap target")
                    self._add_row_button(
                        f"peer:{peer_id}", name, "" if selected else tag, spoken=tag, selected=selected,
                        callback=lambda target=peer_id: self._choose_job({"kind": "cross", "target": target}))
            self._add_sep()

        actions_on = feature_flags.edge_actions_enabled()
        self._add_group_label(tr("Stop or other action") if actions_on else tr("Stop"))

        if self.kind == "notch":
            blocked_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "blocked"
            self._add_row_button(
                "hold", tr("Keep pointer here"),
                "" if blocked_selected else tr("Block"),
                spoken=tr("Active") if blocked_selected else tr("Block"),
                selected=blocked_selected,
                callback=lambda: self._choose_job({"kind": "blocked"}),
            )
            if status == "override":
                self._add_row_button("clear", tr("Use automatic crossing here"), "", callback=self._choose_automatic)
        else:
            hold_selected = status == "override" and job is None
            self._add_row_button(
                "hold", tr("Keep pointer here"),
                "" if hold_selected else tr("Block"),
                spoken=tr("Active") if hold_selected else tr("Block"),
                selected=hold_selected,
                callback=lambda: self._choose_job(None),
            )
            if actions_on:
                if self.kind in ("edge", "segment"):
                    wrap_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "wrap"
                    self._add_row_button(
                        "wrap", tr("Wrap round to opposite side"),
                        "" if wrap_selected else tr("Wrap"),
                        spoken=tr("Active") if wrap_selected else tr("Wrap"),
                        selected=wrap_selected,
                        callback=lambda: self._choose_job({"kind": "wrap"}),
                    )
                next_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "next"
                self._add_row_button(
                    "next", tr("Next desktop"),
                    spoken=tr("Active") if next_selected else "",
                    selected=next_selected,
                    callback=lambda: self._choose_job({"kind": "next"}),
                )
                prev_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "previous"
                self._add_row_button(
                    "previous", tr("Previous desktop"),
                    spoken=tr("Active") if prev_selected else "",
                    selected=prev_selected,
                    callback=lambda: self._choose_job({"kind": "previous"}),
                )
                desk_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "desktop"
                desk_tag = (tr("Desktop {number}").format(number=job["number"])
                            if desk_selected else tr("1–16 ›"))
                # The catalogue's range carries its own chevron; the row draws that in the chevron column.
                desk_btn = self._add_row_button("desktop", tr("Go to desktop…"), desk_tag.rstrip(" ›"),
                                                spoken=desk_tag, selected=desk_selected, submenu=True)
                desk_btn.view.callback = lambda v=desk_btn.view: self._open_desktop_menu(v)

                if self.shell_options:
                    shell_selected = status == "override" and isinstance(job, dict) and job.get("kind") == "shell"
                    shell_btn = self._add_row_button(
                        "shell", tr("Switch to an open terminal…"),
                        spoken=tr("Active") if shell_selected else "›",
                        selected=shell_selected, submenu=True,
                    )
                    shell_btn.view.callback = lambda v=shell_btn.view: self._open_shell_menu(v)

            if touching is None and status in ("override", "mixed"):
                self._add_row_button("clear", tr("Use automatic crossing here"), "", callback=self._choose_automatic)

        self._add_sep()
        if self.display_label:
            lock_label = (tr("Unlock position of {screen}").format(screen=self.display_label) if self.locked
                          else tr("Lock position of {screen}").format(screen=self.display_label))
        else:
            lock_label = tr("Unlock this screen’s position") if self.locked else tr("Lock this screen’s position")
        self._add_row_button(
            "lock", lock_label,
            tr("Locked") if self.locked else tr("Unlocked"),
            selected=self.locked,
            callback=self._choose_lock,
        )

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

    def _open_desktop_menu(self, anchor_view):
        menu = AppKit.NSMenu.alloc().initWithTitle_(tr("Go to desktop…"))
        menu.setAutoenablesItems_(False)
        for number in range(1, 17):
            item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                tr("Desktop {number}").format(number=number), "fire:", "")
            target = widgets.callback_target(
                lambda _s=None, n=number: self._choose_job({"kind": "desktop", "number": n}))
            item.setTarget_(target)
            self._targets.append(target)
            menu.addItem_(item)
        self._menus.append(menu)
        bounds = anchor_view.bounds()
        menu.popUpMenuPositioningItem_atLocation_inView_(
            None, AppKit.NSMakePoint(bounds.size.width, bounds.size.height), anchor_view)

    def _open_shell_menu(self, anchor_view):
        menu = AppKit.NSMenu.alloc().initWithTitle_(tr("Switch to an open terminal…"))
        menu.setAutoenablesItems_(False)
        for label, shell_target in self.shell_options:
            item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(label, "fire:", "")
            target = widgets.callback_target(
                lambda _s=None, st=shell_target: self._choose_job({"kind": "shell", "shell": dict(st)}))
            item.setTarget_(target)
            self._targets.append(target)
            menu.addItem_(item)
        self._menus.append(menu)
        bounds = anchor_view.bounds()
        menu.popUpMenuPositioningItem_atLocation_inView_(
            None, AppKit.NSMakePoint(bounds.size.width, bounds.size.height), anchor_view)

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

    def _handle_closed(self):
        if callable(self.on_closed):
            cb, self.on_closed = self.on_closed, None
            cb()

    def show_relative_to(self, rect, view, preferred_edge=AppKit.NSRectEdgeMaxX):
        window = view.window() if view is not None else None
        screen = (window.screen() if window is not None else None) or AppKit.NSScreen.mainScreen()
        self._max_height = screen.visibleFrame().size.height - 48 if screen is not None else None
        self.popover.setContentSize_(self.content_size())
        if view is not None and view.window() is not None and view.window().isVisible():
            self.popover.showRelativeToRect_ofView_preferredEdge_(rect, view, preferred_edge)

    def close(self):
        if self.popover.isShown():
            self.popover.performClose_(None)
        else:
            self._handle_closed()


def build_tile_context_menu(view, *, machine_label, screen_label="", locked=False,
                            multi_screen=False, has_custom_name=False, can_toggle_lock=True,
                            on_toggle_lock=None, can_rename=True, on_rename=None):
    """Build a native NSMenu on right-click to rename or lock/unlock a screen on the Crossing map."""
    menu = AppKit.NSMenu.alloc().initWithTitle_("")
    menu.setAutoenablesItems_(False)
    targets = []
    if has_custom_name and screen_label and not multi_screen:
        text = (tr("Unlock position of {screen}").format(screen=screen_label)
                if locked else tr("Lock position of {screen}").format(screen=screen_label))
    elif (multi_screen or has_custom_name) and screen_label:
        text = (tr("Unlock position of {screen} on {computer}").format(screen=screen_label, computer=machine_label)
                if locked else tr("Lock position of {screen} on {computer}").format(screen=screen_label, computer=machine_label))
    else:
        text = (tr("Unlock position of {computer}").format(computer=machine_label)
                if locked else tr("Lock position of {computer}").format(computer=machine_label))
    item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(text, "fire:", "")
    item.setEnabled_(bool(can_toggle_lock))
    target = widgets.callback_target(lambda _s=None: on_toggle_lock() if callable(on_toggle_lock) else None)
    item.setTarget_(target)
    targets.append(target)
    menu.addItem_(item)
    if callable(on_rename):
        rename_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(tr("Rename…"), "fire:", "")
        rename_item.setEnabled_(bool(can_rename))
        rename_target = widgets.callback_target(lambda _s=None: on_rename())
        rename_item.setTarget_(rename_target)
        targets.append(rename_target)
        menu.addItem_(rename_item)
    if view is not None:
        view._context_menu_targets = targets
    return menu


def show_tile_context_menu(view, point, *, machine_label, screen_label="", locked=False,
                           multi_screen=False, has_custom_name=False, can_toggle_lock=True,
                           on_toggle_lock=None, can_rename=True, on_rename=None):
    """Show a native NSMenu on right-click to rename or lock/unlock a screen on the Crossing map."""
    menu = build_tile_context_menu(
        view,
        machine_label=machine_label,
        screen_label=screen_label,
        locked=locked,
        multi_screen=multi_screen,
        has_custom_name=has_custom_name,
        can_toggle_lock=can_toggle_lock,
        on_toggle_lock=on_toggle_lock,
        can_rename=can_rename,
        on_rename=on_rename,
    )
    menu.popUpMenuPositioningItem_atLocation_inView_(None, point, view)
