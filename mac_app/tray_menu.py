"""The full desktop status item's native AppKit menu."""

from dataclasses import dataclass
from functools import partial
from typing import Callable

import AppKit
import objc

import awdl_mac
import link_state
from settings_store import SettingsError
from core import crossing_state, feature_flags, peerlist, profiles, quit_reason
from core.audio_page_model import PENDING_AUDIO_CAPTION, incoming_approval
from core.i18n import tr
from core.tray_audio import apply_audio_action, audio_menu
from core.tray_menu import DesktopPresence, desktop_labels


def _quit_from_tray(owner):
    quit_reason.record("tray")
    owner.quit_app(None)


@dataclass(frozen=True)
class _Row:
    key: object
    title: str = ""
    run: Callable[[], object] | None = None
    enabled: bool = True
    state: int = 0
    children: tuple = ()


class TrayMenu(AppKit.NSObject):
    def initWithOwner_menu_(self, owner, menu):
        self = objc.super(TrayMenu, self).init()
        if self is None:
            return None
        self.owner = owner
        self.menu = menu
        self.presence = DesktopPresence()
        self._items = {}
        self._actions = {}
        self._open = set()
        self._timer = None
        self._configure(menu)
        return self

    @objc.python_method
    def _configure(self, menu):
        menu.setAutoenablesItems_(False)
        menu.setDelegate_(self)

    @objc.python_method
    def _connections(self, settings):
        owner = self.owner
        desktops = desktop_labels(dict(settings, hide_addresses=owner.controller.cfg.hide_addresses))
        outbound = {peer for peer in desktops
                    if (link := owner.controller._peers_up.get(peer)) is not None and link.live()}
        online = outbound | (desktops.keys() & owner.control_window.inbound_ids())
        return desktops, online, self.presence.refresh(desktops, online)

    @objc.python_method
    def refresh(self, *, prepare=False):
        # Keep the connection debounce current between opens without rebuilding native menus.
        settings = self.owner.settings_store.current()
        connections = self._connections(settings)
        if prepare or self._open:
            self._sync(self.menu, self._rows(settings, *connections))

    def menuNeedsUpdate_(self, _menu):
        self.refresh(prepare=True)

    def menuWillOpen_(self, menu):
        self._open.add(menu)
        if self._timer is None:
            self._timer = AppKit.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
                0.25, self, "refreshWhileTracking:", None, True)
            AppKit.NSRunLoop.mainRunLoop().addTimer_forMode_(self._timer, AppKit.NSEventTrackingRunLoopMode)

    def menuDidClose_(self, menu):
        self._open.discard(menu)
        if menu == self.menu:
            self.stop()

    @objc.python_method
    def stop(self):
        self._open.clear()
        if self._timer is not None:
            self._timer.invalidate()
            self._timer = None

    def refreshWhileTracking_(self, _timer):
        self.refresh()

    def activate_(self, sender):
        action = self._actions.get(sender)
        if action is not None and sender.isEnabled():
            action()
            self.refresh()

    @objc.python_method
    def _remove(self, menu):
        for item in self._items.pop(menu, {}).values():
            self._actions.pop(item, None)
            if item.submenu() is not None:
                self._remove(item.submenu())
        menu.removeAllItems()

    @objc.python_method
    def _sync(self, menu, rows):
        items = self._items.get(menu, {})
        if menu not in self._open and tuple(items) != tuple(row.key for row in rows):
            self._remove(menu)
            items = self._items[menu] = {}
            for row in rows:
                if row.title:
                    item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(row.title, None, "")
                    if row.children:
                        child = AppKit.NSMenu.alloc().init()
                        self._configure(child)
                        item.setSubmenu_(child)
                else:
                    item = AppKit.NSMenuItem.separatorItem()
                menu.addItem_(item)
                items[row.key] = item

        # A highlighted item keeps its original identity throughout native tracking. Existing
        # rows can change state, but additions and removals wait until their menu next opens.
        wanted = {row.key: row for row in rows}
        controller = self.owner.controller
        # Match the native text column, including the checkmark gutter when it is in use.
        text_inset = 14 + (13 if menu.showsStateColumn() and any(row.state for row in rows) else 0)
        for key, item in items.items():
            row = wanted.get(key)
            audio_note = isinstance(key, tuple) and key[0] == "audio-note"
            if item.isSeparatorItem() or audio_note or key == "audio-request" or controller.cfg.hide_addresses:
                hidden = row is None
                if item.isHidden() != hidden:
                    item.setHidden_(hidden)
            elif item.isHidden():
                item.setHidden_(False)
            if item.isSeparatorItem():
                continue
            run = row.run if row is not None and row.enabled else None
            if run is None:
                self._actions.pop(item, None)
            else:
                self._actions[item] = run
            submenu = item.submenu()
            if submenu is None and (item.action() is None) != (run is None):
                item.setTarget_(self if run is not None else None)
                item.setAction_("activate:" if run is not None else None)
            if row is not None:
                title = link_state.shown(controller, row.title)
                if item.title() != title:
                    item.setTitle_(title)
                if audio_note or key in ("connection", "input", "audio"):
                    self._set_status_text(item, title, text_inset)
                if key == "audio-request" and item.image() is None:
                    dot = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("circle.fill", None)
                    if dot is not None:
                        tint = AppKit.NSImageSymbolConfiguration.configurationWithPaletteColors_(
                            [AppKit.NSColor.systemBlueColor()])
                        item.setImage_(dot.imageWithSymbolConfiguration_(tint))
                if item.state() != row.state:
                    item.setState_(row.state)
            if submenu is not None:
                self._sync(submenu, row.children if row is not None else ())
            enabled = bool(row is not None and row.enabled and (row.children or run is not None))
            if item.isEnabled() != enabled:
                item.setEnabled_(enabled)

    @objc.python_method
    def _set_status_text(self, item, title, inset):
        # AppKit dims disabled menu titles even with an attributed foreground colour.
        view = item.view()
        if view is None:
            view = AppKit.NSView.alloc().init()
            label = AppKit.NSTextField.labelWithString_(title)
            label.setFont_(AppKit.NSFont.menuFontOfSize_(0))
            label.setTextColor_(AppKit.NSColor.secondaryLabelColor())
            label.setLineBreakMode_(AppKit.NSLineBreakByTruncatingMiddle)
            view.addSubview_(label)
            item.setView_(view)
        else:
            label = view.subviews()[0]
            if label.stringValue() == title and label.frame().origin.x == inset:
                return
            label.setStringValue_(title)
        label.sizeToFit()
        size = label.frame().size
        available = min((screen.visibleFrame().size.width for screen in AppKit.NSScreen.screens()), default=800)
        width = min(size.width, max(1, available - inset - 28))
        label.setFrame_(((inset, 4), (width, size.height)))
        label.setToolTip_(title if width < size.width else None)
        view.setFrameSize_((width + inset + 14, size.height + 8))

    @objc.python_method
    def _audio_rows(self, rows):
        result = []
        for index, row in enumerate(rows):
            if row.children:
                key = row.value
            elif row.action in ("destination", "output"):
                key = row.action, row.value
            elif row.action == "separator":
                key = row.action, row.value
            elif row.action is None:
                key = "audio-note", index
            else:
                key = row.action
            run = partial(self._audio_action, row.action, row.value) if row.action not in (None, "separator") else None
            result.append(_Row(key, row.title, run, row.enabled, int(bool(row.checked)),
                               self._audio_rows(row.children) if row.children else ()))
        return tuple(result)

    @objc.python_method
    def _audio_action(self, action, value):
        owner = self.owner
        window = owner.control_window
        if action == "audio_settings":
            window.show("audio")
            return
        store = owner.settings_store
        try:
            with store.lock:
                settings = store.current()
                _desktops, online, _status = self._connections(settings)
                changed = apply_audio_action(settings, owner.controller.audio_service, online, action, value,
                                             window._save_audio_follow)
        except (SettingsError, OSError, ValueError):
            owner.logger.exception("Could not change audio from the menu bar")
        else:
            if changed and action == "resume" and hasattr(window, "audio_page"):
                window.audio_page.refresh()

    @objc.python_method
    def _targets(self, desktops, peers):
        controller = self.owner.controller
        current = controller.owner.on if controller.redirecting else None
        return [ident for ident in desktops if ident != current and ident in peers
                and peers[ident].get("send") is True and peers[ident].get("in_use", True) is True]

    @objc.python_method
    def _update(self, notice):
        if self.owner.update_notice == notice:
            self.owner.open_update(None)

    @objc.python_method
    def _send(self, ident):
        owner = self.owner
        controller = owner.controller
        if (controller.input_ready and controller._ready(ident) and controller._may_send(ident)
                and (not controller.redirecting or controller.owner.on != ident)):
            controller.set_redirecting(True, peer=ident, reason="menu")
            owner.refresh_status(None)

    @objc.python_method
    def _bring_back(self):
        controller = self.owner.controller
        if controller.redirecting:
            controller.set_redirecting(False)
            self.owner.refresh_status(None)

    @objc.python_method
    def _profile(self, ident):
        owner = self.owner
        settings = owner.settings_store.current()
        choices = profiles.profile_list(settings)
        if len(choices) > 1 and any(p["id"] == ident for p in choices):
            owner.control_window._profile_event(crossing_state.switch_profile, ident)

    @objc.python_method
    def _directions(self, peers):
        owner = self.owner
        desktops = peerlist.desktops(peers)
        def tick(entries, key):
            total = sum(peer.get(key) is True for peer in entries)
            return 1 if total and total == len(entries) else -1 if total else 0

        send_state = tick(desktops, "send")
        receive_state = tick(peers, "allow_drive")
        return (_Row("send-permission", peerlist.tray_permission_caption("send", send_state),
                     partial(owner.toggle_send_to_windows, None), bool(desktops), send_state),
                _Row("receive-permission", peerlist.tray_permission_caption("allow_drive", receive_state),
                     partial(owner.toggle_windows_drives, None), bool(peers), receive_state))

    @objc.python_method
    def _rows(self, settings, desktops, online, connection):
        owner = self.owner
        controller = owner.controller
        window = owner.control_window
        status, audio = audio_menu(dict(settings, hide_addresses=controller.cfg.hide_addresses),
                                   controller.audio_service, online)
        rows = [_Row("connection", connection), _Row("input", owner._drive_status()), _Row("audio", status)]
        if owner.update_notice is not None:
            version, url = owner.update_notice
            rows.append(_Row(("update", url), tr("Beamer {version} is available…").format(version=version),
                             partial(self._update, owner.update_notice)))
        if incoming_approval(settings, controller.audio_service):
            rows.append(_Row("audio-request", tr(PENDING_AUDIO_CAPTION), owner.open_audio_approval))
        rows.extend((_Row("audio-divider"), *self._audio_rows(audio), _Row("crossing-divider")))

        if controller.redirecting:
            rows.append(_Row("bring-back", tr("Bring input back"), self._bring_back))
        peers = controller.book.peers()
        by_id = {peer.get("id"): peer for peer in peers}
        targets = self._targets(desktops, by_id)
        if targets and not controller.input_ready:
            rows.append(_Row("input-setup", tr("Set up input permissions…"), partial(window.show, "readiness")))
        elif targets:
            choices = tuple(_Row(("send", ident), desktops[ident], partial(self._send, ident),
                                 controller._ready(ident) and controller._may_send(ident)) for ident in targets)
            if any(choice.enabled for choice in choices):
                if len(choices) == 1:
                    choice = choices[0]
                    rows.append(_Row(choice.key, tr("Send input to {name}").format(name=choice.title), choice.run))
                else:
                    rows.append(_Row("send-input", tr("Send input"), children=tuple(
                        row if row.enabled else _Row(row.key, tr("{name} is unavailable").format(name=row.title),
                                                     enabled=False) for row in choices)))

        pause = tr("Resume crossing") if controller.crossing_paused else tr("Pause crossing")
        rows.append(_Row("pause", pause, partial(owner.toggle_pause, None)))
        awdl = getattr(controller, "awdl_controller", None)
        if awdl is not None and getattr(awdl, "available", False):
            awdl_on = bool(getattr(controller.cfg, "disable_awdl_while_linked", False))
            awdl_status = awdl_mac.status_text(awdl.status)
            awdl_title = (tr("Turn off AWDL while linked · {status}").format(status=awdl_status)
                          if awdl_on else tr("Turn off AWDL while linked"))
            rows.append(_Row("awdl", awdl_title, partial(owner.toggle_awdl, None), state=int(awdl_on)))
        profiles_ = profiles.profile_list(settings)
        if len(profiles_) > 1:
            active = profiles.active_id(settings)
            labels = {profile["id"]: link_state.shown(controller, profiles.profile_label(profile))
                      for profile in profiles_}
            label = labels.get(active, profiles.profile_label(None))
            rows.append(_Row("profile", tr("Active profile: {name}").format(name=label), children=tuple(
                _Row(("profile", ident), label, partial(self._profile, ident), state=int(ident == active))
                for ident, label in labels.items())))
        rows.extend((_Row("input-permissions", tr("Input permissions"), children=self._directions(peers)),
                     _Row("window-divider")))

        setup = window._opening_page(None) != "overview"
        rows.append(_Row("overview", tr("Set up Beamer…") if setup else tr("Open Overview"),
                         owner.open_tray_overview))
        rows.append(_Row("map", tr("Open Crossing Map"), owner.open_tray_map))
        computers = [_Row(("computer", ident),
                          (tr("{name} · Connected") if ident in online else tr("{name} · Offline")).format(name=name),
                          partial(owner.open_tray_computer, ident)) for ident, name in desktops.items()]
        if computers:
            computers.append(_Row("computer-divider"))
        computers.extend((_Row("computers-page", tr("Open Computers"), partial(window.show, "computers")),
                          _Row("pair", tr("Pair a computer…"), owner.open_tray_pairing)))
        rows.append(_Row("computers", tr("Computers"), children=tuple(computers)))
        if feature_flags.PHONE_FEATURES:
            rows.append(_Row("mobile", tr("Open Mobile"), partial(window.show, "mobile")))
        rows.append(_Row("support", tr("Support"), children=(
            _Row("log", tr("Open log folder"), partial(owner.open_log_folder, None)),
            _Row("reload", tr("Reload settings from disk"), partial(owner.reload_config, None)),
            _Row("about", tr("About Beamer"), partial(window.showAbout_, None)))))
        rows.extend((_Row("quit-divider"), _Row("quit", tr("Quit Beamer"), partial(_quit_from_tray, owner))))
        return rows
