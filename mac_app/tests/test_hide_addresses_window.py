"""Hide addresses in the real settings window: the pairing sheet's typed address, the machines list
and what they say. Built as the README's screenshots build it, never put on screen, starting no network."""

import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import AppKit  # noqa: E402
import Quartz  # noqa: E402

AppKit.NSApplication.sharedApplication()

import kvm_bridge_app  # noqa: E402
import settings_store  # noqa: E402
from bridge_fakes import FakeClipboard, FakeQuartz, PAIRED_TOKEN, stop_controller  # noqa: E402
from core import crossing_state, pairing  # noqa: E402
from design_offscreen import settle  # noqa: E402
from fake_link import FakeLink  # noqa: E402
from test_complayout import click  # noqa: E402
from wake import WakingController  # noqa: E402


def rendered_text(root):
    """Collect mounted text, accessibility strings, menu items and rendered map labels."""
    texts = []
    seen_layers = set()

    def layers(layer):
        if layer is None or layer in seen_layers or layer.isHidden():
            return
        seen_layers.add(layer)
        if isinstance(layer, Quartz.CATextLayer):
            texts.append(layer.string())
        for child in layer.sublayers() or ():
            layers(child)

    def views(view):
        if view.isHiddenOrHasHiddenAncestor():
            return
        if isinstance(view, AppKit.NSTextField) and not isinstance(view, AppKit.NSSecureTextField):
            texts.append(view.stringValue())
        if isinstance(view, AppKit.NSButton):
            texts.append(view.title())
        if isinstance(view, AppKit.NSPopUpButton):
            texts.extend(item.title() for item in view.itemArray())
        texts.extend((view.toolTip(), view.accessibilityLabel(), view.accessibilityHelp()))
        if not isinstance(view, AppKit.NSSecureTextField):
            texts.append(view.accessibilityValue())
        layers(view.layer())
        for child in view.subviews():
            views(child)

    views(root)
    return "\n".join(str(value) for value in texts if value is not None)


