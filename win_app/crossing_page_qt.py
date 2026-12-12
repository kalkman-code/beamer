"""Arrange the window's retained Crossing controls into two open decks."""

import weakref
from shiboken6 import isValid
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

import feature_ledger
import theme
import tokens
import widgets
from core import feature_flags, profiles
from core.i18n import tr


class CrossingPage(QWidget):
    def __init__(self, window, groups, scroll, on_select):
        super().__init__()
        self.owner, self.scroll, self.on_select = window, scroll, on_select
        self._natural_measurement = None
        self._measuring = False
        self.setProperty("vernier", "plain")
        self._records = [(None, capability) for _title, items in groups for capability in items]
        self._active_capability = None
        self.showing_extras = False
        self._main_scroll = 0
        self.sections = {}
        self.section_headers = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.main, self.extras = QWidget(), QWidget()
        for deck in (self.main, self.extras):
            deck.setProperty("vernier", "plain")
            body = QVBoxLayout(deck)
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(12)
            outer.addWidget(deck)
        self.extra_keys = {"crossing-profile", "desktop-actions", "desktop-shortcuts",
                           "desktop-permissions", "vm-display", "headless-screen", "linux-guidance"}
        self.main_keys = {capability.key for _, capability in self._records} - self.extra_keys
        self._visible_keys = self.main_keys
        w = window
        self.arranging = False
        self.arrange_button = widgets.ActionButton(tr("Arrange computers"))
        self.arrange_button.setCheckable(True)
        self.arrange_button.toggled.connect(self._arrange)
        self._section("mode", tr("How you cross"), True, w.crossing_mode_module)
        self._section("ways", "", True, w.profile_ledger_module, w.crossing_pair_button,
                      w.crossing_zone_editor, w.crossing_ledger, w.ways_explained,
                      w.crossing_wrap_module, w.crossing_wrap_summary, w.own_screens_module,
                      heading=w.profile_ledger_module.eyebrow)
        # Arrange computers sits in the Map card's heading once the grouped page is applied
        # (grouped_crossing_pages); this ungrouped page keeps it in the header.
        title_layout = w.crossing_title_controls.layout()
        title_layout.insertWidget(title_layout.indexOf(w.pause_button), self.arrange_button)
        self.precision_button = widgets.ActionButton(tr("Precision tools"))
        self.precision_button.setCheckable(True)
        self.precision_button.toggled.connect(self._precision)
        actions = QWidget()
        action_layout = QHBoxLayout(actions)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.addWidget(self.precision_button)
        action_layout.addStretch(1)
        self.sections["ways"][0].layout().insertWidget(4, actions)
        self.ways_help_body = w.ways_explained
        self.ways_help_body.hide()
        from grouped_settings import DisclosureRow
        self.custom_disclosures = []
        ways_layout = self.sections["ways"][0].layout()
        for name, title, detail, callback in (
                ("other_ways_button", tr("Crossing routes by computer"), w.crossing_ledger, self._other_ways),
                ("ways_help_button", tr("Crossing ways explained"), self.ways_help_body, self.ways_help_body.setVisible)):
            index = ways_layout.indexOf(detail)
            ways_layout.removeWidget(detail)
            group = DisclosureRow(title, detail)
            button = group.button
            button.toggled.connect(callback)
            setattr(self, name, button)
            group.setProperty("ledger_control_group", True)
            detail.setMaximumWidth(16777215)
            policy = detail.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
            detail.setSizePolicy(policy)
            ways_layout.insertWidget(index, group)
            self.custom_disclosures.append((group, button, detail))
        for button in (self.arrange_button, self.precision_button, self.other_ways_button, self.ways_help_button):
            button.toggled.connect(self._refit)
        w.crossing_zone_module.hide()
        self._section("back", tr("Getting back"), False, w.resistance_module,
                      w.way_home_module, w.home_chord_module, w.mouse_shortcuts_module)
        self._section("shortcut", tr("Switch with a shortcut"), False, w.shortcut_module)
        self._section("guard", tr("Protection"), False, w.fullscreen_hold_module, w.pointer_module)
        w.crossing_extra_button = widgets.ActionButton(tr("More"))
        w.crossing_extra_button.setToolTip(tr("More crossing settings"))
        w.crossing_extra_button.clicked.connect(lambda: self.show_extras(True))
        self.main.layout().addWidget(w.crossing_extra_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.back_button = widgets.ActionButton(tr("Back to Crossing"))
        self.back_button.clicked.connect(lambda: self.show_extras(False))
        self.extras.layout().addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        self._section("profiles", tr("Settings sharing"), True, w.profile_controls, extra=True)
        if feature_flags.BEAM_ENABLED:
            self._section("desktop-actions", tr("Desktop actions"), False, w.local_actions_module, extra=True)
        self._section("desktop-shortcuts", tr("Keyboard shortcuts"), False, w.shortcut_customiser, extra=True)
        if feature_flags.BEAM_ENABLED:
            self._section("desktop-permissions", tr("Desktop action permissions"), False,
                          w.local_actions_module.permissions_module, extra=True)
        self._section("vm-display", tr('VM screen'), False, w.display_peer_module,
                      w.headless_viewer_module, extra=True)
        self._section("linux-guidance", tr("Read Linux desktop guidance"), False, w.linux_tray_note, extra=True)
        for module in (w.crossing_mode_module, w.crossing_zone_module):
            module.eyebrow.hide()
        w.crossing_zone_editor.canvas.show()
        w.crossing_ledger.hide()
        w.profile_ledger_module.setProperty("vernier", "plain")
        self.extras.hide()
        self.refresh_states()
        self._observed = weakref.WeakSet()
        for widget in (self, *self.findChildren(QWidget)):
            widget.setProperty("_crossing_explicit_hidden", widget.isHidden())
            self._observed.add(widget)
            widget.installEventFilter(self)

    def retire_observers(self):
        if getattr(self, '_retired', False):
            return
        self._retired = True
        # ChildAdded can expose a temporary base wrapper that vanishes from the WeakSet.
        # Recover its live target before controls leave these construction roots.
        roots = [self, self.scroll, self.owner,
                 getattr(self.owner, 'crossing_scroll', None),
                 getattr(self.owner, '_zoom_content', None),
                 getattr(self.owner, 'crossing_document', None), *self._observed]
        targets, seen = [], set()
        for root in roots:
            if not isinstance(root, QObject) or not isValid(root):
                continue
            for watched in (root, *root.findChildren(QObject)):
                if isValid(watched) and id(watched) not in seen:
                    seen.add(id(watched))
                    targets.append(watched)
        for watched in targets:
            watched.removeEventFilter(self)
        self._observed.clear()

    @theme.qt_override
    def eventFilter(self, watched, event):
        if getattr(self, '_retired', False):
            return False
        kind = event.type()
        if kind == QEvent.Type.ChildAdded:
            child = event.child()
            if isinstance(child, QWidget):
                child.setProperty("_crossing_explicit_hidden", child.isHidden())
            self._observed.add(child)
            child.installEventFilter(self)
        if self._measuring:
            return False
        changed = kind in (QEvent.Type.ChildAdded, QEvent.Type.ChildRemoved)
        if isinstance(watched, QWidget):
            if kind in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
                hidden = watched.isHidden()
                changed |= watched.property("_crossing_explicit_hidden") != hidden
                watched.setProperty("_crossing_explicit_hidden", hidden)
            elif kind == QEvent.Type.LayoutRequest:
                if watched is not self and not watched.isVisibleTo(self):
                    return False
                hint = str(feature_ledger.CapabilityLedgerPage._content_size_hint(watched))
                changed |= watched.property("_crossing_layout_hint") != hint
                watched.setProperty("_crossing_layout_hint", hint)
        if changed:
            self.schedule_fit()
        return False

    def attach_map(self, stage, map_controls):
        self.map_stage = stage
        editor = self.owner.crossing_zone_editor
        from crossing_ledger import _Flow
        tools = widgets.Card("well", editor)
        tools.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.mapping_tools = tools
        controls = QWidget()
        controls.setProperty("vernier", "plain")
        tools.body.addWidget(controls)
        flow = _Flow(controls, gap=8)
        primary = QWidget()
        primary.setProperty("vernier", "plain")
        segment = QHBoxLayout(primary)
        segment.setContentsMargins(0, 0, 0, 0)
        segment.setSpacing(0)
        for tool in ("select",):
            button = self.owner.crossing_tool_buttons[tool]
            button.setProperty("map_segment", tool)
            segment.addWidget(widgets.detach_widget(button))
        flow.addWidget(primary)
        secondary = QWidget()
        secondary.setProperty("vernier", "plain")
        actions = _Flow(secondary, gap=8)
        for tool in ("clear", "reset", "draw", "redraw"):
            button = self.owner.crossing_tool_buttons[tool]
            button.setProperty("vernier", "map_action")
            actions.addWidget(widgets.detach_widget(button))
        flow.addWidget(secondary)
        self.mapping_tools_layout = flow
        self.map_controls = map_controls
        self.map_controls_layout = map_controls.layout()
        editor.layout().removeWidget(editor.canvas)
        editor.layout().insertWidget(0, editor.canvas)
        editor.layout().insertWidget(1, tools)
        ways_layout = self.sections["ways"][0].layout()
        ways_layout.removeWidget(editor)
        self.main.layout().insertWidget(0, editor)
        mode = self.sections["mode"][0]
        self.main.layout().removeWidget(mode)
        self.main.layout().insertWidget(2, mode)
        widgets.detach_widget(self.owner.profile_note)
        self.main.layout().insertWidget(0, self.owner.profile_note)
        self.precision_button.hide()
        vm = self.owner.display_peer_module
        self.sections["ways"][0].layout().insertWidget(self.sections["ways"][0].layout().count() - 2, widgets.detach_widget(vm))
        self.extra_keys.remove("vm-display")
        self.main_keys.add("vm-display")
        vm.setVisible(True)
        self._arrange(self.arranging)
        widgets.order_tab_groups([self.main, self.extras])

    def _arrange(self, arranging):
        self.arranging = bool(arranging)
        if hasattr(self, "map_stage") and self.arranging != getattr(self, "_tools_in_stage", False):
            source = self.owner.crossing_zone_editor.layout() if self.arranging else self.map_stage.layout()
            target = self.map_stage.layout() if self.arranging else self.owner.crossing_zone_editor.layout()
            source.removeWidget(self.mapping_tools)
            target.insertWidget(0 if self.arranging else 1, self.mapping_tools)
            self._tools_in_stage = self.arranging
        if self.arranging:
            self.owner._set_crossing_tool("select")
        elif getattr(self.owner, "crossing_page", None) is self:
            selected = next((tool for tool, button in self.owner.crossing_tool_buttons.items()
                             if button.isChecked()), "select")
            self.owner._set_crossing_tool(selected)
        if hasattr(self, "map_stage"):
            self.map_stage.setVisible(self.arranging)
            self.owner.atlas_canvas_hint.setVisible(self.arranging)
            self.owner.crossing_zone_editor.setVisible(not self.arranging)
        self.arrange_button.setText(tr("Done arranging") if self.arranging else tr("Arrange computers"))
        if hasattr(self.owner, "crossing_tool_buttons"):
            self.owner._refresh_crossing_tools()
        if hasattr(self, "_fit_map_stage"):
            self._fit_map_stage()
        self.schedule_fit()

    def _other_ways(self, showing):
        self.owner.crossing_ledger.setVisible(showing)
        self.schedule_fit()

    def _precision(self, showing):
        self.owner.crossing_zone_editor.precision_controls.setVisible(showing)
        if not showing and hasattr(self.owner, "crossing_tool_buttons"):
            self.owner._set_crossing_tool("select")
        self.schedule_fit()

    def _refit(self, _checked):
        # Visibility changes do not resize the scroll area watched by ColumnFit.
        self.schedule_fit()

    def _section(self, key, title, shared, *controls, heading=None, extra=False):
        section = widgets.Card()
        body = section.body
        body.setSpacing(8)
        header = QWidget()
        header.setProperty("vernier", "rack")
        header.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        head = QHBoxLayout(header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        heading = heading if heading is not None else widgets.label(title, "body", wrap=True)
        heading.setFont(theme.font(tokens.TYPE["body"], 700))
        head.addWidget(widgets.detach_widget(heading), 1)
        scope = widgets.Eyebrow(tr("Shared desk") if shared else tr('This computer'))
        scope.setToolTip(tr('Shared with every computer on this desk.') if shared
                         else tr('This computer only.'))
        head.addWidget(scope, 0, Qt.AlignmentFlag.AlignRight)
        body.addWidget(header)
        for control in controls:
            if isinstance(control, widgets.Card):
                control.setProperty('vernier', 'plain')
                QVBoxLayout.setContentsMargins(control.body, 0, 0, 0, 0)
            body.addWidget(widgets.detach_widget(control))
        rule = QFrame()
        rule.setFrameShape(QFrame.Shape.HLine)
        body.addWidget(rule)
        (self.extras if extra else self.main).layout().addWidget(section)
        self.sections[key] = (section, heading, scope, controls)
        self.section_headers[key] = header

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        for key, header in self.section_headers.items():
            row = header.layout()
            required = sum(row.itemAt(index).widget().sizeHint().width() for index in range(row.count()))
            scope = self.sections[key][2]
            scope.setVisible(header.width() >= required + 24 + row.spacing() * (row.count() - 1))

    def refresh_states(self):
        for _, capability in self._records:
            if (capability.key != "crossing-overview"
                    and capability.controls is not self.owner.profile_ledger_module):
                visible = feature_ledger.is_available(capability.controls)
                if capability.controls.isHidden() == visible:
                    capability.controls.setVisible(visible)
        self.sections["ways"][2].setText(
            tr("Shared desk") if profiles.same_ways_on(self.owner._profile_settings()) else tr('This computer'))
        if hasattr(self, "other_ways_button"):
            self.owner.crossing_ledger.setVisible(self.other_ways_button.isChecked())
        self.owner.crossing_zone_module.hide()
        profile = self.owner.profile_ledger_module
        profile.setVisible(any(item.widget() is not None and not item.widget().isHidden()
                               and item.widget().sizeHint().height() > 0
                               for item in (profile.body.itemAt(index) for index in range(profile.body.count()))))
        for section, _heading, _scope, controls in self.sections.values():
            visible = any(not control.isHidden() for control in controls)
            if section.isHidden() == visible:
                section.setVisible(visible)

    def cancel_recorders(self, deck=None):
        root = deck or self
        for recorder_type in (widgets.InputRecorder, widgets.JumpKeyRecorder):
            for recorder in root.findChildren(recorder_type):
                recorder.cancel()
        if root is self or root is self.main:
            self.owner.crossing_ledger.cancel_recording()

    def natural_height(self):
        deck = self.extras if self.showing_extras else self.main
        width = max(1, self.width())
        last = self._natural_measurement
        if last is not None and last[:2] == (deck, width):
            return last[2]
        self._measuring = True
        try:
            widgets.fit_height_for_width(deck)
            height = deck.heightForWidth(width)
            for widget in (self, *self.findChildren(QWidget)):
                widget.setProperty("_crossing_explicit_hidden", widget.isHidden())
                # Hidden content is measured again when it shows (ShowToParent schedules a fit);
                # snapshotting it too doubled Crossing's first show.
                if widget is self or widget.isVisibleTo(self):
                    widget.setProperty("_crossing_layout_hint", str(
                        feature_ledger.CapabilityLedgerPage._content_size_hint(widget)))
            self._natural_measurement = (deck, width, height)
            return height
        finally:
            self._measuring = False

    def schedule_fit(self):
        self._natural_measurement = None
        self.scroll.column_fit.invalidate()

    def shown_changed(self, *_args):
        """A disclosure opened or shut, and nothing else changed."""
        self._natural_measurement = None
        self.scroll.column_fit.invalidate(shown_only=True)

    def show_extras(self, showing):
        showing = bool(showing)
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

    def select(self, key, reveal=True):
        capability = next((capability for _, capability in self._records if capability.key == key), None)
        if capability is None:
            return
        self.show_extras(key in self.extra_keys)
        if reveal and key == "crossing-overview":
            self.arrange_button.setChecked(True)
        self._active_capability = capability
        self.on_select(key)
        if reveal and key != "crossing-overview":
            QTimer.singleShot(0, self, lambda: self.scroll.ensureWidgetVisible(capability.controls, 0, 12))
