import copy
import json
import unittest
from unittest.mock import patch

from core import protocol, settings_sync, shortcut_customiser as shortcuts


def state():
    return {
        "trigger_key": "alt_r", "trigger_style": "double_tap", "switch_enabled": True,
        "home_chord": "ctrl+alt+shift+h",
        "peers": [{"id": "desk", "name": "Office", "port": 5000, "jump_key": "ctrl+shift+d"},
                  {"id": "phone", "name": "Phone", "port": 0, "jump_key": "ctrl+p"}],
        "virtual_desktops": {
            "shortcuts": {"previous": "ctrl+left", "next": "ctrl+right", "normal": ""},
            "numbered_shortcuts": {"2": "ctrl+2"},
            "actions": [{"id": "work", "action": "next", "shape": "hotkey",
                         "hotkey": "ctrl+shift+n", "enabled": True, "display": "display"}],
        },
        "application_shortcuts": {}, "untouched": {"x": [1]},
    }


class ShortcutCustomiserTests(unittest.TestCase):
    def test_display_titles_are_translated_once_and_custom_names_are_data(self):
        document = state()
        document["virtual_desktops"]["actions"][0]["name"] = "My custom action"
        with patch.object(shortcuts, "tr", side_effect=lambda text: "[" + text + "]"):
            rows = {row.key: row for row in shortcuts.entries(document)}
        self.assertEqual(rows["peer:desk"].title, "[Jump to Office]")
        self.assertEqual(rows["numbered:2"].title, "[Go to desktop 2]")
        self.assertEqual(rows["action:work"].title, "My custom action")
        self.assertTrue(all("[[" not in row.title for row in rows.values()))

    def test_pause_is_optional_conflict_checked_reset_and_persisted(self):
        for platform in ("mac", "windows"):
            with self.subTest(platform=platform):
                original = state()
                row = next(row for row in shortcuts.entries(original, platform) if row.key == "pause")
                self.assertEqual((row.value, row.default, row.enabled), ("", "", False))
                home = next(row for row in shortcuts.entries(original, platform) if row.key == "home")
                self.assertIn("Already used", shortcuts.conflict(original, "pause", home.value, platform))
                updated = shortcuts.change(original, "pause", "ctrl+alt+p", platform)
                saved = shortcuts.apply_document({}, updated, platform, now=1000)
                self.assertEqual(shortcuts.snapshot(saved, platform)["pause_chord"], updated["pause_chord"])
                self.assertEqual(saved["same_stamps"]["pause_chord"][0], 1000)
                self.assertEqual(shortcuts.reset(updated, "pause", platform)["pause_chord"], "")

    def test_qt_linux_desktop_reset_keeps_the_native_os_shortcut_defaults(self):
        original = state()
        original["desktop_platform"] = "linux"
        rows = {row.key: row for row in shortcuts.entries(original, "windows")}
        self.assertEqual(rows["desktop:previous"].default, "cmd+page_up")
        self.assertEqual(rows["desktop:next"].default, "cmd+page_down")
        restored = shortcuts.reset(original, "desktop:previous", "windows")
        self.assertEqual(restored["virtual_desktops"]["shortcuts"]["previous"], "cmd+page_up")
        restored_all = shortcuts.reset(original, platform="windows")
        self.assertEqual(restored_all["virtual_desktops"]["shortcuts"]["next"], "cmd+page_down")

    def test_windows_capability_back_is_listed_conflict_checked_and_reset(self):
        original = state()
        rows = {row.key: row for row in shortcuts.entries(original, "windows")}
        self.assertEqual(rows["application:back"].value, "alt+left")
        self.assertIn("Back to previous setting", shortcuts.conflict(original, "application:quit", "alt+left", "windows"))
        disabled = shortcuts.change(original, "application:back", "", "windows")
        self.assertFalse(next(row.enabled for row in shortcuts.entries(disabled, "windows")
                              if row.key == "application:back"))
        reset = shortcuts.reset(disabled, "application:back", "windows")
        self.assertEqual(next(row.value for row in shortcuts.entries(reset, "windows")
                              if row.key == "application:back"), "alt+left")
        self.assertNotIn("back", shortcuts.application_defaults("mac"))

    def test_inventory_has_every_desktop_binding_and_no_phone(self):
        rows = shortcuts.entries(state())
        self.assertEqual([row.key for row in rows[:4]], ["switch", "home", "pause", "peer:desk"])
        self.assertNotIn("peer:phone", [row.key for row in rows])
        self.assertEqual(len([row for row in rows if row.key.startswith("numbered:")]), 16)
        self.assertEqual(next(row.value for row in rows if row.key == "numbered:2"), "ctrl+2")
        self.assertEqual(shortcuts.application_defaults()["page:crossing"], "cmd+1")
        self.assertEqual(shortcuts.application_defaults()["page:features"], "cmd+2")
        self.assertEqual(shortcuts.application_defaults()["page:transfers"], "cmd+4")
        self.assertEqual(shortcuts.application_defaults()["page:audio"], "cmd+5")
        self.assertEqual(shortcuts.application_defaults()["page:readiness"], "cmd+6")
        self.assertEqual(shortcuts.application_defaults()["page:app"], "cmd+7")
        self.assertNotIn("page:mobile", shortcuts.application_defaults())

    def test_windows_activation_converts_physical_modifiers_but_os_chords_do_not(self):
        original = state()
        original["trigger_key"] = "cmd_r"
        rows = {row.key: row for row in shortcuts.entries(original, "windows")}
        self.assertEqual(rows["switch"].value, "ctrl_r")
        self.assertEqual(rows["home"].value, "alt+shift+cmd+h")
        self.assertEqual(rows["peer:desk"].value, "shift+cmd+d")
        self.assertEqual(rows["desktop:previous"].value, "ctrl+left")
        self.assertEqual(rows["action:work"].value, "shift+cmd+n")
        updated = shortcuts.change(original, "peer:desk", "ctrl+alt+k", "windows")
        self.assertEqual(updated["peers"][0]["jump_key"], "alt+cmd+k")
        updated = shortcuts.change(original, "desktop:previous", "ctrl+alt+k", "windows")
        self.assertEqual(updated["virtual_desktops"]["shortcuts"]["previous"], "ctrl+alt+k")

    def test_recording_normalises_modifiers_and_does_not_mutate_input(self):
        original = state()
        before = copy.deepcopy(original)
        updated = shortcuts.change(original, "home", "shift+ctrl+k")
        self.assertEqual(updated["home_chord"], "ctrl+shift+k")
        self.assertEqual(original, before)
        self.assertEqual(updated["untouched"], original["untouched"])
        updated["untouched"]["x"].append(2)
        self.assertEqual(original["untouched"]["x"], [1])
        for invalid in ("k", "shift+k", "ctrl+ctrl+k", "ctrl+no_such_key"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                shortcuts.change(original, "home", invalid)

    def test_modifier_tap_recording_and_disable_preserve_style_and_key(self):
        updated = shortcuts.change(state(), "switch", "ctrl_r")
        self.assertEqual(updated["trigger_style"], "double_tap")
        self.assertEqual(updated["trigger_key"], "ctrl_r")
        disabled = shortcuts.change(updated, "switch", "")
        self.assertFalse(disabled["switch_enabled"])
        self.assertEqual(disabled["trigger_key"], "ctrl_r")
        self.assertEqual(next(row.value for row in shortcuts.entries(disabled) if row.key == "switch"), "")
        with self.assertRaises(ValueError):
            shortcuts.change(updated, "switch", "a")

    def test_disable_clears_chords_but_preserves_action_for_reenable(self):
        for key in ("home", "peer:desk", "desktop:previous", "numbered:2", "application:quit"):
            with self.subTest(key=key):
                updated = shortcuts.change(state(), key, "")
                self.assertFalse(next(row.enabled for row in shortcuts.entries(updated) if row.key == key))
        updated = shortcuts.change(state(), "action:work", "")
        action = updated["virtual_desktops"]["actions"][0]
        self.assertFalse(action["enabled"])
        self.assertEqual(action["hotkey"], "ctrl+shift+n")
        self.assertFalse(next(row.enabled for row in shortcuts.entries(updated) if row.key == "action:work"))
        restored = shortcuts.change(updated, "action:work", "ctrl+shift+j")
        self.assertTrue(restored["virtual_desktops"]["actions"][0]["enabled"])

    def test_duplicate_checks_include_every_group_and_physical_windows_keys(self):
        self.assertIn("Office", shortcuts.conflict(state(), "home", "ctrl+shift+d"))
        self.assertIn("Quit", shortcuts.conflict(state(), "home", "cmd+q"))
        self.assertTrue(shortcuts.conflict(state(), "peer:desk", "ctrl+shift+n"))
        self.assertTrue(shortcuts.conflict(state(), "home", "shift+cmd+d", "windows"))
        self.assertEqual(shortcuts.conflict(state(), "peer:desk", "ctrl+shift+d"), "")
        self.assertEqual(shortcuts.conflict(state(), "home", "ctrl+alt+shift+h"), "")

    def test_system_conflicts_warn_but_os_output_fields_can_use_system_bindings(self):
        self.assertTrue(shortcuts.conflict(state(), "home", "cmd+space"))
        self.assertTrue(shortcuts.conflict(state(), "home", "ctrl+alt+delete", "windows"))
        self.assertEqual(shortcuts.conflict(state(), "desktop:normal", "cmd+space"), "")
        self.assertEqual(shortcuts.conflict(state(), "application:quit", "cmd+q"), "")

    def test_reset_row_and_all_restore_defaults_without_removing_actions(self):
        original = shortcuts.change(state(), "application:quit", "ctrl+shift+x")
        original = shortcuts.change(original, "home", "ctrl+shift+j")
        row_reset = shortcuts.reset(original, "home")
        self.assertEqual(row_reset["home_chord"], "ctrl+alt+shift+h")
        self.assertEqual(row_reset["application_shortcuts"], original["application_shortcuts"])
        all_reset = shortcuts.reset(original)
        self.assertEqual(all_reset["application_shortcuts"], {})
        self.assertEqual(all_reset["peers"][0]["jump_key"], "")
        self.assertFalse(all_reset["virtual_desktops"]["actions"][0]["enabled"])
        self.assertEqual(all_reset["virtual_desktops"]["actions"][0]["hotkey"], "ctrl+shift+n")
        self.assertEqual(all_reset["virtual_desktops"]["numbered_shortcuts"].get("2", ""), "")
        self.assertEqual(all_reset["untouched"], original["untouched"])

    def test_saving_roundtrip_preserves_every_recorded_binding_and_disabled_state(self):
        updated = shortcuts.change(state(), "home", "")
        updated = shortcuts.change(updated, "numbered:16", "ctrl+alt+9")
        updated = shortcuts.change(updated, "application:zoom_in", "ctrl+alt+plus")
        updated = shortcuts.change(updated, "switch", "f9")
        restored = json.loads(json.dumps(updated))
        self.assertEqual(shortcuts.entries(restored), shortcuts.entries(updated))

    def test_keycaps_are_native_and_keep_sided_modifier_taps(self):
        self.assertEqual(shortcuts.keycaps("ctrl+alt+shift+cmd+h"), ("⌃", "⌥", "⇧", "⌘", "H"))
        self.assertEqual(shortcuts.keycaps("ctrl+alt+cmd+h", "windows"), ("Ctrl", "Alt", "Win", "H"))
        self.assertEqual(shortcuts.keycaps("alt_r"), ("Right ⌥",))
        self.assertEqual(shortcuts.keycaps("ctrl_r", "windows"), ("Right Ctrl",))
        self.assertEqual(shortcuts.keycaps(""), ())

    def test_unknown_keys_are_rejected(self):
        for key in ("peer:missing", "application:mobile", "numbered:17", "bad"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                shortcuts.change(state(), key, "ctrl+k")

    def test_app_commands_reject_keys_native_menus_cannot_bind(self):
        for key in ("media_play_pause", "caps_lock", "browser_back", "pause"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                shortcuts.change(state(), "application:quit", "ctrl+" + key)

    def test_application_document_validator_rejects_unknown_or_inert_commands(self):
        for valid in ({}, {"quit": ""}, {"quit": "ctrl+alt+k"}):
            self.assertTrue(shortcuts.valid_application_shortcuts(valid, "mac"))
        for invalid in ([], None, {"quit": 1}, {"quit": "alt+ctrl+k"}, {"quit": "ctrl+media_play_pause"},
                        {"page:mobile": "cmd+3"}, {"quit": "k"}):
            self.assertFalse(shortcuts.valid_application_shortcuts(invalid, "mac"))
        self.assertFalse(shortcuts.valid_application_shortcuts({"hide": "ctrl+h"}, "windows"))

    def test_default_windows_zoom_aliases_reserve_the_same_command(self):
        for alias in ("ctrl+=", "ctrl+shift+=", "ctrl+shift+plus"):
            self.assertIn("Zoom in", shortcuts.conflict(state(), "application:quit", alias, "windows"))
        disabled = shortcuts.change(state(), "application:zoom_in", "", "windows")
        self.assertEqual(shortcuts.conflict(disabled, "application:quit", "ctrl+=", "windows"), "")
        custom = shortcuts.change(state(), "application:zoom_in", "ctrl+alt+k", "windows")
        self.assertEqual(shortcuts.conflict(custom, "application:quit", "ctrl+=", "windows"), "")

    def test_peer_and_action_activation_chords_cannot_include_active_switch_key(self):
        for key in ("peer:desk", "action:work"):
            for style in ("double_tap", "hold"):
                with self.subTest(key=key, style=style):
                    current = state()
                    current["trigger_style"] = style
                    self.assertTrue(shortcuts.conflict(current, key, "alt+shift+k"))
                    current["switch_enabled"] = False
                    self.assertEqual(shortcuts.conflict(current, key, "alt+shift+k"), "")

    def test_switch_key_edit_checks_existing_peer_and_action_chords_both_platforms(self):
        for platform, physical_trigger in (("mac", "ctrl_r"), ("windows", "cmd_r")):
            with self.subTest(platform=platform):
                current = state()
                current["switch_enabled"] = False
                self.assertIn("Office", shortcuts.conflict(current, "switch", physical_trigger, platform))
                current["peers"][0]["jump_key"] = ""
                self.assertIn("Next desktop", shortcuts.conflict(current, "switch", physical_trigger, platform))

    def test_physical_windows_control_trigger_matches_semantic_command_storage(self):
        current = state()
        current["trigger_key"] = "cmd_r"
        self.assertTrue(shortcuts.conflict(current, "peer:desk", "ctrl+alt+k", "windows"))
        self.assertEqual(shortcuts.conflict(current, "peer:desk", "alt+cmd+k", "windows"), "")

    def test_hold_switch_conflicts_with_window_chords_but_taps_allow_them(self):
        current = state()
        self.assertEqual(shortcuts.conflict(current, "application:quit", "alt+k"), "")
        current["trigger_style"] = "hold"
        self.assertTrue(shortcuts.conflict(current, "application:quit", "alt+k"))
        current["application_shortcuts"] = {"quit": "alt+k"}
        current["trigger_key"] = "f9"
        self.assertIn("Quit", shortcuts.conflict(current, "switch", "alt_r"))

    def test_emergency_return_and_injected_os_chords_remain_usable_with_switch_modifier(self):
        for style in ("double_tap", "hold"):
            with self.subTest(style=style):
                current = state()
                current["trigger_style"] = style
                self.assertEqual(shortcuts.conflict(current, "home", "ctrl+alt+shift+h"), "")
                self.assertEqual(shortcuts.conflict(current, "desktop:normal", "alt+k"), "")
                current["peers"][0]["jump_key"] = ""
                current["virtual_desktops"]["actions"] = []
                current["application_shortcuts"] = {"hide_others": ""}
                self.assertEqual(shortcuts.conflict(current, "switch", "alt_r"), "")

    def test_default_windows_right_control_hold_keeps_standard_window_commands_available(self):
        current = state()
        current["trigger_key"] = "cmd_r"
        current["trigger_style"] = "hold"
        self.assertEqual(shortcuts.conflict(current, "switch", "ctrl_r", "windows"), "")
        self.assertEqual(shortcuts.conflict(current, "application:quit", "ctrl+q", "windows"), "")
        self.assertEqual(shortcuts.conflict(current, "application:close", "ctrl+w", "windows"), "")

    def test_window_commands_still_conflict_with_held_function_or_unsided_modifier(self):
        current = state()
        current["trigger_style"] = "hold"
        current["trigger_key"] = "f9"
        self.assertTrue(shortcuts.conflict(current, "application:quit", "ctrl+f9"))
        current["application_shortcuts"] = {"quit": "ctrl+f9"}
        self.assertIn("Quit", shortcuts.conflict(current, "switch", "f9"))
        current["trigger_key"] = "cmd"
        self.assertTrue(shortcuts.conflict(current, "application:quit", "cmd+q"))

    def test_native_snapshot_and_save_document_roundtrip_for_both_platforms(self):
        for platform in ("mac", "windows"):
            with self.subTest(platform=platform):
                document = {
                    "trigger_key": "alt_r", "trigger_style": "hold", "shortcut": False,
                    "crossing": {"home_chord": "ctrl+alt+h", "side": "left"},
                    "home_chord": "ctrl+shift+h", "application_shortcuts": {"quit": ""},
                    "virtual_desktops": state()["virtual_desktops"],
                    "peers": [{"id": "desk", "port": 5000, "name": "Desk", "jump_key": "ctrl+d",
                               "token": "synthetic-token", "learned": {"display": 3}}],
                    "machine_id": "own", "other": {"preserve": True},
                }
                before = copy.deepcopy(document)
                snapshot = shortcuts.snapshot(document, platform)
                self.assertFalse(snapshot["switch_enabled"])
                self.assertEqual(snapshot["home_chord"], "ctrl+alt+h" if platform == "mac" else "ctrl+shift+h")
                self.assertNotIn("token", snapshot["peers"][0])
                edited = shortcuts.change(snapshot, "home", "ctrl+alt+k", platform)
                saved = shortcuts.apply_document(document, edited, platform)
                home = saved["crossing"]["home_chord"] if platform == "mac" else saved["home_chord"]
                self.assertEqual(home, "ctrl+alt+k" if platform == "mac" else "alt+cmd+k")
                self.assertEqual(saved["peers"], document["peers"])
                self.assertEqual(saved["other"], document["other"])
                self.assertEqual(saved["crossing"]["side"], "left")
                self.assertEqual(document, before)
                self.assertEqual(shortcuts.snapshot(json.loads(json.dumps(saved)), platform), edited)

    def test_applying_stale_peer_shortcuts_preserves_fresh_peer_data_and_new_peers(self):
        old = {"peers": [{"id": "desk", "port": 5000, "name": "Old name", "jump_key": "ctrl+d"}]}
        edited = shortcuts.change(shortcuts.snapshot(old), "peer:desk", "ctrl+shift+d")
        fresh = {"peers": [{"id": "desk", "port": 5001, "name": "New name", "jump_key": "ctrl+d",
                            "token": "fresh-synthetic-token", "learned": [1, 2]},
                           {"id": "new", "port": 5002, "jump_key": "ctrl+n"}], "other": [3]}
        saved = shortcuts.apply_document(fresh, edited)
        self.assertEqual(saved["peers"][0], {**fresh["peers"][0], "jump_key": "ctrl+shift+d"})
        self.assertEqual(saved["peers"][1], fresh["peers"][1])
        self.assertEqual(saved["other"], fresh["other"])

    def test_native_edits_stamp_only_changed_shared_shortcut_values(self):
        own, other = protocol.id_text(bytes(range(16))), protocol.id_text(bytes(range(16, 32)))
        for platform in ("mac", "windows"):
            with self.subTest(platform=platform):
                document = {"machine_id": own, "trigger_key": "alt_r", "trigger_style": "double_tap",
                            "shortcut": True, "crossing": {"home_chord": "ctrl+alt+shift+h"},
                            "home_chord": "ctrl+alt+shift+h", "same_on_both": True,
                            "same_groups": ["shortcut"], "same_set_at": 400, "same_by": other,
                            "design_set_at": 450, "design_by": other,
                            "same_stamps": {"glow_colour": [420, other], "trigger_key": [390, other]}}
                before = copy.deepcopy(document)
                edited = shortcuts.change(shortcuts.snapshot(document, platform), "home", "", platform)
                saved = shortcuts.apply_document(document, edited, platform, now=1000)
                self.assertEqual(saved["same_stamps"]["home_chord"], [1000, own])
                self.assertEqual(saved["same_stamps"]["trigger_key"], [390, other])
                self.assertEqual(saved["same_stamps"]["glow_colour"], [420, other])
                self.assertEqual(saved["same_stamps"]["double_tap_ms"], [400, other])
                self.assertEqual((saved["same_set_at"], saved["same_by"]), (1000, own))
                self.assertEqual((saved["design_set_at"], saved["design_by"]), (450, other))
                self.assertEqual(document, before)
                stale = settings_sync.message_data(
                    True, 900, {"home_chord": "ctrl+alt+shift+h"}, by=other, groups=["shortcut"],
                    stamps={"home_chord": (900, other)})
                merged = settings_sync.merge(
                    stale, settings_sync.held_stamps(saved["same_stamps"], saved["same_set_at"], saved["same_by"]),
                    saved["same_set_at"], {"alt_r"}, by_here=own, on_here=True, now=1000,
                    current_groups=saved["same_groups"])
                self.assertNotIn("home_chord", merged["values"])

    def test_local_shortcut_edits_keep_value_stamps_even_when_same_or_shortcut_group_is_off(self):
        own, other = protocol.id_text(bytes(range(16))), protocol.id_text(bytes(range(16, 32)))
        for on, groups in ((False, ["shortcut"]), (True, ["design"])):
            with self.subTest(on=on, groups=groups):
                document = {"machine_id": own, "same_on_both": on, "same_groups": groups,
                            "same_set_at": 400, "same_by": other, "design_set_at": 450}
                edited = shortcuts.change(shortcuts.snapshot(document), "switch", "f9")
                edited["trigger_style"] = "hold"
                edited["switch_enabled"] = False
                saved = shortcuts.apply_document(document, edited, now=300)
                for key in ("trigger_key", "trigger_style", "shortcut"):
                    self.assertEqual(saved["same_stamps"][key], [451, own])
                self.assertEqual(saved["same_stamps"]["home_chord"], [400, other])
                self.assertEqual((saved["same_set_at"], saved["same_by"]), (400, other))

    def test_unchanged_or_local_only_customiser_edits_do_not_touch_sync_metadata(self):
        own = protocol.id_text(bytes(range(16)))
        document = {"machine_id": own, "same_on_both": True, "same_groups": ["shortcut"],
                    "same_set_at": 400, "same_by": own,
                    "same_stamps": {"trigger_key": [390, own]},
                    "peers": [{"id": "desk", "port": 5000, "jump_key": "ctrl+d"}]}
        initial = shortcuts.snapshot(document)
        edited_states = [initial, shortcuts.change(initial, "application:quit", "ctrl+alt+k"),
                         shortcuts.change(initial, "peer:desk", "ctrl+shift+d"),
                         shortcuts.change(initial, "desktop:normal", "ctrl+alt+j")]
        for edited in edited_states:
            saved = shortcuts.apply_document(document, edited, now=1000)
            self.assertEqual(saved["same_stamps"], document["same_stamps"])
            self.assertEqual((saved["same_set_at"], saved["same_by"]), (400, own))


if __name__ == "__main__":
    unittest.main()
