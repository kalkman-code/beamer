"""Crossing's Grouped presentation; the window retains settings and action owners."""

import weakref

import AppKit
import objc

import settings_ledger
import feature_details
import widgets
import theme
import tokens
from core import crossing_resistance, protocol, crossing_state, drawn, edge_segments, feature_flags, identify_screens, map_viewport, profiles, screen_names, screen_options, screen_sizes, ways
from core.i18n import tr, N_
from grouped_settings import SectionPanel, OptionRow, ChildWell, GroupCaption, DisclosureRow, details, register_disclosures, destination_link
from row_controls import detach


class ResistanceEditor:
    def __init__(self, owner):
        self.owner = owner
        self.atlas = owner.atlas_canvas
        self.atlas.resistance_editor = self
        self.selection = set()
        self.settings = crossing_resistance.normalise(None)
        self.editing = False
        self.same = widgets.Switch(tr("Same for every crossing"), on_change=self._set_same)
        self.view = widgets.stack(spacing=4)
        self.view.setDetachesHiddenViews_(True)
        self.caption = widgets.note(tr("Click a crossing. Shift-click to select more."))
        self.view.addArrangedSubview_(self.caption.view)
        self.controls = widgets.stack(vertical=False, spacing=8)
        distance_box, self.distance = widgets.field()
        self.distance.setAccessibilityLabel_(tr("Push distance to cross"))
        widgets.cap_field_width(distance_box, 72)
        self.controls.addArrangedSubview_(distance_box)
        self.controls.addArrangedSubview_(widgets.note("px").view)
        self.apply = widgets.action_button(tr("Apply"), self._apply, scale="small")
        self.controls.addArrangedSubview_(self.apply.view)
        self.view.addArrangedSubview_(self.controls)
        self.view.setHidden_(True)

    def _set_same(self, value):
        self.owner._profile_event(crossing_state.set_crossing_resistance, bool(value))

    def _apply(self):
        selected = tuple(key for key in self.selection if self.value(key) is not None)
        if not self.editing or not selected:
            return
        try:
            value = int(self.distance.stringValue())
        except ValueError:
            value = -1
        if not 0 <= value <= protocol.MAX_RESISTANCE_PX:
            self.atlas.announce(tr("Enter a valid push distance."))
            return
        self.owner._profile_event(crossing_state.set_crossing_resistance, None, selected, value)

    def value(self, key):
        crossing = self.owner.controller.cfg.crossing
        if not crossing_resistance.editable(key, crossing):
            return None
        return self.settings["distances"].get(key, crossing["resistance_px"])

    def select(self, key, extend):
        if extend and self.value(key) is None:
            return
        screen = getattr(self.atlas, "screen_editor", None)
        if screen is not None:
            screen.select(None, None)
        if extend:
            self.selection.symmetric_difference_update({key})
        else:
            self.selection = {key}
        self.refresh(self.owner.settings_store.current())

    def refresh(self, settings):
        previous = getattr(self, "_drawn_state", None)
        self.settings = crossing_resistance.normalise(settings.get(crossing_resistance.KEY))
        self.same.value = self.settings["same"]
        self.same.set_enabled(not self.owner._editing_other())
        self.editing = not self.same.value and not self.owner._editing_other() and not self.atlas.read_only
        crossing = self.owner.controller.cfg.crossing
        self.selection, caption = crossing_resistance.map_selection(
            self.selection, self.atlas.resistance_segments(), crossing)
        self.view.setHidden_(not self.editing)
        self.controls.setHidden_(not self.selection)
        self.caption.set(caption)
        if self.selection:
            self.distance.setStringValue_(str(min(self.value(key) for key in self.selection)))
        state = (self.settings, self.editing, frozenset(self.selection),
                 crossing_resistance.own_screens_enabled(crossing))
        if state != previous:
            self._drawn_state = state
            self.atlas._draw(False)


