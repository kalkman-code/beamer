"""Readiness uses native SettingsCards with one page scroller."""

from dataclasses import replace
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QScrollArea, QFrame, QPushButton
import widgets
import theme
import tokens
import pages_win
import platform_parts
from core.i18n import N_, tr
from core import first_setup, settings_sync
from grouped_settings import SectionPanel, OptionRow, ChildWell, GroupCaption, DisclosureRow, attach_note


class ReadinessPage(QWidget):
    def __init__(self, owner, groups, on_select):
        super().__init__()
        column = owner.page_subtitles['readiness'].parentWidget()
        column.setProperty('grouped_page', True)
        page_layout = column.layout()
        title = widgets.take_widget(page_layout)
        subtitle = widgets.take_widget(page_layout)
        header = QWidget()
        header.setProperty('vernier', 'plain')
        heading = QVBoxLayout(header)
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(round(tokens.GROUPED['subtitle_gap']))
        heading.addWidget(title)
        heading.addWidget(subtitle)
        page_layout.addWidget(header)
        self.setProperty("vernier", "plain")
        self._on_select = on_select
        self.owner = owner
        self._active_capability = None
        self._visible_keys = None
        self.always_open = True
        self._records = []
        self.sections = {}
        self.disclosures = []
        self.back_shortcut = QShortcut(QKeySequence("Alt+Left"), self)
        self.back_shortcut.activated.connect(self.collapse_all)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(round(tokens.GROUPED["section_gap"]))
        # The page fills a tall viewport; unaligned, its spare height went equally to each
        # panel and left an empty band under Permissions (MAP161f Qt 0200).
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        def section(key, title, scope, capability):
            result = SectionPanel(title, scope)
            layout.addWidget(result)
            self.sections[key] = result
            self._records.append((result, capability))
            return result

        capabilities = {cap.key: cap for _title, records in groups for cap in records}
        self.legacy_hosts = [cap.controls for cap in capabilities.values()]
        for host in self.legacy_hosts:
            widgets.detach_widget(host)
            host.setParent(self)
            host.hide()
        access = section("access", tr("Permissions"), tr("This PC"), capabilities["access"])
        from grouped_settings import StatusPill
        self.required_badge = StatusPill(widgets.label(tr('Required'), 'body'))
        # A jump to Permissions draws the heading outline out to the card inset.
        access.heading.insertSpacing(1, round(tokens.CARD_PADDING))
        access.heading.insertWidget(2, self.required_badge)
        self.firewall_state = widgets.label(tr(owner._firewall_readiness_label()), 'body')
        self.firewall_status = StatusPill(self.firewall_state)
        firewall_content = QWidget()
        firewall_content.setProperty("vernier", "plain")
        firewall_layout = QVBoxLayout(firewall_content)
        firewall_layout.setContentsMargins(0, 0, 0, 0)
        firewall_layout.setSpacing(round(tokens.GROUPED["subtitle_gap"]))
        firewall_layout.addWidget(widgets.detach_widget(owner.firewall_note))
        firewall_layout.addWidget(widgets.detach_widget(owner.firewall_button), 0, Qt.AlignmentFlag.AlignLeft)
        firewall = access.add(OptionRow(owner.firewall_module.eyebrow.text(), self.firewall_status,
                                        content=firewall_content,
                                        row_height=56))
        self.firewall_row = firewall
        if owner.permissions_module is not None:
            widgets.embed_card(owner.permissions_module)
            access.add(OptionRow(content=owner.permissions_module))
        self.secure_input_row = None
        secure_title = widgets.label(tr(N_("Secure desktop")), "body", wrap=False)
        secure_title.setFont(theme.font(tokens.TYPE["option"], 600))
        if owner.secure_input_settings is not None:
            content = QWidget()
            content.setProperty("vernier", "plain")
            column = QVBoxLayout(content)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(round(tokens.GROUPED["subtitle_gap"]))
            column.addWidget(secure_title)
            column.addWidget(widgets.detach_widget(owner.secure_input_settings))
            self.secure_input_row = access.add(OptionRow(content=content))
            self.secure_input_column = column
        elif owner._setup_platform() == "windows":
            # The portable build, or a build with SECURE_DESKTOP_SERVICE_ENABLED off, has no service.
            content = QWidget()
            content.setProperty("vernier", "plain")
            column = QVBoxLayout(content)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(round(tokens.GROUPED["subtitle_gap"]))
            note = widgets.label(tr(pages_win.SECURE_INPUT_UNAVAILABLE), "note", wrap=True)
            column.addWidget(secure_title)
            column.addWidget(note)
            self.secure_input_row = access.add(OptionRow(content=content))
            self.secure_input_column = column
        # Platform diagnostics (the Wayland clipboard and its native .deb or wl-clipboard advice) were
        # computed and logged but no page showed them.
        platform_note = QWidget()
        platform_note.setProperty("vernier", "plain")
        platform_column = QVBoxLayout(platform_note)
        platform_column.setContentsMargins(0, 0, 0, 0)
        platform_column.setSpacing(round(tokens.GROUPED["subtitle_gap"]))
        self.platform_summary = widgets.label("", "body", wrap=True)
        self.platform_summary.setFont(theme.font(tokens.TYPE["option"], 600))
        self.platform_detail = widgets.label("", "note", wrap=True)
        platform_column.addWidget(self.platform_summary)
        platform_column.addWidget(self.platform_detail)
        platform_note.hide()
        self.platform_note = platform_note
        self.platform_row = access.add(OptionRow(content=platform_note))
        again = QPushButton(tr(first_setup.RUN_AGAIN))
        again.clicked.connect(lambda: owner._run_setup_again())
        owner.setup_again_button = again
        setup_row = access.add(OptionRow(tr(pages_win.SETUP_TITLE), again))
        self.setup_row = setup_row
        owner.setup_again_note = widgets.label("", "note", wrap=True)
        owner.setup_again_note.hide()
        setup_row.reading.addWidget(owner.setup_again_note)
        access.add(GroupCaption(tr("Addresses")))
        title = owner.hide_switch.text()
        owner.hide_switch.setText("")
        owner.hide_switch.setAccessibleName(title)
        access.add(OptionRow(title, owner.hide_switch,
            tr("Hides every IP and hardware address in this window and the tray.")))

        connection = section("groups", tr("Connection"), tr("This PC"), capabilities["groups"])
        owner.status_heading.setFont(theme.font(tokens.TYPE["option"], 600))
        owner.location_readout.setFont(theme.font(tokens.TYPE["child"], 500))
        status_line = QWidget()
        status_line.setProperty("vernier", "plain")
        status_layout = QHBoxLayout(status_line)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.addWidget(widgets.detach_widget(owner.led))
        status_layout.addWidget(widgets.detach_widget(owner.status_heading), 1)
        status = connection.add(OptionRow(content=status_line))
        content = status.body.itemAt(status.body.count() - 1).widget().layout()
        content.addWidget(widgets.detach_widget(owner.status_detail))
        content.addWidget(widgets.detach_widget(owner.location_readout))
        widgets.embed_card(owner.input_module)
        owner.input_module.eyebrow.hide()
        connection.add(OptionRow(owner.input_module.eyebrow.text(), content=owner.input_module))

        group_panel = SectionPanel(tr("Computer group"), tr("Shared desk"))
        layout.addWidget(group_panel)
        self.sections["computer-group"] = group_panel
        self._records.append((group_panel, replace(capabilities["groups"], key="computer-group",
            title=tr("Computer group"), controls=group_panel, scope=tr("Shared desk"),
            outcome=tr("Invite, introduce or remove a computer."))))
        controls = owner.machines.groups
        group_panel.add(OptionRow(content=controls))
        controls.show()
        owner.groups_more = group_panel.add(DisclosureRow(tr("More"), widgets.detach_widget(controls.form)))
        owner.groups_more.button.setAccessibleName(tr("More group settings"))
        owner.machines.on_manage_groups = lambda: (owner._select_page("readiness"), self.select("computer-group"))
        pending_body = QWidget()
        pending_body.setProperty("vernier", "plain")
        old_pending = controls.pending
        controls.pending = QVBoxLayout(pending_body)
        controls.pending.setContentsMargins(0, 0, 0, 0)
        while old_pending.count():
            widget = widgets.take_widget(old_pending)
            if widget is not None:
                controls.pending.addWidget(widget)
        pending = group_panel.add(DisclosureRow(tr("Pending group requests"), pending_body))
        pending.reading.addWidget(widgets.detach_widget(controls.summary))
        self.request_summary = controls.summary
        self.pending_requests = controls.pending
        self.pending_disclosure = pending
        self.disclosures.append(pending)
        group_refresh = controls.refresh
        def refresh_groups(force=False):
            group_refresh(force)
            owner.groups_more.setVisible(not controls.form.isHidden())
            self.refresh_pending()
        controls.refresh = refresh_groups
        owner.groups_more.setVisible(not controls.form.isHidden())
        self.refresh_pending()
        controls.actions[0].setProperty("vernier", "primary")

        sharing = section("settings-sharing", tr("Settings sharing"), tr("Shared desk"), capabilities["settings-sharing"])
        title = owner.same_master_switch.text()
        owner.same_master_switch.setText("")
        owner.same_master_switch.setAccessibleName(title)
        master = sharing.add(OptionRow(title, owner.same_master_switch))
        master.reading.addWidget(widgets.detach_widget(owner.same_count))
        master.reading.addWidget(widgets.detach_widget(owner.same_warning_frame))
        well = ChildWell()
        owner.sharing_more = sharing.add(DisclosureRow(tr("More"), well))
        owner.sharing_more.button.setAccessibleName(tr("More sharing settings"))
        owner.same_table = well
        owner.same_table_layout = well.body
        for key in settings_sync.MASTER_GROUPS:
            widgets.set_role(owner.same_state_labels[key], 'grouped-child-muted')
            owner.same_state_labels[key].setStyleSheet('')
            row = well.add(OptionRow(tr(settings_sync.MASTER_LABELS[key]), owner.same_state_labels[key],
                                    tr(settings_sync.MASTER_DETAILS[key]), child=True))
            row.reading.addWidget(widgets.detach_widget(owner.same_home_buttons[key]))
            link = owner.same_home_buttons[key]
            # A text link under the row's words, not a bordered box half the card wide;
            # theme roles rather than a baked sheet so it follows appearance changes.
            link.setStyleSheet("")
            link.setFlat(True)
            widgets.set_role(link, "small")
            for label in link.findChildren(widgets.QLabel):
                label.setStyleSheet("")
                widgets.set_role(label, "note-live")
                font = label.font()
                font.setUnderline(True)
                label.setFont(font)
        # What the switch does in its present state reads with the switch, in its card.
        attach_note(master, owner.same_note)
        for view in (owner.same_old_note, owner.same_revert):
            sharing.add(OptionRow(content=view))
        actions = QWidget()
        actions.setProperty("vernier", "plain")
        line = QHBoxLayout(actions)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(widgets.detach_widget(owner.display_size_smaller))
        line.addWidget(widgets.detach_widget(owner.display_size_larger))
        line.addStretch(1)
        rule = QFrame()
        rule.setProperty("vernier", "commit")
        master.body.addWidget(rule)
        self.resize_row = OptionRow(tr("Screen size on the map"), owner.display_size_machine, content=actions)
        master.body.addWidget(self.resize_row)
        for panel, capability in self._records:
            capability.controls = panel
        self.refresh_states()

    def select(self, key, reveal=True):
        match = next(((section, capability) for section, capability in self._records
                      if capability.key == key), None)
        if match is None:
            return False
        section, self._active_capability = match
        self._on_select(key)
        if reveal:
            parent = self.parentWidget()
            while parent is not None and not isinstance(parent, QScrollArea):
                parent = parent.parentWidget()
            if parent is not None:
                parent.ensureWidgetVisible(section)
        return True

    def refresh_platform_note(self):
        """Show what platform_parts.readiness_diagnostics() holds; hide the row when it holds nothing."""
        diagnostics = [item for item in platform_parts.readiness_diagnostics().values()
                       if item.status == "unavailable"]
        if not diagnostics:
            self.platform_note.hide()
            return
        self.platform_summary.setText("\n".join(dict.fromkeys(tr(item.summary) for item in diagnostics)))
        self.platform_detail.setText("\n".join(tr(item.detail) for item in diagnostics))
        self.platform_note.show()

    def refresh_states(self):
        self.refresh_platform_note()
        self.required_badge.setVisible(not self.owner._grants_in())
        self.firewall_state.setText(tr(self.owner._firewall_readiness_label()))
        setup_open = self.owner._setup_open()
        setup_key = self.owner._setup_view.key if setup_open and self.owner._setup_view is not None else None
        self.setup_row.setVisible(not setup_open)
        self.firewall_row.setVisible(not (setup_key == "firewall"))
        secure_step = False
        if self.secure_input_row is not None:
            secure_step = setup_key == "secure_desktop" and self.owner.secure_input_settings is not None
            self.secure_input_row.setVisible(not secure_step)
            if self.owner.secure_input_settings is not None:
                if secure_step:
                    self.owner.setup_steps["secure_desktop"].layout().addWidget(
                        widgets.detach_widget(self.owner.secure_input_settings))
                elif self.secure_input_column.indexOf(self.owner.secure_input_settings) < 0:
                    self.secure_input_column.addWidget(widgets.detach_widget(self.owner.secure_input_settings))
        for section in self.sections.values():
            for row in section.rows:
                # While the setup card holds the secure input settings, their Readiness row stays
                # hidden: its own content check would show it again on every refresh, so it painted
                # on each idle tick and sat on the page beside the step.
                if isinstance(row, OptionRow) and not (secure_step and row is self.secure_input_row):
                    row.refresh_visibility()
        self.refresh_pending()

    def refresh_pending(self):
        # The chevron opens pending requests only; with none it would open an empty well.
        pending = self.pending_disclosure
        waiting = self.pending_requests.count() > 0
        if not waiting:
            pending.set_open(False)
        pending.button.setVisible(waiting)
        pending.setVisible(waiting or bool(self.request_summary.text()))

    def collapse_all(self):
        for disclosure in self.disclosures:
            disclosure.set_open(False)

    def refit(self):
        self.updateGeometry()
