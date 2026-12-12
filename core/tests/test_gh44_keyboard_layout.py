"""Foreground-layout and Russian punctuation regressions without native input injection."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[2] / "win_app/input_injector.py"


def injector():
    spec = importlib.util.spec_from_file_location("gh44_input_injector", PATH)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "input_blocker": SimpleNamespace(foreground_blocker=lambda: None),
        "firewall_win": SimpleNamespace(is_elevated=lambda: False),
    }):
        spec.loader.exec_module(module)
    return module


class ForegroundLayoutTests(unittest.TestCase):
    def setUp(self):
        self.module = injector()
        self.foreground = 42
        self.layout = 0x04190419
        self.module.user32 = SimpleNamespace(
            GetForegroundWindow=lambda: self.foreground,
            GetWindowThreadProcessId=lambda hwnd, pid: 7,
            GetKeyboardLayout=lambda tid: self.layout if tid == 7 else 0x08090809,
            VkKeyScanW=lambda ch: 0x00BC,
            VkKeyScanExW=lambda ch, hkl: 0x01BF if hkl == self.layout else 0x00BC,
            MapVirtualKeyW=lambda code, mode: 0xBC if mode == 1 else 0x33,
            MapVirtualKeyExW=lambda code, mode, hkl: (0xBE if mode == 1 else 0x34)
            if hkl == self.layout else 0,
            ToUnicodeEx=self.to_unicode,
        )

    def to_unicode(self, vk, scan, state, buffer, size, flags, layout):
        buffer.value = "ю" if layout == self.layout else "."
        return 1

    def test_character_lookup_uses_the_foreground_layout_instead_of_the_worker_layout(self):
        self.assertEqual(self.module._vk_key_scan(","), 0x01BF)

    def test_scan_lookup_uses_the_foreground_layout(self):
        self.assertEqual(self.module._map_virtual_key(0xBE), 0x34)

    def test_position_and_character_lookup_use_the_same_foreground_layout(self):
        self.assertEqual(self.module._key_at("."), (0xBE, "ю"))

    def test_missing_foreground_window_falls_back_to_the_current_thread(self):
        self.foreground = 0
        self.assertEqual(self.module._vk_key_scan(","), 0x00BC)


class RussianPunctuationTests(unittest.TestCase):
    def setUp(self):
        self.module = injector()

    def test_ascii_punctuation_on_russian_letter_keys_uses_the_physical_position(self):
        for ch, us, letter, vk, scan, lookup in (
            (",", ",", "б", 0xBC, 0x33, 0x01BF),
            (".", ".", "ю", 0xBE, 0x34, 0x00BF),
            (";", ";", "ж", 0xBA, 0x27, -1),
            ("'", "'", "э", 0xDE, 0x28, -1),
            ("[", "[", "х", 0xDB, 0x1A, -1),
            ("]", "]", "ъ", 0xDD, 0x1B, -1),
            ("`", "`", "ё", 0xC0, 0x29, -1),
            ("<", ",", "б", 0xBC, 0x33, -1),
        ):
            with self.subTest(ch=ch):
                held = {}
                mods = {"shift"} if ch == "<" else set()
                def plan(down, lookup=lookup):
                    return self.module.plan_key_inputs(ch, down, mods, held, lambda _: lookup,
                                                       lambda _: scan, us, lambda _: (vk, letter))
                self.assertEqual(plan(True), [(vk, scan, 0)])
                self.assertEqual(plan(True), [(vk, scan, 0)])
                self.assertEqual(plan(False), [(vk, scan, 2)])
                self.assertEqual(held, {})

    def test_phone_and_same_script_punctuation_keep_their_text(self):
        for us, here in ((None, "б"), (";", "ö"), (";", None)):
            with self.subTest(us=us, here=here):
                plan = self.module.plan_key_inputs(";", True, set(), {}, lambda _: -1,
                                                   lambda _: 0x27, us, lambda _: (0xBA, here))
                self.assertEqual(plan, [(0, ord(";"), 4)])

    def test_release_after_a_layout_change_releases_the_original_virtual_key(self):
        held = {}
        plan = self.module.plan_key_inputs
        plan(".", True, set(), held, lambda _: 0xBF, lambda _: 0x34, ".", lambda _: (0xBE, "ю"))
        self.assertEqual(plan(".", False, set(), held, lambda _: -1, lambda _: 0x34,
                              ".", lambda _: (0x99, "x")), [(0xBE, 0x34, 2)])

    def test_other_script_letters_and_existing_shortcuts_keep_their_routes(self):
        plan = self.module.plan_key_inputs
        self.assertEqual(plan("c", True, set(), {}, lambda _: -1, lambda _: 0x2E,
                              "c", lambda _: (0x43, "с")), [(0x43, 0x2E, 0)])
        self.assertEqual(plan("a", True, {"ctrl"}, {}, lambda _: 0x41, lambda _: 0x1E,
                              "q", lambda _: (0x51, "й")), [(0x41, 0x1E, 0)])


if __name__ == "__main__":
    unittest.main()