class HideAddressesWindowTests(unittest.TestCase):
    """The address entered under PC not listed? stayed visible, the no-answer message repeated it,
    and a found PC's screen-reader label carried it."""

    def setUp(self):
        self.enterContext(mock.patch.object(kvm_bridge_app.socket, "gethostname", return_value="fixture-mac.example"))
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name) / "config.json"
        raw = settings_store.config_to_raw(settings_store.editable_default_config())
        raw.update(
            host="192.0.2.20",
            pc_name="example-host",
            auth_token="synthetic",
            hide_addresses=True,
            files_destination=str(Path(self.directory.name) / "Downloads" / "Beamer"),
        )
        path.write_text(json.dumps(raw))
        store = settings_store.SettingsStore(path)
        logger = logging.getLogger("test-hide-addresses")
        controller = WakingController(store.load(), logger=logger, quartz=FakeQuartz,
                                     clipboard=FakeClipboard(), link_factory=FakeLink,
                                     desktop_bounds=lambda: (0, 0, 1920, 1080))
        self.addCleanup(stop_controller, controller)
        controller.start_input_capture = mock.Mock()
        controller._set_cursor_follows_mouse = mock.Mock()
        from mac_app.tests import tcc_guard
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup, shell_windows=[])
        self.window = kvm_bridge_app.ControlWindow.alloc().initWithController_settingsStore_logger_(
            controller, store, logger
        )
        from test_window_geometry import preload_pages
        preload_pages(self.window)
        self.service = mock.Mock(machines=mock.Mock(return_value=[]), error=None, code=None,
                                 nearby_status={"state": "inactive"})
        self.window.panel.service = self.service

    def tearDown(self):
        self.window.appearance_watch.stop()
        self.directory.cleanup()

    def test_the_typed_address_is_dots_and_is_never_said_back(self):
        panel = self.window.panel
        plain_box, secret_box = panel.find_boxes
        self.assertTrue(plain_box.isHidden())
        self.assertFalse(secret_box.isHidden())
        panel.find_secret.setStringValue_("192.0.2.10")
        for field, digit in zip(panel.code_boxes.fields, "123456"):
            field.setStringValue_(digit)
        with mock.patch.object(kvm_bridge_app.machines_panel.threading, "Thread"):
            panel._pair()
        self.assertIn("Pairing with", panel.pair_status.text)
        self.assertNotIn("192.0.2.10", panel.pair_status.text)

    def test_switching_it_off_shows_the_typed_address_again(self):
        panel = self.window.panel
        panel.find_secret.setStringValue_("192.0.2.10")
        self.window._set_hide_addresses(False)
        self.assertEqual(panel.find_field.stringValue(), "192.0.2.10")
        self.assertFalse(panel.find_boxes[0].isHidden())

    def test_the_footer_hides_an_address_in_a_failed_switch(self):
        # A failed switch put the connection status, which names the PC's
        # address, in the footer as it was.
        self.window._say("Connecting to example-host at 192.0.2.20:24820", "fault")
        message = self.window.message_label.view.stringValue()
        self.assertNotIn("example-host", message)
        self.assertNotIn("192.0.2.20", message)

    def test_existing_footer_message_tracks_privacy_without_losing_its_tone(self):
        self.window._set_hide_addresses(False)
        self.window._say("Connecting to 192.0.2.20:24820", "fault")
        for hide in (False, True, False):
            with self.subTest(hide=hide):
                self.window._set_hide_addresses(hide)
                expected = "Connecting to •••" if hide else "Connecting to 192.0.2.20:24820"
                self.assertEqual(self.window.message_label.text, expected)
                self.assertEqual(self.window.message_label.ink, "fault")

    def test_the_switch_on_advanced_leaves_the_computers_rows_until_that_page_opens(self):
        # Each Hide addresses click rebuilt every Computers row offscreen,
        # about 50 ms of a 100 ms click on a test Mac. The rows now rebuild when Computers opens.
        window, panel = self.window, self.window.panel

        def row_text():
            texts = []

            def walk(view):
                if isinstance(view, kvm_bridge_app.AppKit.NSTextField):
                    texts.append(str(view.stringValue()))
                texts.append(str(view.accessibilityLabel() or ""))
                for sub in view.subviews():
                    walk(sub)
            for row in panel.list.arrangedSubviews():
                walk(row)
            return " ".join(texts)

        window._select_page("computers")
        self.assertNotIn("192.0.2.20", row_text())
        window._select_page("app")
        readiness = not window.controller.input_ready
        with mock.patch.object(type(window.controller), "input_ready", new_callable=mock.PropertyMock,
                               return_value=readiness), \
                mock.patch.object(panel, "_build_rows", wraps=panel._build_rows) as build:
            window._set_hide_addresses(False)
            build.assert_not_called()
            self.assertTrue(panel._rows_deferred)
            window._select_page("computers")
            build.assert_called_once()
            self.assertFalse(panel._rows_deferred)
            self.assertIn("192.0.2.20", row_text())
            window._select_page("app")
            window._set_hide_addresses(True)
            window._select_page("computers")
            self.assertEqual(build.call_count, 2)
        self.assertNotIn("192.0.2.20", row_text())
        # Other hidden row changes wait too; arrival renders the latest state once.
        window._select_page("app")
        panel.removing = not panel.removing
        with mock.patch.object(panel, "_build_rows", wraps=panel._build_rows) as build:
            panel.refresh()
            build.assert_not_called()
            self.assertTrue(panel._rows_deferred)
            window._select_page("computers")
            build.assert_called_once()
            self.assertFalse(panel._rows_deferred)
        panel.removing = not panel.removing
        panel.refresh()
        window._select_page("app")
        with mock.patch.object(panel, "_build_rows", wraps=panel._build_rows) as build:
            panel.removing = not panel.removing
            panel.refresh()
            self.assertTrue(panel._rows_deferred)
            panel.removing = not panel.removing
            panel.refresh()
            self.assertFalse(panel._rows_deferred)
            window._select_page("computers")
            build.assert_not_called()

    def test_an_unnamed_machine_is_not_named_by_its_address(self):
        # labels() falls back to the address when a machine has no name.
        self.window.controller.cfg.pc_name = ""
        peer = self.window.controller.book.peers()[0]
        self.window.settings_store.set_peer(peer["token"], send=True)
        settings = self.window.settings_store.current()
        settings["peers"][0]["name"] = ""
        self.window.settings_store.save_settings(settings)
        self.window.panel.refresh()
        texts = []

        def walk(view):
            if isinstance(view, kvm_bridge_app.AppKit.NSTextField):
                texts.append(view.stringValue())
            texts.append(view.accessibilityLabel() or "")
            for sub in view.subviews():
                walk(sub)

        for row in self.window.panel.list.arrangedSubviews():
            walk(row)
        self.assertTrue(texts)
        self.assertNotIn("192.0.2.20", " ".join(texts))

    def add_fixture_peer(self):
        window = self.window
        store = window.settings_store
        cfg = window.controller.cfg
        ident = bytes([23]) * 16
        peer = pairing.peer_entry(ident, "example-host", "windows", cfg.port,
                                  PAIRED_TOKEN, "192.0.2.20", 1_700_000_000)
        peer.update(side="right", linked=True, send=True, hw="00:00:5E:00:53:09")
        store.add_peer(peer, replaced=store.current()["peers"][0])
        outcome = crossing_state.set_crossing_mode(store.current(), "edges", platform="mac")
        store.save_settings(outcome["settings"])
        window.peers_changed()
        return peer["id"]

    def test_advanced_hides_sidebar_header_footer_and_wake_address(self):
        window = self.window
        self.add_fixture_peer()
        window._set_hide_addresses(False)
        window._select_page("advanced")
        window._say("Retrying example-host at 192.0.2.20:24820", "fault")
        settle(window.window)
        self.assertEqual(window.page, "computers")
        self.assertIn("example-host", window.sidebar.header.toolTip())
        self.assertIn("192.0.2.20", window.message_label.view.stringValue())
        self.assertIn("192.0.2.20", window.peer_footer.view.stringValue())
        self.assertEqual("00:00:5E:00:53:09", window.wake_state.view.stringValue())

        self.click_privacy()
        self.assertTrue(window.controller.cfg.hide_addresses)
        header = window.sidebar.header
        for text in (header.toolTip(), header.accessibilityLabel()):
            self.assertNotIn("example-host", text)
            self.assertIn("Computer 2", text)
        self.assertEqual("Retrying ••• at •••", window.message_label.view.stringValue())
        self.assertEqual("", window.peer_footer.view.stringValue())
        self.assertEqual("•••", window.wake_state.view.stringValue())
        self.assertIn("Computer 2", window.wake_hint.view.stringValue())

        self.click_privacy()
        self.assertIn("example-host", header.toolTip())
        self.assertIn("192.0.2.20", window.peer_footer.view.stringValue())
        self.assertEqual("00:00:5E:00:53:09", window.wake_state.view.stringValue())

    def test_design_sidebar_uses_the_neutral_computer_name(self):
        window = self.window
        self.add_fixture_peer()
        window._set_hide_addresses(False)
        click(window.sidebar.rows["design"][1])
        settle(window.window)
        self.assertEqual(window.page, "design")
        self.assertIn("example-host", window.sidebar.peer.view.stringValue())

        window._set_hide_addresses(True)
        header = window.sidebar.header
        for text in (window.sidebar.peer.view.stringValue(), header.toolTip(), header.accessibilityLabel()):
            self.assertNotIn("example-host", text)
            self.assertNotIn("192.0.2.20", text)
            self.assertIn("Computer 2", text)

        window._set_hide_addresses(False)
        self.assertIn("example-host", window.sidebar.peer.view.stringValue())

    def test_crossing_map_right_tile_uses_the_neutral_computer_name(self):
        window = self.window
        ident = self.add_fixture_peer()
        window._set_hide_addresses(False)
        click(window.sidebar.rows["crossing"][1])
        settle(window.window)
        self.assertEqual(window.page, "crossing")
        settle(window.window)
        canvas = window.atlas_canvas
        self.assertFalse(canvas.isHiddenOrHasHiddenAncestor())
        frames, _scale = canvas._map()
        self.assertGreater(frames[ident][0], frames[window.own_id()][0])
        self.assertEqual("example-host", canvas.label_for_tile[ident].string())
        canvas.announce("example-host moved one third.")

        window._set_hide_addresses(True)
        settle(window.window)
        self.assertNotIn("example-host", rendered_text(canvas))
        self.assertNotIn("192.0.2.20", rendered_text(canvas))
        self.assertNotIn("example-host", canvas.accessibilityLabel())
        self.assertEqual("Computer 2", canvas.label_for_tile[ident].string())

        window._set_hide_addresses(False)
        self.assertEqual("example-host", canvas.label_for_tile[ident].string())

    def test_settings_pages_scan_rendered_private_identities(self):
        window = self.window
        ident = self.add_fixture_peer()
        with mock.patch.object(kvm_bridge_app.socket, "gethostname", return_value="fixture-mac.example"):
            window._set_hide_addresses(False)
            window.controller.cfg.mac_address = "00:00:5E:00:53:09"
            window.refresh()
            self.assertIn("example-host", rendered_text(window.sidebar.header))
            click(window.sidebar.rows["computers"][1])
            for more in window.panel.computer_more.values():
                more.set_open(True)
            settle(window.window)
            self.assertIn("192.0.2.20", rendered_text(window.panel.list))
            self.click_privacy()
            self.assertTrue(window.controller.cfg.hide_addresses)
            self.assertNotIn("example-host", rendered_text(window.sidebar.header))
            self.assertIn("Computer 2", rendered_text(window.sidebar.header))
            self.assertNotIn("00:00:5E:00:53:09", window.wake_state.text)
            for page in kvm_bridge_app.pages.KEYS:
                with self.subTest(page=page):
                    click(window.sidebar.rows[page][1])
                    self.assertEqual(window.page, page)
                    settle(window.window)
                    text = rendered_text(window.window.contentView())
                    for private in ("example-host", "fixture-mac", "192.0.2.20", "00:00:5E:00:53:09"):
                        self.assertNotIn(private, text)
                    if page == "crossing":
                        settle(window.window)
                        self.assertFalse(window.atlas_canvas.isHiddenOrHasHiddenAncestor())
                        self.assertEqual(window.atlas_canvas.labels[ident], "Computer 2")
                        self.assertIn("Computer 2", rendered_text(window.atlas_canvas))
                        self.assertNotIn("example-host", rendered_text(window.atlas_canvas))
            click(window.sidebar.rows["computers"][1])
            for more in window.panel.computer_more.values():
                more.set_open(True)
            settle(window.window)
            self.click_privacy()
            self.assertFalse(window.controller.cfg.hide_addresses)
            for more in window.panel.computer_more.values():
                more.set_open(True)
            settle(window.window)
            self.assertIn("192.0.2.20", rendered_text(window.panel.list))

    def test_keyboard_and_mouse_source_menus_follow_privacy_with_unchanged_peers(self):
        window = self.window
        peer = self.add_fixture_peer()
        window._set_hide_addresses(False)
        window._select_page("features")
        window.capability_ledgers["features"].select("input-sources")
        settle(window.window)
        click(window.independent_sources_switch.view)
        for menu in window.source_choices.values():
            menu.value = peer
            AppKit.NSApp.sendAction_to_from_(menu.popup.action(), menu.popup.target(), menu.popup)
            self.assertEqual(menu.popup.selectedItem().title(), "example-host")
        window._apply_settings()
        self.assertEqual(window.controller.cfg.keyboard_source, peer)
        self.assertEqual(window.controller.cfg.pointer_source, peer)

        for hidden, label in ((True, "Computer 2"), (False, "example-host")):
            window._select_page("computers")
            self.click_privacy()
            self.assertEqual(window.controller.cfg.hide_addresses, hidden)
            window._select_page("features")
            window.capability_ledgers["features"].select("input-sources")
            settle(window.window)
            for category, menu in window.source_choices.items():
                with self.subTest(hidden=hidden, category=category):
                    self.assertEqual(menu.popup.selectedItem().title(), label)
                    self.assertEqual(menu.value, peer)

    def test_pairing_both_columns_scan_rendered_private_identities(self):
        window = self.window
        panel = window.panel
        click(window.sidebar.rows["computers"][1])
        self.click_privacy()
        self.assertFalse(window.controller.cfg.hide_addresses)
        self.service.code = "123456"
        self.service.seconds_left = 30
        self.service.tcp_port = 24821
        self.service.qr_text.return_value = None
        self.service.machines.return_value = [
            {"name": "fixture-peer.example", "address": "192.0.2.11",
             "platform": "windows", "port": 24821, "pair_id": "synthetic-code", "pairing": pairing.PAIRING_V3},
            {"name": "fixture-other.example", "address": "192.0.2.12",
             "platform": "windows", "port": 24821, "pair_id": None, "pairing": pairing.PAIRING_V3},
        ]
        with mock.patch.object(pairing, "pairing_address", return_value="192.0.2.9"), \
                mock.patch.object(pairing, "pairing_addresses", return_value=["192.0.2.9", "192.0.2.10"]):
            click(panel.pair_button.view)
            panel.select_step("code")
            settle(window.window)
            self.assertFalse(panel.code_host_view.isHiddenOrHasHiddenAncestor())
            self.assertFalse(panel.code_entry_view.isHiddenOrHasHiddenAncestor())
            self.assertIn("192.0.2.9", rendered_text(panel.code_host_view))
            self.assertIn("fixture-peer.example", rendered_text(panel.code_entry_view))
            self.assertIn("192.0.2.11", rendered_text(panel.code_entry_view))
            window._set_hide_addresses(True)
            settle(window.window)
            self.assertIn("123456", "".join(control.stringValue() for control in panel.shown_code_boxes.fields))
            self.assertTrue(panel.qr_view.isHidden())
            for view in (panel.code_host_view, panel.code_entry_view):
                text = rendered_text(view)
                for private in ("fixture-peer.example", "fixture-other.example", "192.0.2.9", "192.0.2.10",
                                "192.0.2.11", "192.0.2.12"):
                    self.assertNotIn(private, text)
            self.assertIn("Nearby device 1", rendered_text(panel.code_entry_view))
            self.assertIn("Nearby device 2", rendered_text(panel.code_entry_view))
            window._set_hide_addresses(False)
            self.assertIn("192.0.2.10", rendered_text(panel.code_host_view))
            self.assertIn("192.0.2.12", rendered_text(panel.code_entry_view))

    def test_pairing_message_stays_private_when_a_chosen_device_disappears(self):
        window = self.window
        panel = window.panel
        window._set_hide_addresses(False)
        self.service.machines.return_value = [
            {"name": "fixture-peer.example", "address": "192.0.2.11",
             "platform": "windows", "port": 24821, "pair_id": None, "pairing": pairing.PAIRING_V3},
        ]
        panel._toggle_sheet()
        panel.select_step("code")
        panel._choose(0)
        self.assertIn("fixture-peer.example", panel.pair_status.view.stringValue())
        self.service.machines.return_value = []
        panel.refresh()
        for hidden in (False, True):
            window._set_hide_addresses(hidden)
            message = panel.pair_status.view.stringValue()
            self.assertNotIn("fixture-peer.example", message)
            self.assertIn("That computer is no longer available", message)
            self.assertEqual(panel.step, "address")
            field = panel.find_secret if hidden else panel.find_field
            self.assertFalse(field.isHiddenOrHasHiddenAncestor())

    def test_hidden_rename_does_not_restore_a_draft_or_blank_a_saved_name(self):
        window = self.window
        window._select_page("computers")
        panel = window.panel
        draft = {"name": "fixture-mac"}
        window.settings_store.save_settings({**window.settings_store.current(), **draft})
        _name, _button, box, edit, _note, _delegate = panel._own_rename_views
        panel.restore_navigation_drafts({None: "fixture-draft.example"})
        self.assertTrue(box.isHidden())
        panel._begin_rename(None)
        self.assertEqual("", edit.stringValue())
        panel._save_rename(None, edit.stringValue())
        self.assertEqual("fixture-mac", window.settings_store.current()["name"])

    def click_privacy(self):
        view = self.window.hide_switch.view
        view.scrollRectToVisible_(view.bounds())
        settle(self.window.window)
        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        self.assertGreater(view.bounds().size.height, 0)
        click(view)


class ReloadTests(unittest.TestCase):
    def test_a_reload_sets_the_controller_before_the_window_reads_it(self):
        # The window was filled before the controller had the reloaded config,
        # so both address fields followed the old Hide addresses.
        calls = []
        tray = mock.Mock()
        tray.controller.paired_setup = None
        tray.settings_store.load.return_value = "cfg"
        tray.controller.update_config.side_effect = lambda cfg: calls.append("controller")
        tray.control_window._load.side_effect = lambda raw: calls.append("window")
        with mock.patch.object(kvm_bridge_app, "config_to_raw", return_value={}):
            kvm_bridge_app.TrayApp.reload_config(tray, None)
        self.assertEqual(calls, ["controller", "window"])


class NotificationTests(unittest.TestCase):
    def test_a_notification_hides_the_pcs_address(self):
        tray = mock.Mock()
        tray.controller.cfg.hide_addresses = True
        with mock.patch.object(kvm_bridge_app.AppKit, "NSBeep"):
            kvm_bridge_app.TrayApp._notify_user_main(tray, "Cannot switch", "Connecting to 192.0.2.20:24820")
        self.assertNotIn("192.0.2.20", tray.notices.post.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