class ScreenEditor:
    def __init__(self, owner):
        self.owner = owner
        self.atlas = owner.atlas_canvas
        self.atlas.screen_editor = self
        self.selection = None
        self.view = widgets.stack(spacing=4)
        self.view.setDetachesHiddenViews_(True)
        # Always on the page under the map: a bold row, then the hint or the selected screen's fields.
        self.title = widgets.Label(tr("Resolution"), theme.TYPE["body"], 700)
        self.view.addArrangedSubview_(self.title.view)
        self.hint = widgets.note(tr("Click a screen on the map to see or type its resolution. It is filled in from the detected resolution."))
        self.view.addArrangedSubview_(self.hint.view)
        self.caption = widgets.note("")
        self.view.addArrangedSubview_(self.caption.view)
        self.readback = None
        width_box, self.width = widgets.field()
        height_box, self.height = widgets.field()
        self.width.setAccessibilityLabel_(tr("Width in pixels"))
        self.height.setAccessibilityLabel_(tr("Height in pixels"))
        resolution = widgets.stack(vertical=False, spacing=8)
        resolution.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        for field in (width_box, height_box):
            widgets.cap_field_width(field, 72)
        widgets.add(resolution, width_box)
        widgets.add(resolution, widgets.note("×").view)
        widgets.add(resolution, height_box)
        widgets.add(resolution, widgets.note("px").view)
        self.apply = widgets.action_button(tr("Apply"), self._apply_resolution, scale="small")
        self.auto = widgets.action_button(tr("Auto"), lambda: self._save_resolution(None), scale="small")
        self.rename_button = widgets.action_button(tr("Rename"), self._open_rename, scale="small")
        widgets.add(resolution, self.apply.view)
        widgets.add(resolution, self.auto.view)
        widgets.add(resolution, self.rename_button.view)
        # Everything hugs the left; the spare width goes to an empty trailing view, not between the fields.
        for part in resolution.arrangedSubviews():
            widgets.hug(part)
        spacer = AppKit.NSView.alloc().init()
        spacer.setContentHuggingPriority_forOrientation_(1, AppKit.NSLayoutConstraintOrientationHorizontal)
        resolution.addArrangedSubview_(spacer)
        self.resolution_row = resolution
        self.view.addArrangedSubview_(resolution)
        rename_box, self.rename_field = widgets.field(mono=False)
        self.rename_field.setAccessibilityLabel_(tr("Screen name"))
        self._rename_submit_target = widgets.callback_target(lambda _s=None: self._save_rename())
        self.rename_field.setTarget_(self._rename_submit_target)
        self.rename_field.setAction_("fire:")
        widgets.cap_field_width(rename_box, 190)
        self.rename_save = widgets.action_button(tr("Save"), self._save_rename, scale="small")
        self.rename_cancel = widgets.action_button(tr("Cancel"), self._cancel_rename, scale="small")
        rename_row = widgets.stack(vertical=False, spacing=8)
        rename_row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        widgets.add(rename_row, rename_box)
        widgets.add(rename_row, self.rename_save.view)
        widgets.add(rename_row, self.rename_cancel.view)
        for part in rename_row.arrangedSubviews():
            widgets.hug(part)
        rename_spacer = AppKit.NSView.alloc().init()
        rename_spacer.setContentHuggingPriority_forOrientation_(1, AppKit.NSLayoutConstraintOrientationHorizontal)
        rename_row.addArrangedSubview_(rename_spacer)
        self.rename_row = rename_row
        self.rename_row.setHidden_(True)
        self.view.addArrangedSubview_(rename_row)
        self.rename_hint = widgets.note("")
        self.rename_hint.view.setHidden_(True)
        self.view.addArrangedSubview_(self.rename_hint.view)
        self.renaming = False
        self.feedback = widgets.note("")
        self.view.addArrangedSubview_(self.feedback.view)
        self.landing = widgets.MenuChoice([(key, tr(label)) for key, label in screen_options.LANDING_CHOICES],
                                          on_change=self._save_landing, label=tr("Pointer landing"), width=180)
        self.landing_row, _ = widgets.field_row(tr("Pointer landing"), self.landing.view)
        self.view.addArrangedSubview_(self.landing_row)
        self.view.setHidden_(True)
        self.resolution_row.setHidden_(True)

    def select(self, machine, display):
        if (machine, display) != self.selection:
            self.renaming = False
        self.selection = (machine, display) if machine is not None else None
        self.readback = None
        self.refresh(self.owner.settings_store.current())

    def begin_rename(self, machine, display):
        self.selection = (machine, display)
        self.readback = None
        self.renaming = True
        settings = self.owner.settings_store.current()
        tile = self.atlas.tiles.get(machine, {})
        self.rename_display_id = screen_names.hardware_id(tile, display)
        self.rename_profile_id = profiles.active_id(settings)
        number = identify_screens.display_numbers(tile).get(display, 1)
        default_name = tr("Screen {number}").format(number=number)
        current = profiles.screen_name(settings, machine, display, tile=tile)
        self.rename_field.setPlaceholderString_(default_name)
        self.rename_field.setStringValue_(current)
        self.rename_hint.set(tr("Leave blank to use {name}.").format(name=default_name))
        self.refresh(settings)
        window = self.rename_field.window()
        if window is not None:
            window.makeFirstResponder_(self.rename_field)

    def _open_rename(self):
        if self.selection is not None:
            self.begin_rename(*self.selection)

    def _cancel_rename(self):
        self.renaming = False
        self.rename_row.setHidden_(True)
        self.rename_hint.view.setHidden_(True)
        self.feedback.set("")

    def _save_rename(self):
        if not self.renaming or self.selection is None:
            return
        machine, display = self.selection
        text = str(self.rename_field.stringValue() or "")
        if screen_names.normalise_name(text) is None:
            self.feedback.set(tr("Screen names can be up to {count} characters.").format(
                count=screen_names.MAX_NAME_LENGTH))
            return
        outcome = self.owner._profile_event(crossing_state.set_screen_name, machine, display, text,
                                            stable_id=self.rename_display_id, expected_profile_id=self.rename_profile_id)
        if outcome is not None and outcome.get("reason") == "profile_changed":
            self._cancel_rename()
            return
        if outcome is not None and outcome["accepted"]:
            self.renaming = False
            self.rename_row.setHidden_(True)
            self.rename_hint.view.setHidden_(True)
            self.feedback.set("")
            self.owner._show_arrangement()
            self.refresh(outcome["settings"])
        else:
            self.feedback.set(tr("Could not save that screen name."))

    def _selected_detected(self):
        if self.selection is None:
            return None
        machine, display = self.selection
        tile = self.atlas.tiles.get(machine, {})
        return screen_sizes.detected(tile, display)

    def _apply_resolution(self):
        if self.selection is None:
            return
        try:
            pixels = (int(str(self.width.stringValue()).strip()), int(str(self.height.stringValue()).strip()))
        except ValueError:
            pixels = ()
        detected = self._selected_detected()
        problem = screen_sizes.validate_custom_pixels(pixels, detected)
        if problem:
            self.feedback.set(screen_sizes.feedback_message(problem, detected))
            return
        self._save_resolution(pixels)

    def _save_resolution(self, pixels):
        if self.selection is None:
            return
        detected = self._selected_detected()
        outcome = self.owner._profile_event(crossing_state.set_screen_resolution, *self.selection, pixels)
        if outcome is not None and outcome["accepted"]:
            self.feedback.set("")
            self.refresh(outcome["settings"])
        else:
            reason = outcome.get("reason", "size_arrangement") if isinstance(outcome, dict) else "size_arrangement"
            self.feedback.set(screen_sizes.feedback_message(reason, detected))

    def _save_landing(self, value):
        if self.selection is not None:
            self.owner._profile_event(crossing_state.set_screen_landing, self.selection[1], value or "")

    def refresh(self, settings):
        if self.renaming and profiles.active_id(settings) != self.rename_profile_id:
            self._cancel_rename()
        machine, display = self.selection or (None, None)
        tile = self.atlas.tiles.get(machine, {})
        editable = not self.atlas.read_only and not self.owner._editing_other()
        visible = (bool(tile) and (display in tile.get("displays", {}) or not tile.get("displays"))
                   and editable)
        self.view.setHidden_(not editable or not self.atlas.tiles)
        self.hint.view.setHidden_(visible)
        for part in (self.caption.view, self.resolution_row, self.feedback.view):
            part.setHidden_(not visible)
        if not visible:
            self.renaming = False
            self.rename_row.setHidden_(True)
            self.rename_hint.view.setHidden_(True)
            self.landing_row.setHidden_(True)
            return
        manual = screen_sizes.saved_resolution(tile, display)
        detected = screen_sizes.detected(tile, display)
        status = tr("Custom") if manual else tr("Detected") if detected else tr("Resolution unavailable")
        screen_label = profiles.screen_label(settings, machine, display, tile=tile)
        self.caption.set(tr("{computer} · {screen} · {status}").format(
            computer=self.atlas.labels.get(machine, ""),
            screen=screen_label, status=status))
        self.auto.set_enabled(detected is not None)
        self.rename_row.setHidden_(not self.renaming)
        self.rename_hint.view.setHidden_(not self.renaming)
        readback = (machine, display, manual or detected)
        if readback != self.readback:
            self.readback = readback
            width, height = manual or detected or ("", "")
            self.width.setStringValue_(str(width))
            self.height.setStringValue_(str(height))
            self.feedback.set("")
        self.landing_row.setHidden_(machine != self.atlas.own_id or display is None)
        choices = settings.get(screen_options.LANDING)
        self.landing.value = choices.get(display, "") if isinstance(choices, dict) else ""


