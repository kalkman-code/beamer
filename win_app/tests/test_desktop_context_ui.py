"""Local privacy grants and the PC's per-phone sharing controls."""

import tempfile
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.append(str(Path(__file__).resolve().parents[2]))

import app_config
from core import pairing, protocol
from phone_features_fixture import phone_features

try:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication
    import machines_win
except ImportError:
    machines_win = None


OFF = dict.fromkeys(("enabled", "window_titles", "media", "presentation", "notes"), False)
FIRST = protocol.id_text(bytes(range(1, 17)))
SECOND = protocol.id_text(bytes(range(21, 37)))


def phone(ident=FIRST, platform="ios"):
    return pairing.peer_entry(protocol.read_id(ident), "Pocket", platform, 0,
                              protocol.id_text(protocol.read_id(ident) * 2), "192.0.2.10", 1_700_000_000)


class DesktopContextSettingsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "settings.json"
        settings = app_config.load_settings(self.path)
        settings["peers"] = [phone()]
        app_config.write_settings(self.path, settings)

    def test_missing_and_corrupt_grants_fail_closed(self):
        settings = app_config.load_settings(self.path)
        self.assertEqual(settings["peers"][0]["desktop_context"], OFF)
        settings["peers"][0]["desktop_context"] = {
            "enabled": 1, "window_titles": "yes", "media": True,
            "presentation": False, "notes": True, "unknown": True,
        }
        app_config.write_settings(self.path, settings)
        self.assertEqual(app_config.load_settings(self.path)["peers"][0]["desktop_context"], {**OFF, "media": True})

    def test_round_trip_and_notes_require_presentation(self):
        grant = app_config.set_peer_desktop_context(self.path, FIRST, enabled=True, presentation=True, notes=True)
        self.assertTrue(grant["notes"])
        self.assertEqual(app_config.load_settings(self.path)["peers"][0]["desktop_context"], grant)
        app_config.set_peer_desktop_context(self.path, FIRST, presentation=False)
        self.assertFalse(app_config.load_settings(self.path)["peers"][0]["desktop_context"]["notes"])

    def test_hand_edited_grants_normalise_without_truthy_values(self):
        for corrupt in (None, [], "enabled", {"enabled": 0, "notes": True, "private": True}):
            settings = app_config.load_settings(self.path)
            settings["peers"][0]["desktop_context"] = corrupt
            self.path.write_text(json.dumps(settings), encoding="utf-8")
            grant = app_config.load_settings(self.path)["peers"][0]["desktop_context"]
            self.assertEqual(grant, OFF)
            self.assertTrue(all(type(value) is bool for value in grant.values()))
            saved = json.loads(self.path.read_text())["peers"][0]["desktop_context"]
            self.assertTrue(all(type(value) is bool for value in saved.values()))

    def test_grants_are_local_to_one_peer_and_removed_with_pairing(self):
        settings = app_config.load_settings(self.path)
        settings["peers"].append(phone(SECOND, "android"))
        app_config.write_settings(self.path, settings)
        app_config.set_peer_desktop_context(self.path, FIRST, enabled=True)
        settings = app_config.load_settings(self.path)
        self.assertEqual(settings["peers"][1]["desktop_context"], OFF)
        settings["peers"] = settings["peers"][1:]
        settings["peers"].append(phone())
        app_config.write_settings(self.path, settings)
        self.assertEqual(app_config.load_settings(self.path)["peers"][1]["desktop_context"], OFF)

    def test_setter_rejects_unknown_fields_non_booleans_and_removed_peers(self):
        before = self.path.read_bytes()
        for choices in ({"enabled": 1}, {"notes": "true"}, {"all": True}, {}):
            with self.assertRaises(app_config.ConfigError):
                app_config.set_peer_desktop_context(self.path, FIRST, **choices)
        with self.assertRaises(app_config.ConfigError):
            app_config.set_peer_desktop_context(self.path, SECOND, enabled=True)
        self.assertEqual(self.path.read_bytes(), before)


