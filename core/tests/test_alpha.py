"""The Alpha mark's list: every setting 1.6 added is covered by a badge, and the mark shows only in
an alpha build. Pure: the settings are read from the source with ast, so no GUI framework loads."""

import ast
import unittest
from pathlib import Path

from core import alpha

ROOT = Path(__file__).resolve().parents[2]

# Every settings key public 1.5.10 (private dbaabcf5) had, read with the functions below. A key not
# here is new in 1.6 and must be in alpha.SETTINGS.
KEYS_1_5_10 = {
    "mac_app/config.py": {
        "allow_windows_to_drive", "appearance", "auth_token", "check_updates", "crossing",
        "design_by", "design_follow_peer", "design_set_at", "double_tap_ms", "hide_addresses",
        "hide_idle_pointer", "host", "ignored_inputs", "key_map", "language", "mac_address",
        "mouse_only", "pc_name", "pointer_speed", "port", "reconnect_interval_s", "reverse_scroll",
        "same_by", "same_groups", "same_on_both", "same_set_at", "same_stamps", "scroll_speed",
        "send_to_windows", "trigger_key", "trigger_style",
    },
    "mac_app/crossing.py": {
        "arrangement_set_at", "block_while_dragging", "corner", "edge", "edge_parts",
        "effect_length", "effect_pace", "effect_size", "effect_size_fraction", "frame_rate", "glow",
        "glow_colour", "glow_style", "haptic_feel", "haptic_steps", "haptics", "hold_full_screen",
        "methods", "notch_after_ms", "notch_style", "resistance_px", "shortcut_arrival",
        "shortcut_arrival_style", "shortcut_goes_to",
    },
    "mac_app/settings_store.py:SETTINGS_ONLY": {
        "crossing", "dismissed_update_version", "layout", "layout_by", "layout_set_at", "machine_id",
        "migrated_token_sha256", "name", "peers", "port", "schema", "shortcut", "show_in_dock", "show_in_tray",
        "zones",
    },
    "mac_app/settings_store.py:PEER_DEFAULTS": {
        "allow_drive", "from_1_4", "host", "hw", "id", "in_use", "jump_key", "linked", "name", "paired_at",
        "paired_with", "platform", "port", "send", "side", "side_by", "side_set_at", "token",
    },
    "win_app/app_config.py": {
        "allow_mac_to_drive", "appearance", "arrangement_set_at", "auth_token",
        "block_while_dragging", "check_updates", "crossing_corner", "crossing_edge_parts",
        "crossing_methods", "crossing_resistance_px", "design_by", "design_follow_peer",
        "design_set_at", "double_tap_ms", "edge_glow", "effect_length", "effect_pace",
        "effect_size", "effect_size_fraction", "frame_rate", "glow_colour", "glow_style",
        "hide_addresses", "hide_idle_pointer", "hold_full_screen", "home_shortcut", "host",
        "ignored_inputs", "language", "layout", "layout_by", "layout_set_at",
        "mac_hardware_address", "mac_host", "mac_resistance_px", "mac_return_edge", "machine_id",
        "modifier_style", "mouse_only", "name", "paired_with", "pointer_speed", "port",
        "reconnect_interval_s", "reverse_scroll", "same_by", "same_groups", "same_on_both",
        "same_set_at", "same_stamps", "scroll_speed", "send_to_mac", "shortcut_arrival",
        "shortcut_arrival_style", "shortcut_goes_to", "show_in_tray", "trigger_key", "trigger_style",
    },
}


def config_fields(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Config":
            return {item.target.id for item in node.body
                    if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)}
    raise AssertionError(f"no Config in {path}")