class SegmentControlsBar:
    """Compact keyboard-accessible editor for granular edge segments under the Crossing map."""

    def __init__(self, owner):
        self.owner = owner
        self.atlas = owner.atlas_canvas
        self.selected_edge = None  # (display, side)
        self.selected_index = 0
        self._edge_keys = []
        self._seg_count = 1
        self.view = widgets.stack(spacing=6)
        self.view.setDetachesHiddenViews_(True)
        self.title = widgets.Label(tr("Edge segments"), theme.TYPE["body"], 700)
        self.view.addArrangedSubview_(self.title.view)
        self.hint = widgets.note(tr("Click a segment to edit, or drag handles."))
        self.view.addArrangedSubview_(self.hint.view)

        row1 = widgets.stack(vertical=False, spacing=8)
        row1.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.edge_choice = widgets.MenuChoice([], on_change=self._edge_picked, label=tr("Edge"), width=150)
        self.segment_choice = widgets.MenuChoice([], on_change=self._segment_picked, label=tr("Segment"), width=240)
        row1.addArrangedSubview_(self.edge_choice.view)
        row1.addArrangedSubview_(self.segment_choice.view)
        spacer1 = AppKit.NSView.alloc().init()
        spacer1.setContentHuggingPriority_forOrientation_(1, AppKit.NSLayoutConstraintOrientationHorizontal)
        row1.addArrangedSubview_(spacer1)
        self.view.addArrangedSubview_(row1)

        row2 = widgets.stack(vertical=False, spacing=6)
        row2.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.edit_button = widgets.action_button(tr("Edit…"), self._edit_clicked, scale="small", single_line=True)
        self.split_button = widgets.action_button(tr("Split"), self._split_clicked, scale="small", single_line=True)
        self.merge_button = widgets.action_button(tr("Merge"), self._merge_clicked, scale="small", single_line=True)
        self.reset_button = widgets.action_button(tr("Reset"), self._reset_clicked, scale="small", single_line=True)
        for btn in (self.edit_button, self.split_button, self.merge_button, self.reset_button):
            widgets.hug(btn.view)
            row2.addArrangedSubview_(btn.view)
        self.divider_label = widgets.note("")
        widgets.hug(self.divider_label.view)
        row2.addArrangedSubview_(self.divider_label.view)
        self.nudge_minus = widgets.action_button(tr("−5%"), lambda: self._nudge(-edge_segments.SNAP_STEP), scale="small", single_line=True)
        self.nudge_plus = widgets.action_button(tr("+5%"), lambda: self._nudge(edge_segments.SNAP_STEP), scale="small", single_line=True)
        self.nudge_minus.view.setAccessibilityLabel_(tr("Move divider back 5%"))
        self.nudge_plus.view.setAccessibilityLabel_(tr("Move divider forward 5%"))
        for btn in (self.nudge_minus, self.nudge_plus):
            widgets.hug(btn.view)
            row2.addArrangedSubview_(btn.view)
        spacer2 = AppKit.NSView.alloc().init()
        spacer2.setContentHuggingPriority_forOrientation_(1, AppKit.NSLayoutConstraintOrientationHorizontal)
        row2.addArrangedSubview_(spacer2)
        self.view.addArrangedSubview_(row2)
        self.view.setHidden_(True)

    def sync_from_focus(self, focus):
        if focus is None:
            return
        _kind, display, side, idx = focus
        self.selected_edge = (str(display), side)
        self.selected_index = int(idx)
        self.refresh(self.owner.settings_store.current())

    def _edge_picked(self, value):
        if not value or ":" not in value:
            return
        display, side = value.split(":", 1)
        self.selected_edge = (display, side)
        self.selected_index = 0
        self.atlas.set_segment_focus(("segment", display, side, 0), notify=False)
        self.refresh(self.owner.settings_store.current())

    def _segment_picked(self, value):
        if self.selected_edge is None:
            return
        try:
            idx = int(value)
        except (TypeError, ValueError):
            return
        self.selected_index = idx
        display, side = self.selected_edge
        self.atlas.set_segment_focus(("segment", display, side, idx), notify=False)
        self.refresh(self.owner.settings_store.current())

    def _edit_clicked(self):
        if self.selected_edge is None:
            return
        display, side = self.selected_edge
        self.atlas._activate_segment_key((display, side, self.selected_index))

    def _split_clicked(self):
        if self.selected_edge is None:
            return
        display, side = self.selected_edge
        self.owner._split_edge_segment(display, side, None, self.selected_index)

    def _merge_clicked(self):
        if self.selected_edge is None or self._seg_count <= 1:
            return
        display, side = self.selected_edge
        b_idx = min(self.selected_index, self._seg_count - 2)
        self.owner._merge_edge_boundary(display, side, b_idx)

    def _reset_clicked(self):
        if self.selected_edge is None:
            return
        display, side = self.selected_edge
        self.owner._reset_edge_segments(display, side)

    def _nudge(self, delta):
        if self.selected_edge is None or self._seg_count <= 1:
            return
        display, side = self.selected_edge
        b_idx = min(self.selected_index, self._seg_count - 2)
        self.atlas._nudge_handle((display, side, b_idx), delta)

    def refresh(self, settings):
        adv_on = profiles.advanced_edges_on(settings)
        editable = not self.atlas.read_only and not self.owner._editing_other()
        own_id = self.atlas.own_id or self.owner.own_id()
        own_tile = self.atlas.tiles.get(own_id, {}) if own_id else {}
        visible = bool(adv_on and editable and own_tile)
        self.view.setHidden_(not visible)
        if not visible:
            return
        displays = list(own_tile.get("displays") or {"0": {}})
        multi = len(displays) > 1
        side_titles = {"left": tr("Left"), "right": tr("Right"),
                       "top": tr("Top"), "bottom": tr("Bottom")}
        edge_options = []
        default_edge = None
        for disp in displays:
            disp_str = str(disp)
            slabel = profiles.screen_label(settings, own_id, disp_str, tile=own_tile)
            has_custom = bool(profiles.screen_name(settings, own_id, disp_str, tile=own_tile))
            for side in ("right", "left", "top", "bottom"):
                key = f"{disp_str}:{side}"
                text = (tr("{screen} · {edge}").format(screen=slabel, edge=side_titles[side])
                        if (multi or has_custom) else side_titles[side])
                edge_options.append((key, text))
                if default_edge is None:
                    segs_probe = self.atlas._segments_for_edge(disp_str, side)
                    if len(segs_probe) > 1:
                        default_edge = (disp_str, side)
        if self.selected_edge is None or f"{self.selected_edge[0]}:{self.selected_edge[1]}" not in [k for k, _ in edge_options]:
            self.selected_edge = default_edge or (str(displays[0]), "right")
            self.selected_index = 0
        display, side = self.selected_edge
        segs = self.atlas._segments_for_edge(display, side)
        self._seg_count = len(segs)
        if self.selected_index >= len(segs):
            self.selected_index = max(0, len(segs) - 1)
        seg_options = []
        for seg in segs:
            idx = seg["index"]
            desc = edge_segments.describe_segment(seg, peer_labels=self.atlas.labels, short=True)
            span_txt = edge_segments.format_span_percent(seg["span"])
            seg_options.append((str(idx), tr("{index}: {span} · {state}").format(
                index=idx + 1, span=span_txt, state=desc)))
        self.edge_choice.set_choices(edge_options)
        self.edge_choice.value = f"{display}:{side}"
        self.segment_choice.set_choices(seg_options)
        self.segment_choice.value = str(self.selected_index)
        seg = segs[self.selected_index] if segs else {"span": [0.0, 1.0], "automatic": True}
        can_split = ((seg["span"][1] - seg["span"][0]) >= 2 * edge_segments.MIN_SEGMENT_SPAN - 1e-6
                     and len(segs) < edge_segments.MAX_SEGMENTS)
        self.split_button.set_enabled(can_split)
        self.merge_button.set_enabled(len(segs) > 1)
        self.reset_button.set_enabled(len(segs) > 1 or not seg.get("automatic", True))
        show_divider = len(segs) > 1
        self.divider_label.view.setHidden_(not show_divider)
        self.nudge_minus.view.setHidden_(not show_divider)
        self.nudge_plus.view.setHidden_(not show_divider)
        if show_divider:
            b_idx = min(self.selected_index, len(segs) - 2)
            pct = int(round(segs[b_idx]["span"][1] * 100))
            if len(segs) == 2:
                self.divider_label.set(tr("Divider {percent}%").format(percent=pct))
            else:
                self.divider_label.set(tr("Divider {index}: {percent}%").format(index=b_idx + 1, percent=pct))


