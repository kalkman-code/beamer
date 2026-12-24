"""Crossing map behaviour and retained controls, with an optional Grouped deck adapter.

Additional features uses a second deck; returning restores the main deck's scroll position.
Settings and action handlers belong to the window.
"""

import math

import AppKit
import objc

import closed_rows
import highlight_style
import motion
import settings_ledger
import theme
import widgets
import edge_tools
import feature_details
from core.i18n import N_, tr

# The map's height on stage. 300 keeps the deck's first section in view at 900 × 640; at the
# minimum window the map gives way down to the floor before the deck loses its room.
MAP_HEIGHT = 300.0
MAP_FLOOR = 190.0
DECK_ROOM = 200.0

SHARED = "desk"
LOCAL = "mac"
SCOPE_WORDS = {SHARED: N_("Shared desk"), LOCAL: N_("This Mac")}


def _hidden(view):
    """Hidden, or on its way there: a row fading out still answers isHidden with False."""
    return motion.heading_hidden(view)


def _hold(view):
    """Raises the fill widgets.add gave `view` so its content's width preferences cannot narrow
    it, and through it the deck. A view with its own width cap (a note at the reading width) gets
    no fill, and keeps its cap."""
    fill = objc.getAssociatedObject(view, motion.STACK_FILL)
    if fill is not None:
        fill.setPriority_(settings_ledger.HOLD)
    return view




class Section:
    """A heading with whose setting it is at the trailing end, the controls beneath, and a rule
    after. Hidden as a whole once every control in it is hidden, so an empty heading never shows."""

    def __init__(self, title, scope, *views, heading=None, narrow=(), tip=None):
        self.view = widgets.card()
        rows = widgets.stack(spacing=8)
        self.rows = rows
        rows.setDetachesHiddenViews_(True)
        self.view.addSubview_(rows)
        widgets.pin(rows, self.view)
        head_panel = widgets.box("well")
        self.header = head_panel
        head = widgets.stack(vertical=False, spacing=8)
        head_panel.addSubview_(head)
        widgets.pin(head, head_panel)
        head.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.head = head
        self.heading = heading if heading is not None else widgets.Label(title, theme.TYPE["body"], 700, wrap=True)
        title_view = self.heading.view
        widgets.hug(title_view, AppKit.NSLayoutPriorityDefaultLow)
        head.addArrangedSubview_(title_view)
        self.scope = widgets.eyebrow(tr(SCOPE_WORDS[scope])) if scope else None
        if self.scope is not None:
            self.scope.setToolTip_(tip if tip is not None else (
                tr("Shared with every computer on this desk.") if scope == SHARED
                else tr("This Mac's own, whichever computer is selected.")))
            widgets.hug(self.scope)
            self.scope.setContentCompressionResistancePriority_forOrientation_(
                AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationHorizontal)
            head.addArrangedSubview_(self.scope)
        _hold(widgets.add(rows, head_panel))
        content = widgets.stack(spacing=8)
        content.setDetachesHiddenViews_(True)
        _hold(widgets.add(rows, content))
        self.body = content
        self.content = list(views)
        for view in self.content:
            widgets.embed_card(view)
            # A row of hugging controls is never stretched: a horizontal stack pins its ends to its
            # first and last child at required priority, so stretched, a capped note inside one
            # would cap the row, the section and the whole deck at the note's reading width.
            _hold(widgets.add(content, view, full_width=view not in narrow))
        self.rule = widgets.hairline()

    def set_scope(self, scope):
        if self.scope is not None:
            self.scope.setAttributedStringValue_(widgets.attributed(
                tr(SCOPE_WORDS[scope]), theme.TYPE["eyebrow"], 700, "ink_3",
                tracking=theme.TRACKING["eyebrow"], upper=True))

    def refresh(self):
        self.view.setHidden_(all(_hidden(view) for view in self.content))