def literal_keys(path, name):
    """The string keys of the module-level dict, or the strings of the tuple, called `name`."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            items = node.value.keys if isinstance(node.value, ast.Dict) else node.value.elts
            return {item.value for item in items if isinstance(item, ast.Constant)}
    raise AssertionError(f"no {name} in {path}")


def current_keys():
    return {
        "mac_app/config.py": config_fields("mac_app/config.py"),
        "mac_app/crossing.py": literal_keys("mac_app/crossing.py", "DEFAULT_CROSSING"),
        "mac_app/settings_store.py:SETTINGS_ONLY": literal_keys("mac_app/settings_store.py", "SETTINGS_ONLY"),
        "mac_app/settings_store.py:PEER_DEFAULTS": literal_keys("mac_app/settings_store.py", "PEER_DEFAULTS"),
        "win_app/app_config.py": config_fields("win_app/app_config.py"),
    }


class AlphaListTests(unittest.TestCase):
    def test_every_setting_new_in_1_6_has_a_badge_or_a_reason(self):
        for path, keys in current_keys().items():
            for key in sorted(keys - KEYS_1_5_10[path]):
                with self.subTest(path=path, key=key):
                    self.assertIn(key, alpha.SETTINGS, f"{key} is new in 1.6 and has no Alpha mark")
                    surface = alpha.SETTINGS[key]
                    self.assertTrue(surface in alpha.SURFACES or surface in alpha.UNMARKED,
                                    f"{key} points at {surface!r}, which no badge or recorded reason covers")

    def test_every_listed_setting_exists(self):
        # A typo in alpha.SETTINGS would leave the real key unguarded. Core-owned keys
        # (such as ui_zoom, ui_font, and Wave 1/2 settings wired by P15-P18) live in core
        # modules rather than only in app schema literals.
        core_owned = {
            "ui_zoom", "ui_font", "local_control_enabled", "disable_awdl_while_linked",
            "escape_home", "sync_keyboard_layout", "keyboard_sync",
            "crossing_excluded_apps", "cursor_centering", "shared_pointer_mode",
            "clipboard_file_paste", "clipboard_file_paste_max_mb",
            "own_screens_drag_bypass", "local_displays",
        }
        known = set().union(*current_keys().values()) | core_owned
        self.assertEqual(set(alpha.SETTINGS) - known, set())

    def test_the_1_5_10_list_is_real(self):
        # A typo in KEYS_1_5_10 would wave a 1.6 key through; every listed key must still exist.
        for path, keys in current_keys().items():
            self.assertLessEqual(KEYS_1_5_10[path], keys, path)

    def test_every_surface_is_listed_once(self):
        self.assertEqual(len(alpha.SURFACES), len(set(alpha.SURFACES)))
        for key in alpha.PAGES:
            self.assertIn(alpha.page_surface(key), alpha.SURFACES)
        self.assertFalse(set(alpha.SURFACES) & set(alpha.UNMARKED))

    def test_only_an_alpha_build_shows_the_mark(self):
        self.assertTrue(alpha.shown_for("1.6.0-alpha.1"))
        for version in ("1.6.0", "1.5.11", "1.6.0-preview.16", "1.6.0-beta.1", "", "dev"):
            self.assertFalse(alpha.shown_for(version), version)

    def test_audio_is_marked_experimental_in_every_build(self):
        from unittest.mock import patch

        audio = alpha.page_mark("audio")
        for active, beta in ((False, False), (True, False), (False, True)):
            with patch.object(alpha, "ACTIVE", active), patch.object(alpha, "BETA_ACTIVE", beta):
                self.assertTrue(alpha.marked(audio))
                self.assertEqual(alpha.label(audio), "Experimental")
                self.assertEqual(alpha.tip(audio), alpha.EXPERIMENTAL_TIP)
        with patch.object(alpha, "ACTIVE", False), patch.object(alpha, "BETA_ACTIVE", False):
            self.assertTrue(alpha.marked(alpha.page_mark("mobile")))
        self.assertIsNone(alpha.page_mark("crossing"))
        self.assertEqual(alpha.label(alpha.page_mark("mobile")), "Beta")

    def test_beta_build_marks_mobile(self):
        from unittest.mock import patch

        with patch.object(alpha, "ACTIVE", False), patch.object(alpha, "BETA_ACTIVE", True):
            self.assertEqual({surface for surface in alpha.SURFACES if alpha.marked(surface)}, alpha.BETA_SURFACES)
            self.assertFalse(alpha.marked(None))
            self.assertFalse(alpha.marked("connection-audio-follow"))
            self.assertEqual(alpha.titled("Beamer"), "Beamer")
            self.assertEqual(alpha.titled("Saved designs"), "Saved designs")

    def test_finished_build_keeps_persistent_marks(self):
        from unittest.mock import patch

        with patch.object(alpha, "ACTIVE", False), patch.object(alpha, "BETA_ACTIVE", False):
            self.assertEqual({surface for surface in alpha.SURFACES if alpha.marked(surface)}, alpha.BETA_SURFACES)

    def test_alpha2_additions_have_named_marks(self):
        self.assertIn("language-options", alpha.TITLED)
        self.assertIn("crossing-drawn-path", alpha.TITLED)

    def test_only_the_six_new_language_choices_are_marked(self):
        from unittest.mock import patch
        from core.i18n import LANGUAGES

        for active in (True, False):
            with patch.object(alpha, "ACTIVE", active), patch.object(alpha, "tr", lambda text: text):
                for code, name in (*LANGUAGES.items(), ("tr", "Türkçe")):
                    self.assertEqual(alpha.language_name(code, name),
                                     name + " (Alpha)" if active and code not in {"en", "it"} else name)


if __name__ == "__main__":
    unittest.main()