class _Section(SectionPanel):

    def __init__(self, title, scope=''):
        super().__init__(title, scope)
        self.heading_row = self.heading
        self.heading = self.title

    def set_scope(self, scope):
        self.scope.set(tr('Shared desk') if scope == 'desk' else tr('This Mac'))


class _ClosingDisclosure(DisclosureRow):
    def __init__(self, title, content, on_close, on_open=None):
        self.on_close = on_close
        self.on_open = on_open
        super().__init__(title, content)

    def set_open(self, opened, done=None):
        if opened and self.on_open is not None:
            self.on_open()
        if not opened and hasattr(self, 'well') and self.is_open:
            self.on_close()
        super().set_open(opened, done)


def _stack(*views):
    result = widgets.stack(spacing=8)
    result.setDetachesHiddenViews_(True)
    for view in views:
        detach(view)
        widgets.embed_card(view)
        widgets.add(result, view)
    return result


def _switch(switch, *, child=False, description=''):
    switch.words.view.setHidden_(True)
    return OptionRow(switch.words.text, switch.view, description, child=child)


def _empty(stack):
    for view in list(stack.arrangedSubviews()):
        detach(view)


def selected_design_way(owner):
    feature = getattr(owner, '_edge_selected_feature', None)
    if feature:
        return 'notch' if feature[0] == 'notch' else 'corner:' + feature[1]
    part = owner.edge_canvas.selected_part
    if part:
        index = max(0, min(2, int(part['span'][0] * 3)))
        way = 'part:' + part['side'] + ':' + ('start', 'middle', 'end')[index]
        if any(value[1] == way for value in owner._design_target_choices()[1].values()):
            return way
        return 'edge:' + part['side']
    return None


def _display_size_row(owner):
    owner.display_size_select = widgets.choice_state()
    owner.display_size_select.setTranslatesAutoresizingMaskIntoConstraints_(False)
    owner.display_size_select.setAccessibilityLabel_(tr('Computer display size'))
    owner.display_size_select.setTarget_(owner)
    owner.display_size_select.setAction_('displaySizeChoice:')
    widgets.themed_popup(owner.display_size_select)
    row = OptionRow(tr("Screen size on the map"), owner.display_size_select,
        tr("Choose a screen to resize on the map. Its actual resolution stays the same."))
    owner.display_size_note = widgets.note()
    row.add(owner.display_size_note.view)
    owner.display_smaller = widgets.action_button(tr('Smaller'), lambda: owner._resize_display(-1), scale='small')
    owner.display_larger = widgets.action_button(tr('Larger'), lambda: owner._resize_display(1), scale='small')
    actions = widgets.stack(False, spacing=8)
    for button in (owner.display_smaller, owner.display_larger):
        actions.addArrangedSubview_(button.view)
    row.add(actions)
    return row


