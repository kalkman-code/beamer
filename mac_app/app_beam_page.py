"""Session-only App Beam options and a view-only receiver, using Beamer's native rows."""
import AppKit
import Foundation
import objc

from core.app_beam import dimensions
from core import peerlist
from core.i18n import approval_countdown, tr
import theme
import widgets
import tokens
from grouped_settings import OptionRow, SectionPanel, StatusPill


class _ChoiceTarget(AppKit.NSObject):
    def initWithCallback_(self, callback):
        self = objc.super(_ChoiceTarget, self).init()
        if self is not None:
            self.callback = callback
        return self

    def fire_(self, sender):
        self.callback(sender.indexOfSelectedItem())


class AppBeamPage:
    def __init__(self, settings, feature):
        self._settings, self.feature = settings, feature
        self._choices, self._selected, self._targets = {}, {}, []
        self._image_bytes = None
        self.view = widgets.stack(spacing=tokens.GROUPED['section_gap'])
        self.view.setAlignment_(AppKit.NSLayoutAttributeWidth)
        self.panels = {}
        self.state = widgets.Label(tr('Ready to share one app'), theme.TYPE['body'], 600, wrap=True)
        self.feedback = widgets.note(tr('Choose an app window to share.'), reading=False)
        self.feedback.view.setAccessibilityLabel_(tr('App Beam status'))
        session = self._section('session', tr('Session'))
        status = session.add(OptionRow(tr('App Beam'), StatusPill(self.state).view,
                                      tr('View only. Audio and input stay here.')))
        status.add(self.feedback.view)
        # The request is answered where it is announced, and Stop exists only while a session does.
        self.allow = widgets.action_button(tr('Allow once'), lambda: self._decide(True), style='primary')
        self.decline = widgets.action_button(tr('Decline'), lambda: self._decide(False))
        self.stop = widgets.action_button(tr('Stop App Beam'), self._stop)
        actions = widgets.stack(vertical=False, spacing=12)
        self.receive_actions = actions
        for button in (self.allow, self.decline, self.stop):
            actions.addArrangedSubview_(button.view)
        status.add(actions)

        send = self._section('send', tr('Send an app window'))
        self.app = self._popup(send, tr('App window'), 'app')
        self.destination = self._popup(send, tr('Send to'), 'destination')
        self.quality = self._popup(send, tr('Picture quality'), 'quality')
        self._reflect(self.quality, 'quality', [('balanced', tr('Balanced · 5 fps')),
                                              ('low', tr('Low bandwidth · 2 fps'))], True)
        self.start = widgets.action_button(tr('Start App Beam'), self._start, style='primary')
        self.refresh_button = widgets.action_button(tr('Refresh windows'), self._refresh_windows)
        self.permission = widgets.action_button(tr('Allow screen capture'), self._permission)
        buttons = widgets.stack(vertical=False, spacing=12)
        for button in (self.start, self.refresh_button):
            buttons.addArrangedSubview_(button.view)
        send.add(OptionRow(content=buttons))
        send.add(OptionRow(content=self.permission.view))
        send.add(OptionRow(description=tr('The other computer must allow each session. Closing the app window stops sharing.')))

        receive = self._section('receive', tr('Receive an app window'))
        self.incoming = widgets.note(tr('Incoming requests appear here.'), reading=False)
        receive.add(OptionRow(content=self.incoming.view))
        self.picture = AppKit.NSImageView.alloc().init()
        self.picture.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.picture.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
        self.picture.setAccessibilityLabel_(tr('Shared app window, view only'))
        self.picture.heightAnchor().constraintEqualToConstant_(220).setActive_(True)
        receive.add(OptionRow(content=self.picture))
        if feature is not None:
            feature.arm_approval()
        self.refresh()

    def _section(self, key, title):
        section = SectionPanel(title)
        self.panels[key] = section
        widgets.add(self.view, section.view)
        section.view.widthAnchor().constraintEqualToAnchor_(self.view.widthAnchor()).setActive_(True)
        return section

    def _popup(self, module, caption, field):
        popup = widgets.choice_state()
        popup.setTranslatesAutoresizingMaskIntoConstraints_(False)
        popup.setFont_(theme.font(theme.TYPE['body']))
        popup.setAccessibilityLabel_(caption)
        target = _ChoiceTarget.alloc().initWithCallback_(lambda index: self._choose(field, index))
        popup.setTarget_(target)
        popup.setAction_('fire:')
        self._targets.append(target)
        choice = widgets.compact_popup(popup)
        preferred = choice.widthAnchor().constraintEqualToConstant_(230)
        preferred.setPriority_(750)
        preferred.setActive_(True)
        module.add(OptionRow(caption, widgets.squeeze(choice)))
        return popup

    def _choose(self, field, index):
        if 0 <= index < len(self._choices[field]):
            self._selected[field] = self._choices[field][index][0]
        self.refresh()

    def _reflect(self, popup, field, choices, enabled):
        self._choices[field] = choices
        selected = self._selected.get(field, choices[0][0])
        if selected not in [key for key, _label in choices]:
            selected = choices[0][0]
        self._selected[field] = selected
        titles = [label for _key, label in choices]
        if list(popup.itemTitles()) != titles:
            popup.removeAllItems()
            popup.addItemsWithTitles_(titles)
        popup.selectItemAtIndex_([key for key, _label in choices].index(selected))
        popup.setEnabled_(enabled)

    def _refresh_windows(self):
        if self.feature is not None:
            self.feature.refresh_windows()
        self.refresh()

    def _permission(self):
        if self.feature is not None:
            self.feature.refresh_windows(permission=True)
        self.refresh()

    def _start(self):
        if self.feature is not None:
            window = self._selected['app']
            label = dict(self._choices['app']).get(window, '')
            self.feature.start(self._selected['destination'], window, label, self._selected['quality'])
        self.refresh()

    def _decide(self, approved):
        if self.feature is not None:
            self.feature.decide(approved)
        self.refresh()

    def _stop(self):
        if self.feature is not None:
            self.feature.service.stop()
            self.feature.status = 'App Beam stopped. Choose a window to share.'
        self.refresh()

    def refresh(self):
        feature = self.feature
        snapshot = feature.service.snapshot() if feature else dict(state='idle', incoming=None, links=[], image=None)
        idle = snapshot['state'] == 'idle'
        headings = {'idle': tr('Ready to share one app'), 'offering': tr('Waiting for approval'),
                    'pending': tr('An app window is waiting'), 'sending': tr('Sharing an app window'),
                    'viewing': tr('Viewing an app window')}
        self.state.set(headings.get(snapshot['state'], tr('App Beam')))
        detail = {'pending': tr('A paired computer wants to share a window.'),
                  'offering': tr('Allow the session on the other computer.'),
                  'sending': snapshot.get('label') or tr('The selected window is being shared.'),
                  'viewing': snapshot.get('label') or tr('The other computer is sharing an app window.')}
        self.feedback.set(detail.get(snapshot['state'], tr(feature.status) if feature else
                                     tr('App Beam is unavailable in this build.')))
        windows = feature.windows if feature else []
        self._reflect(self.app, 'app', [('', tr('Choose a window'))] + windows, idle and bool(windows))
        settings = self._settings()
        peers = settings.get('peers', ())
        names = {entry['id']: peerlist.label_for(peers, peer_id=entry['id'], hide=settings.get('hide_addresses', False))
                 for entry in peers if entry.get('id')}
        links = []
        seen = set()
        for key, peer in snapshot['links']:
            if peer not in seen and peer in names:
                seen.add(peer)
                links.append((key, names[peer] or tr('Paired computer')))
        self._reflect(self.destination, 'destination', [('', tr('Choose a computer'))] + links,
                      idle and bool(links))
        self.quality.setEnabled_(idle)
        self.start.set_enabled(idle and bool(self._selected['app']) and bool(self._selected['destination']))
        live = snapshot['state'] in ('offering', 'sending', 'viewing')
        self.stop.view.setHidden_(not live)
        self.stop.set_enabled(live)
        # Listing windows proves capture access, so the permission action is only offered without them.
        self.permission.view.setHidden_(bool(windows))
        self.permission.set_enabled(idle and feature is not None)
        self.refresh_button.set_enabled(idle and feature is not None)
        incoming = snapshot['incoming']
        if incoming:
            peer = names.get(incoming['peer']) or tr('Paired computer')
            self.feedback.set(tr('{computer} wants to share {app}.').format(computer=peer, app=incoming['label']))
            text = tr('Allow or decline the request above.')
        elif snapshot['state'] == 'viewing':
            text = tr('View only. Stop clears the picture.')
        else:
            text = tr('Incoming requests appear here. Pair and connect a computer to receive.')
        if incoming and incoming.get('expires_at') is not None:
            text = '\n'.join((text, approval_countdown(incoming['expires_at'])))
        self.incoming.set(text)
        self.allow.set_enabled(incoming is not None)
        self.decline.set_enabled(incoming is not None)
        self.allow.view.setHidden_(incoming is None)
        self.decline.view.setHidden_(incoming is None)
        self.receive_actions.setHidden_(incoming is None and not live)
        raw = snapshot['image']
        if raw != self._image_bytes:
            self._image_bytes = raw
            image = None
            if raw and dimensions(raw):
                data = Foundation.NSData.dataWithBytes_length_(raw, len(raw))
                image = AppKit.NSImage.alloc().initWithData_(data)
            self.picture.setImage_(image)
        self.picture.setHidden_(raw is None)
        for panel in self.panels.values():
            panel.refresh()
