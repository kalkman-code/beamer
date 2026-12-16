"""The Mobile page, read top to bottom.

Until a phone is paired: the title and what the page is for, then one stage with the code that
puts Beamer Pocket on a phone, and under it the one step after that, Pair a phone, which shows
the pairing codes in place. Once a phone is paired: the same title, then one open deck of
sections, Phones (each phone's row with what it may receive, and Pair another phone) and Phone
zone. Nothing folds and nothing is a drawer, as on Crossing.

Whether a phone is paired is core.mobile_access.paired, the one rule the services share; this
module only arranges the controls, and the handlers stay where they were.
"""
from __future__ import annotations
import json
import uuid

import AppKit
import objc
from core import pairing, mobile_access
from core import desktop_shortcuts_wire as shortcuts_wire
from core import feature_flags
from core import phone_layout
from core import reverse_desktop
from core import phone_zone
from core.i18n import N_, tr, trn
from crossing_page import LOCAL, Section
import mobile_onboarding
import qr
import settings_ledger
import theme
import widgets

PHONE_ZONE_SIZE_NAMES = phone_zone.SIZE_NAMES
PHONE_ZONE_SIZES = phone_zone.SIZES
QR_SIDE = 176


def _open_url(url):
    AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(url))


def phone_zone_size_choices():
    return tuple((key, PHONE_ZONE_SIZE_NAMES[key]) for key in PHONE_ZONE_SIZES)


SYMBOLS = {
    'app': 'app', 'browser': 'safari', 'copy': 'doc.on.doc', 'paste': 'doc.on.clipboard', 'cut': 'scissors',
    'undo': 'arrow.uturn.backward', 'redo': 'arrow.uturn.forward', 'keyboard': 'keyboard', 'text': 'textformat',
    'folder': 'folder', 'media': 'play.fill', 'window': 'macwindow', 'arrow': 'arrow.right', 'star': 'star',
    'code': 'chevron.left.forwardslash.chevron.right', 'terminal': 'terminal',
}
SYMBOL_NAMES = {
    'app': N_('App'), 'browser': N_('Browser'), 'copy': N_('Copy'), 'paste': N_('Paste'), 'cut': N_('Cut'),
    'undo': N_('Undo'), 'redo': N_('Redo'), 'keyboard': N_('Keyboard'), 'text': N_('Text'), 'folder': N_('Folder'),
    'media': N_('Media'), 'window': N_('Window'), 'arrow': N_('Arrow'), 'star': N_('Star'), 'code': N_('Code'),
    'terminal': N_('Terminal'),
}
MODIFIER_NAMES = (('primary', N_('Cmd (Primary)')), ('cmd', N_('Win')), ('ctrl', N_('Ctrl')),
                  ('alt', N_('Opt')), ('shift', N_('Shift')))
CHARACTER_KEY = ''


def symbol_image(name):
    image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
        SYMBOLS.get(name, 'keyboard'), tr(SYMBOL_NAMES.get(name, N_('Keyboard'))))
    return image


def title(value):
    return str(value).replace('_', ' ').capitalize()


def shown_url(url):
    """The address as a person would type it: no scheme, no trailing slash."""
    for prefix in ('https://', 'http://'):
        if url.startswith(prefix):
            url = url[len(prefix):]
    return url.rstrip('/')


class _PopupTarget(AppKit.NSObject):

    def initWithCallback_(self, callback):
        self = objc.super(_PopupTarget, self).init()
        if self is not None:
            self.callback = callback
        return self

    def fire_(self, sender):
        self.callback(sender.indexOfSelectedItem())


class _FieldWatcher(AppKit.NSObject):

    def initWithCallback_(self, callback):
        self = objc.super(_FieldWatcher, self).init()
        if self is not None:
            self.callback = callback
        return self

    def controlTextDidChange_(self, notification):
        self.callback(str(notification.object().stringValue()))


class _PhoneZonePreview(AppKit.NSView):
    def isFlipped(self):
        return True

    @objc.python_method
    def set_geometry(self, config, screens):
        self.config = config
        self.screens = screens
        ratio = phone_zone.preview_aspect_ratio(config, screens)
        if ratio != getattr(self, 'aspect_ratio', None):
            if hasattr(self, 'aspect_constraint'):
                self.aspect_constraint.setActive_(False)
            self.aspect_ratio = ratio
            # Preserve the 1 pt inset on all four sides: (height - 2) = (width - 2) / ratio.
            self.aspect_constraint = self.heightAnchor().constraintEqualToAnchor_multiplier_constant_(
                self.widthAnchor(), 1 / ratio, 2 * (1 - 1 / ratio))
            self.aspect_constraint.setActive_(True)
        self.setNeedsDisplay_(True)

    @objc.python_method
    def preview_rects(self):
        bounds = self.bounds()
        return phone_zone.preview_geometry(
            self.config, self.screens, (0, 0, bounds.size.width, bounds.size.height), inset=1)

    def drawRect_(self, _rect):
        (sx, sy, sw, sh), (zx, zy, zw, zh) = self.preview_rects()
        screen_rect = AppKit.NSMakeRect(sx, sy, sw, sh)
        theme.colour('panel').setFill()
        theme.colour('edge').setStroke()
        outline = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(screen_rect, 5, 5)
        outline.setLineWidth_(1)
        outline.fill()
        outline.stroke()
        zone_rect = AppKit.NSMakeRect(zx, zy, zw, zh)
        theme.colour('signal_dim' if self.config['enabled'] else 'well').setFill()
        theme.colour('signal' if self.config['enabled'] else 'edge').setStroke()
        mark = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(zone_rect, 3, 3)
        mark.fill()
        mark.stroke()


