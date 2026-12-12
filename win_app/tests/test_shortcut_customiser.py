"""Synthetic native shortcut editing; no hooks or input injection are started."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

import app_config
import theme
import shortcut_customiser
import widgets
from core import shortcut_customiser as shortcuts, virtual_desktops
from actions_on_fixture import actions_on_for
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


def native_key(virtual, scan):
    if sys.platform.startswith("linux"):
        return {0xA2: (0xFFE3, 37), 0xA3: (0xFFE4, 105),
                0xA5: (0xFE03, 108)}.get(virtual, (virtual, scan))
    return virtual, scan


class ShortcutCustomiserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        actions_on_for(self, "test_reset_all_includes_peer_jumps_numbered_desktops_and_action_hotkeys")
        self.folder = tempfile.TemporaryDirectory(prefix="beamer-shortcuts-")
        self.addCleanup(self.folder.cleanup)
        self.path = write_synthetic_settings(Path(self.folder.name))
        document = app_config.load_settings(self.path)
        document["peers"][0]["jump_key"] = "shift+cmd+j"
        document["application_shortcuts"] = {"quit": "ctrl+alt+f10"}
        document["virtual_desktops"] = virtual_desktops.normalise({
            "shortcuts": {"previous": "ctrl+alt+left", "next": "ctrl+alt+right", "normal": ""},
            "setup_checked": {"previous": True, "next": True},
            "numbered_shortcuts": {"2": "ctrl+alt+2"},
            "numbered_checked": {"2": True},
            "actions": [{"id": "work", "action": "next", "shape": "hotkey", "display": "synthetic",
                         "hotkey": "alt+cmd+f8", "enabled": True}],
        }, platform="linux" if sys.platform.startswith("linux") else "windows")
        app_config.write_settings(self.path, document)
        self.peer_id = document["peers"][0]["id"]
        self.displays_patch = mock.patch("virtual_desktop_actions.Backend.displays", return_value={})
        self.displays_patch.start()
        self.addCleanup(self.displays_patch.stop)
        self.state_patch = mock.patch("virtual_desktop_actions.Backend.state", return_value={})
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        self.window = SyntheticWindow(self.path)
        self.addCleanup(self.dispose)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.local_action_timer.stop()
        self.local_timer_patch = mock.patch.object(self.window, "_sync_local_action_timer", return_value=None)
        self.local_timer_patch.start()
        self.addCleanup(self.local_timer_patch.stop)
        self.refresh_patch = mock.patch.object(self.window.sender, "refresh", return_value=None)
        self.refresh_patch.start()
        self.addCleanup(self.refresh_patch.stop)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.resize(1300, 900)
        self.window.show()
        self.window._select_feature_capability("desktop-shortcuts")
        self.settle()
        # Exercise the reusable full inventory in isolation. Mounted task pages use scoped
        # editors. The map tests cover their canonical locations and navigation separately.
        self.editor = self.window.shortcut_customiser
        self.editor.navigation = False
        self.editor._signature = None
        self.editor.refresh()

    def dispose(self):
        if hasattr(self, 'editor'):
            self.editor.cancel()
        self.window.design_picker.hide()
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        self.settle()

    def settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def record(self, key, qt_key, modifiers=Qt.KeyboardModifier.NoModifier,
               *, native_virtual=0, native_scan=0, repeat=False):
        recorder = self.editor.rows[key]["recorder"]
        if not recorder.armed:
            recorder.click()
        self.assertTrue(recorder.armed)
        self.assertTrue(self.window.sender.jump_recording)
        native_virtual, native_scan = native_key(native_virtual, native_scan)
        event = QKeyEvent(QEvent.Type.KeyPress, qt_key, modifiers,
                          native_scan, native_virtual, 0, "", repeat, 1)
        QApplication.sendEvent(recorder, event)
        self.settle()
        return recorder

    def caps(self, key):
        recorder = self.editor.rows[key]["recorder"]
        return [label.text() for label in recorder.caps.findChildren(QLabel)]

    def row_reset_button(self, key):
        return self.editor.rows[key]["reset"]

    def menu_action(self, key, text):
        return next(action for action in self.editor.menu_for(key).actions() if action.text() == text)

    def test_native_chord_saves_reloads_and_updates_the_running_sender(self):
        recorder = self.record("home", Qt.Key.Key_K,
                               Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
        self.assertFalse(recorder.armed)
        self.assertFalse(self.window.sender.jump_recording)
        self.assertEqual(self.window._config.home_chord, "alt+cmd+k")
        self.assertEqual(self.window.sender._config.home_chord, "alt+cmd+k")
        self.assertEqual(app_config.load_config(self.path).home_chord, "alt+cmd+k")
        self.assertEqual(self.caps("home"), ["Ctrl", "Alt", "K"])
        # The chip and Reset show the save; the note is kept for refusals.
        self.assertIn("Saved", self.editor.rows["home"]["note"].text())
        self.assertTrue(self.editor.rows["home"]["note"].isHidden())
        self.assertFalse(self.editor.rows["home"]["reset"].isHidden())

    def test_tab_cancels_shortcut_recording_without_changing_the_binding(self):
        recorder = self.editor.rows["home"]["recorder"]
        before = self.path.read_bytes()
        recorder.click()
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier)
        self.assertFalse(recorder.eventFilter(recorder, event))
        self.assertFalse(recorder.armed)
        self.assertFalse(self.window.sender.jump_recording)
        self.assertEqual(self.path.read_bytes(), before)

    def test_pause_chord_records_reloads_disables_and_rejects_conflicts(self):
        self.assertEqual(self.window._config.pause_chord, "")
        self.record("pause", Qt.Key.Key_P,
                    Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
        self.assertEqual(self.window.sender._config.pause_chord, "alt+cmd+p")
        self.assertEqual(app_config.load_config(self.path).pause_chord, "alt+cmd+p")
        self.assertEqual(self.caps("pause"), ["Ctrl", "Alt", "P"])
        before = self.path.read_bytes()
        self.record("pause", Qt.Key.Key_J,
                    Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIn("Already used", self.editor.rows["pause"]["note"].text())
        self.editor.edit("pause", "")
        self.assertEqual(app_config.load_config(self.path).pause_chord, "")
        self.assertEqual(self.window.sender._config.pause_chord, "")

    def test_recording_an_application_command_replaces_its_live_shortcut(self):
        self.record("application:quit", Qt.Key.Key_F9,
                    Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
        self.assertEqual(app_config.load_config(self.path).application_shortcuts["quit"], "ctrl+alt+f9")
        self.assertEqual(self.window.quit_shortcut.key().toString(), "Ctrl+Alt+F9")
        self.assertTrue(self.window.quit_shortcut.isEnabled())
        self.assertEqual(self.caps("application:quit"), ["Ctrl", "Alt", "F9"])

    def test_sided_modifier_tap_records_the_physical_right_control_key(self):
        self.record("switch", Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier,
                    native_virtual=0xA3, native_scan=0x11D)
        self.assertEqual(self.window._config.trigger_key, "cmd_r")
        self.assertEqual(app_config.load_config(self.path).trigger_key, "cmd_r")
        self.assertEqual(self.window._config.trigger_style, "double_tap")
        self.assertEqual(self.caps("switch"), ["Right Ctrl"])
        self.assertIn("Double-tap", self.editor.rows["switch"]["recorder"].hint.text())

    def test_altgr_records_right_alt_after_the_synthetic_left_control_press(self):
        before = self.path.read_bytes()
        recorded = []
        self.editor.rows["switch"]["recorder"].on_record = recorded.append
        recorder = self.record("switch", Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier,
                               native_virtual=0xA2, native_scan=0x1D)
        self.assertTrue(recorder.armed)
        self.assertEqual(self.path.read_bytes(), before)
        recorder = self.record("switch", Qt.Key.Key_Alt,
                               Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
                               native_virtual=0xA5, native_scan=0x138)
        self.assertFalse(recorder.armed)
        self.assertFalse(self.window.sender.jump_recording)
        self.assertEqual(recorded, ["alt_r"])

    def test_genuine_left_control_records_on_release(self):
        recorded = []
        self.editor.rows["switch"]["recorder"].on_record = recorded.append
        recorder = self.record("switch", Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier,
                               native_virtual=0xA2, native_scan=0x1D)
        self.assertTrue(recorder.armed)
        virtual, scan = native_key(0xA2, 0x1D)
        event = QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier,
                          scan, virtual, 0, "", False, 1)
        QApplication.sendEvent(recorder, event)
        self.settle()
        self.assertFalse(recorder.armed)
        self.assertFalse(self.window.sender.jump_recording)
        self.assertEqual(recorded, ["ctrl"])

    def test_escape_clears_the_pending_left_control_without_saving(self):
        before = self.path.read_bytes()
        recorder = self.record("switch", Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier,
                               native_virtual=0xA2, native_scan=0x1D)
        self.assertTrue(recorder.armed)
        QTest.keyClick(recorder, Qt.Key.Key_Escape)
        self.settle()
        self.assertFalse(recorder.armed)
        self.assertFalse(recorder._pending_left_ctrl)
        recorder.click()
        virtual, scan = native_key(0xA2, 0x1D)
        release = QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier,
                            scan, virtual, 0, "", False, 1)
        QApplication.sendEvent(recorder, release)
        self.settle()
        self.assertTrue(recorder.armed)
        self.assertEqual(self.path.read_bytes(), before)

    def test_escape_and_repeat_leave_the_previous_combination_saved(self):
        before = self.path.read_bytes()
        recorder = self.record("home", Qt.Key.Key_F9, Qt.KeyboardModifier.ControlModifier, repeat=True)
        self.assertTrue(recorder.armed)
        QTest.keyClick(recorder, Qt.Key.Key_Escape)
        self.settle()
        self.assertFalse(recorder.armed)
        self.assertFalse(self.window.sender.jump_recording)
        self.assertEqual(self.path.read_bytes(), before)

    def test_duplicate_and_system_conflicts_keep_the_previous_saved_keys(self):
        for qt_key, modifiers, expected in (
            (Qt.Key.Key_J, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier, "Already used"),
            (Qt.Key.Key_L, Qt.KeyboardModifier.MetaModifier, "system"),
        ):
            with self.subTest(key=qt_key):
                before = self.path.read_bytes()
                previous = self.window._config.home_chord
                self.record("home", qt_key, modifiers)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual(self.window._config.home_chord, previous)
                self.assertIn(expected, self.editor.rows["home"]["note"].text())
                self.assertFalse(self.window.sender.jump_recording)

    def test_per_row_reset_cannot_take_a_combination_from_another_row(self):
        self.editor.edit("application:quit", "ctrl+alt+f9")
        self.editor.edit("home", "ctrl+q")
        before = self.path.read_bytes()
        self.row_reset_button("application:quit").click()
        self.settle()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.window._config.application_shortcuts["quit"], "ctrl+alt+f9")
        self.assertIn("Always return home", self.editor.rows["application:quit"]["note"].text())

    def test_disable_and_row_reset_update_the_file_and_the_key_caps(self):
        self.menu_action("application:quit", "Disable").trigger()
        self.settle()
        self.assertEqual(self.caps("application:quit"), ["Off"])
        self.assertFalse(self.window.quit_shortcut.isEnabled())
        self.assertEqual(app_config.load_config(self.path).application_shortcuts["quit"], "")
        self.row_reset_button("application:quit").click()
        self.settle()
        self.assertEqual(self.caps("application:quit"), ["Ctrl", "Q"])
        self.assertTrue(self.window.quit_shortcut.isEnabled())
        self.assertNotIn("quit", app_config.load_config(self.path).application_shortcuts)

    def test_reset_all_includes_peer_jumps_numbered_desktops_and_action_hotkeys(self):
        self.editor.reset_all.click()
        self.settle()
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["application_shortcuts"], {})
        peer = next(peer for peer in saved["peers"] if peer["id"] == self.peer_id)
        self.assertEqual(peer["jump_key"], "")
        desktops = saved["virtual_desktops"]
        self.assertEqual(desktops["numbered_shortcuts"].get("2", ""), "")
        self.assertFalse(desktops["numbered_checked"].get("2", False))
        expected_previous = "cmd+page_up" if sys.platform.startswith("linux") else "ctrl+cmd+left"
        self.assertEqual(desktops["shortcuts"]["previous"], expected_previous)
        self.assertFalse(desktops["setup_checked"]["previous"])
        self.assertEqual(len(desktops["actions"]), 1)
        self.assertEqual(desktops["actions"][0]["hotkey"], "alt+cmd+f8")
        self.assertFalse(desktops["actions"][0]["enabled"])
        self.assertEqual(self.window.sender._config.virtual_desktops, self.window._config.virtual_desktops)
        for key in ("peer:" + self.peer_id, "numbered:2", "action:work"):
            self.assertEqual(self.caps(key), ["Off"])

    def test_search_cancels_a_hidden_recorder_and_clear_restores_current_keys(self):
        recorder = self.editor.rows["home"]["recorder"]
        recorder.click()
        self.editor.search.setText("No matching shortcut")
        self.settle()
        self.assertFalse(recorder.armed)
        self.assertFalse(self.window.sender.jump_recording)
        self.assertFalse(self.editor.empty.isHidden())
        self.assertTrue(self.editor.rows["home"]["view"].isHidden())
        self.editor.search.clear()
        self.settle()
        self.assertTrue(self.editor.empty.isHidden())
        self.assertFalse(self.editor.rows["home"]["view"].isHidden())
        self.assertEqual(tuple(self.caps("home")), shortcuts.keycaps(
            next(row.value for row in shortcuts.entries(self.editor.snapshot(), "windows") if row.key == "home"),
            "windows"))

    def test_hiding_leaving_page_and_changing_feature_cancel_recording(self):
        for leave in (lambda: self.editor.hide(), lambda: self.window._select_page("design"),
                      lambda: self.window._select_feature_capability("media-keys")):
            self.window._select_feature_capability("desktop-shortcuts")
            self.editor.show()
            self.settle()
            recorder = self.editor.rows["home"]["recorder"]
            recorder.click()
            self.assertTrue(recorder.armed)
            leave()
            self.settle()
            self.assertFalse(recorder.armed)
            self.assertFalse(self.window.sender.jump_recording)

    def test_arming_another_row_cancels_the_previous_recorder(self):
        first = self.editor.rows["home"]["recorder"]
        second = self.editor.rows["application:quit"]["recorder"]
        first.click()
        second.click()
        self.assertFalse(first.armed)
        self.assertTrue(second.armed)
        self.assertTrue(self.window.sender.jump_recording)
        second.cancel()
        self.assertFalse(self.window.sender.jump_recording)

    def test_switch_press_style_applies_and_persists(self):
        self.editor.edit("switch", "f12")
        self.editor.style._buttons["hold"].click()
        self.assertEqual(app_config.load_config(self.path).trigger_style, "hold")
        self.assertEqual(self.window.sender._config.trigger_style, "hold")
        self.assertEqual(self.editor.rows["switch"]["recorder"].hint.text(), "Hold to switch")
        self.editor.style._buttons["double_tap"].click()
        self.assertEqual(app_config.load_config(self.path).trigger_style, "double_tap")

    def test_shared_home_disable_is_stamped_and_sent_after_saving(self):
        document = app_config.load_settings(self.path)
        document.update(same_on_both=True, same_groups=["shortcut"])
        app_config.write_settings(self.path, document)
        self.window._config = app_config.load_config(self.path)
        send = mock.Mock()
        self.window._send_same = send
        self.editor.edit("home", "")
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["home_chord"], "")
        self.assertGreater(saved["same_stamps"]["home_chord"][0], 0)
        self.assertEqual(saved["same_by"], saved["machine_id"])
        self.assertEqual(self.window._same_seen, self.window._same_fields())
        send.assert_called_once_with()


class CompactRowTests(unittest.TestCase):
    """Each shortcut is one 40 px line; Reset shows only once the keys differ from the default."""

    setUpClass = classmethod(ShortcutCustomiserTests.setUpClass.__func__)
    setUp = ShortcutCustomiserTests.setUp
    dispose = ShortcutCustomiserTests.dispose
    settle = ShortcutCustomiserTests.settle

    def test_rows_are_one_compact_line_and_reset_shows_only_when_changed(self):
        editor = self.window.app_shortcuts
        self.window.settings_filter.navigate("app", "keyboard-shortcuts")
        self.settle()
        self.assertTrue(editor.search.isHidden())
        self.assertTrue(editor.rows)
        for width in (1100, 640):
            self.window.resize(width, 900)
            self.settle()
            for key, row in editor.rows.items():
                entry = row["entry"]
                with self.subTest(width=width, key=key):
                    self.assertEqual(row["view"].height(), shortcut_customiser.ROW_HEIGHT)
                    self.assertEqual(row["recorder"].height(), shortcut_customiser.CHIP_HEIGHT)
                    self.assertEqual(row["reset"].isHidden(), entry.value == entry.default)
        key = "application:close"
        self.assertTrue(editor.rows[key]["reset"].isHidden())
        editor.edit(key, "ctrl+alt+f9")
        self.settle()
        row = editor.rows[key]
        self.assertFalse(row["reset"].isHidden())
        self.assertTrue(row["note"].isHidden())
        self.assertEqual(row["view"].height(), shortcut_customiser.ROW_HEIGHT)
        self.assertEqual(row["reset"].accessibleName(), "Reset Close window to Ctrl + W")
        self.assertEqual(row["recorder"].accessibleName(), "Record Close window: Ctrl + Alt + F9")
        row["reset"].click()
        self.settle()
        self.assertTrue(row["reset"].isHidden())
        self.assertNotIn("close", app_config.load_config(self.path).application_shortcuts)

    def test_menu_records_resets_and_turns_off_and_the_chip_shows_off(self):
        editor = self.window.app_shortcuts
        key = "application:close"
        row = editor.rows[key]
        self.assertEqual(row["more"].accessibleName(), "Options for Close window")
        self.assertEqual(row["recorder"].focusPolicy() & Qt.FocusPolicy.TabFocus, Qt.FocusPolicy.TabFocus)
        self.assertEqual(row["more"].focusPolicy() & Qt.FocusPolicy.TabFocus, Qt.FocusPolicy.TabFocus)
        actions = {action.text(): action for action in editor.menu_for(key).actions()}
        self.assertEqual(list(actions), ["Record new keys", "Reset", "Disable"])
        self.assertFalse(actions["Reset"].isEnabled())
        actions["Disable"].trigger()
        self.settle()
        self.assertEqual([label.text() for label in row["recorder"].caps.findChildren(QLabel)], ["Off"])
        self.assertEqual(row["recorder"].accessibleName(), "Record Close window: Off")
        self.assertFalse(row["reset"].isHidden())
        actions = {action.text(): action for action in editor.menu_for(key).actions()}
        self.assertTrue(actions["Reset"].isEnabled())
        self.assertFalse(actions["Disable"].isEnabled())
        actions["Record new keys"].trigger()
        self.assertTrue(row["recorder"].armed)
        self.assertFalse(row["escape"].isHidden())
        self.assertTrue(row["reset"].isHidden())
        QTest.keyClick(row["recorder"], Qt.Key.Key_Escape)
        self.settle()
        self.assertFalse(row["recorder"].armed)
        self.assertTrue(row["escape"].isHidden())
        self.assertFalse(row["reset"].isHidden())

    def test_space_on_the_focused_chip_starts_recording(self):
        recorder = self.window.app_shortcuts.rows["application:quit"]["recorder"]
        self.window.settings_filter.navigate("app", "keyboard-shortcuts")
        self.settle()
        recorder.setFocus()
        QTest.keyClick(recorder, Qt.Key.Key_Space)
        self.settle()
        self.assertTrue(recorder.armed)
        self.assertEqual(recorder.key.text(), "Press keys…")
        recorder.cancel()


if __name__ == "__main__":
    unittest.main()
