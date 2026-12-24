"""Move retained editors to their task homes; SettingsFilter owns navigation."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget
from core import peerlist
from core import feature_flags
from core.audio_page_model import HEAR
from core.i18n import N_, tr
from grouped_settings import SectionPanel, OptionRow, GroupCaption, DisclosureRow, attach_note
import platform_parts
import pages_win
import tokens
import widgets


def _computer_ledger(owner):
    """The existing grouped ledger contract, over Computers' retained section panels."""
    from grouped_remaining_pages import _Page
    class ComputerPage(_Page):
        def __init__(self):
            QWidget.__init__(self)
            self.setProperty('vernier', 'plain')
            self._active_capability = None
            self._visible_keys = None
            self._records, self.sections = [], {}
            self.disclosures = [owner._page_ledgers['readiness'].pending_disclosure]
            self.pending_disclosure = self.disclosures[0]
            self.disclosures.extend((owner.groups_more, owner.sharing_more, owner.connection_more))
            self._search_targets = {}
            self.always_open = True
            self.back_shortcut = QShortcut(QKeySequence('Alt+Left'), self)
            self.back_shortcut.setEnabled(False)
            def selected(key):
                if key == 'connection':
                    owner.connection_more.set_open(True)
                owner._ledger_page_selected('computers', key)

            self._on_select = selected
            body = QVBoxLayout(self)
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(round(tokens.GROUPED['section_gap']))
            column = owner.stack.widget(owner._page_indexes['computers']).column_fit.column.layout()
            panels = [column.itemAt(index).widget() for index in range(column.count())
                      if isinstance(column.itemAt(index).widget(), SectionPanel)]
            keys = {id(root): key for (page, key), (root, _title) in owner.settings_destinations.items()
                    if page == 'computers'}
            single = getattr(owner, 'single_machine_module', None)
            single_panel = next((panel for panel in panels if single is not None and panel.isAncestorOf(single)), None)
            for index, panel in enumerate(panels):
                if panel is single_panel:
                    module = owner.machine_name_module
                    reading = QVBoxLayout()
                    reading.setContentsMargins(module.link_gutter, 0, 0, 0)
                    reading.addWidget(widgets.detach_widget(single))
                    module.body.addLayout(reading)
                    # Detach first: a bare setParent drops the column's item behind PySide's back.
                    widgets.detach_widget(panel).setParent(self)
                    panel.hide()
                    continue
                key = keys.get(id(panel)) or ('paired' if panel.isAncestorOf(owner.machines)
                    else 'this-computer' if panel.isAncestorOf(owner.machine_name_module) else f'computer-info-{index}')
                body.addWidget(widgets.detach_widget(panel))
                capability = owner._capability(key, panel.title.text(), panel, lambda: '',
                                               '', '', 'network', lambda: '', localised_state=True)
                self.sections[key] = panel
                self._records.append((panel, capability))
            column.insertWidget(1, self)
    ledger = ComputerPage()
    owner._page_ledgers['computers'] = ledger
    owner._capability_ledgers.append(ledger)


def link(owner, caption, page, section, *, elide=False, **context):
    button_type = widgets.ElidingActionButton if elide else widgets.ActionButton
    button = button_type(tr(caption) + ' ›')
    button.setMinimumWidth(0)
    button.setProperty('settings_link', True)
    button.setAccessibleName(button.text())
    destination = next((tr(name) for key, name, _purpose in pages_win.PAGES if key == page), tr('App'))
    button.setAccessibleDescription(tr('Open {page} settings').format(page=destination))
    button.setProperty('settings_page', page)
    button.setProperty('settings_section', section)
    button.clicked.connect(lambda: owner.settings_filter.navigate(page, section, **context))
    if hasattr(owner, 'settings_filter'):
        button.installEventFilter(owner.settings_filter)
    return button


