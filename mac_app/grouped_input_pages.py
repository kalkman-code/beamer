"""Grouped input pages retain the native settings controls and their event targets."""

from types import SimpleNamespace

import AppKit
import feature_details
import widgets
import tokens
from core.i18n import tr, N_
from core.row_descriptions import description_for
from grouped_settings import SectionPanel, OptionRow, ChildWell, DisclosureRow, register_disclosures, destination_link
from row_controls import detach


class _LocalKeysDisclosure(DisclosureRow):
    def __init__(self, title, content, recorder):
        self.recorder = recorder
        super().__init__(title, content)

    def set_open(self, opened, done=None):
        if not opened:
            self.recorder.cancel()
        super().set_open(opened, done)


def _group(panel, first, last):
    views = list(panel.body.arrangedSubviews())
    start, end = views.index(first.view), views.index(last.view)
    root = widgets.stack(spacing=0)
    for view in views[start:end + 1]:
        detach(view)
        widgets.add(root, view)
    widgets.add(panel.body, root)
    panel.body.removeArrangedSubview_(root)
    panel.body.insertArrangedSubview_atIndex_(root, start)
    return root


def _stack(*views):
    result = widgets.stack(spacing=8)
    for view in views:
        detach(view)
        widgets.add(result, view)
    return result


def _switch(control):
    control.view.setHidden_(False)
    control.words.view.setHidden_(True)
    control.view.widthAnchor().constraintEqualToConstant_(44).setActive_(True)
    return control.view


def _details(root):
    pending = [root]
    result = []
    while pending:
        view = pending.pop(0)
        # Looking up a missing selector through PyObjC on every control stalls page warming.
        if isinstance(view, feature_details._DisclosureStack):
            view.feature_body.setHidden_(False)
            result.append(view.feature_body)
        elif (isinstance(view, AppKit.NSTextField) and not view.isEditable()
              and view.font().pointSize() <= tokens.TYPE['note']):
            result.append(view)
        else:
            pending.extend(view.subviews())
    return _stack(*result)


