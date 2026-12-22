"""Grouped surfaces for the remaining settings pages; controls keep their owners."""

from types import SimpleNamespace

import AppKit
import objc
import widgets
import tokens
import settings_ledger
from core import feature_flags
from core.audio_page_model import AUDIO_SWITCH_TITLE, HEAR, OUTPUT_DEVICE_TITLE, SHARE_MICROPHONE_TITLE
from core.i18n import tr, N_
from core.row_descriptions import description_for
from grouped_settings import SectionPanel, OptionRow, ChildWell, DisclosureRow, register_disclosures, destination_link
from row_controls import detach


class _Section:
    def __init__(self, key, panel, summary="", *, search_title=None):
        self.key, self.panel = key, panel
        self.view, self.content = panel.view, panel.panel
        self.inline_control = None
        title = panel.title if search_title is None else widgets.Label(search_title)
        self.row = SimpleNamespace(title=title, summary=widgets.Label(summary),
                                   view=panel.heading, set_narrow=lambda _value: None)

    def set_open(self, _opened):
        return None

    def collapse(self):
        return None

    def refresh(self):
        SectionPanel.refresh(self.panel)


def _items(view):
    if isinstance(view, AppKit.NSStackView):
        items = list(view.arrangedSubviews())
    else:
        stacks = [child for child in view.subviews() if isinstance(child, AppKit.NSStackView)]
        items = list(stacks[0].arrangedSubviews()) if len(stacks) == 1 else [view]
    return [item for item in items if str(item.identifier() or '') != 'hairline']


def _is_note(view):
    """A bare paragraph made by `widgets.note`, not a setting row."""
    return (isinstance(view, AppKit.NSTextField)
            and objc.getAssociatedObject(view, widgets.EMPTY_NOTE_KEY) is not None)


def _is_setting_note(view):
    return (isinstance(view, AppKit.NSTextField)
            and objc.getAssociatedObject(view, widgets.SETTING_NOTE_KEY) is not None)


def _row(view):
    metadata = widgets.view_metadata(view)
    prop = metadata.get('property_owner')
    field = metadata.get('field_owner')
    if prop is not None:
        result = OptionRow(prop.words.text, prop.control)
        if isinstance(prop.help, widgets.Label):
            prop.help.set(size=tokens.TYPE['note'])
        result.add(prop.help.view)
        result.words, result.help = result.title, prop.help
        return result
    if field is not None:
        return OptionRow(field.caption or '', field.control)
    widgets.embed_card(view)
    return OptionRow(content=view)


def _panel(body, key, title, root, scope='', summary=''):
    panel = SectionPanel(title, scope)
    explained = None
    for view in _items(root):
        if isinstance(view, AppKit.NSTextField) and not view.isEditable() and str(view.stringValue()) == title:
            continue
        if explained is not None and _is_setting_note(view):
            # A note reads in the row of the setting it follows, never in a ruled row of its own.
            # Only the first: a second note after it is the section's status line.
            explained.add(view)
            explained = None
            continue
        row = panel.add(_row(view))
        explained = None if _is_note(view) else row
    widgets.add(body, panel.view)
    body.setCustomSpacing_afterView_(tokens.GROUPED['section_gap'], panel.view)
    return _Section(key, panel, summary)


def _more(owner, panel, content):
    row = panel.add(DisclosureRow(tr('More'), content))
    row.button.view.setAccessibilityLabel_(tr('More about {section}').format(section=panel.title.text))
    register_disclosures(owner, 'transfers', row)


def _portal(body, owner, title):
    portal = owner.pinned_portal_settings
    panel = SectionPanel(title)
    portal.enabled.words.view.setHidden_(True)
    parent = panel.add(OptionRow(portal.enabled.words.text, portal.enabled.view))
    # DisclosureRow retains the native view. Its child views refer weakly to their Python rows.
    portal.details = well = ChildWell()
    for title, popup, help_text in (
            (tr('Drop target computer'), portal.peer, tr("Files dropped on the target are offered to this computer.")),
            (tr('Screen'), portal.screen, tr("Choose which display shows the target.")),
            (tr('Position'), portal.position, tr("Place the target on an edge or in a corner."))):
        well.add(OptionRow(title, widgets.compact_popup(popup), help_text, child=True))
    opacity = well.add(OptionRow(tr('Visibility when idle'), portal.idle_opacity_figure.view, child=True))
    opacity.add(portal.idle_opacity.view)
    opacity.add(widgets.note(tr("Choose how bright the target stays when you move away.")).view)
    portal.receive.words.view.setHidden_(True)
    well.add(OptionRow(portal.receive.words.text, portal.receive.view,
                       tr("Show a notice once Beamer has checked the received files."), child=True))
    parent.add(portal.note.view)
    panel.add(OptionRow(content=portal.status.view))
    _more(owner, panel, well.view)
    widgets.add(body, panel.view)
    return _Section('pinned-portal', panel)