def apply(owner):
    destinations = owner.settings_destinations = {}

    def register(page, section, root, title):
        destinations[page, section] = root, tr(title)
        return root

    def section(page, key, title, *controls):
        panel = SectionPanel(tr(title))
        if page == 'app':
            ledger = owner._page_ledgers[page]
            ledger.layout().insertWidget(1, panel)
            sections = list(ledger.sections.items())
            first_panel = sections[0][1]
            section_index = max(index for index, (_key, root) in enumerate(sections)
                                if root is first_panel) + 1
            sections.insert(section_index, (key, panel))
            ledger.sections = dict(sections)
            capability = owner._capability(key, tr(title), panel, lambda: '',
                                           '', '', 'network', lambda: '', localised_state=True)
            record_index = max(index for index, (root, _capability) in enumerate(ledger._records)
                               if root is first_panel) + 1
            ledger._records.insert(record_index, (panel, capability))
        else:
            layout = owner.stack.widget(owner._page_indexes[page]).column_fit.column.layout()
            layout.insertWidget(max(0, layout.count() - 1), panel)
        for control in controls:
            panel.add(OptionRow(content=control))
            control.show()
        return register(page, key, panel, title)

    computers = owner.stack.widget(owner._page_indexes['computers'])
    register('computers', 'paired', owner.machines, N_('Paired computers'))
    register('computers', 'pairing', owner.machines.pair_button, N_('Pair a computer'))
    register('computers', 'this-computer', owner.machine_name_module, N_('This computer'))
    owner.machines.settings_owner = owner
    connection = section('computers', 'connection', N_('Connection'))
    readiness = owner._page_ledgers['readiness']
    access = readiness.sections['access']
    privacy = next(row for row in access.rows if getattr(row, 'control', None) is owner.hide_switch)
    access.rows.remove(privacy)
    connection.add(privacy)
    connection.add(OptionRow(content=owner.overview_page.connection_details))
    # The old caption has no control left beneath it.
    for caption in list(access.rows):
        if isinstance(caption, GroupCaption) and caption.label.text() == tr('Addresses'):
            access.rows.remove(caption)
            widgets.detach_widget(caption)
            caption.setParent(readiness)
            caption.hide()
    status = readiness.sections['groups']
    status_row = status.rows.pop(0)
    details = QWidget()
    details.setProperty('vernier', 'plain')
    network = QVBoxLayout(details)
    network.setContentsMargins(0, 0, 0, 0)
    for control in (owner.connection_module, owner.round_trip_row, status_row):
        network.addWidget(widgets.detach_widget(control))
        control.show()
    network.addWidget(OptionRow(content=owner.redirect_note))
    owner.wayland_send_note.setText(tr('On Wayland the desktop lets input go to another computer only when the pointer pushes through an edge.'))
    network.addWidget(OptionRow(content=owner.wayland_send_note))
    owner.connection_more = connection.add(DisclosureRow(tr('More'), details))
    owner.connection_more.button.setAccessibleName(tr('More connection settings'))
    connection.add(link(owner, N_('Fix permissions in Readiness'), 'readiness', 'permissions'))
    # Preserve the Windows administrator restart/consent path in Permissions.
    if hasattr(owner, 'admin_switch'):
        owner.admin_switch.setAccessibleName(owner.admin_switch.text())
        admin = access.add(OptionRow(owner.admin_switch.text(), owner.admin_switch,
                                    row_height=64))
        attach_note(admin, owner.admin_note)
        admin.reading.addWidget(widgets.detach_widget(owner.admin_restart), 0, Qt.AlignmentFlag.AlignLeft)
        owner.admin_restart.setVisible(owner._admin_limited and not owner._admin_reason)
        owner.admin_switch.setText('')
    input_row = next(row for row in status.rows if row.isAncestorOf(owner.input_module))
    status.rows.remove(input_row)
    widgets.detach_widget(input_row)
    input_row.setParent(readiness)
    input_row.hide()
    status.title.setText(tr('Setup checks'))
    for panel, capability in readiness._records:
        if panel is status:
            capability.title = tr('Setup checks')
    status.add(OptionRow(content=owner.send_hint))
    actions = QWidget()
    actions.setProperty('vernier', 'plain')
    action_layout = QVBoxLayout(actions)
    action_layout.setContentsMargins(0, 0, 0, 0)
    action_layout.setSpacing(4)
    for text, page, section_name in (
        (N_('Check connection in Computers'), 'computers', 'connection'),
        (N_('Change startup in App'), 'app', 'startup'),
        (N_('Review pending requests in Computers'), 'computers', 'groups/pending'),
    ):
        button = link(owner, text, page, section_name)
        button.setProperty('vernier', 'small-link')
        action_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
    status.add(OptionRow(content=actions))
    for key, title, destination in (('computer-group', N_('Computer group'), 'groups'),
                                     ('settings-sharing', N_('Settings sharing'), 'settings-sharing')):
        panel = readiness.sections.pop(key)
        readiness.layout().removeWidget(panel)
        readiness._records = [(row, cap) for row, cap in readiness._records if row is not panel]
        layout = computers.column_fit.column.layout()
        layout.insertWidget(layout.count() - 1, panel)
        register('computers', destination, panel, title)
    owner.machines.on_manage_groups = lambda: owner.settings_filter.navigate('computers', 'groups')
    register('computers', 'groups/pending', readiness.pending_disclosure, N_('Shared desk requests'))
    register('readiness', 'permissions', access, N_('Permissions'))
    register('readiness', 'setup', status, N_('Setup checks'))

    # Reuse the existing Crossing sections. Map canvas, dimensions and arrangement stay untouched.
    crossing = owner.crossing_page
    for key, old, title in (('map', 'map', N_('Map')), ('getting-back', 'back', N_('Getting back')),
                             ('switching', 'shortcut', N_('Switching shortcuts')), ('protection', 'guard', N_('Protection')),
                             ('desktop-actions', 'desktop-actions', N_('Desktop actions')), ('profiles', 'profiles', N_('Saved crossing routes')),
                             ('vm-screen', 'vm-display', N_('Cross into a virtual machine')),
                             ('other-controls', 'ways', N_('Crossing routes by computer'))):
        if old not in crossing.sections:
            continue
        register('crossing', key, crossing.sections[old][0], title)
    register('crossing', 'advanced-edges', crossing.advanced_edges_row, N_('Advanced edges'))
    size = readiness.resize_row
    widgets.detach_widget(size)
    display_size = crossing.sections['display-size'][0].add(size)
    display_size.show()
    crossing.sections['display-size'][0].show()
    register('crossing', 'map/display-size', size, N_('Screen size on the map'))
    display_size.reading.addWidget(widgets.label(tr('Choose a screen to resize on the map. Its actual resolution stays the same.'), 'body', wrap=True))
    inputs = owner.features_page
    protection = inputs.sections['protection']
    fullscreen = inputs.fullscreen_row
    protection.rows.remove(fullscreen)
    crossing.sections['guard'][0].add(fullscreen)
    fullscreen.setVisible(not platform_parts.WAYLAND)
    crossing.sections['guard'][0].add(OptionRow(content=owner.wayland_crossing_note))
    protection.add(link(owner, N_('Switch with a shortcut in Crossing'), 'crossing', 'switching'))
    protection.add(link(owner, N_('Keyboard shortcuts in App'), 'app', 'keyboard-shortcuts'))
    protection.add(link(owner, N_('Change crossing protection in Crossing'), 'crossing', 'protection'))
    protection.show()
    inputs._records = [(row, cap) for row, cap in inputs._records if cap.key != 'fullscreen-hold']
    register('features', 'input-mode', inputs.sections['sending'], N_('Input to send'))
    register('features', 'keyboard/key-routes', inputs.media_row, N_('Media keys'))
    inputs.sections['media'].add(link(owner, N_('Route sound in Audio'), 'audio', 'routing-status'))

    design = owner._page_ledgers['design']
    frame = design.frame_rate
    owner.frame_rate_choice.view.show()
    register('design', 'frame-rate', frame, N_('Animation frame rate'))
    design._records.append((frame, owner._capability('frame-rate', tr('Animation frame rate'), frame,
        owner._frame_rate_name, tr('This computer'), tr('Animation frame rate'), 'design', owner._frame_rate_name,
        localised_state=True)))
    for key, old, title in (('styles', 'animation-styles', N_('Animation styles')), ('on-screen', 'on-screen-rate', N_('On-screen animation')),
                             ('artwork', 'colour-palette', N_('Artwork, colour and timing'))):
        register('design', key, design.sections[old], title)
    register('design', 'preview', design.preview, N_('Selected animation'))
    register('design', 'sharing', design.sharing, N_('Shared design'))
    register('design', 'shuffle', design.sections['shuffle'], N_('Shuffle crossing animations'))
    owner.design_appearance_link.setText(tr('Change window appearance in App') + ' ›')
    owner.design_appearance_link.clicked.disconnect()
    owner.design_appearance_link.clicked.connect(lambda: owner.settings_filter.navigate('app', 'this-window/appearance'))
    owner.design_appearance_link.setProperty('settings_page', 'app')
    owner.design_appearance_link.setProperty('settings_section', 'this-window/appearance')
    owner.design_target_header.layout().addWidget(link(owner, N_('Open the crossing map'), 'crossing', 'map'),
                                                  0, Qt.AlignmentFlag.AlignLeft)
    crossing.sections['back'][0].add(link(owner, N_('Change shake animation in Design'), 'design', 'styles', moment='shake'))
    for page, panel, group in (('crossing', crossing.sections['profiles'][0], 'ways'),
                               ('crossing', crossing.sections['back'][0], 'crossing'),
                               ('crossing', crossing.sections['shortcut'][0], 'shortcut'),
                               ('computers', owner.machine_name_module, 'names')):
        cue = link(owner, N_('Manage settings sharing'), 'computers', 'settings-sharing', group=group)
        if hasattr(panel, 'add'):
            panel.add(cue)
            if panel is crossing.sections['shortcut'][0]:
                crossing.extracted_rows[owner.shortcut_module].append(cue)
        else:
            # Let the module use the enclosing card's gutter so the link background
            # has room for its padding without shifting the other rows or clipping the fill.
            host = panel.parentWidget().layout()
            margins = host.contentsMargins()
            panel.link_gutter = min(margins.left(), tokens.LINK_PADDING[0] + 2)
            host.setContentsMargins(margins.left() - panel.link_gutter, margins.top(),
                                    margins.right(), margins.bottom())
            reading = QVBoxLayout()
            reading.setContentsMargins(panel.link_gutter, 0, 0, 0)
            reading.setSpacing(panel.body.spacing())
            while panel.body.count():
                reading.addItem(panel.body.takeAt(0))
            panel.body.addLayout(reading)
            panel.body.addWidget(cue)
    homes = {'ways': ('crossing', 'profiles'), 'crossing': ('crossing', 'getting-back'),
             'shortcut': ('crossing', 'switching'), 'design': ('design', 'sharing'), 'names': ('computers', 'this-computer')}
    for group, button in owner.same_home_buttons.items():
        if group not in homes:
            continue
        page, target = homes[group]
        button.clicked.disconnect()
        button.clicked.connect(lambda _=False, page=page, target=target: owner.settings_filter.navigate(page, target))
        button.setProperty('settings_page', page)
        button.setProperty('settings_section', target)
    app = owner._page_ledgers['app']
    register('app', 'this-window', app.sections['appearance'], N_('This window'))
    register('app', 'this-window/appearance', owner.appearance_choice.view, N_('Appearance'))
    register('app', 'startup', app.sections['startup'], N_('Startup and window'))
    register('app', 'support', app.sections['support'], N_('Support'))
    owner.parity_button.clicked.disconnect()
    owner.parity_button.clicked.connect(lambda: owner.settings_filter.navigate('parity', 'comparison'))
    owner.parity_back.clicked.disconnect()
    owner.parity_back.setText(tr('Back to App'))
    owner.parity_back.clicked.connect(lambda: owner.settings_filter.back()
        if owner.settings_filter._history else owner._select_page('app'))
    register('parity', 'comparison', owner.parity_back, N_('What works where'))
    if feature_flags.PHONE_FEATURES:
        mobile = owner.mobile_page
        register('mobile', 'phones', mobile.pair_button, N_('Phones'))
        register('mobile', 'phones/pairing', mobile.pair_button, N_('Pair a phone'))
        register('mobile', 'phone-zone', mobile.phone_zone_enabled, N_('Phone zone'))
        mobile.transfers_link = link(owner, N_('View offers in Transfers'), 'transfers', 'receiving')
        mobile.layout().addWidget(mobile.transfers_link)
        mobile.refresh()
    transfers = owner._page_ledgers['transfers']
    register('transfers', 'clipboard', transfers.sections['clipboard'], N_('Clipboard'))
    register('transfers', 'receiving', transfers.sections['file-receiving'], N_('Receiving'))
    if feature_flags.PHONE_FEATURES:
        transfers.sections['file-sending'].add(link(owner, N_('Pair a phone in Mobile'), 'mobile', 'phones/pairing'))
        transfers.sections['pinned-portal'].add(link(owner, N_('Phone zone in Mobile'), 'mobile', 'phone-zone'))
    if hasattr(owner, 'audio_page'):
        audio = owner.audio_page
        if audio.switch_panel is None:
            register('audio', 'routing-status', audio.automatic, N_('Hear the computer you control'))
        else:
            register('audio', 'routing-status', audio.switch_panel, N_('Audio switch'))
        register('audio', 'hear-controlled', audio.automatic.toggle, HEAR)
        register('audio', 'output-device', audio.output_panel, N_('Output device'))
        register('audio', 'microphone', audio.mic_panel, N_('Share microphone'))
        route_media = link(owner, N_('Route media keys'), 'features', 'keyboard/key-routes')
        route_media.setProperty('link_tone', 'signal')
        audio.add_media_link(route_media)
    owner.crossing_pair_button.clicked.disconnect()
    owner.crossing_pair_button.clicked.connect(lambda: owner.settings_filter.navigate('computers', 'pairing'))
    owner.atlas_canvas.begin_rename = lambda peer: owner.settings_filter.navigate('computers', 'paired', peer=peer)
    owner.atlas_canvas.on_leave_out = lambda peer, _on: owner.settings_filter.navigate('computers', 'paired', peer=peer)
    owner.atlas_canvas.on_cycle = lambda peer, _on: owner.settings_filter.navigate('computers', 'paired', peer=peer)
    owner.atlas_canvas.set_cycle = owner.atlas_canvas.on_cycle
    # Setup remains an ordered checklist. Its actions reveal the existing owners.
    owner.setup_pair.clicked.disconnect()
    owner.setup_pair.clicked.connect(lambda: owner.settings_filter.navigate('computers', 'pairing'))
    owner.setup_nearby.hide()
    for direction, (_, retry) in owner.setup_permission_rows.items():
        retry.clicked.disconnect()
        if direction == "capture":
            retry.setText(tr("Open permissions to send input ›"))
            retry.setToolTip(tr("Requests access to capture keyboard and pointer input."))
        else:
            retry.setText(tr("Open permissions to receive input ›"))
            retry.setToolTip(tr("Requests access to receive keyboard and pointer control."))
        retry.clicked.connect(lambda: owner.settings_filter.navigate("readiness", "permissions"))

    from shortcut_customiser import Editor
    owner.shortcut_customiser.navigation = True
    owner.shortcut_customiser._signature = None
    owner.shortcut_customiser.refresh()
    if feature_flags.BEAM_ENABLED:
        checks = owner.local_actions_module.shortcuts_module
        widgets.detach_widget(checks)
        crossing.sections['desktop-actions'][0].add(OptionRow(content=checks))
        checks.show()
        register('crossing', 'desktop-actions/check-destinations', checks, N_('Set and check system desktop shortcuts'))
    owner.shortcut_verification.hide()
    owner.switching_shortcuts = Editor(owner, include=lambda key: key == 'pause' or key.startswith('peer:'))
    switching_row = crossing.sections['shortcut'][0].add(OptionRow(content=owner.switching_shortcuts))
    crossing.extracted_rows[owner.shortcut_module].append(switching_row)
    owner.app_shortcuts = Editor(owner, include=lambda key: key.startswith('application:'))
    shortcuts = section('app', 'keyboard-shortcuts', N_('Keyboard shortcuts'), owner.app_shortcuts)
    # Page-level Back is owned by SettingsFilter, so its history shortcut has one receiver.
    for ledger in (inputs, design, readiness, app, transfers, crossing):
        ledger.back_shortcut.setEnabled(False)

    def reveal(page, key, context):
        destination = destinations.get((page, key))
        if destination is None:
            owner.footer_note.setText(tr('This setting is unavailable. Its parent page is shown.'))
            return None
        if page == 'crossing' and key == 'switching':
            owner.switching_shortcuts.refresh()
        elif page == 'app' and key == 'keyboard-shortcuts':
            owner.app_shortcuts.refresh()
        target = destination[0]
        if page == 'computers' and key == 'connection':
            owner.connection_more.set_open(True)
        if page == 'computers' and key == 'groups':
            owner.groups_more.set_open(True)
        if page == 'computers' and key == 'groups/pending' and readiness.pending_disclosure.isHidden():
            owner.footer_note.setText(tr('No pending requests. Computer groups are shown.'))
            target = destinations['computers', 'groups'][0]
        if page == 'computers' and key == 'settings-sharing' and context.get('group') in owner.same_state_labels:
            owner.sharing_more.set_open(True)
            target = owner.same_state_labels[context['group']].parentWidget()
        peer_id = context.get('peer')
        if peer_id:
            if page == 'computers' and key == 'paired':
                # A map cue can arrive before the filesystem watcher refreshes the editable row.
                owner._refresh_peers()
            entry = next((entry for entry in peerlist.desktops(owner._peer_entries) if entry.get('id') == peer_id), None)
            if entry is None:
                owner.footer_note.setText(tr('That computer is no longer paired. Choose a computer here.'))
                if page == 'crossing':
                    if hasattr(crossing, 'show_advanced_edges'):
                        crossing.show_advanced_edges(False)
                    crossing.show_extras(False)
                    return destinations['crossing', 'map'][0]
                return target
            if page == 'computers' and key == 'paired':
                target = owner.machines.rows.get(entry['token'], target)
                if hasattr(target, 'more'):
                    target.more.set_open(True)
            elif page == 'crossing':
                if key == 'map/display-size':
                    owner._edit_profile_machine(None)
                    owner._refresh_display_sizes()
                    index = owner.display_size_machine.findData(peer_id)
                    owner._select_display_size_target(peer_id)
                    if index < 0:
                        owner.footer_note.setText(tr('That computer is unavailable. Choose a computer here.'))
                        target = destinations['crossing', 'map'][0]
                else:
                    owner._edit_profile_machine(peer_id)
        if page == 'crossing':
            if hasattr(crossing, 'advanced_edges') and crossing.advanced_edges.isAncestorOf(target):
                crossing.show_advanced_edges(True)
            elif crossing.extras.isAncestorOf(target):
                crossing.show_extras(True)
            else:
                if hasattr(crossing, 'show_advanced_edges'):
                    crossing.show_advanced_edges(False)
                crossing.show_extras(False)
        if page == 'computers' and key == 'pairing':
            owner._open_pairing_sheet()
            target = owner.sheet
        if page == 'design' and context.get('moment'):
            owner.design_moment_choice.set_value(context['moment'])
            owner._design_moment_changed(context['moment'])
        if page == 'design' and key == 'preview' and peer_id:
            owner._refresh_design_targets()
            choices = [choice for choice in owner.design_target_choice._buttons
                       if isinstance(choice, tuple) and choice[0] == peer_id
                       and (not context.get('way') or choice[1] == context['way'])]
            chosen = (owner.design_target_choice.value if owner.design_target_choice.value in choices
                      else choices[0] if choices else 'default')
            owner.design_target_choice.set_value(chosen)
            owner._design_target_changed(chosen)
            if not choices:
                owner.footer_note.setText(tr('That crossing is unavailable. Choose a crossing in Crossing.'))
        shortcut = context.get('shortcut')
        if shortcut:
            if shortcut == 'switch':
                target = owner.trigger_recorder
            elif shortcut == 'home':
                target = owner.home_chord_recorder
            elif shortcut.startswith('application:'):
                target = owner.app_shortcuts.rows.get(shortcut, {}).get('recorder', target)
            elif shortcut == 'pause' or shortcut.startswith('peer:'):
                target = owner.switching_shortcuts.rows.get(shortcut, {}).get('recorder', target)
            elif shortcut.startswith('desktop:'):
                target = owner.local_actions_module.recorders.get(shortcut.split(':')[1], target)
            elif shortcut.startswith('numbered:'):
                owner.local_actions_module.numbered_slot.setValue(int(shortcut.split(':')[1]))
                target = owner.local_actions_module.numbered_recorder
            elif shortcut.startswith('action:'):
                editor = owner.local_actions_module
                index = editor.selection.findData(shortcut.removeprefix('action:'))
                if index >= 0:
                    editor.selection.setCurrentIndex(index)
                    target = editor.hotkey
                else:
                    owner.footer_note.setText(tr('That action is no longer available. Choose a desktop action here.'))
                    target = editor.selection
        return target
    owner.reveal_settings_destination = reveal
    _computer_ledger(owner)
    for row in owner.crossing_ledger.rows.values():
        row.refresh_colours()