class _MapTools(AppKit.NSStackView):
    """Keep tools horizontal; only the status group moves below at the window minimum."""

    def setFrameSize_(self, size):
        wide = size[0] >= 760
        if hasattr(self, "status_fill"):
            self.status_fill.setActive_(not wide)
        self.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal if wide
                             else AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.setAlignment_(AppKit.NSLayoutAttributeCenterY if wide
                           else AppKit.NSLayoutAttributeLeading)
        objc.super(_MapTools, self).setFrameSize_(size)


class _MapToolChoice(widgets.Segmented):
    """One exclusive tool owner: Select, then the separate map-action buttons."""

    def __init__(self, choices, on_change):
        super().__init__(choices, columns=3, on_change=on_change)
        widgets.paint(self.view)
        self.view.layer().setMasksToBounds_(False)
        cap = 320 + 3 * max(0, 2 * highlight_style.SEGMENT_HORIZONTAL - 8)
        self.set_cap(cap)
        self.arrange(cap - 2)
        for _value, cell, _words in self.cells:
            cell.layer().setCornerRadius_(5)
            cell.layer().setBorderWidth_(1)
            theme.tint(cell.layer(), border="edge")

    def set_choice_enabled(self, value, enabled):
        super().set_choice_enabled(value, enabled)
        for candidate, cell, _words in self.cells:
            if candidate == value:
                cell.setAlphaValue_(1 if enabled else .42)

    def arrange(self, width):
        columns = 3 if width >= 300 else 2
        signature = (columns, round(width, 1))
        if self.layout_columns == signature:
            return
        self.layout_columns = signature
        AppKit.NSLayoutConstraint.deactivateConstraints_(self.layout_constraints)
        rows = [self.cells[i:i + columns] for i in range(0, len(self.cells), columns)]
        constraints, previous = [], None
        for row_index, row in enumerate(rows):
            gap = 8
            for index, (_value, cell, words) in enumerate(row):
                words.view.setPreferredMaxLayoutWidth_(
                    max(1, math.floor((width - gap * (len(row) - 1)) / len(row) - 2 * highlight_style.SEGMENT_HORIZONTAL)))
                constraints.extend([
                    cell.topAnchor().constraintEqualToAnchor_constant_(previous.bottomAnchor() if previous else self.grid.topAnchor(), 8 if previous else 0),
                    cell.leadingAnchor().constraintEqualToAnchor_constant_(self.grid.leadingAnchor() if index == 0 else row[index - 1][1].trailingAnchor(), 0 if index == 0 else gap),
                    cell.widthAnchor().constraintEqualToAnchor_multiplier_constant_(self.grid.widthAnchor(), 1 / len(row), -gap * (len(row) - 1) / len(row)),
                    cell.heightAnchor().constraintEqualToAnchor_(row[0][1].heightAnchor()),
                ])
            previous = row[0][1]
        constraints.append(self.grid.bottomAnchor().constraintEqualToAnchor_(previous.bottomAnchor()))
        self.layout_constraints = constraints
        AppKit.NSLayoutConstraint.activateConstraints_(constraints)


class _OtherWaysBox(AppKit.NSView):
    """Keep a detached hidden ledger offscreen so coordinate conversion never overlaps live views."""

    def setHidden_(self, flag):
        objc.super(_OtherWaysBox, self).setHidden_(flag)
        if flag:
            objc.super(_OtherWaysBox, self).setFrameOrigin_((0, -5000))

    def setFrameOrigin_(self, origin):
        objc.super(_OtherWaysBox, self).setFrameOrigin_((0, -5000) if self.isHidden() else origin)

    def setFrame_(self, frame):
        if self.isHidden():
            size = frame.size if hasattr(frame, "size") else frame[1]
            frame = AppKit.NSMakeRect(0, -5000, size[0], size[1])
        objc.super(_OtherWaysBox, self).setFrame_(frame)


