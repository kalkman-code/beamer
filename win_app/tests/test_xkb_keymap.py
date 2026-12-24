"""Keyboard modifier translation and ownership with an inert XKB library."""
import unittest
from unittest.mock import Mock, patch

import xkb_x11 as xkb


class KeymapTests(unittest.TestCase):
    def library(self):
        lib = Mock()
        lib.xkb_context_new.return_value = 10
        lib.xkb_keymap_new_from_string.return_value = 20
        lib.xkb_state_new.return_value = 30
        lib.xkb_keymap_mod_get_index.side_effect = lambda keymap, name: {b"Shift": 4, b"Control": 1, b"Mod5": 7}.get(name, 0xFFFFFFFF)
        lib.xkb_keymap_min_keycode.return_value = 8
        lib.xkb_keymap_max_keycode.return_value = 255
        return lib

    def test_an_incomplete_x11_load_never_exposes_unbound_keymap_functions(self):
        lib = self.library()
        with patch.dict(xkb._libs, clear=True), patch.object(xkb.ctypes.util, "find_library", side_effect=str), \
                patch.object(xkb.ctypes, "CDLL", side_effect=[Mock(), lib, OSError(), lib]):
            with self.assertRaises(RuntimeError):
                xkb._load()
            loaded, = xkb._load({"xkb": "xkbcommon"})
            self.assertIs(loaded.xkb_context_new.restype, xkb.ctypes.c_void_p)
            self.assertIs(loaded.xkb_state_new.restype, xkb.ctypes.c_void_p)

    def test_a_missing_context_stops_before_reading_a_portal_layout(self):
        lib = self.library()
        lib.xkb_context_new.return_value = None
        with patch.object(xkb, "_load", return_value=(lib,)), self.assertRaises(RuntimeError):
            xkb.Keymap.from_text("synthetic")
        lib.xkb_keymap_new_from_string.assert_not_called()

    def test_a_missing_context_closes_the_x11_connection(self):
        xcb, lib, x11 = Mock(), self.library(), Mock()
        xcb.xcb_connect.return_value = 40
        xcb.xcb_connection_has_error.return_value = 0
        x11.xkb_x11_setup_xkb_extension.return_value = 1
        lib.xkb_context_new.return_value = None
        with patch.object(xkb, "_load", return_value=(xcb, lib, x11)), self.assertRaises(RuntimeError):
            xkb.Keymap()
        x11.xkb_x11_keymap_new_from_device.assert_not_called()
        xcb.xcb_disconnect.assert_called_once_with(40)

    def test_a_failed_initial_state_releases_both_layout_and_context(self):
        lib = self.library()
        lib.xkb_state_new.return_value = None
        with patch.object(xkb, "_load", return_value=(lib,)), self.assertRaises(RuntimeError):
            xkb.Keymap.from_text("synthetic")
        lib.xkb_keymap_unref.assert_called_once_with(20)
        lib.xkb_context_unref.assert_called_once_with(10)
        lib.xkb_state_unref.assert_not_called()

    def test_a_failed_replacement_leaves_the_current_layout_usable(self):
        lib = self.library()
        with patch.object(xkb, "_load", return_value=(lib,)):
            keymap = xkb.Keymap.from_text("synthetic")
        self.addCleanup(keymap.close)
        lib.xkb_state_new.return_value = None
        with self.assertRaises(RuntimeError):
            keymap._use(21)
        lib.xkb_keymap_unref.assert_called_once_with(21)
        lib.xkb_state_unref.assert_not_called()
        keymap.keysym(24, 0, 0)
        lib.xkb_state_update_mask.assert_called_once_with(30, 0, 0, 0, 0, 0, 0)

    def test_a_failed_modifier_probe_does_not_use_an_empty_state(self):
        lib = self.library()
        with patch.object(xkb, "_load", return_value=(lib,)):
            keymap = xkb.Keymap.from_text("synthetic")
        self.addCleanup(keymap.close)
        lib.xkb_state_new.return_value = None
        lib.xkb_state_serialize_mods.return_value = 0
        self.assertEqual(keymap.modifier_mask(108), 0)
        lib.xkb_state_update_key.assert_not_called()
        lib.xkb_state_unref.assert_not_called()

    def test_layout_modifiers_use_named_indices_in_both_directions(self):
        lib = self.library()
        with patch.object(xkb, "_load", return_value=(lib,)):
            keymap = xkb.Keymap.from_text("synthetic keymap")
        self.addCleanup(keymap.close)
        self.assertEqual((keymap.min_keycode, keymap.max_keycode), (8, 255))
        self.assertEqual(keymap.core_mods((1 << 4) | (1 << 7)), 1 | 128)
        lib.xkb_state_key_get_one_sym.return_value = 0x40
        self.assertEqual(keymap.keysym(24, 1 | 4, 2), 0x40)
        lib.xkb_state_update_mask.assert_called_once_with(30, (1 << 4) | (1 << 1), 0, 0, 0, 0, 2)

    def test_modifier_probe_uses_temporary_state_and_releases_it(self):
        lib = self.library()
        with patch.object(xkb, "_load", return_value=(lib,)):
            keymap = xkb.Keymap.from_text("synthetic")
        self.addCleanup(keymap.close)
        lib.xkb_state_serialize_mods.return_value = 1 << 7
        self.assertEqual(keymap.modifier_mask(108), 128)
        lib.xkb_state_update_key.assert_called_once_with(30, 108, 1)
        lib.xkb_state_unref.assert_called_once_with(30)
        lib.xkb_keymap_num_layouts_for_key.return_value = 0
        self.assertTrue(keymap.empty(250))
        lib.xkb_keysym_to_utf32.return_value = ord("é")
        self.assertEqual(keymap.text(0x10000E9), "é")
        self.assertIsNone(keymap.text(0))

    def test_replacing_keymap_releases_old_state_and_close_is_idempotent(self):
        lib = self.library()
        with patch.object(xkb, "_load", return_value=(lib,)):
            keymap = xkb.Keymap.from_text("synthetic")
        lib.xkb_state_new.return_value = 31
        keymap._use(21)
        lib.xkb_state_unref.assert_called_once_with(30)
        lib.xkb_keymap_unref.assert_called_once_with(20)
        keymap.close()
        keymap.close()
        self.assertEqual(lib.xkb_state_unref.call_count, 2)
        lib.xkb_context_unref.assert_called_once_with(10)

    def test_bad_portal_keymap_releases_context(self):
        lib = self.library()
        lib.xkb_keymap_new_from_string.return_value = None
        with patch.object(xkb, "_load", return_value=(lib,)), self.assertRaisesRegex(RuntimeError, "desktop gave"):
            xkb.Keymap.from_text("invalid")
        lib.xkb_context_unref.assert_called_once_with(10)

    def test_x11_connection_failure_disconnects_before_raising(self):
        xcb, lib, x11 = Mock(), self.library(), Mock()
        xcb.xcb_connect.return_value = 40
        xcb.xcb_connection_has_error.return_value = 1
        with patch.object(xkb, "_load", return_value=(xcb, lib, x11)), self.assertRaisesRegex(RuntimeError, "xcb connection"):
            xkb.Keymap(":synthetic")
        xcb.xcb_disconnect.assert_called_once_with(40)

    def test_x11_reload_replaces_layout_and_rejects_missing_extension(self):
        xcb, lib, x11 = Mock(), self.library(), Mock()
        xcb.xcb_connect.return_value = 40
        xcb.xcb_connection_has_error.return_value = 0
        x11.xkb_x11_setup_xkb_extension.return_value = 1
        x11.xkb_x11_get_core_keyboard_device_id.return_value = 3
        x11.xkb_x11_keymap_new_from_device.return_value = 20
        with patch.object(xkb, "_load", return_value=(xcb, lib, x11)):
            keymap = xkb.Keymap()
        x11.xkb_x11_keymap_new_from_device.return_value = None
        with self.assertRaisesRegex(RuntimeError, "read the keyboard layout"):
            keymap.reload()
        keymap.close()
        x11.xkb_x11_setup_xkb_extension.return_value = 0
        with patch.object(xkb, "_load", return_value=(xcb, lib, x11)), self.assertRaisesRegex(RuntimeError, "no XKB"):
            xkb.Keymap()
