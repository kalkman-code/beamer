"""Crossing's retained controls, arranged as one scrolling document."""

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtGui import QIntValidator, QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget, QLabel, QVBoxLayout, QHBoxLayout, QSizePolicy, QScrollArea, QSpinBox, QComboBox, QLineEdit
from shiboken6 import isValid

from core.i18n import N_, tr
from core import crossing_resistance, peerlist, protocol, crossing_state, drawn, edge_segments, feature_flags, identify_screens, profiles, screen_names, screen_options, screen_sizes, ways
from core.map_viewport import map_height
from crossing_ledger import _Flow
from crossing_page_qt import CrossingPage
from grouped_settings import (SectionPanel, OptionRow, ChildWell, GroupCaption, DisclosureRow, details,
                              attach_note, is_note, place_note)
import feature_ledger
import theme
import widgets
import tokens


def _column():
    view = QWidget()
    view.setProperty('vernier', 'plain')
    body = QVBoxLayout(view)
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(3)
    return view


def _take_contents(layout):
    contents = []
    while layout.count():
        item = layout.itemAt(0)
        if item.widget() is not None:
            contents.append(widgets.take_widget(layout))
        elif item.layout() is not None:
            nested = widgets.take_layout(layout)
            holder = QWidget()
            holder.setProperty('vernier', 'plain')
            holder.setProperty('grouped_layout_holder', True)
            holder.setLayout(nested)
            contents.append(holder)
        else:
            widgets.delete_layout_item(layout.takeAt(0))
    return contents


def _switch(switch, *, child=False, description=""):
    unavailable = switch.isHidden() and switch.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)
    title = switch.text() or switch.accessibleName()
    switch.setAccessibleName(title)
    switch.setText('')
    switch.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
    row = OptionRow(title, switch, description=description, child=child)
    if unavailable:
        row.hide()
    return row


class SegmentControlsBar(QWidget):
    """Compact keyboard-accessible editor for granular edge segments under the Crossing map."""

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.setProperty('vernier', 'plain')
        self.owner = owner
        self.atlas = owner.atlas_canvas
        self.selected_edge = None  # (display, side)
        self.selected_index = 0
        self._seg_count = 1
        self._refreshing = False
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 6, 0, 2)
        body.setSpacing(6)
        self.title = widgets.label(tr('Edge segments'), 'body-strong')
        body.addWidget(self.title)
        self.hint = widgets.label(
            tr('Click a segment to edit, or drag handles.'),
            'note', wrap=True,
        )
        body.addWidget(self.hint)

        pickers = QWidget(self)
        pickers.setProperty('vernier', 'plain')
        row1 = QHBoxLayout(pickers)
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(8)
        self.edge_choice = QComboBox(pickers)
        self.edge_choice.setAccessibleName(tr('Edge'))
        self.edge_choice.setMinimumWidth(120)
        widgets.cap_choice_to_contents(self.edge_choice, 120, elide=Qt.TextElideMode.ElideMiddle)
        self.edge_choice.currentTextChanged.connect(self.edge_choice.setToolTip)
        self.edge_choice.activated.connect(self._edge_picked)
        self.segment_choice = QComboBox(pickers)
        self.segment_choice.setAccessibleName(tr('Segment'))
        self.segment_choice.setMinimumWidth(180)
        widgets.cap_choice_to_contents(self.segment_choice, 180)
        self.segment_choice.currentTextChanged.connect(self.segment_choice.setToolTip)
        self.segment_choice.activated.connect(self._segment_picked)
        row1.addWidget(self.edge_choice, 1)
        row1.addWidget(self.segment_choice, 1)
        row1.addStretch()
        body.addWidget(pickers)

        actions = QWidget(self)
        actions.setProperty('vernier', 'plain')
        row2 = _Flow(actions, gap=6)
        self.edit_button = widgets.ActionButton(tr('Edit…'))
        self.edit_button.setProperty('vernier', 'small')
        self.edit_button.clicked.connect(self._edit_clicked)
        self.split_button = widgets.ActionButton(tr('Split'))
        self.split_button.setProperty('vernier', 'small')
        self.split_button.clicked.connect(self._split_clicked)
        self.merge_button = widgets.ActionButton(tr('Merge'))
        self.merge_button.setProperty('vernier', 'small')
        self.merge_button.clicked.connect(self._merge_clicked)
        self.reset_button = widgets.ActionButton(tr('Reset'))
        self.reset_button.setProperty('vernier', 'small')
        self.reset_button.clicked.connect(self._reset_clicked)
        for btn in (self.edit_button, self.split_button, self.merge_button, self.reset_button):
            row2.addWidget(btn)
        self.divider_group = QWidget(actions)
        self.divider_group.setProperty('vernier', 'plain')
        div_row = QHBoxLayout(self.divider_group)
        div_row.setContentsMargins(4, 0, 0, 0)
        div_row.setSpacing(6)
        self.divider_label = widgets.label('', 'note')
        self.divider_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.nudge_minus = widgets.ActionButton(tr('−5%'))
        self.nudge_minus.setProperty('vernier', 'small')
        self.nudge_minus.setAccessibleName(tr('Move divider back 5%'))
        self.nudge_minus.clicked.connect(lambda: self._nudge(-edge_segments.SNAP_STEP))
        self.nudge_plus = widgets.ActionButton(tr('+5%'))
        self.nudge_plus.setProperty('vernier', 'small')
        self.nudge_plus.setAccessibleName(tr('Move divider forward 5%'))
        self.nudge_plus.clicked.connect(lambda: self._nudge(edge_segments.SNAP_STEP))
        div_row.addWidget(self.divider_label, 0, Qt.AlignmentFlag.AlignVCenter)
        div_row.addWidget(self.nudge_minus, 0, Qt.AlignmentFlag.AlignVCenter)
        div_row.addWidget(self.nudge_plus, 0, Qt.AlignmentFlag.AlignVCenter)
        row2.addWidget(self.divider_group)
        body.addWidget(actions)
        self.hide()

    def sync_from_focus(self, focus):
        if focus is None:
            return
        _kind, display, side, idx = focus
        self.selected_edge = (str(display), side)
        self.selected_index = int(idx)
        self.refresh(self.owner._profile_settings())

    def _edge_picked(self, index):
        if self._refreshing:
            return
        value = self.edge_choice.itemData(index)
        if not value or ':' not in value:
            return
        display, side = value.split(':', 1)
        self.selected_edge = (display, side)
        self.selected_index = 0
        self.atlas.set_segment_focus(('segment', display, side, 0))
        self.refresh(self.owner._profile_settings())

    def _segment_picked(self, index):
        if self._refreshing or self.selected_edge is None:
            return
        value = self.segment_choice.itemData(index)
        try:
            idx = int(value)
        except (TypeError, ValueError):
            return
        self.selected_index = idx
        display, side = self.selected_edge
        self.atlas.set_segment_focus(('segment', display, side, idx))
        self.refresh(self.owner._profile_settings())

    def _edit_clicked(self):
        if self.selected_edge is None:
            return
        display, side = self.selected_edge
        segs = self.atlas._segments_for(display, side)
        if 0 <= self.selected_index < len(segs):
            pt = self.atlas._segment_midpoint_global(display, side, segs[self.selected_index]['span'])
            self.owner._open_segment_popover(display, side, self.selected_index, pt)

    def _split_clicked(self):
        if self.selected_edge is None:
            return
        display, side = self.selected_edge
        segs = self.atlas._segments_for(display, side)
        if 0 <= self.selected_index < len(segs):
            span = segs[self.selected_index]['span']
            pos = edge_segments.snap_position((span[0] + span[1]) / 2.0)
            self.owner._split_edge_segment(display, side, pos)

    def _merge_clicked(self):
        if self.selected_edge is None or self._seg_count <= 1:
            return
        display, side = self.selected_edge
        b_idx = min(self.selected_index, self._seg_count - 2)
        self.selected_index = max(0, b_idx)
        self.owner._merge_edge_boundary(display, side, b_idx)

    def _reset_clicked(self):
        if self.selected_edge is None:
            return
        display, side = self.selected_edge
        self.selected_index = 0
        self.owner._reset_edge_segments(display, side)

    def _nudge(self, delta):
        if self.selected_edge is None or self._seg_count <= 1:
            return
        display, side = self.selected_edge
        segs = self.atlas._segments_for(display, side)
        if len(segs) <= 1:
            return
        b_idx = min(self.selected_index, len(segs) - 2)
        low_lim = segs[b_idx]['span'][0] + edge_segments.MIN_SEGMENT_SPAN
        high_lim = segs[b_idx + 1]['span'][1] - edge_segments.MIN_SEGMENT_SPAN
        new_pos = max(low_lim, min(high_lim, round(segs[b_idx]['span'][1] + delta, 4)))
        self.owner._resize_edge_boundary(display, side, b_idx, new_pos)

    def refresh(self, settings):
        adv_on = profiles.advanced_edges_on(settings)
        editable = not self.atlas.read_only and not self.owner._profile_remote()
        own_id = self.atlas._own_id() or settings.get('machine_id', '')
        own_tile = self.atlas.tiles.get(own_id, {}) if own_id else {}
        visible = bool(adv_on and editable and own_tile)
        if self.isHidden() == visible:
            self.setVisible(visible)
        if not visible:
            return
        displays = list(own_tile.get('displays') or {'0': {}})
        multi = len(displays) > 1
        side_titles = {
            'left': tr('Left'), 'right': tr('Right'),
            'top': tr('Top'), 'bottom': tr('Bottom'),
        }
        edge_options = []
        default_edge = None
        for disp in displays:
            disp_str = str(disp)
            slabel = profiles.screen_label(settings, own_id, disp_str, tile=own_tile)
            has_custom = bool(profiles.screen_name(settings, own_id, disp_str, tile=own_tile))
            for side in ('right', 'left', 'top', 'bottom'):
                key = f'{disp_str}:{side}'
                text = (tr('{screen} · {edge}').format(screen=slabel, edge=side_titles[side])
                        if (multi or has_custom) else side_titles[side])
                edge_options.append((key, text))
                if default_edge is None and len(self.atlas._segments_for(disp_str, side)) > 1:
                    default_edge = (disp_str, side)
        valid_keys = [k for k, _ in edge_options]
        if self.selected_edge is None or f'{self.selected_edge[0]}:{self.selected_edge[1]}' not in valid_keys:
            self.selected_edge = default_edge or (str(displays[0]), 'right')
            self.selected_index = 0
        display, side = self.selected_edge
        segs = self.atlas._segments_for(display, side)
        self._seg_count = len(segs)
        if self.selected_index >= len(segs):
            self.selected_index = max(0, len(segs) - 1)
        seg_options = []
        for seg in segs:
            idx = seg['index']
            desc = (edge_segments.describe_segment(seg, peer_labels=self.atlas.labels, short=True)
                    if self.atlas.segment_crosses(display, side, seg['span']) else tr('Blocked'))
            span_txt = edge_segments.format_span_percent(seg['span'])
            seg_options.append((str(idx), tr('{index}: {span} · {state}').format(
                index=idx + 1, span=span_txt, state=desc)))
        self._refreshing = True
        try:
            # Rebuilding unchanged models posts a layout request on each revisit.
            for combo, options, selected in (
                (self.edge_choice, edge_options, f'{display}:{side}'),
                (self.segment_choice, seg_options, str(self.selected_index)),
            ):
                if options != [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]:
                    combo.clear()
                    for key, text in options:
                        combo.addItem(text, key)
                combo.setCurrentIndex(max(0, combo.findData(selected)))
        finally:
            self._refreshing = False
        seg = segs[self.selected_index] if segs else {'span': [0.0, 1.0], 'automatic': True}
        can_split = ((seg['span'][1] - seg['span'][0]) >= 2 * edge_segments.MIN_SEGMENT_SPAN - 1e-6
                     and len(segs) < edge_segments.MAX_SEGMENTS)
        self.split_button.setEnabled(can_split)
        self.merge_button.setEnabled(len(segs) > 1)
        self.reset_button.setEnabled(len(segs) > 1 or not seg.get('automatic', True))
        show_divider = len(segs) > 1
        self.divider_group.setVisible(show_divider)
        self.divider_label.setVisible(show_divider)
        self.nudge_minus.setVisible(show_divider)
        self.nudge_plus.setVisible(show_divider)
        if show_divider:
            b_idx = min(self.selected_index, len(segs) - 2)
            pct = int(round(segs[b_idx]['span'][1] * 100))
            if len(segs) == 2:
                self.divider_label.setText(tr('Divider {percent}%').format(percent=pct))
            else:
                self.divider_label.setText(tr('Divider {index}: {percent}%').format(index=b_idx + 1, percent=pct))