def _qr_view(text, label):
    image = AppKit.NSImageView.alloc().initWithFrame_(((0, 0), (QR_SIDE, QR_SIDE)))
    image.setTranslatesAutoresizingMaskIntoConstraints_(False)
    image.widthAnchor().constraintEqualToConstant_(QR_SIDE).setActive_(True)
    image.heightAnchor().constraintEqualToConstant_(QR_SIDE).setActive_(True)
    if text is not None:
        image.setImage_(qr.image(text, QR_SIDE))
    image.setAccessibilityLabel_(label)
    return image


def _detach(view):
    parent = view.superview()
    if isinstance(parent, AppKit.NSStackView):
        parent.removeArrangedSubview_(view)
    view.removeFromSuperview()


class MobilePage:

    def __init__(self, app):
        for _ in self._build(app):
            pass

    @classmethod
    def prepare(cls, app):
        page = cls.__new__(cls)
        yield from page._build(app)
        return page

    def _build(self, app):
        self.app = app
        self._retained = {}
        self._retention_scope = 'shared'
        self._wide = None
        self.pairing = mobile_onboarding.PairingCards()
        self.pairing_module = widgets.Module()
        self._pairing_signature = None
        self.reverse_controls = widgets.stack(spacing=10)
        self._reverse_signature = None
        self._build_pairing_cards()
        yield
        self.view = widgets.stack(spacing=24)
        self.view.setIdentifier_('mobile-workbench')
        self.view.setDetachesHiddenViews_(True)
        self.download_view = self._build_stage()
        settings_ledger.hold(widgets.add(self.view, self.download_view))
        yield
        # The phone rows are the Computers panel's: it builds and refreshes them, this page only
        # places them. A page built without the panel (the unit tests) gets an empty list.
        panel = getattr(app, 'panel', None)
        self.phone_list = panel.phone_list if panel is not None else widgets.stack(spacing=8)
        _detach(self.phone_list)
        self.pair_button = widgets.action_button(tr('Pair a phone'), lambda: self.open_pairing(refresh=True),
                                                 scale='small', single_line=True)
        self.pair_hint = widgets.note(tr('Once Pocket is on your phone, pair it here.'), reading=False)
        self.pair_row = widgets.stack(vertical=False, spacing=12)
        self.pair_row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.pair_row.addArrangedSubview_(self.pair_button.view)
        self.pair_row.addArrangedSubview_(self.pair_hint.view)
        # The Computers pairing sheet, when a phone pairs through it, lands here.
        self.phones_section = Section(
            tr('Phones'), LOCAL, self.phone_list, self.reverse_controls, self.pair_row, self.pairing_module.view,
            narrow=(self.pair_row,), tip=tr('Pairing and what each phone may receive belong to this Mac.'))
        self.phones_section.view.setIdentifier_('mobile-phones')
        self.phones_section.head.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        settings_ledger.hold(widgets.add(self.view, self.phones_section.view))
        yield
        self.phone_zone_module = widgets.Module()
        self.zone_section = Section(tr('Phone zone'), LOCAL, self.phone_zone_module.view,
                                    tip=tr("The strip sits on this Mac's screen."))
        self.zone_section.view.setIdentifier_('mobile-zone')
        settings_ledger.hold(widgets.add(self.view, self.zone_section.view))
        self._phone_zone_signature = None
        self._render_phone_zone()
        yield
        self.shortcuts_module = widgets.Module()
        self.shortcuts_module.view.setIdentifier_('mobile-shortcuts')
        settings_ledger.hold(widgets.add(self.view, self.shortcuts_module.view))
        self._shortcut_draft = None
        self._shortcut_signature = None
        self._shortcut_error = ''
        self._render_shortcuts()
        yield
        self.phone_video_feature = None
        from core import feature_flags
        if feature_flags.PHONE_VIDEO_ENABLED:
            from phone_video_ui import PhoneVideoFeature
            self.phone_video_feature = PhoneVideoFeature(app)
            widgets.add(self.view, self.phone_video_feature.view)
        self.refresh()

    def grouped(self):
        from grouped_settings import SectionPanel, OptionRow, ChildWell
        self._grouped_panels = []
        old = (self.phones_section.view, self.zone_section.view, self.shortcuts_module.view)
        self._grouped_legacy = old
        for view in old:
            _detach(view)
        phones = SectionPanel(tr('Phones'), tr('This Mac'))
        # Unpaired, the code that gets Pocket is the panel's first row, over Pair a phone: one
        # section in the page's card style, not a bordered column above a separate strip.
        _detach(self.download_view)
        _detach(self.download_layout.view)
        self.download_row = phones.add(OptionRow(content=self.download_layout.view))
        self.download_row.view.setIdentifier_('mobile-download')
        self.download_view = self.download_layout.view
        for view in (self.phone_list, self.reverse_controls, self.pair_row, self.pairing_module.view):
            phones.add(OptionRow(content=view))
        self.phones_section.view = phones.view
        self.phones_section.header = phones.heading
        self.phones_section.head = phones.heading
        yield
        zone = SectionPanel(tr('Phone zone'), tr('This Mac'))
        if hasattr(self, 'phone_zone_enabled'):
            zone.add(OptionRow(content=self.phone_zone_intro.view))
            master = zone.add(OptionRow(tr('Enable Phone zone'), self.phone_zone_enabled.view))
            self.phone_zone_well = master.add_well(ChildWell())
            for title, popup in ((tr('Screen'), self.phone_zone_screen),
                                 (tr('Position'), self.phone_zone_position), (tr('Size'), self.phone_zone_size)):
                self.phone_zone_well.add(OptionRow(title, widgets.compact_popup(popup), child=True))
            preview = widgets.stack(spacing=8)
            for view in (self.phone_zone_fallback.view, self.phone_zone_preview_label.view,
                         self.phone_zone_preview, self.phone_zone_status.view, self.phone_zone_error.view):
                widgets.add(preview, view)
            zone.add(OptionRow(content=preview))
        else:
            zone.add(OptionRow(content=self.phone_zone_module.view))
        self.zone_section.view = zone.view
        yield
        shortcuts = SectionPanel(tr('Desktop shortcuts'), tr('This Mac'))
        widgets.embed_card(self.shortcuts_module.view)
        self.shortcuts_module.body.arrangedSubviews()[0].setHidden_(True)
        shortcuts.add(OptionRow(content=self.shortcuts_module.view))
        self.shortcuts_section = shortcuts
        for panel in (phones, zone, shortcuts):
            widgets.add(self.view, panel.view)
            self._grouped_panels.append(panel)
        if hasattr(self, 'phone_zone_enabled'):
            import phone_zone_mac
            self._reflect_phone_zone(phone_zone.normalise(self.app.settings_store.current().get('phone_zone')),
                                     phone_zone_mac.displays())
        self.refresh()

    @property
    def mobile_unlocked(self):
        store = getattr(self.app, 'settings_store', None)
        return mobile_onboarding.unlocked(store.current() if store is not None else {})

    @property
    def pairing_service(self):
        return getattr(getattr(self.app, 'panel', None), 'service', None)

    # ----- stage -----

    def _build_stage(self):
        """The code that gets Pocket: the QR on the left, what it is and the address on the right,
        in one frame like the map on Crossing."""
        host = widgets.stack(spacing=12)
        host.setIdentifier_('mobile-download')
        host.setDetachesHiddenViews_(True)
        frame = widgets.card(stroke='edge')
        frame.layer().setMasksToBounds_(True)
        tile = widgets.stack(spacing=0)
        self.download_image = _qr_view(mobile_access.DOWNLOAD_URL, tr('Get Beamer Pocket'))
        widgets.add(tile, self.download_image, full_width=False)
        # Below the column fill (490): stacked, the tile is tied to the column's width, and a
        # stronger hug pulled the whole card in to the QR's width, a third of the page.
        widgets.hug(tile, 480)
        words = widgets.stack(spacing=6)
        heading = widgets.Label(tr('Get Beamer Pocket'), theme.TYPE['body'], 700, wrap=True)
        widgets.add(words, heading.view)
        self.download_description = widgets.note(
            tr('Use your phone as the trackpad and keyboard for this computer.'), reading=False)
        widgets.add(words, self.download_description.view)
        self.download_note = widgets.note(
            tr("Pocket for iPhone and Android is in an invited test. Scan the code with your phone's camera to ask for a place."), reading=False)
        widgets.add(words, self.download_note.view)
        address = shown_url(mobile_access.DOWNLOAD_URL)
        # The app's own link style, in the reading face: a monospaced title spread each dot over a
        # full cell, so the address read as "beamerapp. co. uk/pocket".
        self.download_address = widgets.action_button(
            address, lambda: _open_url(mobile_access.DOWNLOAD_URL), style='link', scale='small',
            text_alignment=AppKit.NSTextAlignmentLeft, single_line=True)
        self.download_address.view.setAccessibilityLabel_(tr('Address of Beamer Pocket'))
        self.download_address.view.setToolTip_(mobile_access.DOWNLOAD_URL)
        widgets.add(words, self.download_address.view)
        words.setCustomSpacing_afterView_(10, self.download_note.view)
        self.download_layout = widgets.SideBySide(tile, words, QR_SIDE, 210, gap=20)
        frame.addSubview_(self.download_layout.view)
        widgets.pin(self.download_layout.view, frame)
        widgets.add(host, frame)
        return host

    # ----- pairing codes -----

    def _build_pairing_cards(self):
        body = self.pairing_module.body
        self.pairing_status = widgets.note('', reading=False)
        widgets.add(body, self.pairing_status.view)
        cards = []
        self.pairing_images = {}
        self.pairing_labels = {}
        for platform, label in (('ios', N_('iPhone and iPad')), ('android', N_('Android'))):
            card = widgets.stack(spacing=10)
            heading = widgets.Label(tr(label), theme.TYPE['body'], 600, wrap=True)
            self.pairing_labels[platform] = heading.view
            widgets.add(card, heading.view)
            image = _qr_view(None, tr('{platform} phone pairing QR').format(platform=tr(label)))
            widgets.add(card, image, full_width=False)
            self.pairing_images[platform] = image
            cards.append(card)
        self.pairing_layout = widgets.SideBySide(*cards, 260, 260, gap=20)
        self.pairing_cards = self.pairing_layout.view
        equal = cards[0].widthAnchor().constraintEqualToAnchor_(cards[1].widthAnchor())
        equal.setPriority_(750)
        equal.setActive_(True)
        widgets.add(body, self.pairing_cards)
        widgets.add(body, widgets.note(tr('Scan the code for your phone in Pocket. Pairing needs this computer to be reachable, normally on the same network.'), reading=False).view)
        self.pairing_manual = widgets.note('', reading=False)
        widgets.add(body, self.pairing_manual.view)
        self.pairing_actions = widgets.stack(vertical=False, spacing=10)
        self.refresh_pairing = widgets.action_button(tr('New codes'), lambda: self.open_pairing(refresh=True),
                                                     scale='small', single_line=True)
        self.cancel_pairing = widgets.action_button(tr('Cancel pairing'), self.cancel_pairing_codes,
                                                    scale='small', single_line=True)
        widgets.add(self.pairing_actions, self.refresh_pairing.view, full_width=False)
        widgets.add(self.pairing_actions, self.cancel_pairing.view, full_width=False)
        widgets.add(body, self.pairing_actions)


    def activate(self):
        """Opening the page starts nothing: the codes appear when Pair a phone is pressed."""
        self.refresh()

    def open_pairing(self, *, refresh=False):
        panel = getattr(self.app, 'panel', None)
        if panel is not None and not self.pairing.opened:
            panel.stop_showing()
        self.pairing.open(self.pairing_service, refresh=refresh)
        self._refresh_pairing_cards()
        refresh_activity = getattr(self.app, 'refresh_activity_handler', None)
        if refresh_activity is not None:
            refresh_activity(visible=True)

    def cancel_pairing_codes(self):
        self.pairing.cancel(self.pairing_service)
        self.pairing.opened = False
        self._refresh_pairing_cards()

    def _refresh_pairing_cards(self):
        store = getattr(self.app, 'settings_store', None)
        hide = bool(store and store.current().get('hide_addresses'))
        state = self.pairing.snapshot(self.pairing_service, hide_addresses=hide)
        if state['status'] == 'paired':
            self.pairing.opened = False
        opened = self.pairing.opened
        self.pairing_module.view.setHidden_(not opened)
        self.pair_row.setHidden_(opened)
        self.pairing_cards.setHidden_(not state['live'] or hide)
        status = {
            'idle': N_('Get new codes to pair from Pocket.'),
            'known': N_('This computer still remembers the phone. Remove the pairing on both devices, then scan a new code.'),
            'known_there': N_('Pocket may still remember this computer. Remove the pairing on both devices, then scan a new code.'),
            'expired': N_('Pairing expired. Get new codes to try again.'),
            'cancelled': N_('Pairing cancelled. Get new codes to try again.'),
            'paired': N_('Phone paired. You can pair another phone at any time.'),
            'unavailable': N_('Pairing is unavailable. Check the network, then get new codes.'),
        }.get(state['status'], N_('Pairing did not complete. Get new codes to try again.'))
        status = (trn('Pairing codes expire in {seconds} second.', 'Pairing codes expire in {seconds} seconds.',
                      state['seconds']) if state['status'] == 'live' else tr(status))
        self.pairing_status.set(status.format(seconds=state['seconds']))
        # Cancel closes the codes whatever their state: expired or unavailable, it is the way back
        # to the Pair a phone button.
        self.cancel_pairing.set_enabled(True)
        manual = (tr("Addresses are hidden. Change address privacy in Computers → Connection to use pairing codes or enter an address.") if hide else
                  tr('In older Pocket, enter the computer address, port and six-digit code: {manual}').format(manual=state['manual'])
                  if state['live'] and state['manual'] else '')
        self.pairing_manual.set(manual)
        self.pairing_manual.view.setHidden_(not manual)
        signature = tuple(state['urls'].items()) if state['live'] and not hide else None
        if signature != self._pairing_signature:
            self._pairing_signature = signature
            for platform, image in self.pairing_images.items():
                image.setImage_(qr.image(state['urls'][platform], QR_SIDE) if signature is not None else None)
        for panel in getattr(self, '_grouped_panels', ()):
            panel.refresh()

    def _gate(self, view, enabled=True):
        enabled = bool(enabled and self.mobile_unlocked)
        if hasattr(view, 'setEnabled_'):
            view.setEnabled_(enabled)
        if not self.mobile_unlocked:
            view.setAccessibilityHelp_(tr('Phone controls are disabled until the first successful pairing.'))
        return enabled

    def _guarded(self, callback):
        return lambda *args: callback(*args) if self.mobile_unlocked else None

    @property
    def retained(self):
        return self._retained.setdefault(self._retention_scope, [])

    def _retain_pane(self, name):
        self._retention_scope = name
        self._retained[name] = []

    def _clear(self, stack):
        for view in list(stack.arrangedSubviews()):
            stack.removeArrangedSubview_(view)
            view.removeFromSuperview()

    def _note(self, parent, words, ink='ink_2'):
        label = widgets.note(tr(words), ink=ink, reading=False)
        widgets.add(parent, label.view)
        return label

    def _heading(self, parent, words):
        widgets.add(parent, widgets.Label(tr(words), 16, 600, wrap=True).view)

    def _button(self, parent, label, callback, *, enabled=True, primary=False, identifier=None):
        label = tr(label)
        button = widgets.action_button(label, self._guarded(callback), style='primary' if primary else 'plain', full_width=True)
        button.set_enabled(self._gate(button.view, enabled))
        button.view.setAccessibilityLabel_(label)
        if identifier:
            button.view.setIdentifier_(identifier)
        widgets.add(parent, button.view)
        self.retained.append(button)
        return button

    def _popup(self, parent, label, choices, value, callback, enabled=True):
        choices = list(choices)
        popup = widgets.choice_state()
        popup.setTranslatesAutoresizingMaskIntoConstraints_(False)
        popup.addItemsWithTitles_([tr(str(name)) for _key, name in choices])
        keys = [key for key, _name in choices]
        popup.mobile_keys = keys
        if value in keys:
            popup.selectItemAtIndex_(keys.index(value))
        popup.setFont_(theme.font(theme.TYPE['body']))
        self._gate(popup, enabled and choices)
        popup.setAccessibilityLabel_(tr(label))
        popup.setIdentifier_('mobile-' + label.lower().replace(' ', '-'))
        widgets.squeeze(popup)
        target = _PopupTarget.alloc().initWithCallback_(self._guarded(lambda index: callback(keys[index]) if index >= 0 else None))
        popup.setTarget_(target)
        popup.setAction_('fire:')
        self.retained.append(target)
        popup_frame = widgets.themed_popup(popup)
        popup_frame.widthAnchor().constraintLessThanOrEqualToConstant_(240).setActive_(True)
        row, _words = widgets.field_row(tr(label), popup_frame, compact=True)
        row.field_owner.set_balanced()
        widgets.add(parent, row)
        return popup

    def run(self, command, **_kwargs):
        if command == 'pair':
            self.open_pairing()

    def handle_legacy_message(self, peer_id=None, message=None):
        return phone_layout.handle_legacy_message(peer_id, message)

    receive = handle_legacy_message

    def refresh(self):
        unlocked = self.mobile_unlocked
        if getattr(self, 'phone_video_feature', None) is not None:
            self.phone_video_feature.view.setHidden_(not unlocked)
            if unlocked:
                self.phone_video_feature.refresh()
        if not unlocked and getattr(self, '_last_unlocked', False) and self.pairing.live:
            self.pairing.cancel(self.pairing_service)
            self.pairing.opened = False
        self._refresh_pairing_cards()
        self.download_view.setHidden_(unlocked)
        # Unpaired, the Phones section is only its Pair a phone row and the codes it opens: no
        # heading over an empty list, and no rule under it.
        self.phones_section.header.setHidden_(not unlocked)
        self.phones_section.rule.setHidden_(not unlocked)
        # Unpaired, the row goes back into the padded body: the outer rows stack has no insets,
        # so a row placed there sat on the card's left edge and hung off its bottom.
        target = self.phones_section.head if unlocked else self.phones_section.body
        if not hasattr(self, '_grouped_panels') and self.pair_row.superview() != target:
            _detach(self.pair_row)
            if unlocked:
                target.addArrangedSubview_(self.pair_row)
            else:
                target.insertArrangedSubview_atIndex_(self.pair_row, 0)
        # An empty phone list still costs a stack gap above the row.
        self.phone_list.setHidden_(not unlocked or not self.phone_list.arrangedSubviews())
        self.pair_button.set_title(tr('Pair another phone') if unlocked else tr('Pair a phone'))
        self.pair_hint.view.setHidden_(unlocked)
        self.zone_section.view.setHidden_(not unlocked)
        if hasattr(self, 'shortcuts_section'):
            self.shortcuts_section.view.setHidden_(not unlocked)
        self._last_unlocked = unlocked
        self._render_phone_zone()
        self._render_shortcuts()
        getattr(self, '_refresh_reverse_controls', lambda: None)()
        self.reflow()
        for panel in getattr(self, '_grouped_panels', ()):
            panel.refresh()

    def _reverse_server(self):
        return getattr(getattr(self.app, 'windows_input', None), 'server', None)

    def _refresh_reverse_controls(self):
        """A row for each phone that offers control: its state, Accept or Stop. Hidden when none does."""
        server = self._reverse_server()
        rows = server.reverse_offers() if getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and server is not None else []
        signature = tuple((row['id'], row['name'], row['state']) for row in rows)
        if signature == self._reverse_signature:
            return
        self._reverse_signature = signature
        self._retain_pane('reverse')
        self._clear(self.reverse_controls)
        for row in rows:
            view = reverse_desktop.row_view(row)
            self._heading_text(self.reverse_controls, view['title'])
            label = widgets.note(view['status'], reading=False)
            widgets.add(self.reverse_controls, label.view)
            if view['action'] is not None:
                self._button(self.reverse_controls, view['action_label'],
                             lambda peer=row['id'], action=view['action']: self._reverse_action(peer, action),
                             primary=view['action'] == 'accept',
                             identifier='mobile-reverse-' + view['action'])
        self.reverse_controls.setHidden_(not rows)

    def _heading_text(self, parent, text):
        widgets.add(parent, widgets.Label(text, 16, 600, wrap=True).view)

    def _reverse_action(self, peer, action):
        controller = self.app.controller
        (controller.accept_reverse if action == 'accept' else controller.stop_reverse)(peer)
        self._reverse_signature = None
        self._refresh_reverse_controls()

    def deactivate(self):
        self.pairing.cancel(self.pairing_service)
        self.pairing.opened = False
        self._refresh_pairing_cards()

    def reflow(self):
        width = self._available_width()
        grouped = hasattr(self, '_grouped_panels')
        def available(view):
            nested = view.bounds().size.width
            return nested if grouped and nested > 0 else width

        self.download_layout.update_orientation(
            available(self.download_layout.view))
        self.pairing_layout.update_orientation(
            available(self.pairing_layout.view))
        actions_width = available(self.pairing_actions)
        self.pairing_actions.setOrientation_(
            AppKit.NSUserInterfaceLayoutOrientationVertical
            if 0 < actions_width < 400
            else AppKit.NSUserInterfaceLayoutOrientationHorizontal
        )
        pair_width = available(self.pair_row)
        self.pair_row.setOrientation_(
            AppKit.NSUserInterfaceLayoutOrientationVertical
            if not self.mobile_unlocked and 0 < pair_width < 520
            else AppKit.NSUserInterfaceLayoutOrientationHorizontal
        )
        self.pair_row.setAlignment_(
            AppKit.NSLayoutAttributeLeading if not self.mobile_unlocked and 0 < pair_width < 520
            else AppKit.NSLayoutAttributeCenterY)
        wide = width <= 0 or width >= 720
        if wide != self._wide:
            self._wide = wide
            self._shortcut_signature = None
            self._render_shortcuts()

    def _available_width(self):
        return self.view.bounds().size.width

    def _render_phone_zone(self):
        store = getattr(self.app, 'settings_store', None)
        if store is None:
            return
        import phone_zone_mac

        config = phone_zone.normalise(store.current().get('phone_zone'))
        screens = phone_zone_mac.displays()
        display_signature = tuple((row['id'], row['name'], row['rect'], row.get('primary')) for row in screens)
        signature = (self.mobile_unlocked, tuple(sorted(config.items())), display_signature)
        if signature == self._phone_zone_signature:
            return
        self._phone_zone_signature = signature
        if hasattr(self, 'phone_zone_enabled'):
            self._reflect_phone_zone(config, screens)
            return
        self._retain_pane('phone-zone')
        body = self.phone_zone_module.body
        self._clear(body)
        self.phone_zone_intro = self._note(body, N_('Drag files onto a strip at the edge of your screen to send them to your phone.'))
        enabled = widgets.Switch(tr(N_('Enable')), on_change=self._phone_zone_enable_changed)
        self.phone_zone_enabled = enabled
        enabled.value = config['enabled']
        enabled.set_enabled(self.mobile_unlocked)
        self._gate(enabled.view)
        enabled.view.setAccessibilityLabel_(tr(N_('Enable Phone zone')))
        enabled_row, _ = widgets.field_row(tr(N_('Enable Phone zone')), enabled.view)
        enabled.words.view.setHidden_(True)
        enabled_row.field_owner.set_balanced()
        widgets.add(body, enabled_row)
        self.retained.append(enabled)
        choices = [('primary', N_('Primary screen'))]
        for display in screens:
            if not display.get('primary'):
                name = (display['name'] if not display['id'].startswith('session:') else
                        tr(N_('{name} · This session')).format(name=display['name']))
                choices.append((display['id'], name))
        _selected, fallback = phone_zone.selection(config, screens) if screens else (None, True)
        screen_choices = list(choices)
        if config['screen_id'] not in [key for key, _label in screen_choices]:
            screen_choices.append((config['screen_id'], N_('Unavailable screen')))
        fields = widgets.stack(spacing=8)
        self.phone_zone_screen = self._popup(fields, N_('Screen'), screen_choices, config['screen_id'],
                    lambda value: self._save_phone_zone(screen_id=value), enabled=config['enabled'])
        self.phone_zone_position = self._popup(fields, N_('Position'), list(phone_zone.POSITION_NAMES.items()), config['position'],
            lambda value: self._save_phone_zone(position=value), enabled=config['enabled'])
        self.phone_zone_size = self._popup(fields, N_('Size'), phone_zone_size_choices(),
                    config['size'], lambda value: self._save_phone_zone(size=value), enabled=True)
        widgets.add(body, fields)
        self.phone_zone_fallback = self._note(body, N_('Screen unavailable — using primary'))
        self.phone_zone_fallback.view.setHidden_(not fallback)
        self.phone_zone_preview_label = self._note(body, N_('Where the strip sits on your screen'), 'ink_2')
        preview = _PhoneZonePreview.alloc().init()
        self.phone_zone_preview = preview
        preview.setWantsLayer_(True)
        width, height = PHONE_ZONE_SIZES[config['size']]
        preview.setAccessibilityLabel_(tr(N_('Phone zone preview, {state}, {width} by {height} logical pixels')).format(
            state=tr(N_('on')) if config['enabled'] else tr(N_('off')), width=width, height=height))
        preview.set_geometry(config, screens)
        widgets.add(body, preview)
        self.phone_zone_status = widgets.note(phone_zone.status_text(config, screens), ink='ink_2', reading=False)
        widgets.add(body, self.phone_zone_status.view)
        self.phone_zone_error = widgets.note('')
        self.phone_zone_error.view.setHidden_(True)
        widgets.add(body, self.phone_zone_error.view)

    def _reflect_phone_zone(self, config, screens):
        if hasattr(self, 'phone_zone_well'):
            self.phone_zone_well.set_enabled(True)
        choices = [('primary', tr('Primary screen'))]
        choices.extend((screen['id'], screen['name']) for screen in screens if not screen.get('primary'))
        if config['screen_id'] not in [key for key, _name in choices]:
            choices.append((config['screen_id'], tr('Unavailable screen')))
        self.phone_zone_enabled.value = config['enabled']
        self.phone_zone_enabled.set_enabled(self.mobile_unlocked)
        for popup, rows, selected in (
                (self.phone_zone_screen, choices, config['screen_id']),
                (self.phone_zone_position, [(key, tr(name)) for key, name in phone_zone.POSITION_NAMES.items()], config['position']),
                (self.phone_zone_size, [(key, tr(name)) for key, name in phone_zone_size_choices()], config['size'])):
            popup.mobile_keys[:] = [key for key, _name in rows]
            popup.removeAllItems()
            popup.addItemsWithTitles_([name for _key, name in rows])
            popup.selectItemAtIndex_(popup.mobile_keys.index(selected))
            popup.setEnabled_(self.mobile_unlocked and (config['enabled'] or popup is self.phone_zone_size))
        _selected, fallback = phone_zone.selection(config, screens) if screens else (None, True)
        self.phone_zone_fallback.view.setHidden_(not fallback)
        self.phone_zone_status.set(phone_zone.status_text(config, screens))
        width, height = PHONE_ZONE_SIZES[config['size']]
        self.phone_zone_preview.setAccessibilityLabel_(tr('Phone zone preview, {state}, {width} by {height} logical pixels').format(
            state=tr('on') if config['enabled'] else tr('off'), width=width, height=height))
        self.phone_zone_preview.set_geometry(config, screens)
        if hasattr(self, 'phone_zone_well'):
            self.phone_zone_well.set_enabled(self.mobile_unlocked)

    def _phone_zone_enable_changed(self, enabled):
        self._save_phone_zone(enabled=bool(enabled))

    def _save_phone_zone(self, **changes):
        if not self.mobile_unlocked:
            return
        from settings_store import SettingsError

        store = self.app.settings_store
        config = phone_zone.normalise(store.current().get('phone_zone'))
        config.update(changes)
        try:
            store.set_phone_zone(config)
            self.phone_zone_error.set('')
            self.phone_zone_error.view.setHidden_(True)
            self._phone_zone_signature = None
            self._render_phone_zone()
        except (SettingsError, ValueError, OSError, TypeError) as error:
            self.phone_zone_error.set(str(error), ink='fault')
            self.phone_zone_error.view.setHidden_(False)
        for panel in getattr(self, '_grouped_panels', ()):
            panel.refresh()

    def _shortcut_doc(self):
        store = getattr(self.app, 'settings_store', None)
        return shortcuts_wire.document(store.current().get('mobile_shortcuts') if store is not None else None)

    def _render_shortcuts(self):
        store = getattr(self.app, 'settings_store', None)
        if store is None:
            return
        doc = self._shortcut_doc()
        draft = self._shortcut_draft
        signature = (self.mobile_unlocked, json.dumps(doc, sort_keys=True), json.dumps(draft, sort_keys=True),
                     self._shortcut_error)
        if signature == self._shortcut_signature:
            return
        self._shortcut_signature = signature
        self._retain_pane('shortcuts')
        body = self.shortcuts_module.body
        self._clear(body)
        if not hasattr(self, '_grouped_panels'):
            self._heading(body, N_('Desktop shortcuts'))
        self._note(body, N_('Key combinations Pocket can show as a Desktop shortcuts block. Pocket runs them on the computer it controls.'))
        # The Phones card directly above already says to pair first; repeating it here read as
        # a second, card-local instruction ("pair it here") in a card that cannot pair.
        items = doc['shortcuts']
        if not items:
            self._note(body, N_('No shortcuts yet.'))
        for index, item in enumerate(items):
            body_row = widgets.stack(vertical=False, spacing=8)
            icon = AppKit.NSImageView.imageViewWithImage_(symbol_image(item['icon']))
            icon.setTranslatesAutoresizingMaskIntoConstraints_(False)
            icon.widthAnchor().constraintEqualToConstant_(22).setActive_(True)
            icon.setContentTintColor_(theme.colour('ink'))
            widgets.add(body_row, icon, full_width=False)
            words = widgets.stack(spacing=2)
            widgets.add(words, widgets.Label(item['name'], theme.TYPE['body'], 600, wrap=True).view)
            widgets.add(words, widgets.Label(shortcuts_wire.chord_text(item['chord'], 'macos'),
                                             theme.TYPE['small'], ink='ink_2', mono=True).view)
            widgets.hug(words, AppKit.NSLayoutPriorityDefaultLow)
            widgets.add(body_row, words)
            for label, callback, enabled in (
                    (N_('Edit'), lambda item=item: self._edit_shortcut(item['id']), True),
                    (N_('Up'), lambda i=index: self._move_shortcut(i, -1), index > 0),
                    (N_('Down'), lambda i=index: self._move_shortcut(i, 1), index < len(items) - 1),
                    (N_('Delete'), lambda item=item: self._delete_shortcut(item['id']), True)):
                button = widgets.action_button(tr(label), self._guarded(callback), style='plain')
                button.set_enabled(self._gate(button.view, enabled))
                button.view.setAccessibilityLabel_('%s %s' % (tr(label), item['name']))
                widgets.add(body_row, button.view, full_width=False)
                self.retained.append(button)
            widgets.add(body, body_row)
        if draft is None:
            full = len(items) >= shortcuts_wire.MAX_SHORTCUTS
            self._button(body, N_('Add shortcut'), self._add_shortcut, enabled=not full, identifier='mobile-add-shortcut')
            if full:
                self._note(body, N_('Pocket shows up to 32 shortcuts.'))
        else:
            self._render_shortcut_editor(body, draft)
        if self._shortcut_error:
            widgets.add(body, widgets.note(self._shortcut_error, ink='fault').view)

    def _render_shortcut_editor(self, body, draft):
        widgets.add(body, widgets.hairline())
        self._heading(body, N_('Edit shortcut') if draft['id'] else N_('New shortcut'))
        container, control = widgets.field(mono=False)
        control.setStringValue_(draft['name'])
        control.setPlaceholderString_(tr(N_('Name')))
        control.setAccessibilityLabel_(tr(N_('Shortcut name')))
        control.setIdentifier_('mobile-shortcut-name')
        control.setDelegate_(_FieldWatcher.alloc().initWithCallback_(lambda text: draft.__setitem__('name', text)))
        self.retained.append(control.delegate())
        self._note(body, N_('Name'))
        widgets.add(body, container)
        self._note(body, N_('Symbol'))
        buttons = []
        for name in shortcuts_wire.ICONS:
            button = widgets.action_button(tr(SYMBOL_NAMES[name]),
                                           self._guarded(lambda name=name: self._set_draft(icon=name)),
                                           style='live' if draft['icon'] == name else 'plain')
            # Equal grid cells must outgrow the compact-button cap without capping the module.
            # Keep that cap below HOLD, like the button's measured width preference.
            for constraint in list(button.view.constraints()):
                if (constraint.firstItem() == button.view and constraint.secondItem() is None
                        and constraint.firstAttribute() == AppKit.NSLayoutAttributeWidth
                        and constraint.relation() == AppKit.NSLayoutRelationLessThanOrEqual):
                    constraint.setActive_(False)
                    constraint.setPriority_(AppKit.NSLayoutPriorityDragThatCannotResizeWindow)
                    constraint.setActive_(True)
            button.view.setImage_(symbol_image(name))
            button.view.setImagePosition_(AppKit.NSImageLeft)
            button.view.setAccessibilityLabel_(tr(SYMBOL_NAMES[name]))
            button.view.setAccessibilityValue_(1 if draft['icon'] == name else 0)
            buttons.append(button.view)
            self.retained.append(button)
        settings_ledger.hold(widgets.add(body, widgets.grid(buttons, columns=4 if self._wide is not False else 2)))
        self._note(body, N_('Keys'))
        switches = []
        for key, label in MODIFIER_NAMES:
            switch = widgets.Switch(tr(label), on_change=lambda on, key=key: self._set_modifier(key, on))
            switch.value = key in draft['modifiers']
            switches.append(switch.view)
            self.retained.append(switch)
        settings_ledger.hold(widgets.add(body, widgets.grid(switches, columns=3 if self._wide is not False else 1)))
        named = shortcuts_wire.NAMED_KEYS
        choices = [(CHARACTER_KEY, tr(N_('A character')))] + [(name, name.replace('_', ' ')) for name in named]
        menu = widgets.MenuChoice(choices, on_change=lambda value: self._set_draft(key_name=value))
        menu.popup.setAccessibilityLabel_(tr(N_('Key')))
        menu.value = draft['key_name']
        widgets.add(body, menu.view)
        self.retained.append(menu)
        if draft['key_name'] == CHARACTER_KEY:
            container, char = widgets.field(mono=False)
            char.setStringValue_(draft['character'])
            char.setPlaceholderString_(tr(N_('One character')))
            char.setAccessibilityLabel_(tr(N_('Character')))
            char.setIdentifier_('mobile-shortcut-character')
            char.setDelegate_(_FieldWatcher.alloc().initWithCallback_(lambda text: draft.__setitem__('character', text)))
            self.retained.append(char.delegate())
            widgets.add(body, container)
        actions = widgets.stack(vertical=False, spacing=10)
        save = widgets.action_button(tr(N_('Save shortcut')), self._guarded(self._save_shortcut), style='primary')
        cancel = widgets.action_button(tr(N_('Cancel')), self._guarded(self._cancel_shortcut))
        for button in (save, cancel):
            widgets.add(actions, button.view, full_width=False)
            self.retained.append(button)
        widgets.add(body, actions)

    def _set_draft(self, **changes):
        draft = self._shortcut_draft
        if draft is None:
            return
        draft.update(changes)
        self._shortcut_error = ''
        self._shortcut_signature = None
        self._render_shortcuts()

    def _set_modifier(self, key, on):
        draft = self._shortcut_draft
        if draft is None:
            return
        mods = set(draft['modifiers'])
        (mods.add if on else mods.discard)(key)
        draft['modifiers'] = [m for m in shortcuts_wire.MODIFIERS if m in mods]

    def _add_shortcut(self):
        self._shortcut_draft = {'id': None, 'name': '', 'icon': 'star', 'modifiers': ['primary'],
                                'key_name': CHARACTER_KEY, 'character': ''}
        self._shortcut_error = ''
        self._render_shortcuts()

    def _edit_shortcut(self, ident):
        item = next((i for i in self._shortcut_doc()['shortcuts'] if i['id'] == ident), None)
        if item is None:
            return
        key = item['chord']['key']
        named = key in shortcuts_wire.NAMED_KEYS
        self._shortcut_draft = {'id': ident, 'name': item['name'], 'icon': item['icon'],
                                'modifiers': list(item['chord']['modifiers']),
                                'key_name': key if named else CHARACTER_KEY, 'character': '' if named else key}
        self._shortcut_error = ''
        self._render_shortcuts()

    def _cancel_shortcut(self):
        self._shortcut_draft = None
        self._shortcut_error = ''
        self._render_shortcuts()

    def _save_shortcut(self):
        draft = self._shortcut_draft
        if draft is None:
            return
        key = draft['character'] if draft['key_name'] == CHARACTER_KEY else draft['key_name']
        try:
            item = shortcuts_wire.shortcut({
                'id': draft['id'] or str(uuid.uuid4()), 'name': draft['name'], 'icon': draft['icon'],
                'chord': {'key': key, 'modifiers': draft['modifiers']}})
        except ValueError as error:
            self._shortcut_error = str(error)
            self._render_shortcuts()
            return
        items = self._shortcut_doc()['shortcuts']
        if draft['id']:
            items = [item if i['id'] == draft['id'] else i for i in items]
        else:
            items = items + [item]
        if self._store_shortcuts(items):
            self._shortcut_draft = None
        self._render_shortcuts()

    def _move_shortcut(self, index, step):
        items = self._shortcut_doc()['shortcuts']
        target = index + step
        if 0 <= target < len(items):
            items[index], items[target] = items[target], items[index]
            self._store_shortcuts(items)
            self._render_shortcuts()

    def _delete_shortcut(self, ident):
        self._store_shortcuts([i for i in self._shortcut_doc()['shortcuts'] if i['id'] != ident])
        self._render_shortcuts()

    def _store_shortcuts(self, items):
        from settings_store import SettingsError

        try:
            self.app.settings_store.set_mobile_shortcuts(items)
        except (SettingsError, OSError, ValueError) as error:
            self._shortcut_error = str(error)
            return False
        self._shortcut_error = ''
        responder = getattr(getattr(self.app, 'controller', None), 'responder', None)
        if responder is not None:
            responder.send_shortcuts()
        return True
