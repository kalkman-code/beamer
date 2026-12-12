"""Native customiser interactions with an offscreen window and synthetic settings only."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
import kvm_bridge_app
import settings_store
from core import protocol, shortcut_customiser as shortcuts
from mac_app.tests.test_window_geometry import offscreen_control_window


class Event:
    def __init__(self, code, flags=0, kind=AppKit.NSEventTypeKeyDown, repeat=False):
        self.code, self.flags, self.kind, self.repeat = code, flags, kind, repeat

    def keyCode(self):
        return self.code

    def modifierFlags(self):
        return self.flags

    def type(self):
        return self.kind

    def isARepeat(self):
        return self.repeat


def text(view):
    if isinstance(view, AppKit.NSTextField):
        return str(view.stringValue())
    return " ".join(text(child) for child in view.subviews()).strip()


class ShortcutCustomiserTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        AppKit.NSApplication.sharedApplication()
        self.previous_menu = AppKit.NSApp.mainMenu()
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.shortcut_customiser.cancel)
        self.path = Path(self.directory.name) / "settings.json"
        self.store = settings_store.SettingsStore(self.path)
        cfg = self.store.save(settings_store.config_to_raw(self.control.controller.cfg))
        document = copy.deepcopy(self.store.current())
        document["peers"][0].update(id=protocol.id_text(bytes(range(16))), name="Office computer")
        self.store.save_settings(document)
        cfg = self.store.load()
        self.control.settings_store = self.store
        self.control.controller.apply_settings(cfg)
        self.control._load_shared(settings_store.config_to_raw(cfg))
        self.control._save_pending = False
        self.control.shortcut_customiser.refresh()
        from shortcut_customiser import Editor
        # Exercise the complete persistence engine in isolation; production mounts scoped homes.
        self.editor = Editor(self.control, scope='all')
        self.control.shortcut_customiser = self.editor
        self.control._select_page("crossing")
        self.control.crossing_page.show_extras(True)
        self.apply_spy = mock.Mock(wraps=self.control.controller.apply_settings)
        self.control.controller.apply_settings = self.apply_spy

    def tearDown(self):
        self.editor.cancel()
        self.assertFalse(self.control.window.isVisible())
        AppKit.NSApp.setMainMenu_(self.previous_menu)

    def disk(self):
        return json.loads(self.path.read_text())

    def reload(self):
        return settings_store.SettingsStore(self.path).load()

    def test_inventory_groups_native_keycaps_and_inspection_do_not_save(self):
        before = self.path.read_bytes()
        expected = shortcuts.entries(self.editor.snapshot(), "mac")
        self.assertEqual(list(self.editor.rows), [entry.key for entry in expected])
        self.assertEqual(list(self.editor.groups), list(dict.fromkeys(entry.group for entry in expected)))
        self.assertIn("peer:" + protocol.id_text(bytes(range(16))), self.editor.rows)
        self.assertNotIn("application:page:mobile", self.editor.rows)
        home = self.editor.rows["home"]["recorder"]
        self.assertEqual([text(cap) for cap in home.caps.arrangedSubviews()], ["⌃", "⌥", "⇧", "H"])
        self.assertEqual([text(cap) for cap in self.editor.rows["switch"]["recorder"].caps.arrangedSubviews()],
                         ["Right ⌥"])
        self.editor.refresh()
        self.assertEqual(self.path.read_bytes(), before)
        self.apply_spy.assert_not_called()

    def test_modifier_tap_records_saves_and_applies_without_changing_press_style(self):
        recorder = self.editor.rows["switch"]["recorder"]
        recorder._clicked()
        self.assertTrue(self.control.controller.jump_recording)
        recorder._recorded(Event(0x3E, AppKit.NSEventModifierFlagControl, AppKit.NSEventTypeFlagsChanged))
        self.assertIsNone(recorder.monitor)
        self.assertFalse(self.control.controller.jump_recording)
        self.assertEqual(self.reload().trigger_key, "ctrl_r")
        self.assertEqual(self.control.controller.cfg.trigger_key, "ctrl_r")
        self.assertEqual(self.reload().trigger_style, "double_tap")
        self.apply_spy.assert_called_once()

    def test_chord_records_saves_and_applies_immediately(self):
        recorder = self.editor.rows["home"]["recorder"]
        recorder._clicked()
        recorder._recorded(Event(0x28, AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagOption))
        self.assertEqual(self.disk()["crossing"]["home_chord"], "ctrl+alt+k")
        self.assertEqual(self.reload().crossing["home_chord"], "ctrl+alt+k")
        self.assertEqual(self.control.controller.cfg.crossing["home_chord"], "ctrl+alt+k")
        self.apply_spy.assert_called_once()

    def test_pause_chord_records_reloads_and_survives_other_crossing_edits(self):
        self.assertEqual(self.reload().crossing["pause_chord"], "")
        recorder = self.editor.rows["pause"]["recorder"]
        recorder._clicked()
        recorder._recorded(Event(0x23, AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagOption))
        self.assertEqual(self.reload().crossing["pause_chord"], "ctrl+alt+p")
        self.assertEqual(self.control.controller.cfg.crossing["pause_chord"], "ctrl+alt+p")
        self.control._apply_settings()
        self.assertEqual(self.reload().crossing["pause_chord"], "ctrl+alt+p")
        self.editor.edit("pause", "")
        self.assertEqual(self.reload().crossing["pause_chord"], "")

    def test_escape_and_repeat_preserve_saved_keys(self):
        before = self.path.read_bytes()
        for key, event in (("home", Event(0x35)), ("switch", Event(0x35)),
                           ("home", Event(0x28, AppKit.NSEventModifierFlagControl, repeat=True))):
            with self.subTest(key=key, repeat=event.repeat):
                recorder = self.editor.rows[key]["recorder"]
                recorder._clicked()
                recorder._recorded(event)
                if event.repeat:
                    self.assertIsNotNone(recorder.monitor)
                    recorder.cancel()
                self.assertIsNone(recorder.monitor)
                self.assertEqual(self.path.read_bytes(), before)
        self.apply_spy.assert_not_called()

    def test_recording_has_one_owner_and_filtering_cancels_hidden_recorder(self):
        home = self.editor.rows["home"]["recorder"]
        switch = self.editor.rows["switch"]["recorder"]
        home._clicked()
        switch._clicked()
        self.assertIsNone(home.monitor)
        self.assertIsNotNone(switch.monitor)
        self.assertTrue(self.control.controller.jump_recording)
        self.editor.search.setStringValue_("Always return home")
        self.editor.filter()
        self.assertIsNone(switch.monitor)
        self.assertFalse(self.control.controller.jump_recording)
        self.assertFalse(self.editor.rows["home"]["view"].isHidden())
        self.assertTrue(self.editor.rows["switch"]["view"].isHidden())

    def test_leaving_the_page_cancels_recording(self):
        self.control.crossing_page.show_extras(True)
        recorder = self.editor.rows["home"]["recorder"]
        recorder._clicked()
        self.assertIsNotNone(recorder.monitor)
        self.control._select_page("app")
        self.assertIsNone(recorder.monitor)
        self.assertFalse(self.control.controller.jump_recording)

    def test_conflict_preserves_saved_binding_and_displays_local_warning(self):
        before = self.path.read_bytes()
        self.editor.edit("home", "cmd+q")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.control.controller.cfg.crossing["home_chord"], "ctrl+alt+shift+h")
        note = self.editor.rows["home"]["note"]
        self.assertFalse(note.view.isHidden())
        self.assertIn("Quit", text(note.view))
        self.assertEqual(self.editor.rows["home"]["recorder"].value, "ctrl+alt+shift+h")
        self.apply_spy.assert_not_called()

    def test_row_reset_disable_and_reset_all_roundtrip_to_disk_and_runtime(self):
        self.editor.edit("home", "ctrl+alt+k")
        self.editor.rows["home"]["reset"].target.fire_(None)
        self.assertEqual(self.reload().crossing["home_chord"], "ctrl+alt+shift+h")
        self.editor.menu_for("home").itemWithTitle_("Disable").target().fire_(None)
        self.assertEqual(self.reload().crossing["home_chord"], "")
        self.assertEqual(self.control.controller.cfg.crossing["home_chord"], "")
        self.editor.menu_for("switch").itemWithTitle_("Disable").target().fire_(None)
        self.assertNotIn("shortcut", self.reload().crossing["methods"])
        self.editor.edit("application:quit", "ctrl+alt+k")
        self.assertEqual(self.reload().application_shortcuts["quit"], "ctrl+alt+k")
        self.editor.reset_all.target.fire_(None)
        loaded = self.reload()
        self.assertEqual(loaded.trigger_key, "alt_r")
        self.assertIn("shortcut", loaded.crossing["methods"])
        self.assertEqual(loaded.crossing["home_chord"], "ctrl+alt+shift+h")
        self.assertEqual(loaded.application_shortcuts, {})
        self.assertEqual(self.control.controller.cfg, loaded)


    def test_disabled_home_survives_the_next_general_settings_save(self):
        self.editor.edit("home", "")
        self.assertEqual(self.reload().crossing["home_chord"], "")
        self.control.__class__._apply_settings(self.control)
        self.assertEqual(self.reload().crossing["home_chord"], "")
        self.assertEqual(self.control.controller.cfg.crossing["home_chord"], "")

    def test_close_and_deactivation_cancel_recording(self):
        for callback in ("windowWillClose_", "windowDidResignKey_"):
            with self.subTest(callback=callback):
                recorder = self.editor.rows["home"]["recorder"]
                recorder._clicked()
                getattr(self.control, callback)(None)
                self.assertIsNone(recorder.monitor)
                self.assertFalse(self.control.controller.jump_recording)

    def test_switch_press_style_applies_and_persists(self):
        self.editor.style._choose("hold")
        self.assertEqual(self.reload().trigger_style, "hold")
        self.assertEqual(self.control.controller.cfg.trigger_style, "hold")
        self.assertEqual(self.editor.rows["switch"]["recorder"].hint.text, "Hold to switch")
        self.editor.style._choose("double_tap")
        self.assertEqual(self.reload().trigger_style, "double_tap")

    def test_external_shortcut_update_appears_after_recording_is_cancelled(self):
        recorder = self.editor.rows["home"]["recorder"]
        recorder._clicked()
        document = self.store.current()
        document["crossing"]["home_chord"] = "ctrl+alt+k"
        self.store.save_settings(document)
        self.control.controller.apply_settings(self.store.load())
        self.editor.refresh()
        self.assertIsNotNone(recorder.monitor)
        recorder.cancel()
        self.editor.refresh()
        self.assertEqual(recorder.value, "ctrl+alt+k")

    def test_destination_link_starts_with_current_shortcut_tooltip(self):
        from shortcut_customiser import Editor
        crossing = Editor(self.control, scope="crossing")
        self.addCleanup(crossing.cancel)
        link = crossing.rows["home"]["link"].view
        home = next(entry for entry in shortcuts.entries(crossing.snapshot(), "mac") if entry.key == "home")
        expected = " + ".join(shortcuts.keycaps(home.value, "mac"))
        self.assertEqual(link.toolTip(), expected)


    def test_rows_are_one_compact_line_and_reset_shows_only_when_changed(self):
        from shortcut_customiser import ROW_HEIGHT
        self.control._select_page("app")
        editor = self.control.app_shortcut_customiser
        content = self.control.window.contentView()

        def heights():
            content.layoutSubtreeIfNeeded()
            # A row is its 40 pt line plus the hairline above it; the group's first row has none.
            return {key: row["view"].frame().size.height for key, row in editor.rows.items()}

        self.assertIsNone(editor.search_field.superview())
        self.assertTrue(editor.rows)
        for width in (1100, 640):
            self.control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            self.control.windowDidResize_(None)
            for key, height in heights().items():
                entry = editor.rows[key]["entry"]
                with self.subTest(width=width, key=key):
                    self.assertIn(height, (ROW_HEIGHT, ROW_HEIGHT + 1))
                    self.assertEqual(editor.rows[key]["reset"].view.isHidden(), entry.value == entry.default)
        row = editor.rows["application:close"]
        self.assertTrue(row["reset"].view.isHidden())
        editor.edit("application:close", "ctrl+alt+k")
        self.assertFalse(row["reset"].view.isHidden())
        self.assertTrue(row["note"].view.isHidden())
        self.assertIn(heights()["application:close"], (ROW_HEIGHT, ROW_HEIGHT + 1))
        self.assertEqual(str(row["recorder"].view.accessibilityLabel()), "Record Close window: ⌃ + ⌥ + K")
        self.assertEqual(str(row["reset"].view.accessibilityLabel()), "Reset Close window to ⌘ + W")
        self.assertEqual(str(row["more"].view.accessibilityLabel()), "Options for Close window")
        row["reset"].target.fire_(None)
        self.assertTrue(row["reset"].view.isHidden())
        self.assertEqual(self.reload().application_shortcuts, {})

    def test_menu_records_resets_and_turns_off(self):
        row = self.editor.rows["application:close"]
        menu = self.editor.menu_for("application:close")
        self.assertEqual([str(item.title()) for item in menu.itemArray()], ["Record new keys", "Reset", "Disable"])
        self.assertFalse(menu.itemWithTitle_("Reset").isEnabled())
        menu.itemWithTitle_("Disable").target().fire_(None)
        self.assertEqual(self.reload().application_shortcuts["close"], "")
        self.assertEqual(text(row["recorder"].caps), "Off")
        self.assertFalse(row["reset"].view.isHidden())
        menu = self.editor.menu_for("application:close")
        self.assertTrue(menu.itemWithTitle_("Reset").isEnabled())
        self.assertFalse(menu.itemWithTitle_("Disable").isEnabled())
        menu.itemWithTitle_("Record new keys").target().fire_(None)
        self.assertIsNotNone(row["recorder"].monitor)
        self.assertFalse(row["escape"].view.isHidden())
        self.assertTrue(row["reset"].view.isHidden())
        row["recorder"].cancel()
        self.assertTrue(row["escape"].view.isHidden())
        self.assertFalse(row["reset"].view.isHidden())

    def test_shared_home_disable_is_stamped_and_sent_after_saving(self):
        document = self.store.current()
        document.update(same_on_both=True, same_groups=["shortcut"])
        self.store.save_settings(document)
        self.control.controller.apply_settings(self.store.load())
        send = mock.Mock()
        self.control._send_same = send
        self.editor.edit("home", "")
        saved = self.disk()
        self.assertEqual(saved["crossing"]["home_chord"], "")
        self.assertGreater(saved["same_stamps"]["home_chord"][0], 0)
        self.assertEqual(saved["same_by"], saved["machine_id"])
        send.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