def apply(owner, page_key, page):
    if page_key != 'crossing':
        return
    crossing = owner.crossing_page
    crossing.grouped_panels = {}
    crossing.grouped_disclosures = []
    crossing._grouped_modules = []
    crossing.main.setSpacing_(tokens.GROUPED['section_gap'])
    crossing.extras.setSpacing_(tokens.GROUPED['section_gap'])
    crossing.advanced_edges.setSpacing_(tokens.GROUPED['section_gap'])
    _empty(crossing.main)
    _empty(crossing.extras)
    _empty(crossing.advanced_edges)
    crossing.sections = {}

    def section(key, title, scope='', *, extra=False, advanced=False):
        panel = _Section(tr(title), tr(scope))
        host = crossing.advanced_edges if advanced else crossing.extras if extra else crossing.main
        widgets.add(host, panel.view)
        crossing.sections[key] = panel
        if not extra and not advanced:
            crossing.grouped_panels[key] = panel
        return panel

    def banner_row(text, actions, *, tone='signal'):
        row = widgets.stack(vertical=False, spacing=8)
        row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        lbl = widgets.Label(text, theme.TYPE['note'], 600,
                            ink='amber' if tone == 'amber' else 'signal', wrap=True)
        row.addArrangedSubview_(lbl.view)
        for btn_text, cb in actions:
            btn = widgets.action_button(btn_text, lambda _s=None, f=cb: f(), scale='small', single_line=True)
            widgets.hug(btn.view)
            row.addArrangedSubview_(btn.view)
        return row

    def content(panel, view):
        widgets.embed_card(view)
        return panel.add(OptionRow(content=view))

    def disclosure(panel, title, view, *, nested=False, on_close=None, on_open=None):
        row = panel.add(_ClosingDisclosure(tr(title), view, on_close, on_open=on_open) if on_close
                        else details(tr(title), view, nested=nested))
        if isinstance(row, DisclosureRow):
            crossing.grouped_disclosures.append(row)
        return row

    def legacy_module(panel, module):
        # Runtime still hides module.view, so its replacement remains one retained root.
        old = module.view
        children = list(module.body.arrangedSubviews())
        if module is owner.own_screens_module:
            children = children[1:]
        if hasattr(owner, 'crossing_mode_field'):
            children = [view for view in children if view is not owner.crossing_mode_field]
        root = widgets.stack(spacing=0)
        rows = []
        for view in children:
            if isinstance(view, feature_details._DisclosureStack):
                row = _ClosingDisclosure(view.feature_button.view.accessibilityLabel() or tr('Details'),
                    _stack(*list(view.feature_body.arrangedSubviews())), owner.local_actions_editor.cancel_recorders)
                crossing.grouped_disclosures.append(row)
            else:
                row = OptionRow(content=view)
                if isinstance(row.content_only, AppKit.NSTextField):
                    # A note that empties or fills shows or hides its row, as a section's notes do.
                    objc.setAssociatedObject(row.content_only, widgets.CONTENT_REFRESH_KEY,
                                             weakref.WeakMethod(row.refresh_visibility))
            widgets.add(root, row.view)
            rows.append(row)
            yield
        module.view = root
        module.body = root
        crossing._grouped_modules.append((old, rows))
        panel.add(module)
        return root

    map_panel = section('map', tr('Map'))
    # Keep the live editor root: shortcut-only mode hides the complete Map section.
    editor = owner.edge_editor
    _empty(editor)
    detach(map_panel.view)
    widgets.add(editor, map_panel.view)
    widgets.add(crossing.main, editor)
    crossing.main.removeArrangedSubview_(editor)
    crossing.main.insertArrangedSubview_atIndex_(editor, 0)
    detach(crossing.arrange_button.view)
    crossing.arrange_button.view.setHidden_(True)
    for button in (owner.identify_screens_button, owner.fit_map_button, owner.match_real_sizes_button):
        view = button.view
        detach(view)
        widgets.hug(view)
        map_panel.heading_row.addArrangedSubview_(view)
    crossing.match_sizes_note = widgets.note(reading=False)
    crossing.match_sizes_row = map_panel.add(OptionRow(content=crossing.match_sizes_note.view))
    crossing.show_match_note('')

    # Quiet banners for Advanced active, upgrade notice, and Shared desk custom zones.
    crossing.advanced_active_banner_view = banner_row(
        tr('Advanced edge tools are active'),
        (
            (tr('Manage in Advanced edges…'), lambda: crossing.show_advanced_edges(True)),
            (tr('Return to Easy mode'), lambda: owner._toggle_advanced_edges(False)),
        ),
        tone='signal',
    )
    crossing.advanced_active_banner_row = content(map_panel, crossing.advanced_active_banner_view)
    crossing.advanced_active_banner_view.setHidden_(True)

    crossing.upgrade_notice_banner_view = banner_row(
        tr('Your saved painted zones and advanced edge settings are kept in Advanced edges.'),
        (
            (tr('Open Advanced edges…'), lambda: crossing.show_advanced_edges(True)),
            (tr('Dismiss'), owner._dismiss_advanced_upgrade_notice),
        ),
        tone='amber',
    )
    crossing.upgrade_notice_banner_row = content(map_panel, crossing.upgrade_notice_banner_view)
    crossing.upgrade_notice_banner_view.setHidden_(True)

    crossing.shared_custom_banner_view = banner_row(
        tr('Shared desk has custom painted zones'),
        ((tr('Edit in Advanced edges…'), lambda: crossing.show_advanced_edges(True)),),
        tone='amber',
    )
    crossing.shared_custom_banner_row = content(map_panel, crossing.shared_custom_banner_view)
    crossing.shared_custom_banner_view.setHidden_(True)

    # Easy mode: cleaned-up Arrange map is always visible by default; hide inner map_tools strip.
    crossing.map_tools.setHidden_(True)
    crossing.map_height.setConstant_(float(map_viewport.MIN_HEIGHT))
    owner.atlas_canvas.set_arranging(True)
    owner.atlas_canvas.set_easy_mode(True)
    content(map_panel, crossing.frame)
    yield

    # One plain line + 3-swatch Easy legend under the map.
    owner.atlas_canvas_hint.set(
        tr(ways.MAP_HELP))
    owner.atlas_canvas_hint.view.setToolTip_(tr(ways.MAP_MORE_TIPS))
    # The hint takes the full reading width with the legend below it, as on Windows: beside the
    # legend it was squeezed and left "does." alone on a second line at 1000 pt.
    footer = widgets.stack(vertical=True, spacing=6)
    footer.setAlignment_(AppKit.NSLayoutAttributeLeading)
    detach(crossing.caption)
    footer.addArrangedSubview_(crossing.caption)
    easy_legend = widgets.stack(vertical=False, spacing=14)
    crossing.action_legend_item = None
    for key, text, ink in (
        ('cross', tr('Crosses to the other computer'), 'signal'),
        ('action', tr('Runs an action'), 'amber'),
        ('blocked', tr('Blocked'), 'ink_3'),
    ):
        if ink == 'amber' and not feature_flags.BEAM_ENABLED:
            continue
        item = widgets.stack(vertical=False, spacing=4)
        item.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        swatch = widgets.size(widgets.box(fill=ink, radius=1), width=12, height=2)
        swatch.setAccessibilityElement_(False)
        widgets.hug(swatch)
        item.addArrangedSubview_(swatch)
        item.addArrangedSubview_(widgets.note(text).view)
        if key == 'action':
            crossing.action_legend_item = item
            item.setHidden_(not feature_flags.edge_actions_enabled())
        easy_legend.addArrangedSubview_(item)
    widgets.hug(easy_legend)
    crossing.easy_legend = easy_legend
    footer.addArrangedSubview_(easy_legend)
    footer.setCustomSpacing_afterView_(16, easy_legend)
    crossing.overlap_fix = banner_row(
        tr('Screens overlap on the map.'),
        ((tr('Snap apart'), lambda: owner._profile_event(crossing_state.repair_overlap)),),
        tone='amber',
    )
    crossing.overlap_fix.setHidden_(True)
    footer.addArrangedSubview_(crossing.overlap_fix)
    crossing.segment_bar = SegmentControlsBar(owner)
    footer.addArrangedSubview_(crossing.segment_bar.view)
    footer.setCustomSpacing_afterView_(14, crossing.segment_bar.view)
    yield
    crossing.resistance_editor = ResistanceEditor(owner)
    footer.addArrangedSubview_(crossing.resistance_editor.view)
    crossing.screen_editor = ScreenEditor(owner)
    footer.addArrangedSubview_(crossing.screen_editor.view)
    crossing.easy_footer = footer
    content(map_panel, footer)
    content(map_panel, owner.solo_pair_button.view)

    crossing.advanced_edges_switch = widgets.Switch(
        tr('Advanced edges'),
        on_change=owner._toggle_advanced_edges,
    )
    crossing.advanced_edges_row = map_panel.add(_switch(crossing.advanced_edges_switch, description=tr(
        'Split screen edges into custom segments.')))
    map_panel.add(_switch(crossing.resistance_editor.same))
    crossing.crossing_sharing = map_panel.add(_switch(owner.ways_switch))
    yield

    # Secondary deck: VM screen + Display size + Crossing routes by computer (Paint UI removed).
    crossing.advanced_back_button = widgets.action_button(
        tr('Back to Crossing'), lambda _s=None: crossing.show_advanced_edges(False), scale='small')
    widgets.add(crossing.advanced_edges, crossing.advanced_back_button.view, full_width=False)

    adv_mode = section('advanced-mode', tr('Custom edges'), tr('This Mac'), advanced=True)
    crossing.reset_custom_zones_button = widgets.action_button(
        tr('Reset all…'), lambda _s=None: owner._reset_custom_zones(),
        style='destructive', scale='small', single_line=True)
    widgets.hug(crossing.reset_custom_zones_button.view)
    crossing.reset_custom_zones_row = adv_mode.add(OptionRow(
        tr('Edge segments'), crossing.reset_custom_zones_button.view,
        description=tr('Clears custom segments; automatic edges stay.')))
    yield

    if feature_flags.LEGACY_ZONE_EDITOR_ENABLED:
        adv_zones = section('advanced-zones', tr('Painted zones'), '', advanced=True)
        detach(owner.edge_canvas)
        detach(owner.crossing_toolbar)
        _empty(crossing.map_body)
        widgets.add(crossing.map_body, owner.edge_canvas)
        widgets.add(crossing.map_body, owner.crossing_toolbar)
        content(adv_zones, crossing.mapping_stage)
        yield
        crossing.zone_action_row = action = adv_zones.add(OptionRow(tr('Action for new zones'), content=owner.zone_job_choice.view))
        action.add(owner.edge_tool_note.view)
        action.add(owner.zone_desktop_choice.view)
        action.add(owner.zone_notch_display.view)
        actions = widgets.stack(False, spacing=8)
        for view in (owner.edge_new_button.view, owner.edge_remove_button.view):
            detach(view)
            actions.addArrangedSubview_(view)
        action.add(actions)
        yield
        content(adv_zones, owner.edge_key)
        content(adv_zones, destination_link(owner, N_('Change animation in Design'), 'design', 'preview',
            peer=lambda: owner.viewed_machine if owner._editing_other() else owner.chosen_peer,
            display=lambda: owner.edge_canvas.display, way=lambda: selected_design_way(owner)).view)

    vm_panel = section('vm-display', tr('Cross into a virtual machine'), tr('This Mac'), advanced=True)
    vm = owner.display_peer_editor
    vm_children = list(vm.module.body.arrangedSubviews())
    crossing.grouped_vm = disclosure(vm_panel, tr('Cross into a virtual machine'), widgets.stack())
    vm_well = crossing.grouped_vm.well
    _empty(vm_well.body)
    vm_well.rows.clear()
    for title, choice in (('Host screen', vm.host), ('Virtual machine', vm.peer), ('Guest screen', vm.guest)):
        vm_well.add(OptionRow(tr(title), choice.view, child=True))
        yield
    for buttons in ((vm.assign, vm.clear), (vm.confirm, vm.stop)):
        actions = widgets.stack(False, spacing=8)
        for button in buttons:
            detach(button.view)
            actions.addArrangedSubview_(button.view)
        vm_well.add(OptionRow(content=actions, child=True))
    for label in (vm.summary, vm.status):
        vm_well.add(OptionRow(content=label.view, child=True))
    vm_well.add(_switch(vm.confirmation, child=True))
    for view in vm_children:
        if isinstance(view, feature_details._DisclosureStack):
            vm_well.add(OptionRow(content=view, child=True))
    yield

    display_size_panel = section('display-size', tr('Screen size on the map'), tr('This Mac'), advanced=True)
    owner.map_display_size_row = display_size_panel.add(_display_size_row(owner))

    ways_section = section('ways', tr("This Mac's edges"), tr('This Mac'), advanced=True)
    # Refresh updates this same heading when the map selects a different computer.
    detach(ways_section.title.view)
    owner.ledger_heading.set(size=tokens.TYPE['section'], weight=600)
    detach(owner.ledger_heading.view)
    ways_section.heading_row.insertArrangedSubview_atIndex_(owner.ledger_heading.view, 0)
    ways_section.title = owner.ledger_heading
    ways_section.heading = owner.ledger_heading
    for view in (owner.edit_header, owner.remote_changes_note.view, owner.remote_permissions_note.view,
                 owner.profile_status_row):
        content(ways_section, view)
    def open_ledger():
        owner._other_ways_open = True
        owner.crossing_ledger.setHidden_(False)
        owner.crossing_ledger.reflow()

    def close_ledger():
        owner._other_ways_open = False
        for row in owner.crossing_ledger.rows.values():
            row.jump.cancel()
        owner.crossing_ledger.setHidden_(True)

    crossing.grouped_other = disclosure(ways_section, tr('Crossing routes by computer'), owner.crossing_ledger,
                                       on_close=close_ledger, on_open=open_ledger)
    crossing.grouped_other.button.target.callback = lambda _sender: crossing.toggle_other_ways()
    crossing.other_ways_button = crossing.grouped_other.button
    crossing.other_ways_box = crossing.grouped_other.well.view
    crossing.other_ways_fold = crossing.grouped_other.view
    owner.crossing_modules['crossing'] = map_panel.view
    owner.crossing_modules['crossing-ways'] = crossing.grouped_other.view
    help_body = _stack(*list(owner.ways_explained.feature_body.arrangedSubviews()))
    crossing.grouped_help = disclosure(ways_section, tr('How to edit edges'), help_body)
    ways_section.add(GroupCaption(tr("Between this Mac's screens")))
    own_root = yield from legacy_module(ways_section, owner.own_screens_module)
    owner.crossing_modules['local-displays'] = own_root

    yield

    mode = section('mode', tr('How you cross'))
    crossing.mode_row = mode.add(OptionRow(tr('Switch between computers using'), description=tr('Local wrap and desktop actions can still use screen edges.') if feature_flags.BEAM_ENABLED else '', content=owner.crossing_mode_choice.view))
    crossing.shortcut_map_hidden_view = banner_row(
        tr('The screen map is hidden because Shortcut only is on.'),
        ((tr('Use edges and shortcut'), lambda: owner._set_crossing_mode('edges')),),
        tone='signal',
    )
    crossing.shortcut_map_hidden_row = content(mode, crossing.shortcut_map_hidden_view)
    crossing.shortcut_map_hidden_view.setHidden_(True)
    crossing.shortcut_map_hidden_row.refresh_visibility()
    content(mode, owner.shortcut_mode_note.view)

    back = section('back', tr('Getting back'))
    resistance = mode.add(OptionRow(tr('Push distance to cross'), owner.resistance_numeral.view,
        description=tr('Push farther at a screen edge before control switches.'),
        content=owner.push_strip))
    crossing.resistance_sharing_row = mode.add(_switch(owner.crossing_same_switch))
    crossing.resistance_sharing_row.add(owner.crossing_same_marker.view)
    owner.crossing_modules['edge-resistance'] = resistance.view
    owner.resistance_module.view = resistance.view
    mode.add(OptionRow(
        tr('Pointer landing'), owner.cursor_centering_select.view,
        tr('Choose whether the pointer lands at the screen edge or centres on the destination display.')))
    crossing.centre_pointer_on_leave_row = mode.add(_switch(
        owner.centre_pointer_on_leave_switch,
        description=tr(
            "Park this computer's pointer in the middle of the screen it left from when control moves away. "
            "Applies only to this computer."
        ),
    ))
    yield
    shake = back.add(_switch(owner.shake_switch, description=tr(
        'Shake the mouse or trackpad left and right a few times while you drive another computer, and input comes straight back to the computer you are using.')))
    owner.crossing_modules['return-home'] = shake.view
    crossing.shake_well = shake.add_well(ChildWell())
    sensitivity = crossing.shake_well.add(OptionRow(
        tr('Shake sensitivity'), owner.shake_sensitivity.view, child=True))
    sensitivity.add(destination_link(owner, N_('Change shake animation in Design'),
        'design', 'styles', moment='shake').view)
    content(back, owner.home_shortcut_row)
    back.add(OptionRow(description=tr('Push back the way you came: where an edge leads back to This Mac')))
    back.add(_switch(owner.home_pill_switch, description=tr(
        'Click Home to send input back to the computer it came from.')))
    back.add(_switch(owner.escape_home_switch, description=tr(
        'Tap Esc three times quickly while controlling another computer to bring input straight back to this Mac.')))
    content(back, owner.home_warning_box)
    widgets.cap_field_width(owner.home_chord.view, 280)
    home_shortcut = back.add(OptionRow(tr('Emergency return shortcut'), content=owner.home_chord.view))
    owner.home_shortcut_module.view = home_shortcut.view
    owner.crossing_modules['home-shortcut'] = home_shortcut.view
    yield
    home_shortcut.add(widgets.note(tr('This shortcut always brings keyboard and pointer input back to this computer. Choose a keyboard chord without media keys.')).view)
    back.add(_switch(owner.mouse_back_home_switch))
    back.add(_switch(owner.mouse_forward_cycle_switch))
    owner.crossing_modules['mouse-shortcuts'] = back.view
    disclosure(back, tr('When the mouse buttons are reserved'), _stack(widgets.note(tr(
        'Enabled buttons are reserved while this mouse is away. They work normally at home or when sending keyboard only. Forward follows map order, then returns home.')).view))

    yield
    shortcut = section('shortcut', tr('Switching shortcuts'))
    owner.crossing_modules['shortcut'] = shortcut.view
    shortcut.add(_switch(owner.shortcut_same_switch))
    content(shortcut, owner.shortcut_same_marker.view)
    enabled = shortcut.add(OptionRow(content=owner.method_boxes['shortcut'].view))
    crossing.shortcut_well = enabled.add_well(ChildWell())
    owner.shortcut_module.view = crossing.shortcut_well.view
    crossing.shortcut_well.add(OptionRow(tr('Switching key'), description=tr('Click, then press the key you want to use.'), content=owner.key_recorder.view, child=True))
    crossing.shortcut_well.add(OptionRow(tr('How you press it'), content=owner.style_select.view, child=True))
    crossing.shortcut_well.add(OptionRow(tr('Shortcut goes to'), content=owner.shortcut_goes_to.view, child=True))
    timing = DisclosureRow(tr('Double-tap timing and switch order'),
        _stack(owner.double_tap_head, owner.shortcut_cycle_note.view, owner.style_hint.view), nested=True)
    crossing.shortcut_well.add(timing)
    crossing.grouped_disclosures.append(timing)
    yield
    yield from legacy_module(shortcut, owner.shortcut_customiser.module)
    owner.crossing_modules['desktop-shortcuts'] = shortcut.view

    guard = section('guard', tr('Protection'))
    owner.hold_box.view.setHidden_(False)
    hold = guard.add(_switch(owner.hold_box))
    owner.hold_note.set(size=tokens.TYPE['small'], ink='ink_3')
    hold.add(owner.hold_note.view)
    owner.crossing_modules['fullscreen-hold'] = hold.view
    exclusions = guard.add(OptionRow(
        tr('Pause edge crossing for these apps'), owner.crossing_exclusions_box,
        tr('Enter app names or bundle IDs separated by commas. Switching shortcuts still work.')))
    exclusions.add(owner.crossing_exclusions_feedback.view)
    exclusions.add(owner.crossing_exclusions_status.view)
    if owner.crossing_modifier_choice is not None:
        guard.add(OptionRow(tr('Hold a modifier to cross'), owner.crossing_modifier_choice.view))
    drag = guard.add(_switch(owner.dragging_box, description=tr(
        'Applies when this physical pointer pushes through this screen\'s ways; visiting pointers are not protected by this switch.')))
    owner.crossing_modules['crossing-guard'] = drag.view
    owner.pointer_module.view = drag.view
    yield
    crossing.advanced_edges_button = widgets.action_button(
        tr('Advanced edges…'), lambda _s=None: crossing.show_advanced_edges(True), scale='small', single_line=True)
    widgets.hug(crossing.advanced_edges_button.view)
    widgets.add(crossing.main, crossing.advanced_edges_button.view, full_width=False)
    widgets.add(crossing.main, owner.crossing_extra_button.view, full_width=False)
    widgets.add(crossing.extras, crossing.back_button.view, full_width=False)
    for key, title, scope, modules in (
        ('profiles', 'Saved crossing routes', 'Shared desk', (owner.crossing_profile_module, owner.own_ways_module)),
        ('desktop-actions', 'Desktop actions', 'This Mac', (owner.local_actions_editor.module,)),
        ('desktop-permissions', 'Desktop action permissions', 'This Mac', (owner.local_actions_editor.permissions_module,)),
    ):
        if key != 'profiles' and not feature_flags.BEAM_ENABLED:
            continue
        panel = section(key, title, scope, extra=True)
        for module in modules:
            root = yield from legacy_module(panel, module)
            if key in owner.crossing_modules:
                owner.crossing_modules[key] = root
    owner.local_actions_editor.on_rows_changed = lambda: refresh_module_rows(crossing)
    owner.shortcut_customiser.on_rows_changed = lambda: refresh_module_rows(crossing)
    for key, group in (('back', 'crossing'), ('shortcut', 'shortcut'), ('profiles', 'ways')):
        content(crossing.sections[key], destination_link(owner, N_('Manage settings sharing'),
            'computers', 'settings-sharing', group=group).view)
        yield
    owner.page_sections['crossing'] = []
    owner.crossing_modules['crossing-profile'] = crossing.sections['profiles'].view
    owner.crossing_modules['vm-display'] = crossing.grouped_vm.view
    register_disclosures(owner, 'crossing', *crossing.grouped_disclosures)
    owner.page_titles['crossing'].set(size=tokens.TYPE['page_title'])
    row_height = owner.identify_screens_button.view.fittingSize().height
    for panel in crossing.grouped_panels.values():
        panel.heading_row.heightAnchor().constraintGreaterThanOrEqualToConstant_(row_height).setActive_(True)