def _hug_choice(choice):
    for constraint in list(choice.view.constraints()):
        if (constraint.firstItem() == choice.view and constraint.secondItem() is None
                and constraint.firstAttribute() == AppKit.NSLayoutAttributeWidth
                and constraint.relation() == AppKit.NSLayoutRelationEqual
                and abs(constraint.priority() - 255) < 1):
            constraint.setActive_(False)
    pull = choice.view.widthAnchor().constraintEqualToConstant_(80)
    pull.setPriority_(260)
    pull.setActive_(True)
    widgets.hug(choice.view, AppKit.NSLayoutPriorityDefaultHigh)
    widgets.hug(choice.popup, AppKit.NSLayoutPriorityDefaultHigh)


class CrossingPage:
    """Arranges the window's Crossing controls into the stage and the deck."""

    def __init__(self, window, body):
        self.window = window
        self.body = body
        self.showing_extras = False
        self.showing_advanced_edges = False
        self._main_scroll = 0.0
        self.sections = {}

    def build(self, header):
        self.stage = yield from self._build_stage(header)
        yield
        self.main = widgets.stack(spacing=12)
        self.main.setDetachesHiddenViews_(True)
        self.extras = widgets.stack(spacing=12)
        self.extras.setDetachesHiddenViews_(True)
        self.extras.setHidden_(True)
        closed_rows.keep_out(self.extras)
        self.advanced_edges = widgets.stack(spacing=12)
        self.advanced_edges.setDetachesHiddenViews_(True)
        self.advanced_edges.setHidden_(True)
        closed_rows.keep_out(self.advanced_edges)
        yield from self._build_deck()
        _hold(widgets.add(self.body, self.main))
        _hold(widgets.add(self.body, self.extras))
        _hold(widgets.add(self.body, self.advanced_edges))

    # ----- stage -----

    def _build_stage(self, header):
        window = self.window
        host = widgets.stack(spacing=12)
        host.setEdgeInsets_(AppKit.NSEdgeInsetsMake(12, 0, 8, 0))
        host.setAlignment_(AppKit.NSLayoutAttributeLeading)
        host.setContentHuggingPriority_forOrientation_(
            AppKit.NSLayoutPriorityDefaultHigh, AppKit.NSLayoutConstraintOrientationVertical)
        # The title and purpose lead the page, above the map, not under it in the scrolling deck.
        parent = header.superview()
        if isinstance(parent, AppKit.NSStackView):
            parent.removeArrangedSubview_(header)
        header.removeFromSuperview()
        widgets.add(host, header)

        frame = widgets.card(stroke="edge")
        frame.layer().setMasksToBounds_(True)
        window.crossing_map_frame = frame
        inner = widgets.stack(spacing=0)
        frame.addSubview_(inner)
        widgets.pin(inner, frame)

        # The tools sit inside the map's frame: one is active at a time, and the map shows which.
        tools = widgets._autolayout(_MapTools.alloc().init())
        tools.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        tools.setSpacing_(6)
        tools.setDetachesHiddenViews_(True)
        tools.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        tools.setEdgeInsets_(AppKit.NSEdgeInsetsMake(6, 8, 6, 8))
        status = widgets.stack(vertical=False, spacing=8)
        status.setDetachesHiddenViews_(True)
        window.crossing_tool = _MapToolChoice(
            [("select", tr("Select")), ("clear", tr("Clear")), ("reset", tr("Reset a screen")),
             ("draw", tr("Draw it")), ("redraw", tr("Redraw"))],
            on_change=window._crossing_tool_changed)
        window.crossing_tool.view.setAccessibilityLabel_(tr("Map tool"))
        window.crossing_tool.value = "select"
        clear_help = tr("Clear: click a computer to remove its drawn crossing path.")
        clear_cell = next(cell for value, cell, _words in window.crossing_tool.cells if value == "clear")
        clear_cell.setAccessibilityHelp_(clear_help)
        clear_cell.setToolTip_(clear_help)
        reset_help = tr("Click a screen to restore its automatic crossings and remove its custom zones.")
        reset_cell = next(cell for value, cell, _words in window.crossing_tool.cells if value == "reset")
        reset_cell.setAccessibilityHelp_(reset_help)
        reset_cell.setToolTip_(reset_help)
        redraw_help = tr("Redraw: drag from a zone to draw its new shape; it keeps its job.")
        redraw_cell = next(cell for value, cell, _words in window.crossing_tool.cells if value == "redraw")
        redraw_cell.setAccessibilityHelp_(redraw_help)
        redraw_cell.setToolTip_(redraw_help)
        yield
        window.crossing_toolbar = widgets._autolayout(widgets.ResponsiveRow.alloc().init())
        window.crossing_toolbar.setSpacing_(8)
        window.crossing_toolbar.setDetachesHiddenViews_(True)
        window.crossing_toolbar.addArrangedSubview_(window.crossing_tool.view)
        self.map_tools = tools
        for view in (window.identify_screens_button.view, window.atlas_legend,
                     window.atlas_canvas_hint.view, window.atlas_canvas):
            _detach(view)
        spacer = widgets.box()
        widgets.hug(spacer, 1)
        widgets.squeeze(spacer, 1)
        status.addArrangedSubview_(spacer)
        # The legend lives in the strip, where the colours it explains are, on one line.
        legend = widgets.stack(vertical=False, spacing=8)
        for text, ink in ((tr("● Crosses"), "signal"), (tr("● Offline"), "ink_3")):
            word = widgets.Label(text, theme.TYPE["note"], 500, ink).view
            widgets.hug(word)
            legend.addArrangedSubview_(word)
        widgets.hug(legend)
        legend.setToolTip_(tr("Offline computers keep their crossing ways."))
        window.atlas_legend = legend
        status.addArrangedSubview_(legend)
        status.addArrangedSubview_(window.identify_screens_button.view)
        window.fit_map_button = widgets.action_button(
            tr("Fit"), window.atlas_canvas.fit_map, scale="small", single_line=True)
        status.addArrangedSubview_(window.fit_map_button.view)
        window.match_real_sizes_button = widgets.action_button(
            tr("Match reported screen sizes"), window._match_real_sizes, scale="small", single_line=True)
        window.match_real_sizes_button.view.setToolTip_(
            tr("Sets each screen to its real size. This replaces sizes you typed in."))
        status.addArrangedSubview_(window.match_real_sizes_button.view)
        tools.addArrangedSubview_(status)
        tools.status_fill = status.widthAnchor().constraintEqualToAnchor_constant_(tools.widthAnchor(), -16)
        tools.status_fill.setPriority_(settings_ledger.HOLD)
        tools.status_fill.setActive_(True)
        widgets.hug(window.identify_screens_button.view)
        widgets.add(inner, tools)
        widgets.add(inner, widgets.hairline())

        canvas = window.atlas_canvas
        for constraint in canvas.constraints():
            if (constraint.firstItem() == canvas and constraint.secondItem() is None
                    and constraint.firstAttribute() == AppKit.NSLayoutAttributeHeight):
                constraint.setActive_(False)
        # The window's _fit_crossing_stage sets the constant: 208 when the deck keeps its room,
        # down to the floor when the window is short, and the stage scrolls with the deck below that.
        # Below the window's own 500: a pinned map must not set the window's smallest height.
        height = canvas.heightAnchor().constraintEqualToConstant_(MAP_HEIGHT)
        height.setPriority_(499)
        height.setActive_(True)
        self.map_height = height
        # The frame carries the border now, so the map draws none of its own.
        canvas.layer().setBorderWidth_(0)
        canvas.layer().setCornerRadius_(0)
        widgets.add(inner, canvas)
        self.frame = frame
        self.arranging = True
        self.arrange_button = widgets.action_button(tr("Arrange computers"), self.toggle_arrangement,
                                                    style="plain", scale="small")
        widgets.add(host, frame)
        frame.setHidden_(False)

        # One line under the map saying what to do on it.
        self.caption = window.atlas_canvas_hint.view
        widgets.add(host, self.caption)
        self.caption.setHidden_(False)
        host.setCustomSpacing_afterView_(8, frame)
        return host

    def show_match_note(self, message):
        note = getattr(self, 'match_sizes_note', None)
        if note is None:
            return
        note.view.setHidden_(not message)
        note.set(message)
        self.match_sizes_row.refresh_visibility()

    def toggle_arrangement(self):
        if hasattr(self, 'grouped_panels'):
            self.arranging = True
            self.window.atlas_canvas.set_arranging(True)
            self.window.atlas_canvas.set_easy_mode(True)
            self.refresh()
            return
        self.arranging = not self.arranging
        self.window.atlas_canvas.set_arranging(self.arranging)
        _detach(self.window.crossing_toolbar)
        if self.arranging:
            self.map_tools.insertArrangedSubview_atIndex_(self.window.crossing_toolbar, 0)
        else:
            self.map_body.addArrangedSubview_(self.window.crossing_toolbar)
        self.frame.setHidden_(not self.arranging)
        self.caption.setHidden_(not self.arranging)
        self.window.edge_canvas.setHidden_(self.arranging)
        self.mapping_stage.setHidden_(self.arranging)
        self.arrange_button.set_title(tr("Done arranging") if self.arranging else tr("Arrange computers"))
        self.window._crossing_tool_changed(self.window.crossing_tool.value)
        self.window._fit_crossing_stage()

    def toggle_other_ways(self):
        if hasattr(self, 'grouped_other'):
            self.grouped_other.toggle()
            self.window._other_ways_open = self.grouped_other.is_open
            self.refresh()
            return
        window = self.window
        window._other_ways_open = not getattr(window, "_other_ways_open", False)
        open_ways = window._other_ways_open and not (
            getattr(window, "_shortcut_only", False) or window.edge_editor.isHidden())
        self.other_ways_box.setHidden_(not open_ways)
        window.crossing_ledger.setHidden_(not open_ways)
        self.other_ways_row.set_open(open_ways)

    # ----- deck -----

    def _build_deck(self):
        window = self.window
        # The selected machine: its ways across, and what the map knows about it.
        for view in (window.edit_header, window.profile_status_row, window.remote_changes_note.view,
                     window.remote_permissions_note.view, window.crossing_ledger, window.ways_explained):
            _detach(view)
        _detach(window.solo_pair_button.view)
        _detach(window.own_screens_module.view)
        edge_editor = widgets.stack(spacing=8)
        edge_editor.setDetachesHiddenViews_(True)
        window.edge_editor = edge_editor
        window.edge_tool_note = widgets.Label(tr("Choose an action, then drag along an edge."),
                                              theme.TYPE["body"], 600, ink="ink", wrap=True)
        widgets.add(edge_editor, window.edge_tool_note.view)
        _detach(window.zone_notch_display.view)
        _hug_choice(window.zone_notch_display)
        widgets.add(edge_editor, window.zone_notch_display.view, full_width=False)
        selection = widgets._autolayout(widgets.ResponsiveRow.alloc().init())
        selection.setSpacing_(10)
        selection.setDetachesHiddenViews_(True)
        window.edge_selection_label = widgets.Label(tr("Action for new zones"), theme.TYPE["note"],
                                                    ink="ink_2", wrap=False)
        # Stack alignment follows NSTextField's inset alignment rect, not its outer drawing bounds.
        label_insets = window.edge_selection_label.view.alignmentRectInsets()
        selection.setEdgeInsets_(AppKit.NSEdgeInsetsMake(
            0, max(0, label_insets.left), 0, max(0, label_insets.right)))
        selection.addArrangedSubview_(window.edge_selection_label.view)
        widgets.hug(window.edge_selection_label.view, AppKit.NSLayoutPriorityDefaultHigh)
        widgets.squeeze(window.edge_selection_label.view, AppKit.NSLayoutPriorityDefaultHigh)
        _detach(window.zone_job_choice.view)
        _hug_choice(window.zone_job_choice)
        window.zone_job_choice.on_change = window._edge_action_changed
        window.zone_job_choice.popup.setAccessibilityLabel_(tr("Action for the selected edge"))
        selection.addArrangedSubview_(window.zone_job_choice.view)
        _detach(window.zone_desktop_choice.view)
        _hug_choice(window.zone_desktop_choice)
        selection.addArrangedSubview_(window.zone_desktop_choice.view)
        window.edge_new_button = widgets.action_button(tr("Start a new zone"), window._edge_clear_selection,
                                                       scale="small", single_line=True)
        window.edge_new_button.view.setToolTip_(tr(
            "Clears the current selection. Choose an action and then drag along the screen edge."))
        window.edge_new_button.view.setHidden_(True)
        selection.addArrangedSubview_(window.edge_new_button.view)
        widgets.hug(window.edge_new_button.view)
        window.edge_remove_button = widgets.action_button(
            tr("Remove zone"), window._remove_edge_selection, style="destructive",
            scale="small", single_line=True)
        window.edge_remove_button.view.setHidden_(True)
        selection.addArrangedSubview_(window.edge_remove_button.view)
        widgets.hug(window.edge_remove_button.view)
        yield
        widgets.add(edge_editor, selection)
        window.edge_canvas = edge_tools.EdgeCanvas.alloc().init().setup(window)
        widgets.add(edge_editor, window.edge_canvas)
        window.edge_key = widgets.stack(spacing=8)
        window.edge_key.setDetachesHiddenViews_(True)
        widgets.add(edge_editor, window.edge_key)
        window.edge_key.widthAnchor().constraintLessThanOrEqualToAnchor_(edge_editor.widthAnchor()).setActive_(True)
        help_button = window.ways_explained.feature_button.view
        help_button.setHidden_(False)
        _detach(window.edge_canvas)
        map_stage = widgets.card("well", "edge")
        map_body = widgets.stack(spacing=8)
        self.map_body = map_body
        map_stage.addSubview_(map_body)
        widgets.pin(map_body, map_stage)
        widgets.add(map_body, window.edge_canvas)
        widgets.add(map_body, window.crossing_toolbar)
        self.mapping_stage = map_stage
        _hold(widgets.add(edge_editor, map_stage))
        edge_editor.removeArrangedSubview_(map_stage)
        edge_editor.insertArrangedSubview_atIndex_(map_stage, 0)
        window.crossing_tool.view.setHidden_(False)
        _detach(self.frame)
        _detach(self.caption)
        edge_editor.insertArrangedSubview_atIndex_(self.frame, 0)
        edge_editor.insertArrangedSubview_atIndex_(self.caption, 1)
        _detach(window.zone_editor_module.view)
        window.zone_editor_title.view.setHidden_(True)
        self.vm_setup = feature_details.disclosure(N_("VM screen"), window.display_peer_editor.module.view)
        widgets.add(edge_editor, self.vm_setup)
        self.other_ways_box = widgets._autolayout(_OtherWaysBox.alloc().init())
        self.other_ways_box.addSubview_(window.crossing_ledger)
        widgets.pin(window.crossing_ledger, self.other_ways_box)
        self.other_ways_box.setHidden_(True)
        window.crossing_ledger.setHidden_(True)
        from grouped_settings import DisclosureRow
        self.other_ways_row = DisclosureRow(tr("Crossing routes by computer"), self.other_ways_box)
        self.other_ways_button = self.other_ways_row.button
        self.other_ways_button.target.callback = lambda _sender: self.toggle_other_ways()
        self.other_ways_fold = self.other_ways_row.view
        window.ways_explained.setHidden_(False)
        self.ways_help_button = help_button
        window.profile_status_row.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        window.profile_status_row.setAlignment_(AppKit.NSLayoutAttributeLeading)
        window.crossing_extra_button = widgets.Button(
            tr("More crossing settings"), window, "toggleCrossingExtras:", scale="small")
        self.back_button = widgets.Button(tr("Back to Crossing"), window, "toggleCrossingExtras:", scale="small")

    # ----- behaviour -----

    def refresh(self):
        if hasattr(self, 'grouped_panels'):
            from grouped_crossing_pages import refresh
            refresh(self)
            return
        hidden = getattr(self.window, "_shortcut_only", False) or self.window.edge_editor.isHidden()
        self.frame.setHidden_(hidden or not self.arranging)
        self.caption.setHidden_(hidden or not self.arranging)
        self.arrange_button.view.setHidden_(hidden)
        self.other_ways_button.view.setHidden_(hidden)
        self.other_ways_fold.setHidden_(hidden)
        open_ways = not hidden and getattr(self.window, "_other_ways_open", False)
        self.other_ways_box.setHidden_(not open_ways)
        self.window.crossing_ledger.setHidden_(not open_ways)
        self.other_ways_row.set_open(open_ways)
        self.window.edge_canvas.setHidden_(self.arranging)
        self.mapping_stage.setHidden_(hidden or self.arranging)
        self.window.crossing_tool.view.setHidden_(hidden)
        if not open_ways:
            self.window.crossing_ledger.setFrameOrigin_((0, -5000))
        for section in self.sections.values():
            section.refresh()

    def show_extras(self, showing):
        showing = bool(showing)
        if showing and self.showing_advanced_edges:
            self.showing_advanced_edges = False
            self.advanced_edges.setHidden_(True)
        if showing == self.showing_extras:
            return
        scroll = self.window.pages["crossing"]
        clip = scroll.contentView()
        # A recorder left armed on the hidden deck would still take the next key typed anywhere.
        for section in (("crossing-ways", "shortcut") if showing else ("desktop-actions",)):
            self.window._deactivate_capability("crossing", section)
        if showing:
            self._main_scroll = clip.bounds().origin.y
            # The shortcut list is rebuilt on show, as the old row did on opening: a computer
            # paired since the page was built gets its controls.
            self.window.shortcut_customiser.refresh()
        self.showing_extras = showing
        self.main.setHidden_(showing)
        motion.set_hidden_now(self.extras, not showing)
        if showing:
            self.window.local_actions_editor.refresh_status()
        self.window.crossing_extra_button.view.setHidden_(showing)
        self.window.window.contentView().layoutSubtreeIfNeeded()
        clip.scrollToPoint_((0, 0 if showing else self._main_scroll))
        scroll.reflectScrolledClipView_(clip)
        target = self.back_button.view if showing else self.window.crossing_extra_button.view
        self.window.window.makeFirstResponder_(target)

    def show_advanced_edges(self, showing):
        showing = bool(showing)
        if showing and self.showing_extras:
            self.showing_extras = False
            self.extras.setHidden_(True)
            self.window.crossing_extra_button.view.setHidden_(False)
        if showing == self.showing_advanced_edges:
            return
        scroll = self.window.pages["crossing"]
        clip = scroll.contentView()
        for section in (("shortcut",) if showing else ("crossing-ways",)):
            self.window._deactivate_capability("crossing", section)
        if showing:
            self._main_scroll = clip.bounds().origin.y
            self.window._refresh_zone_editor()
        self.showing_advanced_edges = showing
        self.main.setHidden_(showing)
        motion.set_hidden_now(self.advanced_edges, not showing)
        if hasattr(self, 'grouped_panels'):
            self.refresh()
        self.window.window.contentView().layoutSubtreeIfNeeded()
        clip.scrollToPoint_((0, 0 if showing else self._main_scroll))
        scroll.reflectScrolledClipView_(clip)
        back_view = getattr(self, 'advanced_back_button', self.back_button).view
        self.window.window.makeFirstResponder_(back_view if showing else self.window.atlas_canvas)


def _detach(view):
    parent = view.superview()
    if isinstance(parent, AppKit.NSStackView):
        parent.removeArrangedSubview_(view)
    view.removeFromSuperview()