class _MapHeight(QObject):

    def __init__(self, viewport, canvas):
        super().__init__(viewport)
        self.canvas = canvas
        self.fit(viewport.height())
        viewport.installEventFilter(self)

    def fit(self, view_height):
        height = map_height(view_height)
        if isValid(self.canvas) and self.canvas.height() != height:
            self.canvas.setFixedHeight(height)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.fit(watched.height())
        return False


class GroupedCrossingPage(CrossingPage):
    def __init__(self, owner, previous):
        QWidget.__init__(self)
        self.setProperty('vernier', 'plain')
        self.owner, self.scroll, self.on_select = owner, previous.scroll, previous.on_select
        self._active_capability = previous._active_capability
        self.showing_extras = False
        self.showing_advanced_edges = False
        self._main_scroll = 0
        self.arranging = True
        self._natural_measurement = None
        self._measuring = False
        self.disclosures = []
        self.sections, self.section_headers = {}, {}
        self.module_rows = []
        self.extracted_rows = {}
        self.legacy_hosts = []
        self.capability_controls = {cap.key: cap.controls for _, cap in previous._records}
        self._records = list(previous._records)
        self.extra_keys = set(previous.extra_keys)
        self.advanced_keys = {'vm-display', 'crossing-ways', 'own-screens'}
        self.main_keys = set(previous.main_keys) - self.advanced_keys
        self._visible_keys = self.main_keys
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.main, self.extras, self.advanced_edges = _column(), _column(), _column()
        self.main.layout().setSpacing(round(tokens.GROUPED['section_gap']))
        self.extras.layout().setSpacing(round(tokens.GROUPED['section_gap']))
        self.advanced_edges.layout().setSpacing(round(tokens.GROUPED['section_gap']))
        # Keep spare viewport height below the deck so opening a disclosure only pushes later rows.
        self.advanced_edges.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
        outer.addWidget(self.main)
        outer.addWidget(self.extras)
        outer.addWidget(self.advanced_edges)
        self.extras.hide()
        self.advanced_edges.hide()
        self.arrange_button = previous.arrange_button
        self.arrange_button.toggled.disconnect()
        self.arrange_button.toggled.connect(self._arrange)
        widgets.detach_widget(self.arrange_button)
        self.arrange_button.setParent(self)
        self.arrange_button.hide()
        self.map_stage = previous.map_stage
        self.map_controls = previous.map_controls
        self.map_controls.setMinimumHeight(0)
        self.map_controls.setMaximumHeight(16777215)
        self._map_height = _MapHeight(self.scroll.viewport(), owner.atlas_canvas)
        self.mapping_tools = previous.mapping_tools
        self.mapping_tools_layout = previous.mapping_tools_layout
        map_panel = self._section('map', tr('Map'), '')
        map_actions = _Flow(gap=8)
        map_panel.heading.addLayout(map_actions)
        for button in (owner.identify_button, owner.fit_map_button, owner.match_real_sizes_button):
            map_actions.addWidget(widgets.detach_widget(button))
            button.show()
        self.match_sizes_note = widgets.label('', 'note', wrap=True)
        self.match_sizes_row = map_panel.add(OptionRow(content=self.match_sizes_note))
        self.match_sizes_note.hide()
        self.match_sizes_row.refresh_visibility()
        map_panel.add(OptionRow(content=owner.profile_note))

        # Quiet status banners shown only when Advanced edges / upgrade notice / shared custom zones apply.
        self.advanced_active_banner_body = self._banner_row(
            tr('Advanced edge tools are active'),
            (
                (tr('Manage in Advanced edges…'), lambda: self.show_advanced_edges(True)),
                (tr('Return to Easy mode'), lambda: owner._toggle_advanced_edges(False)),
            ),
            tone='signal',
        )
        self.advanced_active_banner = map_panel.add(OptionRow(content=self.advanced_active_banner_body))
        self.advanced_active_banner_body.hide()

        self.upgrade_notice_banner_body = self._banner_row(
            tr('Your saved painted zones and advanced edge settings are kept in Advanced edges.'),
            (
                (tr('Open Advanced edges…'), lambda: self.show_advanced_edges(True)),
                (tr('Dismiss'), owner._dismiss_advanced_upgrade_notice),
            ),
            tone='amber',
        )
        self.upgrade_notice_banner = map_panel.add(OptionRow(content=self.upgrade_notice_banner_body))
        self.upgrade_notice_banner_body.hide()

        self.shared_custom_banner_body = self._banner_row(
            tr('Shared desk has custom painted zones'),
            ((tr('Edit in Advanced edges…'), lambda: self.show_advanced_edges(True)),),
            tone='amber',
        )
        self.shared_custom_banner = map_panel.add(OptionRow(content=self.shared_custom_banner_body))
        self.shared_custom_banner_body.hide()

        self.map_stage.setMinimumWidth(0)
        self.map_stage.setMaximumWidth(16777215)
        self.map_stage.setMinimumHeight(0)
        self.map_stage.setMaximumHeight(16777215)
        self.map_stage.body.removeWidget(owner.atlas_canvas)
        self.map_stage.body.removeWidget(self.map_controls)
        self.map_controls.hide()
        self.map_stage.show()
        self.mapping_tools.setMinimumWidth(0)
        self.mapping_tools.setMaximumWidth(16777215)
        self.mapping_tools.setMinimumHeight(0)
        self.mapping_tools.setMaximumHeight(16777215)
        editor = owner.crossing_zone_editor
        if feature_flags.LEGACY_ZONE_EDITOR_ENABLED:
            editor.layout().removeWidget(self.mapping_tools)
            editor.layout().insertWidget(1, self.mapping_tools)
        else:
            editor.hide()
            self.mapping_tools.hide()
        self.map_stage.body.addWidget(owner.atlas_canvas)
        footer_bar = QWidget()
        footer_bar.setProperty('vernier', 'plain')
        footer_layout = QVBoxLayout(footer_bar)
        footer_layout.setContentsMargins(0, 4, 0, 0)
        footer_layout.setSpacing(4)
        owner.atlas_canvas_hint.setText(
            tr(ways.MAP_HELP))
        owner.atlas_canvas_hint.setToolTip(tr(ways.MAP_MORE_TIPS))
        # The legacy stage fit pinned the hint to a width measured before the page was shown,
        # which followed the face (243 px in the bundled font, 273 in High readability) and was
        # never fitted again, so a live font switch kept the old face's column (windows-82).
        # Under the map it takes the footer's width, capped at the reading measure.
        owner.atlas_canvas_hint.setMinimumWidth(0)
        owner.atlas_canvas_hint.setMaximumWidth(tokens.READING_WIDTH)
        footer_layout.addWidget(widgets.detach_widget(owner.atlas_canvas_hint))
        self.easy_legend = self._build_easy_legend()
        self.action_legend_item = self.easy_legend.action_item
        footer_layout.addWidget(self.easy_legend)
        self.overlap_fix = self._banner_row(
            tr('Screens overlap on the map.'),
            ((tr('Snap apart'), lambda: owner._profile_event(crossing_state.repair_overlap)),),
            tone='amber',
        )
        self.overlap_fix.hide()
        footer_layout.addWidget(self.overlap_fix)
        self.segment_bar = SegmentControlsBar(owner, footer_bar)
        footer_layout.addWidget(self.segment_bar)
        self.resistance_selection = set()
        self.resistance_editing = False
        self.resistance_settings = crossing_resistance.normalise(None)
        self.resistance_panel = _column()
        self.resistance_caption = widgets.label(tr("Click a crossing. Shift-click to select more."), "note", wrap=True)
        self.resistance_panel.layout().addWidget(self.resistance_caption)
        distance_controls = QWidget()
        distance_controls.setProperty("vernier", "plain")
        controls = QHBoxLayout(distance_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        self.edge_distance = QSpinBox()
        self.edge_distance.setRange(0, protocol.MAX_RESISTANCE_PX)
        self.edge_distance.setSuffix(" px")
        self.edge_distance.setAccessibleName(tr("Push distance to cross"))
        controls.addWidget(self.edge_distance)
        apply = widgets.ActionButton(tr("Apply"))
        apply.clicked.connect(self._save_resistance_selection)
        controls.addWidget(apply)
        controls.addStretch()
        self.resistance_panel.layout().addWidget(distance_controls)
        self.resistance_value_row = distance_controls
        self.resistance_panel.hide()
        footer_layout.addWidget(self.resistance_panel)
        self.selected_screen = None
        self._renaming_screen = False
        self.screen_panel = _column()
        self.screen_caption = widgets.label("", "note", wrap=True)
        self.screen_panel.layout().addWidget(self.screen_caption)
        self.resolution_width = QLineEdit()
        self.resolution_height = QLineEdit()
        resolution = QWidget()
        resolution.setProperty("vernier", "plain")
        resolution_line = QHBoxLayout(resolution)
        resolution_line.setContentsMargins(0, 0, 0, 0)
        for field, label in ((self.resolution_width, tr("Width in pixels")),
                             (self.resolution_height, tr("Height in pixels"))):
            field.setAccessibleName(label)
            field.setValidator(QIntValidator(1, 999999, field))
            field.setFixedWidth(72)
            field.returnPressed.connect(self._apply_resolution)
        resolution_line.addWidget(self.resolution_width)
        resolution_line.addWidget(widgets.label("×", "note"))
        resolution_line.addWidget(self.resolution_height)
        resolution_line.addWidget(widgets.label("px", "note"))
        self.resolution_apply = widgets.ActionButton(tr("Apply"))
        self.resolution_apply.clicked.connect(self._apply_resolution)
        resolution_line.addWidget(self.resolution_apply)
        self.resolution_auto = widgets.ActionButton(tr("Auto"))
        self.resolution_auto.clicked.connect(lambda: self._save_resolution(None))
        resolution_line.addWidget(self.resolution_auto)
        self.rename_button = widgets.ActionButton(tr("Rename"))
        self.rename_button.clicked.connect(self._open_screen_rename)
        resolution_line.addWidget(self.rename_button)
        resolution_line.addStretch()
        self.screen_panel.layout().addWidget(resolution)
        self.rename_row = QWidget()
        self.rename_row.setProperty("vernier", "plain")
        rename_line = QHBoxLayout(self.rename_row)
        rename_line.setContentsMargins(0, 4, 0, 0)
        rename_line.setSpacing(6)
        self.rename_field = QLineEdit()
        self.rename_field.setAccessibleName(tr("Screen name"))
        self.rename_field.setMinimumWidth(180)
        self.rename_field.returnPressed.connect(self._save_screen_rename)
        self.rename_save = widgets.ActionButton(tr("Save"))
        self.rename_save.clicked.connect(self._save_screen_rename)
        self.rename_cancel = widgets.ActionButton(tr("Cancel"))
        self.rename_cancel.clicked.connect(self._cancel_screen_rename)
        rename_line.addWidget(self.rename_field)
        rename_line.addWidget(self.rename_save)
        rename_line.addWidget(self.rename_cancel)
        rename_line.addStretch()
        self.rename_row.hide()
        self.screen_panel.layout().addWidget(self.rename_row)
        self.rename_hint = widgets.label("", "note", wrap=True)
        self.rename_hint.hide()
        self.screen_panel.layout().addWidget(self.rename_hint)
        self.resolution_feedback = widgets.label("", "note-amber", wrap=True)
        self.resolution_feedback.hide()
        self.screen_panel.layout().addWidget(self.resolution_feedback)
        self.landing_choice = QComboBox()
        self.landing_choice.setAccessibleName(tr("Pointer landing"))
        for value, label in screen_options.LANDING_CHOICES:
            self.landing_choice.addItem(tr(label), value)
        self.landing_choice.activated.connect(self._save_screen_landing)
        self.landing_row = OptionRow(tr("Pointer landing"), self.landing_choice, compact=True, row_height=44)
        self.screen_panel.layout().addWidget(self.landing_row)
        self.screen_panel.hide()
        footer_layout.addWidget(self.screen_panel)
        owner.atlas_canvas.on_screen_settings = self.select_screen
        owner.atlas_canvas.resistance_editor = self
        self.map_stage.body.addWidget(footer_bar)
        self.map_stage_row = map_panel.add(OptionRow(content=self.map_stage))
        map_panel.add(OptionRow(content=owner.crossing_pair_button))
        self.advanced_edges_switch = widgets.Switch(tr('Advanced edges'))
        self.advanced_edges_switch.toggled.connect(owner._toggle_advanced_edges)
        self.advanced_edges_row = map_panel.add(_switch(
            self.advanced_edges_switch,
            description=tr('Split screen edges into custom segments.'),
        ))
        self.same_resistance = widgets.Switch(tr("Same for every crossing"))
        self.same_resistance.setChecked(True)
        self.same_resistance.toggled.connect(
            lambda value: self.owner._profile_event(crossing_state.set_crossing_resistance, value))
        map_panel.add(_switch(self.same_resistance))
        self.crossing_sharing = map_panel.add(_switch(owner.same_ways_switch))
        settings = owner._window_settings()
        sharing_title = profiles.crossing_sharing_title(settings, hide=owner._hide_addresses())
        self.crossing_sharing.title.setText(sharing_title)
        owner.same_ways_switch.setAccessibleName(sharing_title)
        self.crossing_sharing.setVisible(bool(peerlist.desktops(settings.get("peers", []))))

        # Secondary deck: Custom edges reset + VM + Display size + ledger (Paint UI removed).
        self.advanced_back_button = widgets.ActionButton(tr('Back to Crossing'))
        self.advanced_back_button.clicked.connect(lambda: self.show_advanced_edges(False))
        self.advanced_edges.layout().addWidget(self.advanced_back_button, 0, Qt.AlignmentFlag.AlignLeft)

        adv_mode = self._section('advanced-mode', tr('Custom edges'), tr('This PC'), advanced=True)
        self.reset_custom_zones_button = widgets.ActionButton(tr('Reset all…'))
        self.reset_custom_zones_button.setProperty('vernier', 'small')
        self.reset_custom_zones_button.clicked.connect(owner._reset_custom_zones)
        self.reset_custom_zones_row = adv_mode.add(OptionRow(
            tr('Edge segments'), self.reset_custom_zones_button,
            description=tr('Clears custom segments; automatic edges stay.')))
        self.map_editor_row = None
        if feature_flags.LEGACY_ZONE_EDITOR_ENABLED:
            zones = self._section('advanced-zones', tr('Painted zones'), '', advanced=True)
            self.map_editor_row = zones.add(OptionRow(content=editor))

        vm_panel = self._section('vm-display', tr('Cross into a virtual machine'), tr('This PC'), advanced=True)
        owner.display_peer_module.setVisible(feature_ledger.is_available(owner.display_peer_module))
        vm = self._disclosure(vm_panel, tr('Cross into a virtual machine'), owner.display_peer_module)
        self.vm_disclosure = vm
        self._convert_module(owner.display_peer_module, child=True)

        self._section('display-size', tr('Screen size on the map'), tr('This PC'), advanced=True)

        edges = self._section('ways', tr("This PC's edges"), tr('This PC'), advanced=True)
        self._convert_module(owner.profile_ledger_module, exclude=(owner.crossing_ledger, owner.ways_explained))
        edges.add(owner.profile_ledger_module)
        self.other_disclosure = self._disclosure(edges, tr('Crossing routes by computer'), owner.crossing_ledger)
        self.other_ways_button = self.other_disclosure.button
        self.ways_disclosure = self._disclosure(edges, tr('How to edit edges'), owner.ways_explained)
        # The legacy page hid this note until its own toggle showed it; the disclosure's well
        # now owns its visibility, so the note itself must not stay hidden inside it.
        owner.ways_explained.show()
        self.ways_help_button = self.ways_disclosure.button
        edges.add(GroupCaption(tr("Between this PC's screens")))
        self._convert_module(owner.crossing_wrap_module)
        edges.add(owner.crossing_wrap_module)
        edges.add(OptionRow(content=owner.crossing_wrap_summary))
        self.own_screens_row = edges.add(_switch(owner.own_screens_switch))
        owner.own_screens_switch.toggled.connect(self._refresh_resistance_editor)
        attach_note(self.own_screens_row, owner.own_screens_note)
        drag = edges.add(_switch(owner.own_screens_drag_bypass_switch))
        attach_note(drag, owner.own_screens_drag_bypass_note)
        if not owner.own_screens_drag_bypass_switch.isEnabled():
            attach_note(drag, owner.own_screens_platform_note)

        self._convert_module(owner.own_screens_module)

        mode = self._section('mode', tr('How you cross'), '')
        self._convert_module(owner.crossing_mode_module)
        mode.add(owner.crossing_mode_module)
        self.shortcut_map_hidden_view = self._banner_row(
            tr('The screen map is hidden because Shortcut only is on.'),
            ((tr('Use edges and shortcut'), lambda: owner._set_crossing_mode('edges')),),
            tone='signal',
        )
        self.shortcut_map_hidden_row = mode.add(OptionRow(content=self.shortcut_map_hidden_view))
        self.shortcut_map_hidden_view.hide()
        self.shortcut_map_hidden_row.refresh_visibility()

        back = self._section('back', tr('Getting back'), '')
        self._resistance(mode)
        self._way_home(back, mode)
        self._convert_module(owner.home_chord_module)
        back.add(owner.home_chord_module)
        self._with_details(back, owner.mouse_shortcuts_module, tr('When the mouse buttons are reserved'))
        shortcut = self._section('shortcut', tr('Switch with a shortcut'), '')
        self._shortcut(shortcut)
        guard = self._section('guard', tr('Protection'), '')
        # Features owns this module's inline placeholders until its adapter restores
        # them. Crossing takes only its retained modifier controls, never that host.
        if owner.crossing_modifier_choice is not None:
            modifier = _column()
            for control in (owner.crossing_modifier_label, owner.crossing_modifier_choice.view,
                            owner.crossing_modifier_note):
                widgets.detach_widget(control)
                modifier.layout().addWidget(control)
            guard.add(OptionRow(content=modifier))
        self._convert_module(owner.pointer_module, exclude=(owner.crossing_exclusions_block,))
        guard.add(owner.pointer_module)
        self.crossing_exclusions_row = guard.add(OptionRow(
            tr('Pause edge crossing for these apps'),
            content=widgets.detach_widget(owner.crossing_exclusions_block),
        ))
        self.extracted_rows[owner.pointer_module] = [self.crossing_exclusions_row]
        owner.crossing_extra_button.clicked.disconnect()
        owner.crossing_extra_button.clicked.connect(lambda: self.show_extras(True))
        self.advanced_edges_button = widgets.ActionButton(tr('Advanced edges…'))
        self.advanced_edges_button.clicked.connect(lambda: self.show_advanced_edges(True))
        self.main.layout().addWidget(self.advanced_edges_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.main.layout().addWidget(widgets.detach_widget(owner.crossing_extra_button), 0, Qt.AlignmentFlag.AlignLeft)
        self.back_button = previous.back_button
        self.back_button.clicked.disconnect()
        self.back_button.clicked.connect(lambda: self.show_extras(False))
        self.extras.layout().addWidget(widgets.detach_widget(self.back_button), 0, Qt.AlignmentFlag.AlignLeft)
        for key, title, module in (
            ('profiles', 'Saved crossing routes', owner.profile_controls),
            ('desktop-actions', 'Desktop actions', owner.local_actions_module),
            ('desktop-shortcuts', 'Keyboard shortcuts', owner.shortcut_customiser),
            ('desktop-permissions', 'Desktop action permissions', owner.local_actions_module.permissions_module),
            ('headless-screen', 'Fullscreen visits', owner.headless_viewer_module),
            ('linux-guidance', 'Read Linux desktop guidance', owner.linux_tray_note),
        ):
            if key in ('desktop-actions', 'desktop-permissions') and not feature_flags.BEAM_ENABLED:
                continue
            panel = self._section(key, tr(title), tr('Shared desk') if key == 'profiles' else tr('This PC'), extra=True)
            if isinstance(getattr(module, 'body', module.layout()), QVBoxLayout):
                self._convert_module(module)
                panel.add(module)
            else:
                panel.add(OptionRow(content=module))
        section_for = {
            'crossing-overview': 'map', 'vm-display': 'vm-display', 'crossing-ways': 'ways',
            'own-screens': 'ways', 'edge-resistance': 'back', 'return-home': 'back',
            'home-shortcut': 'back', 'mouse-shortcuts': 'back', 'keyboard-shortcut': 'shortcut',
            'drag-protection': 'guard', 'crossing-profile': 'profiles',
        }
        records = []
        for _, cap in self._records:
            key = section_for.get(cap.key, cap.key)
            panel = self.sections[key][0]
            cap.controls = panel
            records.append((panel, cap))
        self._records = records
        self.back_shortcut = QShortcut(QKeySequence('Alt+Left'), self)
        self.back_shortcut.activated.connect(self.collapse_all)
        self.refresh_states()

    def show_match_note(self, message):
        self.match_sizes_note.setText(message)
        self.match_sizes_note.setVisible(bool(message))
        self.match_sizes_row.refresh_visibility()

    @staticmethod
    def _banner_row(text, actions, *, tone='signal'):
        box = QWidget()
        box.setProperty('vernier', 'plain')
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(8)
        label = widgets.label(text, 'note-amber' if tone == 'amber' else 'note-live', wrap=True)
        row.addWidget(label, 1)
        for btn_text, callback in actions:
            btn = widgets.ActionButton(btn_text)
            btn.setProperty('vernier', 'small')
            btn.clicked.connect(lambda _=False, cb=callback: cb())
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return box

    @staticmethod
    def _build_easy_legend():
        legend = QWidget()
        legend.setProperty('vernier', 'plain')
        row = _Flow(legend, gap=14)
        legend.action_item = None
        for key, role, text in (
            ('cross', 'note-live', N_('Crosses to the other computer')),
            *((('action', 'note-amber', N_('Runs an action')),) if feature_flags.BEAM_ENABLED else ()),
            ('blocked', 'note-quiet', N_('Blocked')),
        ):
            # A visible widget without its parent would flash as a separate window.
            item = QWidget(legend)
            item.setProperty('vernier', 'plain')
            pair = QHBoxLayout(item)
            pair.setContentsMargins(0, 0, 0, 0)
            pair.setSpacing(4)
            pair.addWidget(widgets.label('━', role), 0, Qt.AlignmentFlag.AlignVCenter)
            pair.addWidget(widgets.label(tr(text), 'note'))
            if key == 'action':
                legend.action_item = item
                item.setVisible(feature_flags.edge_actions_enabled())
            row.addWidget(item)
        return legend

    def _section(self, key, title, scope, *, extra=False, advanced=False):
        panel = SectionPanel(title, scope)
        host = self.advanced_edges if advanced else self.extras if extra else self.main
        host.layout().addWidget(panel)
        self.sections[key] = (panel, panel.title, panel.scope, panel.rows)
        return panel

    def _disclosure(self, section, title, content, *, nested=False, after=None):
        last = after or (section.rows[-1] if getattr(section, 'rows', None) else None)
        row = details(title, content, after=last, nested=nested)
        if row is not last:
            section.add(row)
        if not isinstance(row, DisclosureRow):
            return row
        self.disclosures.append(row)
        row.button.toggled.connect(self.shown_changed)
        row.button.toggled.connect(lambda opened: self.cancel_recorders(row.well) if not opened else None)
        return row

    def _convert_module(self, module, *, child=False, exclude=()):
        if module in self.legacy_hosts:
            return
        self.legacy_hosts.append(module)
        module.setProperty('vernier', 'plain')
        body = getattr(module, 'body', module.layout())
        QVBoxLayout.setContentsMargins(body, 0, 0, 0, 0)
        body.setSpacing(3)
        if hasattr(module, 'eyebrow'):
            module.eyebrow.hide()
        for content in _take_contents(body):
            if content in exclude:
                continue
            heading = getattr(module, 'eyebrow', None)
            if heading is not None and (content is heading or content.isAncestorOf(heading)):
                content.hide()
                continue
            if isinstance(content, widgets.Card):
                self._convert_module(content, child=child)
                body.addWidget(content)
                continue
            if isinstance(content, widgets.Switch):
                row = _switch(content, child=child)
            else:
                if module is self.owner.crossing_mode_module:
                    title = tr('Crossing uses')
                elif content is getattr(self.owner, 'home_chord_recorder', None):
                    # Its note moves to a disclosure; untitled, the recorder sat alone in a frame. Same label as AppKit.
                    title = tr('Emergency return shortcut')
                else:
                    title = ''
                if not title and is_note(content):
                    # A note joins the card of the row it follows; it never gets a card of its own.
                    last = body.itemAt(body.count() - 1).widget() if body.count() else None
                    row = place_note(last, content, child=child)
                    if row is None:
                        continue
                else:
                    row = OptionRow(title, content=content, child=child)
            body.addWidget(row)
            self.module_rows.append(row)

    def _with_details(self, section, module, title):
        protected = tuple(vars(self.owner).values())
        notes = [module.body.itemAt(index).widget() for index in range(module.body.count())]
        notes = [note for note in notes if isinstance(note, QLabel) and note.wordWrap()
                 and len(note.text()) > 110 and not any(note is value for value in protected)]
        self._convert_module(module, exclude=notes)
        section.add(module)
        if notes:
            body = _column()
            for note in notes:
                body.layout().addWidget(note)
            # Fine print belongs in the card of the module's last setting, not in a card after it.
            rows = [module.body.itemAt(index).widget() for index in range(module.body.count())]
            after = next((row for row in reversed(rows) if isinstance(row, OptionRow)), None)
            row = self._disclosure(section, title, body, after=after)
            if row is not after:
                self.extracted_rows.setdefault(module, []).append(row)

    def _resistance(self, section):
        w = self.owner
        self._convert_module(w.resistance_module, exclude=(w.same_markers['crossing'], w.resistance_strip))
        row = section.add(OptionRow(tr('Push distance to cross'), w.resistance_readout,
                                    description=tr('Push farther at a screen edge before control switches.'),
                                    content=w.resistance_strip))
        sharing = section.add(_switch(w.same_checks['crossing']))
        attach_note(sharing, w.same_markers['crossing'])
        self.extracted_rows[w.resistance_module] = [row, sharing]

    def _way_home(self, section, mode):
        w = self.owner
        self._convert_module(w.way_home_module, exclude=(w.shake_home_switch, w.shake_sensitivity,
            w.home_pill_switch, w.escape_home_switch, w.escape_home_note,
            w.cursor_centering_label, w.cursor_centering_choice.view, w.cursor_centering_note,
            w.centre_pointer_on_leave_switch, w.centre_pointer_on_leave_note))
        row = section.add(_switch(w.shake_home_switch))
        well = row.add_well(ChildWell())
        self.shake_well = well
        well.add(OptionRow(tr('Shake sensitivity'), w.shake_sensitivity, child=True))
        w.shake_home_switch.toggled.connect(well.set_enabled)
        well.set_enabled(w.shake_home_switch.isChecked())
        section.add(w.way_home_module)
        home_pill = section.add(_switch(w.home_pill_switch))
        attach_note(home_pill, widgets.label(
            tr('Click Home to send input back to the computer it came from.'), 'note', wrap=True))
        escape_home = section.add(_switch(w.escape_home_switch))
        attach_note(escape_home, w.escape_home_note)
        w.cursor_centering_label.hide()
        centering_box = _column()
        centering_box.layout().addWidget(widgets.detach_widget(w.cursor_centering_choice.view))
        centering_box.layout().addWidget(widgets.detach_widget(w.cursor_centering_note))
        cursor_centering = mode.add(OptionRow(tr('Pointer landing'), content=centering_box))
        self.cursor_centering_row = cursor_centering
        centre_on_leave = mode.add(_switch(w.centre_pointer_on_leave_switch))
        attach_note(centre_on_leave, w.centre_pointer_on_leave_note)
        self.centre_pointer_on_leave_row = centre_on_leave
        self.extracted_rows[w.way_home_module] = [
            row, home_pill, escape_home, cursor_centering, centre_on_leave,
        ]

    def _shortcut(self, section):
        w = self.owner
        self._convert_module(w.shortcut_module, exclude=(w.same_markers['shortcut'], w.shortcut_tile,
            w.trigger_recorder, w.trigger_style_row, w.shortcut_target_row,
            w.shortcut_target_note, w.double_tap_row, w.style_hint))
        same = section.add(_switch(w.same_checks['shortcut']))
        attach_note(same, w.same_markers['shortcut'])
        row = section.add(OptionRow(content=w.shortcut_tile))
        well = row.add_well(ChildWell())
        self.shortcut_well = well
        well.add(OptionRow(tr('Switching key'), description=tr('Click, then press the key you want to use.'), content=w.trigger_recorder, child=True))
        well.add(OptionRow(content=w.trigger_style_row, child=True))
        target = _column()
        for control in (w.shortcut_target_row, w.shortcut_target_note):
            target.layout().addWidget(widgets.detach_widget(control))
        well.add(OptionRow(content=target, child=True))
        timing = _column()
        timing.layout().addWidget(w.double_tap_row)
        timing.layout().addWidget(w.style_hint)
        details = DisclosureRow(tr('Double-tap timing and switch order'), timing, nested=True)
        well.add(details)
        self.disclosures.append(details)
        details.button.toggled.connect(self.shown_changed)
        section.add(w.shortcut_module)
        w.shortcut_tile.toggled.connect(well.set_enabled)
        well.set_enabled(w.shortcut_tile.isChecked())
        self.extracted_rows[w.shortcut_module] = [same, row]

    def resistance_value(self, key):
        if not crossing_resistance.editable(key, self.owner._config):
            return None
        return self.resistance_settings["distances"].get(key, getattr(self.owner._config, "crossing_resistance_px", 120))

    def _save_resistance_selection(self):
        selected = tuple(key for key in self.resistance_selection if self.resistance_value(key) is not None)
        if not self.resistance_editing or not selected:
            return
        self.owner._profile_event(crossing_state.set_crossing_resistance, None,
                                  selected, self.edge_distance.value())

    def select_resistance(self, key, extend):
        if extend and self.resistance_value(key) is None:
            return
        self.selected_screen = None
        self._refresh_screen_editor()
        if extend:
            self.resistance_selection.symmetric_difference_update({key})
        else:
            self.resistance_selection = {key}
        self._refresh_resistance_editor()

    def _refresh_resistance_editor(self):
        atlas = self.owner.atlas_canvas
        config = self.owner._config
        self.resistance_settings = crossing_resistance.normalise(getattr(config, "crossing_resistance", None))
        same = self.resistance_settings["same"]
        self.same_resistance.setEnabled(config is not None and not self.owner._profile_remote())
        self.same_resistance.blockSignals(True)
        self.same_resistance.setChecked(same)
        self.same_resistance.blockSignals(False)
        self.resistance_editing = not same and not self.owner._profile_remote() and not atlas.read_only
        self.resistance_selection, caption = crossing_resistance.map_selection(
            self.resistance_selection, atlas.resistance_segments(), config)
        self.resistance_panel.setVisible(self.resistance_editing)
        self.resistance_value_row.setVisible(bool(self.resistance_selection))
        self.resistance_caption.setText(caption)
        if self.resistance_selection:
            self.edge_distance.setValue(min(self.resistance_value(key) for key in self.resistance_selection))
        atlas.update()

    def select_screen(self, machine, display):
        if (machine, display) != self.selected_screen:
            self._renaming_screen = False
        self.selected_screen = (machine, display) if machine is not None else None
        self._resolution_readback = None
        self.resistance_selection.clear()
        self.refresh_map_fixes()

    def begin_rename(self, machine, display):
        self.selected_screen = (machine, display)
        self._resolution_readback = None
        self._renaming_screen = True
        self.resistance_selection.clear()
        settings = self.owner._profile_settings()
        tile = self.owner.atlas_canvas.tiles.get(machine, {})
        self.rename_display_id = screen_names.hardware_id(tile, display)
        self.rename_profile_id = profiles.active_id(settings)
        number = identify_screens.display_numbers(tile).get(display, 1)
        default_name = tr("Screen {number}").format(number=number)
        current = profiles.screen_name(settings, machine, display, tile=tile)
        self.rename_field.setPlaceholderText(default_name)
        self.rename_field.setText(current)
        self.rename_hint.setText(tr("Leave blank to use {name}.").format(name=default_name))
        self.resolution_feedback.clear()
        self.resolution_feedback.hide()
        self.refresh_map_fixes()
        self.rename_field.setFocus(Qt.FocusReason.OtherFocusReason)
        self.rename_field.selectAll()

    def _open_screen_rename(self):
        if self.selected_screen is not None:
            self.begin_rename(*self.selected_screen)

    def _cancel_screen_rename(self):
        self._renaming_screen = False
        self.rename_row.hide()
        self.rename_hint.hide()
        self.resolution_feedback.clear()
        self.resolution_feedback.hide()

    def _save_screen_rename(self):
        if not self._renaming_screen or self.selected_screen is None:
            return
        machine, display = self.selected_screen
        text = self.rename_field.text()
        if screen_names.normalise_name(text) is None:
            self.resolution_feedback.show()
            self.resolution_feedback.setText(
                tr("Screen names can be up to {count} characters.").format(count=screen_names.MAX_NAME_LENGTH))
            return
        ok = self.owner._profile_event(crossing_state.set_screen_name, machine, display, text,
                                       stable_id=self.rename_display_id, expected_profile_id=self.rename_profile_id)
        if ok:
            self._renaming_screen = False
            self.rename_row.hide()
            self.rename_hint.hide()
            self.resolution_feedback.clear()
            self.resolution_feedback.hide()
            self.owner._reflect_ways()
        elif self._renaming_screen:
            self.resolution_feedback.show()
            self.resolution_feedback.setText(tr("Could not save that screen name."))

    def _save_screen_landing(self, index):
        if self.selected_screen is not None:
            self.owner._profile_event(crossing_state.set_screen_landing, self.selected_screen[1],
                                      self.landing_choice.itemData(index))

    def _selected_detected(self):
        if self.selected_screen is None:
            return None
        machine, display = self.selected_screen
        tile = self.owner.atlas_canvas.tiles.get(machine, {})
        return screen_sizes.detected(tile, display)

    def _apply_resolution(self):
        if self.selected_screen is None:
            return
        try:
            pixels = (int(self.resolution_width.text().strip()), int(self.resolution_height.text().strip()))
        except ValueError:
            pixels = ()
        detected = self._selected_detected()
        problem = screen_sizes.validate_custom_pixels(pixels, detected)
        if problem:
            self.resolution_feedback.show()
            self.resolution_feedback.setText(screen_sizes.feedback_message(problem, detected))
            return
        self._save_resolution(pixels)

    def _save_resolution(self, pixels):
        if self.selected_screen is None:
            return
        detected = self._selected_detected()
        outcome = self.owner._profile_event(crossing_state.set_screen_resolution, *self.selected_screen, pixels)
        if outcome:
            self.resolution_feedback.clear()
            self.resolution_feedback.hide()
            self._refresh_screen_editor()
        else:
            reason = getattr(self.owner, "_last_profile_event_reason", "") or "size_arrangement"
            self.resolution_feedback.show()
            self.resolution_feedback.setText(screen_sizes.feedback_message(reason, detected))

    def _refresh_screen_editor(self):
        atlas = self.owner.atlas_canvas
        machine, display = self.selected_screen or (None, None)
        tile = atlas.tiles.get(machine, {})
        visible = (bool(tile) and (display in tile.get("displays", {}) or not tile.get("displays"))
                   and machine not in atlas.shelf_ids
                   and not atlas.read_only and not self.owner._profile_remote())
        self.screen_panel.setVisible(visible)
        if not visible:
            self._renaming_screen = False
            self.rename_row.hide()
            self.rename_hint.hide()
            return
        settings = self.owner._profile_settings()
        if self._renaming_screen and profiles.active_id(settings) != self.rename_profile_id:
            self._cancel_screen_rename()
        manual = screen_sizes.saved_resolution(tile, display)
        detected = screen_sizes.detected(tile, display)
        status = tr("Custom") if manual else tr("Detected") if detected else tr("Resolution unavailable")
        screen_label = profiles.screen_label(settings, machine, display, tile=tile)
        self.screen_caption.setText(tr("{computer} · {screen} · {status}").format(
            computer=atlas.labels.get(machine, ""),
            screen=screen_label, status=status))
        self.resolution_auto.setEnabled(detected is not None)
        self.rename_row.setVisible(self._renaming_screen)
        self.rename_hint.setVisible(self._renaming_screen)
        readback = (machine, display, manual or detected)
        if readback != self._resolution_readback:
            self._resolution_readback = readback
            width, height = manual or detected or ("", "")
            self.resolution_width.setText(str(width))
            self.resolution_height.setText(str(height))
            self.resolution_feedback.clear()
            self.resolution_feedback.hide()
        self.landing_row.setVisible(machine == atlas._own_id() and display is not None)
        choices = getattr(self.owner._config, screen_options.LANDING, None)
        choice = choices.get(display, "") if isinstance(choices, dict) else ""
        self.landing_choice.setCurrentIndex(max(0, self.landing_choice.findData(choice)))

    def refresh_map_fixes(self):
        atlas = self.owner.atlas_canvas
        tiles = {peer: tile for peer, tile in atlas.tiles.items() if peer not in atlas.shelf_ids}
        local = not self.owner._profile_remote()
        own = atlas._own_id()
        overlap = local and ways.overlap_snap(tiles, own) is not None
        self._set_control_visible(self.overlap_fix, overlap)
        self._refresh_resistance_editor()
        self._refresh_screen_editor()
        if hasattr(self, "segment_bar"):
            self.segment_bar.refresh(self.owner._profile_settings())

    def _arrange(self, arranging):
        # Easy mode always keeps the cleaned-up Arrange map active on the main Crossing page.
        available = feature_ledger.is_available(self.owner.arrangement_module)
        self.arranging = bool(available)
        atlas = getattr(self.owner, "atlas_canvas", None)
        if atlas is not None:
            atlas.set_arranging(self.arranging)
            atlas.set_easy_mode(True)
        self.map_stage.setVisible(available)
        self._show_zone_editor(available)
        self.owner.atlas_canvas_hint.setVisible(available)
        self.map_stage_row.refresh_visibility()
        self.owner._refresh_crossing_tools()
        self.schedule_fit()

    def show_extras(self, showing):
        showing = bool(showing)
        if showing and self.showing_advanced_edges:
            self.showing_advanced_edges = False
            self.advanced_edges.hide()
        if showing == self.showing_extras:
            return
        self.cancel_recorders(self.main if showing else self.extras)
        if showing:
            self._main_scroll = self.scroll.verticalScrollBar().value()
            self.owner.shortcut_customiser.refresh()
        self.showing_extras = showing
        self._visible_keys = self.extra_keys if showing else self.main_keys
        self.main.setVisible(not showing)
        self.extras.setVisible(showing)
        self.refresh_states()
        self.layout().activate()
        self.scroll.column_fit.fit()
        value = 0 if showing else self._main_scroll
        def restore_scroll():
            self.scroll.verticalScrollBar().setValue(value)
            if showing:
                self.scroll.ensureWidgetVisible(self.back_button, 0, 12)
        QTimer.singleShot(0, self, restore_scroll)
        (self.back_button if showing else self.owner.crossing_extra_button).setFocus()

    def show_advanced_edges(self, showing):
        showing = bool(showing)
        if showing and self.showing_extras:
            self.showing_extras = False
            self.extras.hide()
        if showing == self.showing_advanced_edges:
            return
        self.cancel_recorders(self.main if showing else self.advanced_edges)
        if showing:
            self._main_scroll = self.scroll.verticalScrollBar().value()
            self.owner.crossing_zone_editor.refresh_context()
            self.owner._refresh_crossing_tools()
        self.showing_advanced_edges = showing
        self._visible_keys = self.advanced_keys if showing else self.main_keys
        self.main.setVisible(not showing)
        self.advanced_edges.setVisible(showing)
        self.refresh_states()
        self.layout().activate()
        self.scroll.column_fit.fit()
        value = 0 if showing else self._main_scroll
        def restore_scroll():
            self.scroll.verticalScrollBar().setValue(value)
            if showing:
                self.scroll.ensureWidgetVisible(self.advanced_back_button, 0, 12)
        QTimer.singleShot(0, self, restore_scroll)
        (self.advanced_back_button if showing else self.advanced_edges_button).setFocus()

    def natural_height(self):
        deck = (self.advanced_edges if self.showing_advanced_edges
                else self.extras if self.showing_extras else self.main)
        # The active deck's own floor participates in the complete page measurement.
        widgets.fit_height_for_width(self)
        return deck.heightForWidth(max(1, self.width()))

    def schedule_fit(self, *_args):
        self.scroll.column_fit.invalidate()

    def refresh_states(self):
        self.shake_well.set_enabled(self.owner.shake_home_switch.isChecked())
        self.shortcut_well.set_enabled(self.owner.shortcut_tile.isChecked())
        settings = self.owner._profile_settings()
        adv_on = profiles.advanced_edges_on(settings)
        explicit_advanced = (settings.get("crossing_own") or {}).get("advanced_edges") is True
        shared_custom = explicit_advanced and profiles.shared_desk_has_custom_zones(settings)
        has_custom = profiles.has_own_custom_zones(settings)
        self.advanced_edges_switch.blockSignals(True)
        try:
            self.advanced_edges_switch.setChecked(adv_on)
        finally:
            self.advanced_edges_switch.blockSignals(False)
        available = feature_ledger.is_available(self.owner.arrangement_module)
        shortcut_map_hidden = profiles.runtime_mode(settings) == 'shortcut' and not available
        self._set_control_visible(self.shortcut_map_hidden_view, shortcut_map_hidden)
        self._set_control_visible(self.advanced_active_banner_body, False)
        self._set_control_visible(self.upgrade_notice_banner_body, False)
        self._set_control_visible(self.shared_custom_banner_body, shared_custom)
        if getattr(self, 'action_legend_item', None) is not None:
            self._set_control_visible(self.action_legend_item, feature_flags.edge_actions_enabled())
        self._set_control_visible(self.reset_custom_zones_row, has_custom)
        self.reset_custom_zones_button.setEnabled(has_custom and not self.owner._profile_read_only())
        if hasattr(self, 'segment_bar'):
            self.segment_bar.refresh(settings)
        for row in self.module_rows:
            row.refresh_visibility()
        for panel, _, _, _ in self.sections.values():
            for row in panel.rows:
                if isinstance(row, OptionRow):
                    row.refresh_visibility()
        for key, control in self.capability_controls.items():
            if key != 'crossing-overview' and control.parentWidget() is not None:
                self._set_control_visible(control, feature_ledger.is_available(control))
        for original, rows in self.extracted_rows.items():
            row_available = feature_ledger.is_available(original)
            for row in rows:
                content = row.content_only if isinstance(row, OptionRow) else None
                self._set_control_visible(row, row_available and (content is None or not content.isHidden()))
        self._set_control_visible(self.vm_disclosure, feature_ledger.is_available(self.owner.display_peer_module))
        for panel, _, _, _ in self.sections.values():
            self._set_control_visible(panel, any(not row.isHidden() for row in panel.rows))
        ways = self.sections['ways'][0]
        ways.scope.setText(tr('Shared desk') if profiles.same_ways_on(settings) else tr('This PC'))
        title = tr("This PC's edges")
        if self.owner._profile_remote():
            name = self.owner._profile_machine_name(settings, self.owner._profile_machine())
            title = tr('Edges for {computer}').format(computer=name)
        ways.title.setText(title)
        self._set_control_visible(self.owner.crossing_zone_module, False)
        self._set_control_visible(self.owner.crossing_ledger, True)
        self.arranging = bool(available)
        self._set_control_visible(self.arrange_button, False)
        self._set_control_visible(self.advanced_edges_button, available)
        self._set_control_visible(self.sections['map'][0], available)
        self._set_control_visible(self.map_stage, available)
        self._show_zone_editor(available)
        self.map_stage_row.refresh_visibility()
        self.advanced_active_banner.refresh_visibility()
        self.upgrade_notice_banner.refresh_visibility()
        self.shared_custom_banner.refresh_visibility()
        self.shortcut_map_hidden_row.refresh_visibility()

    def _show_zone_editor(self, available):
        self._set_control_visible(self.owner.crossing_zone_editor, available and self.map_editor_row is not None)
        if self.map_editor_row is not None:
            self._set_control_visible(self.sections['advanced-zones'][0], available)
            self.map_editor_row.refresh_visibility()

    @staticmethod
    def _set_control_visible(control, visible):
        if control.isHidden() == visible:
            control.setVisible(visible)

    def select(self, key, reveal=True):
        if key in self.advanced_keys:
            self.show_advanced_edges(True)
        elif key in self.extra_keys:
            self.show_extras(True)
        else:
            self.show_advanced_edges(False)
            self.show_extras(False)
        super().select(key, reveal=reveal)
        if reveal and self._active_capability is not None and self._active_capability.key == key:
            parent = self._active_capability.controls.parentWidget()
            disclosures = []
            while parent is not None and parent is not self:
                if isinstance(parent, DisclosureRow):
                    disclosures.append(parent)
                parent = parent.parentWidget()
            for disclosure in reversed(disclosures):
                disclosure.set_open(True)

    def collapse_all(self):
        self.cancel_recorders()
        for row in self.disclosures:
            row.set_open(False)
        if self.showing_advanced_edges:
            self.show_advanced_edges(False)

    @theme.qt_override
    def hideEvent(self, event):
        self.collapse_all()
        QWidget.hideEvent(self, event)


def apply(owner, page_key, page):
    if page_key != 'crossing':
        return
    previous = owner.crossing_page
    scroll = previous.scroll
    column = scroll.column_fit.column
    # The legacy pinned-stage callbacks reparent the title and map after each resize.
    # This page has one scroller, so retire only those two route-local resize hooks.
    for root in (page, column):
        for hook in root.findChildren(QObject, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if type(hook).__name__ == '_OnResize':
                root.removeEventFilter(hook)
                hook._timer.stop()
                hook.deleteLater()
    # Some retained controls were extracted before this grouped page was built.
    previous.retire_observers()
    title = owner.crossing_title_controls.parentWidget()
    while title.parentWidget() is not page and title.parentWidget() is not column:
        title = title.parentWidget()
    purpose = owner.page_subtitles['crossing']
    for control in (title, purpose):
        control.setMinimumWidth(0)
        control.setMaximumWidth(16777215)
    for label in title.findChildren(QLabel):
        if label.property('vernier') == 'heading':
            label.setFont(theme.font(tokens.TYPE['page_title'], 600))
            widgets.set_role(label, 'grouped-page-title')
    layout = column.layout()
    layout.removeWidget(previous)
    previous.setParent(page)
    previous.hide()
    header = _column()
    header.layout().setSpacing(round(tokens.GROUPED['subtitle_gap']))
    header.layout().addWidget(widgets.detach_widget(title))
    header.layout().addWidget(widgets.detach_widget(purpose))
    header.layout().addWidget(widgets.detach_widget(owner.profile_indicators['crossing']))
    layout.insertWidget(0, header)
    grouped = GroupedCrossingPage(owner, previous)
    layout.addWidget(grouped)
    column.setProperty('grouped_page', True)
    inset = round(tokens.GROUPED['page_top'])
    layout.setContentsMargins(0, inset, 0, inset)
    layout.setSpacing(round(tokens.GROUPED['section_gap']))
    owner._grouped_crossing_legacy = (page, previous)
    owner.crossing_page = grouped
    owner._page_ledgers['crossing'] = grouped
    index = owner._page_indexes['crossing']
    owner.stack.removeWidget(page)
    page.layout().removeWidget(scroll)
    owner.stack.insertWidget(index, scroll)
    owner.crossing_scroll = scroll
    owner.crossing_deck_scroll = scroll
    owner.crossing_document = scroll
    grouped._arrange(True)
    scroll.column_fit.invalidate()