def refresh_module_rows(page):
    """Each wrapped module row shows or hides with the row it holds, which the module's own
    editor changes without the page refreshing (Desktop actions shows SSH rows for SSH)."""
    for _old, rows in page._grouped_modules:
        for row in rows:
            row.refresh_visibility()


def refresh(page):
    owner = page.window
    hidden = getattr(owner, '_shortcut_only', False)
    settings = owner.settings_store.current()
    adv_on = profiles.advanced_edges_on(settings)
    explicit_advanced = (settings.get("crossing_own") or {}).get("advanced_edges") is True
    shared_custom = explicit_advanced and profiles.shared_desk_has_custom_zones(settings)
    has_custom = profiles.has_own_custom_zones(settings)
    if hasattr(page, 'advanced_edges_switch'):
        old_cb = page.advanced_edges_switch.on_change
        page.advanced_edges_switch.on_change = None
        try:
            page.advanced_edges_switch.value = adv_on
        finally:
            page.advanced_edges_switch.on_change = old_cb
    if hasattr(page, 'advanced_edges_row'):
        page.advanced_edges_row.view.setHidden_(hidden)
    if getattr(page, 'action_legend_item', None) is not None:
        page.action_legend_item.setHidden_(not feature_flags.edge_actions_enabled())
    if hasattr(page, 'advanced_active_banner_view'):
        page.advanced_active_banner_view.setHidden_(True)
        page.advanced_active_banner_row.refresh_visibility()
    if hasattr(page, 'upgrade_notice_banner_view'):
        page.upgrade_notice_banner_view.setHidden_(True)
        page.upgrade_notice_banner_row.refresh_visibility()
    if hasattr(page, 'shared_custom_banner_view'):
        page.shared_custom_banner_view.setHidden_(hidden or not shared_custom)
        page.shared_custom_banner_row.refresh_visibility()
    if hasattr(page, 'reset_custom_zones_row'):
        page.sections['advanced-mode'].view.setHidden_(not has_custom)
        page.reset_custom_zones_row.view.setHidden_(not has_custom)
        page.reset_custom_zones_button.set_enabled(has_custom and not owner._editing_other())
    if hasattr(page, 'segment_bar'):
        page.segment_bar.refresh(settings)
    page.arranging = not hidden
    page.frame.setHidden_(hidden)
    page.caption.setHidden_(hidden)
    if hasattr(page, 'easy_footer'):
        page.easy_footer.setHidden_(hidden)
    page.mapping_stage.setHidden_(hidden)
    owner.edge_canvas.setHidden_(hidden)
    page.arrange_button.view.setHidden_(True)
    page.grouped_other.view.setHidden_(hidden)
    page.grouped_help.view.setHidden_(owner.ways_explained.isHidden())
    page.mode_row.view.setHidden_(owner.crossing_mode_choice.view.isHidden())
    if hasattr(page, 'shortcut_map_hidden_view'):
        page.shortcut_map_hidden_view.setHidden_(not hidden)
        page.shortcut_map_hidden_row.refresh_visibility()
    if not owner.crossing_mode_choice.view.isHidden():
        owner.crossing_mode_choice.refit()
    owner.crossing_ledger.setHidden_(not page.grouped_other.is_open)
    page.shake_well.set_enabled(owner.shake_switch.value)
    shortcut = owner.method_boxes['shortcut'].value
    page.shortcut_well.set_enabled(shortcut)
    page.shortcut_well.view.setHidden_(owner._editing_other())
    owner.style_select.set_enabled(shortcut)
    owner.shortcut_goes_to.set_enabled(shortcut)
    owner.double_tap_ruler.set_enabled(shortcut)
    for control in (owner.style_select, owner.shortcut_goes_to, owner.double_tap_ruler):
        control.view.setAlphaValue_(1)
    owner.key_recorder.view.enabled = shortcut
    if not shortcut:
        owner.key_recorder.cancel()
    refresh_module_rows(page)
    for panel in page.sections.values():
        panel.refresh()
    page.sections['shortcut'].view.setHidden_(owner._editing_other())
    mode = page.grouped_panels['mode']
    mode.view.setHidden_(all(row.view.isHidden() for row in mode.rows))