def apply(owner, page_key, page):
    body = owner.page_bodies[page_key]
    body.setSpacing_(tokens.GROUPED['section_gap'])
    original = list(body.arrangedSubviews())
    if page_key != 'parity':
        original[0].setSpacing_(tokens.GROUPED['subtitle_gap'])
    owner.__dict__.setdefault('_remaining_legacy', {})[page_key] = original[1:]
    owner.__dict__.setdefault('remaining_panels', {})[page_key] = []
    # The title and scroll document remain owned by the shell.
    for view in original[1:]:
        detach(view)
    body.setCustomSpacing_afterView_(tokens.GROUPED['section_gap'], original[0])
    sections = []
    yield
    if page_key == 'app':
        for title, keys in ((tr('This window'), ('appearance', 'language')),
                            (tr('Startup and window'), ('login', 'dock')),
                            (tr('Updates'), ('updates',)),
                            (tr('Support'), ('support',))):
            panel = SectionPanel(title)
            for key in keys:
                for view in _items(owner.app_modules[key]):
                    result = panel.add(_row(view))
                    prop = widgets.view_metadata(view).get('property_owner')
                    if prop is not None:
                        for name, value in owner.app_setting_rows.items():
                            if value is prop:
                                owner.app_setting_rows[name] = result
            widgets.add(body, panel.view)
            sections.append(_Section(keys[0], panel))
            yield
        owner.app_shortcut_customiser = __import__('shortcut_customiser').Editor(owner, scope='app', defer_refresh=True)
        yield from owner.app_shortcut_customiser.refresh_steps()
        sections.insert(1, _panel(body, 'keyboard-shortcuts', tr('Keyboard shortcuts for Beamer'),
                                 owner.app_shortcut_customiser.module.view))
        shortcut_panel = sections[1].view
        # Moving an arranged view keeps the column fill widgets.add gave it; detaching dropped it.
        body.insertArrangedSubview_atIndex_(shortcut_panel, 2)
        widgets.add(body, owner.parity_button.view)
    elif page_key == 'transfers':
        ledger = owner.capability_ledgers.pop(page_key)
        details = {'clipboard': owner.clipboard_details, 'receiving': owner.receive_details}
        for key, title, _group, _scope, summary, module_key in ledger.capabilities:
            root = owner.transfers_modules[module_key]
            section = (_portal(body, owner, tr(title)) if key == 'pinned-portal' else
                       _panel(body, key, tr(title), root, summary=tr(description_for(key, summary))))
            if key in details:
                widgets.embed_card(details[key].view)
                widgets.paint(details[key].view, None, None, 0)
                _more(owner, section.panel, details[key].view)
            sections.append(section)
            yield
        if feature_flags.PHONE_FEATURES:
            sections[-1].panel.add(OptionRow(content=destination_link(owner, N_('Phone zone in Mobile'),
                'mobile', 'phone-zone').view))
            next(item for item in sections if item.key == 'sending').panel.add(OptionRow(content=destination_link(
                owner, N_('Pair a phone in Mobile'), 'mobile', 'phones/pairing').view))
    elif page_key == 'audio':
        audio = getattr(owner, 'audio_page', None)
        if audio is not None:
            widgets.add(body, audio.view)
            if audio.switch_panel is None:
                sections.append(_Section('routing-status', audio.automatic, search_title=tr(HEAR)))
            else:
                sections.append(_Section('routing-status', audio.switch_panel, search_title=tr(AUDIO_SWITCH_TITLE)))
            sections.append(_Section('output-device', audio.output_panel, search_title=tr(OUTPUT_DEVICE_TITLE)))
            sections.append(_Section('microphone', audio.mic_panel, search_title=tr(SHARE_MICROPHONE_TITLE)))
            audio.add_media_link(destination_link(owner, N_('Route media keys'),
                'features', 'keyboard/key-routes').view)
        else:
            sections.append(_panel(body, 'audio', tr('Audio'), original[1]))
    elif page_key == 'mobile':
        mobile = owner.mobile_workbench
        yield from mobile.grouped()
        mobile.view.setSpacing_(tokens.GROUPED['section_gap'])
        settings_ledger.hold(widgets.add(body, mobile.view))
        sections.extend(_Section(key, panel) for key, panel in zip(
            ('phones', 'phone-zone', 'shortcuts'), mobile._grouped_panels))
        mobile._grouped_panels[1].add(OptionRow(content=destination_link(owner, N_('View offers in Transfers'),
            'transfers', 'receiving').view))
    elif page_key == 'computers':
        for key, title, root in (('computers', tr('Paired computers'), owner.panel.machines_module.view),
                                 ('name', tr('This computer'), owner.panel.own_name_module_view)):
            # These live modules add and replace peer rows during discovery.
            widgets.embed_card(root)
            panel = SectionPanel(title)
            panel.add(OptionRow(content=root))
            widgets.add(body, panel.view)
            sections.append(_Section(key, panel))
            yield
        sections[-1].panel.add(OptionRow(content=destination_link(owner,
            N_('Change computer size on the Crossing map'), 'crossing', 'map/display-size').view))
        sections[-1].panel.add(OptionRow(content=destination_link(owner,
            N_('Manage settings sharing'), 'computers', 'settings-sharing', group='names').view))
        connection = SectionPanel(tr('Connection'), tr('This Mac'))
        owner.hide_switch.words.view.setHidden_(True)
        connection.add(OptionRow(owner.hide_switch.words.text, owner.hide_switch.view,
                                 tr('Hide names and addresses in Beamer and the menu bar.')))
        owner.overview_page.connection_details.setHidden_(False)
        connection.add(OptionRow(content=owner.overview_page.connection_details))
        details = widgets.stack(spacing=12)
        for module in (owner.diagnostics_module, owner.connection_settings_module):
            widgets.embed_card(module.view)
            widgets.add(details, module.view)
        owner.connection_more = connection.add(DisclosureRow(tr('More'), details))
        owner.connection_more.button.view.setAccessibilityLabel_(tr('More connection settings'))
        register_disclosures(owner, 'computers', owner.connection_more)
        connection.add(OptionRow(content=destination_link(owner, N_('Fix permissions in Readiness'),
                                                        'readiness', 'permissions').view))
        widgets.add(body, connection.view)
        sections.append(_Section('connection', connection))
        yield
        import readiness_page
        owner.computer_settings_panels = yield from readiness_page.computer_sections(owner, body)
        sections.extend(_Section(key, panel) for key, panel in owner.computer_settings_panels.items())
        owner.computer_settings_panels['settings-sharing'].add(OptionRow(content=destination_link(
            owner, N_('Change names in Computers'), 'computers', 'name').view))
    elif page_key == 'parity':
        for root in original:
            detach(root)
        comparison = owner.systems_comparison
        yield from comparison.grouped()
        yield
        owner.parity_columns.grouped = True
        owner.parity_header_alignment = [
            owner.parity_columns.view.widthAnchor().constraintEqualToAnchor_(comparison.view.widthAnchor()),
            owner.parity_columns.view.leadingAnchor().constraintEqualToAnchor_(comparison.view.leadingAnchor()),
        ]
        widgets.add(body, comparison.view)
        sections.extend(_Section(str(index), panel) for index, panel in enumerate(comparison.grouped_panels))
        for index, root in enumerate(original[1:]):
            title = next((str(view.stringValue()) for view in _items(root)
                          if isinstance(view, AppKit.NSTextField) and str(view.stringValue())), '')
            sections.append(_panel(body, 'notes-' + str(index), title, root))
            yield
    owner.page_sections[page_key] = sections
    owner.remaining_panels[page_key] = [section.panel for section in sections]