def apply(owner, page_key, page):
    body = owner.page_bodies[page_key]
    header = body.arrangedSubviews()[0]
    header.setSpacing_(tokens.GROUPED['subtitle_gap'])
    body.setCustomSpacing_afterView_(tokens.GROUPED['section_gap'], header)
    owner.page_titles[page_key].set(size=tokens.TYPE['page_title'])
    if page_key == 'app-beam':
        return
    if page_key != 'features':
        return

    ledger = owner.feature_ledger
    owner.input_panels = {}
    owner.input_disclosures = {}
    roots = {}
    disclosures = []

    def section(key, title, scope=''):
        panel = SectionPanel(tr(title), tr(scope))
        owner.input_panels[key] = panel
        widgets.add(body, panel.view)
        body.setCustomSpacing_afterView_(tokens.GROUPED['section_gap'], panel.view)
        return panel

    def option(panel, key, title='', control=None, description='', content=None):
        row = panel.add(OptionRow(tr(title), control, tr(description), content=content))
        if key:
            roots[key] = row.view
        return row

    def more(panel, key, content):
        row = panel.add(DisclosureRow(tr('More'), content))
        row.button.view.setAccessibilityLabel_(tr('More about {section}').format(section=panel.title.text))
        owner.input_disclosures[key] = row
        disclosures.append(row)
        return row

    sending = section('sending', tr('Sharing'))
    mode = option(sending, 'input-mode', tr('Send from this computer'),
                  description=tr('When you change this, your keyboard and mouse work here again.'), content=owner.input_mode_select.view)
    option(sending, None, tr('Let paired computers share control'),
           _switch(owner.shared_pointer_box), owner.shared_pointer_note.text)
    yield
    sources = OptionRow(tr('Receive keyboard and mouse from separate computers'),
                        _switch(owner.independent_sources_switch), child=True)
    source_well = sources.add_well(ChildWell(nested=True))
    for key, title in (('keyboard', tr('Keyboard source')), ('pointer', tr('Mouse source'))):
        source_well.add(OptionRow(title, owner.source_choices[key].view, child=True))
    detach(owner.shared_pointer_note.view)
    detach(owner.keyboard_sync_note.view)
    source_row = more(sending, 'input-sources', sources.view)
    source_row.well.add(OptionRow(content=_details(owner.feature_modules['input-sources']), child=True))
    source_row.well.add(OptionRow(content=_details(owner.feature_modules['input-mode']), child=True))
    roots['input-mode'] = _group(sending, mode, source_row)
    roots['input-sources'] = source_row.view
    owner.input_disclosures['input-mode'] = source_row
    yield

    media_panel = section('media', tr('Media keys'))
    media = media_panel.add(OptionRow(tr('Media keys go to'), owner.route_media_target.view,
        tr('Beamer asks each computer for permission the first time.')))
    roots['media-keys'] = media.view
    source = media_panel.add(OptionRow(tr('Let other computers send media keys here'), _switch(owner.media_receive),
        tr('Choose which paired computers and keys to allow in More.')))
    owner.media_receive_note = source.description
    yield
    route_row = more(media_panel, 'key-routes', _stack())
    placeholder = route_row.well.rows.pop()
    detach(placeholder.view)
    permissions = route_row.well
    permissions.add(OptionRow(tr('Allow routed keys from'), owner.route_source.view, child=True))
    permissions.add(OptionRow(tr('Allow media keys'), _switch(owner.route_media_allow), child=True))
    permissions.add(OptionRow(tr('Key to allow'), owner.route_receive_key.view, child=True))
    permissions.add(OptionRow(tr('Allow this key'), _switch(owner.route_custom_allow), child=True))
    permissions.add(OptionRow(content=_details(owner.feature_modules['key-source']), child=True))
    yield
    permissions.add(OptionRow(tr('Key to send'), owner.route_key.view, child=True))
    permissions.add(OptionRow(tr('Send this key to'), owner.route_custom_target.view, child=True))
    permissions.add(OptionRow(content=_stack(owner.route_summary.view, owner.route_status.view,
        _details(owner.feature_modules['key-routes'])), child=True))
    roots['key-routes'] = route_row.view
    roots['key-source'] = _group(media_panel, source, route_row)
    owner.input_disclosures['key-source'] = route_row
    yield
    media_panel.add(OptionRow(content=destination_link(owner, N_('Route sound in Audio'), 'audio', 'routing-status').view))
    keyboard = section('keyboard', tr('Keyboard'))
    modifier = option(keyboard, 'modifiers', tr('Modifier keys'), content=owner.modifier_select.view)
    modifier.add(owner.modifier_note.view)
    yield
    option(keyboard, None, tr('Synchronise keyboard layouts'), _switch(owner.keyboard_sync_box),
           tr('Match the active input language with paired computers.'))
    local = _stack(owner.ignored_list, owner.ignored_empty.view, owner.ignored_recorder.view,
                   owner.ignored_status.view, _details(owner.feature_modules['local-keys']))
    exceptions = OptionRow(tr('Keep keys and mouse buttons on this computer'), content=local, child=True)
    local_row = keyboard.add(_LocalKeysDisclosure(tr('More'), exceptions.view, owner.ignored_recorder))
    local_row.button.view.setAccessibilityLabel_(tr('More about keys and mouse buttons'))
    local_row.well.add(OptionRow(content=owner.keyboard_sync_note.view, child=True))
    owner.input_disclosures['local-keys'] = local_row
    disclosures.append(local_row)
    roots['local-keys'] = local_row.view
    yield

    pointer = section('pointer', tr('Mouse and trackpad'))
    speed = option(pointer, 'pointer-feel', tr('Pointer speed'), owner.pointer_numeral.view,
                   tr('Both speeds apply when another computer controls this one.'))
    speed.add(owner.pointer_ruler.view)
    scroll = option(pointer, None, tr('Scroll speed'), owner.scroll_numeral.view)
    scroll.add(owner.scroll_ruler.view)
    yield
    reverse = option(pointer, None, tr('Reverse scrolling from other computers'), _switch(owner.reverse_scroll_box))
    idle_pointer = _switch(owner.pointer_box)
    idle_pointer.setToolTip_(owner.pointer_box.words.text)
    option(pointer, 'idle-pointer', tr('Hide this pointer when idle'), idle_pointer, owner.pointer_note.text)
    roots['pointer-feel'] = _group(pointer, speed, reverse)
    yield

    protection = section('protection', tr('Shortcuts and protection'))
    for title, page, destination in (
            (N_('Switching shortcuts in Crossing'), 'crossing', 'switching'),
            (N_('Keyboard shortcuts in App'), 'app', 'keyboard-shortcuts')):
        option(protection, None, content=destination_link(owner, title, page, destination).view)
    owner.input_fullscreen_row = option(protection, 'fullscreen-hold', content=destination_link(owner,
        N_('Change crossing protection in Crossing'), 'crossing', 'protection').view)

    for key, title, capability_group, scope, _summary, module_key in ledger.capabilities:
        if key in roots:
            continue
        panel = section(key, title, scope)
        content = owner.feature_modules[module_key]
        detach(content)
        widgets.embed_card(content)
        option(panel, key, content=content)
        yield

    # Search uses the capability names and summaries with the mounted controls and headings.
    ledger.module_views = roots
    owner.feature_modules = roots

    def reveal(key):
        row = owner.input_disclosures.get(key)
        if row is not None:
            row.set_open(True)

    for key, title, _capability_group, _scope, summary, _module_key in ledger.capabilities:
        root = roots[key]
        panel = next(panel for panel in owner.input_panels.values() if root.isDescendantOf_(panel.view))
        row = SimpleNamespace(view=panel.heading, title=SimpleNamespace(text=tr(title), view=panel.title.view),
                              summary=SimpleNamespace(text=tr(description_for(key, summary))))
        ledger.rows[key] = row
        ledger.sections[key] = SimpleNamespace(key=key, view=root, content=root, row=row, inline_control=None,
            always_open=True, search_heading=panel.heading, collapse=lambda: None, refresh=lambda: None,
            set_open=lambda opened, key=key: reveal(key) if opened else None)

    def select(key, reveal=True):
        if key not in roots:
            raise ValueError(f'Unknown features capability: {key}')
        if ledger.selected is not None and ledger.selected != key:
            owner._deactivate_capability('features', ledger.selected)
        ledger.selected, ledger.drawer_open = key, bool(reveal)
        if reveal:
            row = owner.input_disclosures.get(key)
            if row is not None:
                row.set_open(True)
            body.window().contentView().layoutSubtreeIfNeeded()
            roots[key].scrollRectToVisible_(roots[key].bounds())

    def collapse_all():
        if ledger.selected is not None:
            owner._deactivate_capability('features', ledger.selected)
        ledger.selected, ledger.drawer_open = None, False
        for row in disclosures:
            row.set_open(False)

    ledger.select = select
    ledger.collapse_all = collapse_all
    ledger.set_narrow = lambda narrow: None
    ledger.show_extras = lambda show: None
    def refresh():
        source_well.set_enabled(owner.independent_sources_switch.value)
        for panel in owner.input_panels.values():
            panel.refresh()

    source_changed = owner.independent_sources_switch.on_change
    def sources_changed(on):
        source_well.set_enabled(on)
        source_changed(on)

    owner.independent_sources_switch.on_change = sources_changed
    ledger.refresh = refresh
    owner.page_sections['features'] = []
    register_disclosures(owner, 'features', *disclosures)
    owner.input_row_owners = [sources, media, source, modifier, exceptions, speed, scroll]
    owner.input_wells = [source_well]
