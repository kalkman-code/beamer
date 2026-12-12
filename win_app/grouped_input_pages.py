"""Grouped Keyboard and mouse pages, retaining their original controls and callbacks."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from core.i18n import tr
from grouped_settings import ChildWell, DisclosureRow, OptionRow, SectionPanel, details
import theme
import tokens
import widgets
import platform_parts


def _column(page):
    column = page.column_fit.column
    column.setProperty('grouped_page', True)
    layout = column.layout()
    layout.setSpacing(round(tokens.GROUPED['section_gap']))
    title = layout.itemAt(0).widget()
    for label in (title, *title.findChildren(QLabel)):
        if isinstance(label, QLabel) and label.property('vernier') == 'heading':
            label.setFont(theme.font(tokens.TYPE['page_title'], 600))
    return column, layout


class InputPage(QWidget):
    def __init__(self, owner, legacy):
        super().__init__()
        self.setProperty('vernier', 'plain')
        self.owner = owner
        self._idle_source = owner.idle_pointer_module
        self._active_capability = None
        self._visible_keys = None
        self._records = []
        self.always_open = True
        self.sections = {}
        self.disclosures = []
        self._targets = {}
        self.back_shortcut = QShortcut(QKeySequence('Alt+Left'), self)
        self.back_shortcut.activated.connect(self.collapse_all)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(round(tokens.GROUPED['section_gap']))
        # Anonymous live-refresh slots retain the original capabilities. Their roots must
        # remain retired hosts, so those slots cannot reshape the newly mounted controls.
        retired_capabilities = [cap for _item, cap in legacy._records]
        capabilities = {cap.key: replace(cap) for cap in retired_capabilities}
        self.legacy_hosts = [cap.controls for cap in capabilities.values()]

        # The register can own single controls and header switches outside their modules.
        legacy._adapt_timer.stop()
        legacy.back_shortcut.setEnabled(False)
        for item in list(legacy._inline_controls):
            legacy._restore_inline(item)
        for slot in legacy._header_toggles.values():
            control, _parent, _layout, _position, _marker, caption, minimum, maximum = slot
            control.setText(caption)
            control.setMinimumWidth(minimum)
            control.setMaximumWidth(maximum)
        for host in self.legacy_hosts:
            for control in (host, *host.findChildren(QWidget)):
                control.removeEventFilter(legacy)
            widgets.detach_widget(host)
            host.setParent(legacy)
            host.hide()
        legacy._records = []
        legacy._active_capability = None
        legacy._inline_controls.clear()
        legacy._header_toggles.clear()
        legacy._adapt_timer.stop()
        self.legacy = legacy

        self.notes = {}
        protected = (owner.route_summary, owner.route_status, owner.modifier_note, owner.ignored_note,
                     owner.keyboard_sync_note, owner.shared_pointer_note)
        for key, cap in capabilities.items():
            self.notes[key] = [label for label in cap.controls.findChildren(QLabel)
                               if label.wordWrap() and label.text()
                               and label.property('vernier') in ('note', 'note-quiet', 'note-amber')
                               and (not label.isHidden() or label.property('row_repeat_hidden')
                                    and not label.property('row_repeat_was_hidden'))
                               and not any(label is control for control in protected)]

        sending = self._section('sending', tr('Input to send'))
        mode = sending.add(OptionRow(tr('Send from this computer'),
                                     description=tr('Devices you leave out stay here. Changing this choice brings input back.'), content=self._take(owner.input_mode_choice.view)))
        self._record(capabilities['input-mode'], mode)
        mode_help = self._details(sending, tr('Input sending details'), self._note_body('input-mode'))
        self._record_group(capabilities['input-mode'], sending, mode, mode_help)
        self._targets['input-mode'] = mode_help
        sources = sending.add(OptionRow(self._switch_title(owner.independent_sources_switch),
                                       self._take(owner.independent_sources_switch)))
        self._record(capabilities['input-sources'], sources)
        self.sources_well = sources.add_well(ChildWell())
        for key, title in (('keyboard', tr('Keyboard source')), ('pointer', tr('Mouse source'))):
            self.sources_well.add(OptionRow(title, self._take(owner.source_choices[key]), child=True))
        self.sources_well.add(OptionRow(content=self._note_body('input-sources'), child=True))
        owner.independent_sources_switch.toggled.connect(self.sources_well.set_enabled)
        self.sources_well.set_enabled(owner.independent_sources_switch.isChecked())
        self.shared_pointer_row = sending.add(OptionRow(
            self._switch_title(owner.shared_pointer_switch),
            self._take(owner.shared_pointer_switch),
            content=self._take(owner.shared_pointer_note),
        ))

        keyboard = self._section('keyboard', tr('Keyboard'))
        media = keyboard.add(OptionRow(tr('Default behaviour for media keys'),
            description=tr('This applies when there’s no specific route. Use Media key destination to send these keys to a particular computer.'),
            content=self._take(owner.media_policy_choice.view)))
        self._record(capabilities['media-keys'], media)
        route = keyboard.add(OptionRow(tr('Media key destination'), self._take(owner.route_media_target),
            tr('Follow keyboard uses the normal keyboard route. A chosen computer must allow these media keys.'),
            full_caption="large-text"))
        self._record(capabilities['key-routes'], route)
        self.route_disclosure = self._details(keyboard, tr('Route individual keys'), self._plain())
        placeholder = self.route_disclosure.well.rows.pop()
        self.route_disclosure.well.body.removeWidget(placeholder)
        placeholder.setParent(self)
        placeholder.hide()
        for title, control in ((tr('Key to send'), owner.route_key), (tr('Send this key to'), owner.route_custom_target)):
            self.route_disclosure.well.add(OptionRow(title, self._take(control), child=True))
        advanced = self._plain()
        for control in (owner.route_summary, owner.route_status):
            advanced.layout().addWidget(self._take(control))
        advanced.layout().addWidget(self._note_body('key-routes'))
        self.route_disclosure.well.add(OptionRow(content=advanced, child=True))
        self._record_group(capabilities['key-routes'], keyboard, route, self.route_disclosure)
        self._targets['key-routes'] = self.route_disclosure
        receiving = keyboard.add(OptionRow(tr('Allow routed keys from'), self._take(owner.route_source),
                                           full_caption="large-text"))
        self._record(capabilities['key-source'], receiving)
        receive_well = receiving.add_well(ChildWell())
        receive_well.add(OptionRow(self._switch_title(owner.route_media_allow), self._take(owner.route_media_allow), child=True))
        receive_well.add(OptionRow(tr('Key to allow'), self._take(owner.route_receive_key), child=True))
        receive_well.add(OptionRow(self._switch_title(owner.route_custom_allow), self._take(owner.route_custom_allow), child=True))
        receive_help = self._details(keyboard, tr('Routed key permissions'), self._note_body('key-source'))
        self._record_group(capabilities['key-source'], keyboard, receiving, receive_help)
        self._targets['key-source'] = receive_help
        modifier_content = self._plain()
        modifier_content.layout().addWidget(self._take(owner.modifier_choice.view))
        modifier_content.layout().addWidget(self._take(owner.modifier_note))
        modifiers = keyboard.add(OptionRow(tr('Modifier keys'), content=modifier_content))
        self._record(capabilities['modifiers'], modifiers)
        self.keyboard_sync_row = keyboard.add(OptionRow(
            self._switch_title(owner.keyboard_sync_switch),
            self._take(owner.keyboard_sync_switch),
            content=self._take(owner.keyboard_sync_note),
        ))
        ignored = self._plain()
        ignored.layout().addWidget(self._take(owner.ignored_note))
        old_list = owner.ignored_list
        list_holder = self._plain()
        while old_list.count():
            control = widgets.take_widget(old_list)
            if control is not None:
                list_holder.layout().addWidget(control)
        owner.ignored_list = list_holder.layout()
        ignored.layout().addWidget(list_holder)
        ignored.layout().addWidget(self._take(owner.ignored_recorder))
        self.local_disclosure = self._details(keyboard, tr('Keep keys and mouse buttons on this computer'), ignored)
        self._record(capabilities['ignored-inputs'], self.local_disclosure)
        self._targets['ignored-inputs'] = self.local_disclosure

        pointer = self._section('pointer', tr('Pointer'))
        speed_root = self._plain()
        speed_rows = []
        for key, title in (('pointer_speed', tr('Visiting pointer speed')), ('scroll_speed', tr('Visiting scroll speed'))):
            line = QWidget()
            line.setProperty('vernier', 'plain')
            layout = QHBoxLayout(line)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self._take(owner.speed_sliders[key]), 1)
            layout.addWidget(self._take(owner.speed_readouts[key]))
            description = tr('Changes pointer speed when another computer’s mouse or trackpad drives this computer.') if key == 'pointer_speed' else ''
            speed_rows.append(OptionRow(title, description=description, content=line))
            speed_root.layout().addWidget(speed_rows[-1])
        speed_root.layout().addWidget(OptionRow(self._switch_title(owner.reverse_scroll_switch),
                                              self._take(owner.reverse_scroll_switch)))
        pointer.add(speed_root)
        self._record(capabilities['pointer-speed'], speed_root)
        # The note says whose trackpad or mouse the two speeds are for; it reads under the first of them.
        self._targets['pointer-speed'] = speed_rows[0]
        idle = pointer.add(OptionRow(self._switch_title(owner.pointer_switch), self._take(owner.pointer_switch),
            tr('It stays hidden while this computer controls another and after control ends. Move this computer’s mouse or trackpad to show it again.')))
        idle.setVisible(not platform_parts.WAYLAND)
        self._record(capabilities['idle-pointer'], idle)

        self.idle_group = capabilities['idle-pointer'].controls
        self._targets['idle-pointer'] = idle

        protection = self._section('protection', tr('Protection'))
        self.fullscreen_row = protection.add(OptionRow(self._switch_title(owner.hold_switch),
            self._take(owner.hold_switch), content=self._take(owner.fullscreen_hold_note)))
        self.fullscreen_row.setVisible(not platform_parts.WAYLAND)
        self.fullscreen_row.setProperty('ledger_available', not platform_parts.WAYLAND)
        protection.setVisible(not platform_parts.WAYLAND)
        self._record(capabilities['fullscreen-hold'], self.fullscreen_row)

        extras = [cap for key, cap in capabilities.items() if key.startswith('beam')]
        if extras:
            extra_section = self._section('extras', tr('Additional features'))
            for capability in extras:
                controls = capability.controls
                for module in controls.findChildren(widgets.Module):
                    widgets.embed_card(module)
                if isinstance(controls, widgets.Module):
                    widgets.embed_card(controls)
                    controls.eyebrow.hide()
                controls.show()
                self._record(capability, extra_section.add(OptionRow(tr(capability.title), content=controls)))
        for capability in retired_capabilities:
            retired = QWidget(legacy)
            retired.hide()
            capability.controls = retired
            capability.toggle = None
        self.refresh_states()

    def _section(self, key, title):
        result = SectionPanel(title, tr('This PC'))
        self.body.addWidget(result)
        self.sections[key] = result
        return result

    def _record(self, capability, root):
        capability.controls = root
        self._records.append((root, capability))

    def _record_group(self, capability, section, first, last):
        start = section.body.indexOf(first)
        count = section.body.indexOf(last) - start + 1
        group = self._plain()
        group.layout().setSpacing(round(tokens.GROUPED['card_gap_win']))
        for _index in range(count):
            group.layout().addWidget(widgets.take_widget(section.body, start))
        section.body.insertWidget(start, group)
        capability.controls = group
        for index, (_root, record) in enumerate(self._records):
            if record is capability:
                self._records[index] = (group, capability)
                break

    def _take(self, control):
        widgets.detach_widget(control)
        control.setParent(self)
        control.show()
        return control

    @staticmethod
    def _plain():
        result = QWidget()
        result.setProperty('vernier', 'plain')
        layout = QVBoxLayout(result)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        return result

    @staticmethod
    def _switch_title(control):
        title = control.text() or control.accessibleName()
        control.setText('')
        control.setAccessibleName(title)
        return title

    def _note_body(self, key):
        result = self._plain()
        for label in self.notes.get(key, ()):
            result.layout().addWidget(self._take(label))
        return result

    def _details(self, section, title, content, after=None):
        last = after or (section.rows[-1] if getattr(section, 'rows', None) else None)
        row = details(title, content, after=last)
        if row is not last:
            section.add(row)
        if isinstance(row, DisclosureRow):
            self.disclosures.append(row)
        return row

    def select(self, key, reveal=True):
        match = next(((root, capability) for root, capability in self._records if capability.key == key), None)
        if match is None:
            return False
        root, self._active_capability = match
        target = self._targets.get(key)
        if target is not None and reveal:
            if isinstance(target, DisclosureRow):
                target.set_open(True)
            root = target
        self.owner._feature_page_selected(key)
        if reveal:
            parent = self.parentWidget()
            while parent is not None and not isinstance(parent, QScrollArea):
                parent = parent.parentWidget()
            if parent is not None:
                parent.ensureWidgetVisible(root)
        return True

    def refresh_states(self):
        self.sources_well.set_enabled(self.owner.independent_sources_switch.isChecked())
        available = (not platform_parts.WAYLAND and self._idle_source.property('ledger_available') is not False
                     and getattr(self.owner, '_idle_pointer', None) is not None)
        self.idle_group.setProperty('ledger_available', available)
        self.idle_group.setVisible(available)

    def collapse_all(self):
        for disclosure in self.disclosures:
            disclosure.set_open(False)
        self.owner.ignored_recorder.cancel()

    def refit(self):
        self.updateGeometry()


def apply(owner, page_key, page):
    _column_view, layout = _column(page)
    if page_key == 'app-beam':
        return
    title = widgets.take_widget(layout)
    subtitle = widgets.take_widget(layout)
    header = QWidget()
    header.setProperty('vernier', 'plain')
    heading = QVBoxLayout(header)
    heading.setContentsMargins(0, 0, 0, 0)
    heading.setSpacing(round(tokens.GROUPED['subtitle_gap']))
    heading.addWidget(title)
    heading.addWidget(subtitle)
    layout.insertWidget(0, header)
    legacy = owner.features_page
    replacement = InputPage(owner, legacy)
    layout.removeWidget(legacy)
    legacy.setParent(owner._zoom_content)
    legacy.hide()
    owner._input_legacy = legacy
    layout.addWidget(replacement)
    owner.features_page = replacement
    owner._page_ledgers['features'] = replacement
    owner._capability_ledgers = [replacement if ledger is legacy else ledger
                                 for ledger in owner._capability_ledgers]
