"""Native Qt virtual desktop controls."""

import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QLabel
from core import return_edge, settings_sync, virtual_desktops
import app_config
import theme
from virtual_desktop_controls import LocalActionsModule


class LocalDesktopControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def module(self, wayland=False, config=None):
        backend = NS(parts=NS(WAYLAND=wayland, desktop=NS()), machine_zones=lambda _: [],
                     displays=lambda: {"hardware:A": return_edge.Rect(0, 0, 1920, 1080)})
        app = NS(local_action_backend=backend, sender=NS(jump_recording=False, _entries=[]), _save_local_actions=mock.Mock())
        module = LocalActionsModule(app, config)
        self.addCleanup(module.deleteLater)
        return module, app

    def test_external_excluded_apps_survive_the_next_save(self):
        module, app = self.module(config=dict(excluded_apps=["game.exe"]))
        module.load_external(dict(module.config, excluded_apps=["a.exe", "b.exe"]))
        self.assertEqual(module.excluded.text(), "a.exe, b.exe")
        module.accept_remote.setChecked(not module.accept_remote.isChecked())
        self.assertEqual(app._save_local_actions.call_args.args[0]["excluded_apps"], ["a.exe", "b.exe"])

    def test_external_load_keeps_unsaved_excluded_apps_edit(self):
        module, _ = self.module(config=dict(excluded_apps=["game.exe"]))
        module.excluded.setText("game.exe, typed.exe")
        module.load_external(dict(module.config, accept_remote=not module.config["accept_remote"]))
        self.assertEqual(module.excluded.text(), "game.exe, typed.exe")

    def test_upgrade_has_no_enabled_actions_and_no_continuation(self):
        module, _ = self.module()
        self.assertFalse(module.enabled.isChecked())
        self.assertEqual(module.config["actions"], [])
        self.assertFalse(module.continuation.isEnabled())

    def test_only_spatial_assignments_show_the_screen_preview(self):
        saved = dict(id="from-map", display="0", action="next", shape="edge", edge="left", enabled=True)
        module, app = self.module(config={"actions": [saved]})
        module.display.setCurrentIndex(module.display.findData("0"))
        self.assertIn("Disconnected screen", module.display.currentText())
        self.assertTrue(module.drawing.isHidden())
        module.refresh_assignments("from-map")
        self.assertFalse(module.drawing.isHidden())
        self.assertEqual(module.drawing.row["edge"], "left")
        module.shape.setCurrentIndex(module.shape.findData("hotkey"))
        self.assertTrue(module.drawing.isHidden())
        module.shape.setCurrentIndex(module.shape.findData("edge"))
        self.assertFalse(module.drawing.isHidden())
        module.refresh_assignments()
        self.assertTrue(module.drawing.isHidden())
        app._save_local_actions.assert_not_called()

    def test_map_assignment_selects_one_connected_screen_without_rewriting_its_index(self):
        module, app = self.module()
        left, right = return_edge.Rect(0, 0, 100, 100), return_edge.Rect(100, 0, 100, 100)
        app.local_action_backend.displays = lambda: {"A": left, "B": right, "0": left, "1": right}
        saved = dict(id="map", display="1", action="next", shape="edge", edge="left", enabled=True)
        module.load_external({"actions": [saved]})
        module.refresh_assignments("map")
        self.assertEqual(module.display.count(), 2)
        self.assertEqual(module.display.currentData(), "B")
        self.assertEqual(module.config["actions"][0]["display"], "1")
        app._save_local_actions.assert_not_called()

    def test_wrap_assignment_round_trips_with_stable_identity(self):
        module, app = self.module()
        module.action.setCurrentIndex(module.action.findData("wrap"))
        module.enabled.setChecked(True)
        module.save_assignment()
        saved = app._save_local_actions.call_args.args[0]
        self.assertEqual(saved["actions"][0]["display"], "hardware:A")
        self.assertEqual(saved["actions"][0]["action"], "wrap")
        self.assertTrue(saved["actions"][0]["enabled"])

    def test_ssh_assignment_saves_peer_and_custom_alias_target(self):
        peer_id = "AQEBAQEBAQEBAQEBAQEBAQ"
        module, app = self.module()
        app.sender._entries = [dict(id=peer_id, name="Build server", host="192.0.2.20", port=24820, platform="linux",
                                    in_use=True)]
        module.refresh_peers()
        module.action.setCurrentIndex(module.action.findData("ssh"))
        module.shape.setCurrentIndex(module.shape.findData("corner"))
        module.ssh_peer.setCurrentIndex(module.ssh_peer.findData(peer_id))
        module.enabled.setChecked(True)
        if os.environ.get("SSHCORNER_GRAB"):
            module.resize(720, 1400)
            module.grab().save(os.path.join(os.environ["SSHCORNER_GRAB"], "qt-ssh-peer.png"))
        module.save_assignment()
        saved = app._save_local_actions.call_args.args[0]
        row = saved["actions"][0]
        self.assertEqual(row["ssh"]["peer"], peer_id)
        module.refresh_assignments(row["id"])
        self.assertEqual(module.ssh_peer.currentData(), peer_id)
        module.ssh_peer.setCurrentIndex(0)
        module.ssh_entry.setText("sam@lab.example:2222")
        if os.environ.get("SSHCORNER_GRAB"):
            module.grab().save(os.path.join(os.environ["SSHCORNER_GRAB"], "qt-ssh-other.png"))
        module.save_assignment()
        module.refresh_assignments(row["id"])
        self.assertEqual(module.config["actions"][0]["ssh"],
                         {"host": "lab.example", "user": "sam", "port": 2222})

    def test_wayland_discloses_and_disables_unproven_actions(self):
        module, _ = self.module(wayland=True)
        self.assertFalse(module.apply.isEnabled())
        self.assertFalse(module.enabled.isEnabled())
        self.assertIn("Not supported on Wayland", module.status.text())

    def test_chord_recording_keeps_native_modifier_order(self):
        module, _ = self.module()
        module.record("next", "ctrl+cmd+right")
        self.assertEqual(module.config["shortcuts"]["next"], "ctrl+cmd+right")

    def test_normal_desktop_shortcut_heading_names_the_desktop_once(self):
        module, _ = self.module()
        headings = [label.text() for label in module.shortcuts_module.findChildren(QLabel)]
        self.assertIn("Normal desktop shortcut", headings)
        self.assertNotIn("Normal desktop desktop shortcut", headings)
        self.assertEqual(sum(text.casefold() == "set and check system desktop shortcuts" for text in headings), 1)
        labels = [label.text() for label in module.shortcuts_module.findChildren(QLabel)]
        for direction in ("Previous", "Next", "Normal"):
            self.assertNotIn(direction, labels)
            self.assertEqual(module.recorders[direction.lower()].accessibleName(),
                             direction + " desktop shortcut")

    def test_numbered_checked_shows_only_what_is_saved(self):
        with mock.patch.object(sys, "platform", "win32"):
            module, app = self.module()
        # No shortcut recorded for Desktop 1: the tick cannot be given, so a click does nothing.
        self.assertFalse(module.numbered_checked.isEnabled())
        QTest.mouseClick(module.numbered_checked, Qt.MouseButton.LeftButton)
        self.assertFalse(module.numbered_checked.isChecked())
        self.assertFalse(module.config["numbered_checked"].get("1", False))
        module.record_numbered("ctrl+1")
        self.assertTrue(module.numbered_checked.isEnabled())
        module.numbered_checked.click()
        self.assertTrue(module.numbered_checked.isChecked())
        self.assertTrue(app._save_local_actions.call_args.args[0]["numbered_checked"]["1"])

    def test_shortcut_checks_report_in_the_shortcut_panel(self):
        module, app = self.module()
        app.local_action_backend.check_chord = mock.Mock(return_value="accepted")
        assignment_status = module.status.text()
        for check in (lambda: module.check_shortcut("next"), module.check_numbered):
            check()
            self.assertIn("Shortcut sent", module.shortcuts_status.text())
            self.assertTrue(module.shortcuts_module.isAncestorOf(module.shortcuts_status))
            self.assertEqual(module.status.text(), assignment_status)
        app.local_action_backend.check_chord.side_effect = RuntimeError("synthetic failure")
        module.check_shortcut("next")
        self.assertIn("could not be sent", module.shortcuts_status.text())

    def test_local_action_document_is_not_a_shared_value(self):
        config = app_config.default_config()
        config.virtual_desktops = virtual_desktops.normalise({"actions": [dict(
            id="ssh", display="hardware:A", shape="corner", edge="left", corner="top_left",
            action="ssh", ssh={"alias": "lab"}, enabled=True)]}, platform="windows")
        self.assertEqual(config.virtual_desktops["actions"][0]["action"], "ssh")
        self.assertEqual(app_config.config_to_dict(config)["virtual_desktops"], config.virtual_desktops)
        self.assertNotIn("virtual_desktops", settings_sync.pc_values(config))
