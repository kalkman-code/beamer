"""Hide addresses in the real window, built offscreen as the README's screenshots build it, which
starts no receiver, hooks or announcer."""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QAbstractButton, QComboBox, QLabel, QLineEdit, QWidget

    import kvm_bridge_win
    from core.tests import responder_harness as harness
    import theme
except ImportError:  # PySide6 is only in the Windows venv
    kvm_bridge_win = None


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class HideAddressesWindowTest(unittest.TestCase):
    OWN = "fixture-desktop.example"
    PEER = "fixture-laptop.example"
    SECOND = "fixture-workstation.example"
    MAC = "00:00:5E:00:53:0D"

    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.enterContext(mock.patch.object(kvm_bridge_win.platform, "node", return_value=self.OWN))
        if sys.platform == "win32":
            self.enterContext(mock.patch.object(kvm_bridge_win.secure_desktop_win, "input_desktop_name", return_value="Default"))
            self.enterContext(mock.patch("file_drag_win.NativeFileDrag", return_value=mock.Mock(
                handing_off=False, native_running=threading.Event())))
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        folder = Path(tempfile.mkdtemp())
        self.config = folder / "settings.json"
        self.raw = {"host": "192.0.2.20", "port": harness.free_port(), "auth_token": "synthetic", "paired_with": "MacBook Pro",
                    "mac_host": "192.0.2.10", "mac_return_edge": "left"}
        (folder / "config.json").write_text(json.dumps(self.raw))
        self.window = kvm_bridge_win.WindowsApplication(self.config)

    def tearDown(self):
        self.window.server.stop()
        self.window.deleteLater()

    def edit_settings(self, **changes):
        self.config.write_text(json.dumps({**json.loads(self.config.read_text()), **changes}))

    def rendered_text(self, root):
        strings = []
        for widget in [root, *root.findChildren(QWidget)]:
            if not widget.isVisible():
                continue
            strings.extend((widget.toolTip(), widget.statusTip(), widget.accessibleName(),
                            widget.accessibleDescription(), widget.windowTitle()))
            if isinstance(widget, (QAbstractButton, QLabel)):
                strings.append(widget.text())
            elif isinstance(widget, QLineEdit):
                strings.append(widget.displayText())
            if isinstance(widget, QComboBox):
                strings.extend(widget.itemText(index) for index in range(widget.count()))
        return "\n".join(filter(None, strings)).casefold()

    def show_fixture(self):
        window = self.window
        first = harness.entry(harness.B, self.PEER, label="Fixture laptop alias", host="192.0.2.10",
                              hw=self.MAC, side="right")
        second = harness.entry(harness.C, self.SECOND, host="192.0.2.11", side="top", hw=self.MAC)
        self.edit_settings(name=self.OWN, peers=[first, second])
        window.reload_config()
        window.resize(1180, 900)
        window.show()
        window._select_page("advanced")
        self.app.processEvents()
        return first, second

    def set_privacy(self, hidden):
        self.window._select_page("advanced")
        self.app.processEvents()
        self.assertTrue(self.window.hide_switch.isVisible())
        QTest.mouseClick(self.window.hide_switch, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.window.hide_switch.isChecked(), hidden)
        self.window._refresh_window(before_expose=True)

    def test_privacy_applies_across_the_rendered_pages_and_restores_names(self):
        window = self.window
        first, second = self.show_fixture()
        self.assertEqual(window.own_name_label.text(), self.OWN)
        row = window.machines.rows[first["token"]]
        self.assertEqual(row.name.text(), "Fixture laptop alias")
        window._status_detail = f"{self.PEER} at 192.0.2.10 · {self.MAC}"
        self.assertTrue(window.hide_switch.isVisible())
        QTest.mouseClick(window.hide_switch, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(window.hide_switch.isChecked())

        private = (self.OWN, self.PEER, self.SECOND, "Fixture laptop alias", self.MAC,
                   "192.0.2.10", "192.0.2.11", "192.0.2.20")
        for key, button in window.sidebar._buttons.items():
            with self.subTest(page=key):
                button.click()
                self.app.processEvents()
                self.assertEqual(window._page, key)
                text = self.rendered_text(window)
                self.assertTrue(text.strip())
                for value in private:
                    self.assertNotIn(value.casefold(), text)

        self.assertEqual(window.own_name_label.text(), "Name hidden")
        self.assertNotEqual(row.name.text(), window.machines.rows[second["token"]].name.text())
        self.assertEqual(window.host_readout.text(), "Addresses hidden")
        self.assertIn(first["id"], window.atlas_canvas.labels)
        self.assertEqual(window.atlas_canvas.labels[first["id"]], row.name.text())
        window._select_page("advanced")
        self.app.processEvents()
        QTest.mouseClick(window.hide_switch, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(window.hide_switch.isChecked())
        self.assertEqual(window.own_name_label.text(), self.OWN)
        self.assertEqual(row.name.text(), "Fixture laptop alias")
        self.assertIn("192.0.2.10", row.where.text())

    def test_advanced_sidebar_and_wake_on_lan_detail_follow_privacy(self):
        window = self.window
        first, second = self.show_fixture()
        row = window.machines.rows[second["token"]]
        with mock.patch.object(window.sender.links, "up", side_effect=lambda peer: peer == harness.B), \
                mock.patch.object(window.sender, "is_waking", side_effect=lambda peer: peer == harness.C):
            window._refresh_window(before_expose=True)
            self.assertTrue(window.sidebar.link_peer.isVisible())
            self.assertEqual(window.sidebar.link_peer.accessibleName(), first["label"])
            self.assertTrue(window.sidebar.foot.isVisible())
            footer = self.rendered_text(window.sidebar.foot)
            self.assertIn("waking " + self.SECOND, row.detail.text().casefold())
            self.set_privacy(True)
            self.assertEqual(window.sidebar.link_peer.accessibleName(), "Computer 2")
            self.assertNotIn(first["label"].casefold(), self.rendered_text(window.sidebar.link_header))
            self.assertEqual(self.rendered_text(window.sidebar.foot), footer)
            self.assertIn("Waking Computer 3", row.detail.text())
            for value in (self.SECOND, second["host"], self.MAC):
                self.assertNotIn(value.casefold(), self.rendered_text(row))
                self.assertNotIn(value.casefold(), row.detail.text().casefold())
            self.set_privacy(False)
            self.assertEqual(window.sidebar.link_peer.accessibleName(), first["label"])
            self.assertIn(self.SECOND, row.detail.text())

    def test_keyboard_and_mouse_source_menus_follow_privacy_with_unchanged_peers(self):
        self.SECOND = "fixture-workstation"
        window = self.window
        _, peer = self.show_fixture()
        peer_id = peer["id"]
        window.independent_sources_switch.click()
        for menu in window.source_choices.values():
            menu.setCurrentIndex(menu.findData(peer_id))
            self.assertEqual(menu.currentText(), self.SECOND)

        for hidden, label in ((True, "Computer 3"), (False, self.SECOND)):
            self.set_privacy(hidden)
            for category, menu in window.source_choices.items():
                with self.subTest(hidden=hidden, category=category):
                    self.assertEqual(menu.currentText(), label)
                    self.assertEqual(menu.currentData(), peer_id)

    def test_design_sidebar_and_follow_picker_follow_privacy(self):
        window = self.window
        first, _ = self.show_fixture()
        window._config.design_follow_peer = first["id"]
        window._refresh_design_targets()
        target = next(key for key, label in window.design_target_choice.choices if first["label"] in label)
        window.design_target_choice.set_value(target)
        caps = {first["id"]: {"settings", "layout", "design_sync"}}
        window._design_states[first["id"]] = {"set_at": 1, "by": first["id"], "values": {}}
        with mock.patch.object(window.sender.links, "up", side_effect=lambda peer: peer == harness.B), \
                mock.patch.object(window, "_design_peer_caps", return_value=caps):
            window._refresh_design_follow()
            for hidden, label in ((False, first["label"]), (True, "Computer 2"), (False, first["label"])):
                with self.subTest(hidden=hidden, label=label):
                    if window.hide_switch.isChecked() != hidden:
                        self.set_privacy(hidden)
                    window.sidebar._buttons["design"].click()
                    self.app.processEvents()
                    window._refresh_window(before_expose=True)
                    self.assertEqual(window._page, "design")
                    self.assertTrue(window.sidebar.link_peer.isVisible(),
                                    (window.width(), window.sidebar._rail, window.sidebar._response_peer))
                    self.assertEqual(window.sidebar.link_peer.accessibleName(), label)
                    self.assertIn(label, window.sidebar.link_header.toolTip())
                    self.assertEqual(window.design_follow_choice.currentData(), first["id"])
                    self.assertEqual(window.design_follow_choice.currentText(), label)
                    self.assertEqual(window.design_target_choice.value, target)
                    self.assertIn(label, dict(window.design_target_choice.choices)[target])

    def test_offline_transfer_history_follows_privacy(self):
        window = self.window
        _, peer = self.show_fixture()
        ident = kvm_bridge_win.protocol.read_id(peer["id"])
        transfer = {"id": "history", "peer": ident.hex(), "direction": "send", "state": "complete",
                    "name": "synthetic.txt", "total": 1, "done": 1}
        with mock.patch.object(window.files, "snapshot", return_value=[transfer]), \
                mock.patch.object(window, "_file_peer_caps", return_value={ident: {"files_v1"}}) as caps:
            window._refresh_window(before_expose=True)
            row = window.files_page._rows["history"]
            self.assertIn(self.SECOND, row.name.text())
            caps.return_value = {}
            for hidden, label in ((True, "Computer 3"), (False, self.SECOND)):
                self.set_privacy(hidden)
                with self.subTest(hidden=hidden):
                    self.assertIn(label, row.name.text())
                    if hidden:
                        self.assertNotIn(self.SECOND, row.name.text())

    def test_crossing_map_right_tile_and_accessibility_follow_privacy(self):
        window = self.window
        first, _ = self.show_fixture()
        canvas = window.atlas_canvas
        for hidden, label in ((False, first["label"]), (True, "Computer 2"), (False, first["label"])):
            with self.subTest(hidden=hidden, label=label):
                if window.hide_switch.isChecked() != hidden:
                    self.set_privacy(hidden)
                window.sidebar._buttons["crossing"].click()
                self.app.processEvents()
                self.assertTrue(canvas.isVisible())
                tile = canvas.tile_rect(first["id"])
                self.assertGreater(tile.center().x(), canvas.tile_rect(canvas.own_id).center().x())
                QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=tile.center().toPoint())
                self.assertEqual(canvas.selected, first["id"])
                self.assertEqual(canvas.labels[first["id"]], label)
                self.assertIn(label, canvas.accessibleDescription())
                if hidden:
                    self.assertNotIn(first["label"], canvas.accessibleDescription())
                    self.assertNotIn(self.PEER, canvas.accessibleDescription())

    def test_a_reload_that_turns_it_on_hides_this_pcs_and_each_machines_address(self):
        # The tray's Reload configuration set the switch on but left
        # the address readable, as the switch's handler never ran.
        self.edit_settings(hide_addresses=True)
        self.window.reload_config()
        self.assertTrue(self.window.hide_switch.isChecked())
        self.assertNotIn("192.0.2", self.window.host_readout.text())
        row = next(iter(self.window.machines.rows.values()))
        self.assertNotIn("192.0.2.10", row.where.text())

    def test_the_directions_note_hides_the_macs_address(self):
        # With it on, the note under Send input across still
        # read "Connected to the Mac at" and its address.
        self.edit_settings(hide_addresses=True)
        self.window.reload_config()
        self.window._sending_detail = "Connected to the Mac at 192.0.2.10"
        self.window.show()
        self.app.processEvents()
        self.window._refresh_window()
        self.assertIn("Connected to the Mac at", self.window.send_hint.text())
        self.assertNotIn("192.0.2.10", self.window.send_hint.text())

    def test_a_tray_alert_hides_the_macs_address(self):
        # "Cannot switch — <status>" carries the sender's status, which can name the Mac's address.
        self.edit_settings(hide_addresses=True)
        self.window.reload_config()
        shown = []
        if sys.platform.startswith("linux"):
            import portal

            with mock.patch.object(portal, "sandboxed", return_value=True), \
                    mock.patch.object(portal, "notify", side_effect=lambda _title, message: shown.append(message)):
                self.window._on_alert("Beamer", "Cannot switch — Connected to the Mac at 192.0.2.10")
        else:
            self.window.tray = mock.Mock()
            self.window._on_alert("Beamer", "Cannot switch — Connected to the Mac at 192.0.2.10")
            shown.append(self.window.tray.showMessage.call_args.args[1])
        self.assertEqual(shown, ["Cannot switch — Connected to the Mac at •••"])


if __name__ == "__main__":
    unittest.main()