@unittest.skipIf(machines_win is None, "needs PySide6")
class DesktopContextRowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        self.app = QApplication.instance() or QApplication([])
        self.changed = mock.Mock()
        self.row = machines_win.PeerRow("token", mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock(), self.changed)
        self.addCleanup(self.row.deleteLater)

    def refresh(self, **choices):
        entry = {**phone(), "desktop_context": {**OFF, **choices}}
        self.row.refresh(entry, "Pocket", SimpleNamespace(tone="off", word="Waiting", detail=""), "")

    def test_default_is_explicit_and_scopes_stay_disabled_until_enabled(self):
        self.refresh()
        self.assertEqual(self.row.context_status.text(), "Desktop context off")
        self.assertFalse(self.row.context_switches["notes"].isEnabled())
        self.assertFalse(self.row.context_switches["media"].isEnabled())
        self.row.context_switches["enabled"].click()
        self.changed.assert_called_once_with("token", "enabled", True)

    def test_held_screen_view_stays_hidden_even_for_a_capable_phone(self):
        self.row._screen_view_info = lambda _: (True, False)
        self.refresh()
        self.assertTrue(self.row.screen_view.isHidden())
        self.assertTrue(self.row.context_screen_note.isHidden())
        self.row._ask(True)
        self.row._ask(False)
        self.assertTrue(self.row.screen_view.isHidden())

    def test_selected_scopes_and_accessibility_name_the_peer(self):
        self.refresh(enabled=True, window_titles=True, presentation=True, notes=True)
        self.assertEqual(self.row.context_status.text(),
                         "Sharing app identity and volume, window titles, presentation and speaker notes")
        self.assertTrue(self.row.context_switches["notes"].isEnabled())
        for switch in self.row.context_switches.values():
            self.assertIn("Pocket", switch.accessibleName())
        self.changed.assert_not_called()

    def test_phone_header_and_right_permissions_need_no_disclosure(self):
        self.refresh(enabled=True, presentation=True)
        for width in (640, 1300):
            self.row.resize(width, 720)
            self.row.show()
            self.app.processEvents()
            self.assertTrue(self.row.context_group.isVisible())
            self.assertFalse(self.row.directions.isVisible())
            for control in (self.row.rename_button, self.row.remove_button, *self.row.context_switches.values()):
                self.assertTrue(control.isVisibleTo(self.row))
                origin = control.mapTo(self.row, QPoint(0, 0))
                self.assertGreater(control.width(), 0)
                self.assertGreater(control.height(), 0)
                self.assertGreaterEqual(origin.x(), 0)
                self.assertGreaterEqual(origin.y(), 0)
                self.assertLessEqual(origin.x() + control.width(), self.row.width())
                self.assertLessEqual(origin.y() + control.height(), self.row.height())
            # Grouped puts Rename beside the name, and Remove after the sharing rows.
            rename = self.row.rename_button.mapTo(self.row, self.row.rename_button.rect().center())
            name = self.row.name.mapTo(self.row, self.row.name.rect().center())
            remove = self.row.remove_button.mapTo(self.row, QPoint(0, 0))
            context_end = self.row.context_group.mapTo(self.row, self.row.context_group.rect().bottomLeft())
            self.assertAlmostEqual(rename.y(), name.y(), delta=1)
            self.assertGreater(remove.y(), context_end.y())
            switches = list(self.row.context_switches.values())
            trailing = [switch.mapTo(self.row, switch.rect().topRight()).x() for switch in switches]
            self.assertEqual(len(set(trailing)), 1)
            self.assertGreater(switches[0].width(), width / 2)
            self.row.rename_button.click()
            self.assertTrue(self.row.rename_edit.isVisibleTo(self.row))
            self.row._cancel_rename()
            self.row.remove_button.click()
            self.assertTrue(self.row.confirm.isVisibleTo(self.row))
            self.row._on_remove.assert_not_called()
            self.row._ask(False)

    def test_desktop_peers_do_not_show_phone_sharing_controls(self):
        entry = {**phone(), "platform": "macos", "port": 24820}
        self.row.refresh(entry, "Studio", SimpleNamespace(tone="off", word="Waiting", detail=""), "")
        self.assertTrue(self.row.context_group.isHidden())
        self.assertTrue(self.row.context_status.isHidden())

    def test_unsupported_host_shows_disabled_context_controls_for_phones(self):
        row = machines_win.PeerRow("token", mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock())
        self.addCleanup(row.deleteLater)
        row.refresh(phone(), "Pocket", SimpleNamespace(tone="off", word="Waiting", detail=""), "")
        self.assertFalse(row.context_group.isHidden())
        self.assertFalse(row.context_status.isHidden())
        self.assertIn('unavailable', row.context_status.text())
        self.assertIn('unavailable', row.context_status.accessibleName())
        self.assertTrue(all(not switch.isEnabled() for switch in row.context_switches.values()))
