"""Grouped input pages retain the native settings controls and their event targets."""

from types import SimpleNamespace

import AppKit
import feature_details
import feature_previews
import widgets
import tokens
from core.i18n import tr, N_
from core.row_descriptions import description_for
from grouped_settings import SectionPanel, OptionRow, ChildWell, DisclosureRow, details, register_disclosures, destination_link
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

    def section(key, title, scope='This Mac'):
        panel = SectionPanel(tr(title), tr(scope))
        owner.input_panels[key] = panel
        widgets.add(body, panel.view)
        body.setCustomSpacing_afterView_(tokens.GROUPED['section_gap'], panel.view)
        return panel

    def option(panel, key, title='', control=None, description='', content=None):
        row = panel.add(OptionRow(tr(title), control, tr(description), content=content))
        picture = feature_previews.picture(key)
        if picture is not None:
            row.add(picture)
        if key:
            roots[key] = row.view
        return row

    def disclosure(panel, key, title, content):
        row = panel.add(details(tr(title), content))
        if not isinstance(row, DisclosureRow):
            return row
        owner.input_disclosures[key] = row
        disclosures.append(row)
        return row

    sending = section('sending', tr('Input to send'), tr('This keyboard'))
    option(sending, 'input-mode', tr('Send from this computer'),
           description=tr('Devices you leave out stay here. Changing this choice brings input back.'), content=owner.input_mode_select.view)
    yield
    disclosure(sending, 'input-mode', tr('Input sending details'), _details(owner.feature_modules['input-mode']))
    yield
    sources = option(sending, 'input-sources', tr('Receive keyboard and mouse from separate computers'),
                     _switch(owner.independent_sources_switch))
    source_well = sources.add_well(ChildWell())
    for key, title in (('keyboard', tr('Keyboard source')), ('pointer', tr('Mouse source'))):
        source_well.add(OptionRow(tr(title), owner.source_choices[key].view, child=True))
    disclosure(sending, 'input-sources', tr('How separate input sources work'), _details(owner.feature_modules['input-sources']))
    yield

    keyboard = section('keyboard', tr('Keyboard'), tr('This keyboard'))
    option(keyboard, 'media-keys', tr('Default behaviour for media keys'),
           description=tr('This applies when there’s no specific route. Use Media key destination to send these keys to a particular computer.'),
           content=owner.media_policy.view)
    yield
    option(keyboard, 'key-routes', tr('Media key destination'), owner.route_media_target.view,
           tr('Follow keyboard uses the normal keyboard route. A chosen computer must allow these media keys.'))
    yield
    route_row = disclosure(keyboard, 'key-routes', tr('Route individual keys'), _stack())
    placeholder = route_row.well.rows.pop()
    detach(placeholder.view)
    route_row.well.add(OptionRow(tr('Key to send'), owner.route_key.view, child=True))
    route_row.well.add(OptionRow(tr('Send this key to'), owner.route_custom_target.view, child=True))
    route_row.well.add(OptionRow(content=_stack(owner.route_summary.view, owner.route_status.view,
        _details(owner.feature_modules['key-routes'])), child=True))
    yield
    source = option(keyboard, 'key-source', tr('Allow routed keys from'), owner.route_source.view)
    permissions = source.add_well(ChildWell())
    permissions.add(OptionRow(tr('Allow media keys'), _switch(owner.route_media_allow), child=True))
    permissions.add(OptionRow(tr('Key to allow'), owner.route_receive_key.view, child=True))
    permissions.add(OptionRow(tr('Allow this key'), _switch(owner.route_custom_allow), child=True))
    yield
    disclosure(keyboard, 'key-source', tr('Routed key permissions'), _details(owner.feature_modules['key-source']))
    yield
    modifier = option(keyboard, 'modifiers', tr('Modifier keys'), content=owner.modifier_select.view)
    modifier.add(owner.modifier_note.view)
    yield
    local = _stack(owner.ignored_list, owner.ignored_empty.view, owner.ignored_recorder.view,
                   owner.ignored_status.view, _details(owner.feature_modules['local-keys']))
    local_row = keyboard.add(_LocalKeysDisclosure(tr('Keep keys and mouse buttons on this computer'), local, owner.ignored_recorder))
    local_row.add(feature_previews.picture('local-keys'))
    owner.input_disclosures['local-keys'] = local_row
    disclosures.append(local_row)
    roots['local-keys'] = local_row.view
    keyboard.add(OptionRow(
        tr('Synchronise keyboard layouts'),
        _switch(owner.keyboard_sync_box),
        owner.keyboard_sync_note.text,
    ))
    yield

    pointer = section('pointer', tr('Pointer'), tr('This screen'))
    speed = option(pointer, 'pointer-feel', tr("Visiting pointer speed"), owner.pointer_numeral.view,
                   tr("Changes pointer speed when another computer’s mouse or trackpad drives this computer."))
    speed.add(owner.pointer_ruler.view)
    scroll = option(pointer, None, tr('Visiting scroll speed'), owner.scroll_numeral.view)
    scroll.add(owner.scroll_ruler.view)
    yield
    option(pointer, None, tr("Reverse other computers' scrolling"), _switch(owner.reverse_scroll_box))
    idle_pointer = _switch(owner.pointer_box)
    idle_pointer.setToolTip_(owner.pointer_box.words.text)
    option(pointer, 'idle-pointer', tr('Hide this pointer when idle'), idle_pointer, owner.pointer_note.text)
    yield
    roots['input-mode'] = _group(sending, sending.rows[0], sending.rows[1])
    roots['input-sources'] = _group(sending, sending.rows[2], sending.rows[3])
    roots['key-routes'] = _group(keyboard, keyboard.rows[1], keyboard.rows[2])
    roots['key-source'] = _group(keyboard, keyboard.rows[3], keyboard.rows[4])
    roots['pointer-feel'] = _group(pointer, pointer.rows[0], pointer.rows[2])
    sending.add(OptionRow(
        tr('Let paired computers share control'),
        _switch(owner.shared_pointer_box),
        owner.shared_pointer_note.text,
    ))
    yield

    protection = section('protection', tr('Protection'))
    hold = option(protection, 'fullscreen-hold', content=destination_link(owner,
        N_('Change crossing protection in Crossing'), 'crossing', 'protection').view)
    owner.input_fullscreen_row = hold
    keyboard.add(OptionRow(content=destination_link(owner, N_('Route sound in Audio'), 'audio', 'routing-status').view))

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
    owner.input_row_owners = [sources, source, modifier, speed, scroll]
    owner.input_wells = [source_well, permissions]
