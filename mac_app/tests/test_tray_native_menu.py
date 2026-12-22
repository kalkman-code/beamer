"""Native menu construction, tracking updates and AppKit action dispatch."""

from threading import RLock
from types import SimpleNamespace
import unittest
from unittest import mock

import AppKit
import rumps

from core.tests.audio_page_fixture import AudioFixture
from core import audio_product, crossing_state, profiles, protocol
from core.tests.phone_features import phone_features
import kvm_bridge_app as kvm
from tray_menu import TrayMenu


STUDIO = protocol.id_text(b"S" * 16)
LAPTOP = protocol.id_text(b"L" * 16)
PHONE = protocol.id_text(b"P" * 16)
OUTPUTS = ({"id": "headphones", "name": "Headphones", "available": True},
           {"id": "display", "name": "Display", "available": True})


def peer(ident, name, **fields):
    return {"id": ident, "token": f"fixture-{ident}", "name": name, "port": 24820, "send": True, **fields}


def titles(menu):
    return [None if item.isSeparatorItem() else str(item.title()) for item in menu.itemArray()]


def item(menu, title):
    return menu.itemAtIndex_(titles(menu).index(title))


def perform(menu, title):
    menu.performActionForItemAtIndex_(titles(menu).index(title))


class TrayNativeMenuTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        AppKit.NSApplication.sharedApplication()
        self.app = app = kvm.TrayApp.__new__(kvm.TrayApp)
        with mock.patch.object(rumps.rumps, "application_support", return_value=""):
            rumps.App.__init__(app, "Beamer", quit_button=None)
        self.peers = []
        self.inbound = set()
        self.outbound = {}
        self.settings = {"peers": self.peers, "audio_follow": audio_product.normalise({"enabled": False}),
                         "crossing_desk": {"active": {"value": "desk"}, "profiles": {}}}
        self.audio = {"available": True, "status": "Choose an app to send.", "outputs": OUTPUTS,
                      "destinations": {STUDIO, LAPTOP}}
        self.controller = app.controller = SimpleNamespace(
            cfg=SimpleNamespace(hide_addresses=False, input_mode="both"),
            owner=SimpleNamespace(on=None), redirecting=False, driver=None, crossing_paused=False,
            input_ready=True, _peers_up=self.outbound, book=SimpleNamespace(peers=lambda: self.peers),
            audio_service=AudioFixture(),
            _ready=lambda ident: ident in self.outbound and self.outbound[ident].live(),
            _may_send=lambda ident: any(entry["id"] == ident and entry["send"] for entry in self.peers),
            set_redirecting=mock.Mock())
        self.window = app.control_window = SimpleNamespace(
            inbound_ids=lambda: self.inbound, _opening_page=mock.Mock(return_value="overview"),
            show=mock.Mock(), showAbout_=mock.Mock(), _open_computer_pairing=mock.Mock(),
            _profile_event=mock.Mock(), settings_filter=mock.Mock(),
            _save_audio_follow=mock.Mock(side_effect=self.save_audio))
        app.settings_store = SimpleNamespace(current=lambda: self.settings, lock=RLock())
        app.logger = mock.Mock()
        for name in ("open_log_folder", "reload_config", "quit_app", "refresh_status", "toggle_pause",
                     "toggle_send_to_windows", "toggle_windows_drives", "open_update"):
            setattr(app, name, mock.Mock(name=name))
        app.update_notice = None
        self.menu = app.menu._menu
        self.tray = app.tray_menu = TrayMenu.alloc().initWithOwner_menu_(app, self.menu)
        self.addCleanup(self.tray.stop)

    def save_audio(self, raw):
        self.settings["audio_follow"] = raw
        return raw

    def update(self, menu=None):
        menu = menu if menu is not None else self.menu
        menu.delegate().menuNeedsUpdate_(menu)

    def pair(self, *peers):
        self.peers.extend(peers)

    def connect(self, *peers):
        self.outbound.update({ident: SimpleNamespace(live=lambda: True) for ident in peers})

    def submenu(self, menu, title):
        return item(menu, title).submenu()

    def test_audio_first_order_and_setup_readiness(self):
        self.window._opening_page.return_value = "readiness"
        self.controller.input_ready = False
        self.update()
        self.assertEqual(titles(self.menu), [
            "No computers paired", "Input on this Mac", "Sound from other computers is off", None,
            "Hear the computer you control", None,
            "Pause crossing", "Input permissions", None, "Set up Beamer…", "Open Crossing Map", "Computers",
            "Open Mobile", "Support", None, "Quit Beamer"])
        self.assertFalse(self.menu.itemAtIndex_(0).isEnabled())
        self.assertEqual(str(item(self.menu, "Quit Beamer").action()), "activate:")
        support = self.submenu(self.menu, "Support")
        self.assertEqual(titles(support), ["Open log folder", "Reload settings from disk", "About Beamer"])
        perform(support, "Open log folder")
        perform(support, "Reload settings from disk")
        perform(self.menu, "Pause crossing")
        perform(self.menu, "Quit Beamer")
        self.app.open_log_folder.assert_called_once_with(None)
        self.app.reload_config.assert_called_once_with(None)
        self.app.toggle_pause.assert_called_once_with(None)
        self.app.quit_app.assert_called_once_with(None)
        directions = self.submenu(self.menu, "Input permissions")
        self.assertEqual([row.isEnabled() for row in directions.itemArray()], [False, False])
        perform(self.menu, "Set up Beamer…")
        self.window.show.assert_called_once_with("readiness")
        self.pair(peer(STUDIO, "Studio PC"))
        self.update()
        perform(self.menu, "Set up input permissions…")
        self.window.show.assert_called_with("readiness")
        self.controller.set_redirecting.assert_not_called()

    def test_status_item_right_and_control_click_take_the_native_menu_path(self):
        self.app.status_item_view = status = mock.Mock()
        self.app.detached_menu = self.menu
        handler = kvm.StatusItemClick.alloc().initWithTray_(self.app)

        def event(kind, flags=0):
            return AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                kind, (0, 0), flags, 0, 0, None, 0, 1, 0)

        clicks = (event(AppKit.NSEventTypeLeftMouseUp), event(AppKit.NSEventTypeRightMouseUp),
                  event(AppKit.NSEventTypeLeftMouseUp, AppKit.NSEventModifierFlagControl))
        with mock.patch.object(AppKit, "NSApp", SimpleNamespace(currentEvent=mock.Mock(side_effect=clicks))):
            handler.clicked_(None)
            self.window.show.assert_called_once_with()
            status.setMenu_.assert_not_called()
            handler.clicked_(None)
            handler.clicked_(None)
        self.assertGreater(self.menu.numberOfItems(), 0)
        self.assertEqual(status.setMenu_.call_args_list, [mock.call(self.menu), mock.call(None)] * 2)
        self.assertEqual(status.button().performClick_.call_args_list, [mock.call(None)] * 2)
        self.window.show.assert_called_once_with()

    def test_tray_has_one_audio_switch_and_uses_the_current_status(self):
        self.pair(peer(STUDIO, 'Studio PC'))
        self.connect(STUDIO)
        self.update()
        perform(self.menu, 'Hear the computer you control')
        self.update()
        self.assertEqual(item(self.menu, 'Hear the computer you control').state(), AppKit.NSControlStateValueOn)
        self.assertTrue(self.settings['audio_follow']['hear_controlled'])
        self.controller.audio_service.offer = (STUDIO, object())
        self.update()
        self.assertIn('Hear Studio PC here?', titles(self.menu))
        self.controller.audio_service.offer = None
        self.controller.audio_service.active()
        self.controller.audio_service.fixture_model['peer'] = STUDIO
        self.update()
        self.assertIn('Studio PC’s sound plays here', titles(self.menu))
        self.assertNotIn('Audio options', titles(self.menu))

    def test_tray_offers_and_dispatches_resume_for_paused_per_computer_route(self):
        self.pair(peer(STUDIO, 'Studio PC'))
        self.connect(STUDIO)
        self.settings['audio_follow'] = audio_product.set_peer_route(
            dict(hear_controlled=False), STUDIO, play_on=audio_product.ROUTE_LOCAL)
        service = self.controller.audio_service
        service.switch_model['paused'] = True
        self.window.audio_page = SimpleNamespace(refresh=mock.Mock())

        def do_resume():
            service.calls.append(('resume',))
            service.switch_model['paused'] = False

        service.resume = do_resume
        self.update()
        self.assertIn('Audio is paused', titles(self.menu))
        self.assertIn('Resume audio', titles(self.menu))
        resume_item = item(self.menu, 'Resume audio')
        self.assertTrue(resume_item.isEnabled())
        self.assertEqual(resume_item.state(), AppKit.NSControlStateValueOff)
        perform(self.menu, 'Resume audio')
        self.assertEqual(service.calls, [('resume',)])
        self.window._save_audio_follow.assert_not_called()
        self.window.audio_page.refresh.assert_called_once_with()
        self.update()
        self.assertNotIn('Resume audio', titles(self.menu))

    def test_send_target_is_revalidated_while_menu_is_tracking(self):
        self.pair(peer(STUDIO, 'Studio PC'), peer(LAPTOP, 'Laptop'))
        self.connect(STUDIO)
        self.update()
        target = item(self.submenu(self.menu, 'Send input'), 'Studio PC')
        self.tray.menuWillOpen_(self.menu)
        self.outbound.pop(STUDIO)
        self.tray.activate_(target)
        self.controller.set_redirecting.assert_not_called()

    def test_input_profile_permissions_and_window_actions(self):
        self.pair(peer(STUDIO, "Studio PC"), peer(LAPTOP, "Laptop", allow_drive=True),
                  peer(PHONE, "Phone", platform="ios", send=False))
        self.peers[-1]["port"] = 0
        self.controller.redirecting = True
        self.controller.owner.on = STUDIO
        self.controller.on_label = "Studio PC"
        self.connect(STUDIO, LAPTOP)
        self.inbound.update((STUDIO, PHONE))
        choices = [{"id": "desk", "label": "Desk"}, {"id": "sofa", "label": "Sofa"}]
        with mock.patch.object(profiles, "profile_list", return_value=choices), \
                mock.patch.object(profiles, "same_ways_on", return_value=True):
            self.update()
            self.assertEqual(titles(self.menu)[:2], ["2 of 2 computers connected", "Driving Studio PC"])
            self.assertIn("Send input to Laptop", titles(self.menu))
            perform(self.menu, "Send input to Laptop")
            self.controller.set_redirecting.assert_called_once_with(True, peer=LAPTOP, reason="menu")
            self.controller.set_redirecting.reset_mock()
            self.outbound.clear()
            perform(self.menu, "Bring input back")
            self.controller.set_redirecting.assert_called_once_with(False)
            profile = self.submenu(self.menu, "Active profile: Desk")
            self.assertEqual(item(profile, "Desk").state(), AppKit.NSControlStateValueOn)
            perform(profile, "Sofa")
            self.window._profile_event.assert_called_once_with(crossing_state.switch_profile, "sofa")
            self.settings["crossing_desk"]["active"]["value"] = "sofa"
            self.update()
            self.assertEqual(item(self.submenu(self.menu, "Active profile: Sofa"), "Sofa").state(),
                             AppKit.NSControlStateValueOn)
        directions = self.submenu(self.menu, "Input permissions")
        self.assertEqual(item(directions, "Allow paired computers to drive this computer · Some computers allowed").state(), AppKit.NSControlStateValueMixed)
        perform(directions, "Allow this computer to drive paired computers · All computers allowed")
        self.app.toggle_send_to_windows.assert_called_once_with(None)
        perform(self.menu, "Open Overview")
        self.window.show.assert_called_with("overview")
        perform(self.menu, "Open Crossing Map")
        self.window.show.assert_called_with("crossing")
        self.window.settings_filter.open_destination.assert_called_with("crossing", "map", remember=False)
        perform(self.menu, "Open Mobile")
        self.window.show.assert_called_with("mobile")
        computers = self.submenu(self.menu, "Computers")
        perform(computers, "Open Computers")
        self.window.show.assert_called_with("computers")
        perform(computers, "Laptop · Offline")
        self.window.settings_filter.open_destination.assert_called_with("computers", "paired", peer=LAPTOP, remember=False)
        perform(computers, "Pair a computer…")
        # Since 944553db9 the sheet opens through the page request, once Computers is built.
        self.window.show.assert_called_with("computers")
        self.window.settings_filter.open_destination.assert_called_with("computers", "pairing", remember=False)
        perform(self.submenu(self.menu, "Support"), "About Beamer")
        self.window.showAbout_.assert_called_once_with(None)

    def test_five_peers_keep_order_and_native_labels_hide_addresses(self):
        self.controller.cfg.hide_addresses = True
        peers = [peer(protocol.id_text(bytes([number]) * 16),
                      f"Desk {number} at 192.0.2.{number} " + "Long computer name " * 5) for number in range(1, 6)]
        self.pair(*peers)
        self.connect(peers[2]["id"])
        self.update()
        self.assertEqual(self.menu.itemAtIndex_(0).title(), "1 of 5 computers connected")
        menu = self.submenu(self.menu, "Send input")
        self.assertEqual([title.split()[:2] for title in titles(menu)],
                         [["Computer", str(number)] for number in range(2, 7)])
        self.assertTrue(all("192.0.2" not in title for title in titles(menu)))
        self.assertEqual([row.isEnabled() for row in menu.itemArray()], [False, False, True, False, False])
        self.app._refresh_update_header(("9.9.9", "https://example.invalid/download"))
        self.update()
        self.assertEqual(self.menu.itemAtIndex_(3).title(), "Beamer 9.9.9 is available…")
        perform(self.menu, "Beamer 9.9.9 is available…")
        self.app.open_update.assert_called_once_with(None)
        self.app._refresh_update_header(None)
        self.update()
        self.assertTrue(self.menu.itemAtIndex_(3).isSeparatorItem())

    def test_directions_show_permission_scope_and_exclude_disabled_send_targets(self):
        self.pair(peer(STUDIO, "Studio PC"))
        self.connect(STUDIO)
        self.update()
        directions = self.submenu(self.menu, "Input permissions")
        self.assertEqual(titles(directions), ["Allow this computer to drive paired computers · All computers allowed", "Allow paired computers to drive this computer · No computers allowed"])
        self.assertIn("Send input to Studio PC", titles(self.menu))
        self.peers[0]["send"] = False
        self.update()
        self.assertNotIn("Send input to Studio PC", titles(self.menu))
        self.assertNotIn("Send input", titles(self.menu))


class TrayPairingDestinationTests(unittest.TestCase):
    def test_pairing_destination_opens_the_pairing_sheet(self):
        """The tray's Pair a computer destination reaches the real sheet, not only the page."""
        from design_offscreen import offscreen_control_window, settle
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control._select_page("overview")
        self.assertFalse(control.panel.open)
        control.settings_filter.open_destination("computers", "pairing", remember=False)
        settle(control.window)
        self.assertEqual(control.page, "computers")
        self.assertTrue(control.panel.open)


if __name__ == "__main__":
    unittest.main()
