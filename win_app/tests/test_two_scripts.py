"""GitHub issue 3: a keyboard on one script driving a machine on another. A PC switched to Russian
sent its C key as "с", which a Mac on English cannot type, so it arrived as text with Ctrl
cleared and Ctrl+C typed "с"; a Mac on Russian did the same to a PC on English. Keys now carry
their place on a US keyboard (`us`), from the scan code here and the key code on the Mac, and a
character the receiving layout cannot type lands on that place when a shortcut needs it or its
letter is from another script than the one typed there."""

import unittest
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import capture_win
from core import protocol
from input_injector import KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, plan_key_inputs
from links_rig import B, Rig

VK_C, VK_2 = 0x43, 0x32
VK_OEM_1, VK_OEM_2, VK_OEM_3, VK_OEM_4, VK_OEM_6, VK_OEM_7 = 0xBA, 0xBF, 0xC0, 0xDB, 0xDD, 0xDE
VK_OEM_COMMA, VK_OEM_PERIOD = 0xBC, 0xBE
VK_4, VK_6 = 0x34, 0x36
SCANS = {
    VK_C: 0x2E, VK_2: 0x03, VK_4: 0x05, VK_6: 0x07,
    VK_OEM_1: 0x27, VK_OEM_2: 0x35, VK_OEM_3: 0x29,
    VK_OEM_4: 0x1A, VK_OEM_6: 0x1B, VK_OEM_7: 0x28,
    VK_OEM_COMMA: 0x33, VK_OEM_PERIOD: 0x34,
}
# VkKeyScanW on each layout, and what the key at each US place is and types there.
RUSSIAN = {
    "с": VK_C, "С": 0x100 | VK_C, "2": VK_2,
    ".": VK_OEM_2, ",": 0x100 | VK_OEM_2,
    ";": 0x100 | VK_4, ":": 0x100 | VK_6, '"': 0x100 | VK_2,
}
ENGLISH = {"c": VK_C, "C": 0x100 | VK_C, "2": VK_2}
RUSSIAN_PLACES = {
    "c": (VK_C, "с"), "2": (VK_2, "2"),
    ",": (VK_OEM_COMMA, "б"), ".": (VK_OEM_PERIOD, "ю"),
    ";": (VK_OEM_1, "ж"), "'": (VK_OEM_7, "э"),
    "[": (VK_OEM_4, "х"), "]": (VK_OEM_6, "ъ"),
    "`": (VK_OEM_3, "ё"), "/": (VK_OEM_2, "."),
}
ENGLISH_PLACES = {
    "c": (VK_C, "c"), "2": (VK_2, "2"),
    ",": (VK_OEM_COMMA, ","), ".": (VK_OEM_PERIOD, "."),
    ";": (VK_OEM_1, ";"), "'": (VK_OEM_7, "'"),
    "[": (VK_OEM_4, "["), "]": (VK_OEM_6, "]"),
    "`": (VK_OEM_3, "`"), "/": (VK_OEM_2, "/"),
}


def plan(name, layout, places, mods=(), us=None, down=True, held=None):
    return plan_key_inputs(
        name, down, set(mods), {} if held is None else held,
        lambda ch: layout.get(ch, -1), lambda vk: SCANS.get(vk, 0), us, places.get,
    )


class PlaceTests(unittest.TestCase):
    def test_cmd_c_from_a_mac_on_english_is_ctrl_c_on_a_pc_on_russian(self):
        self.assertEqual(plan("c", RUSSIAN, RUSSIAN_PLACES, {"cmd"}, us="c"), [(VK_C, 0x2E, 0)])

    def test_cmd_c_from_a_mac_on_russian_is_ctrl_c_on_a_pc_on_english(self):
        self.assertEqual(plan("с", ENGLISH, ENGLISH_PLACES, {"cmd"}, us="c"), [(VK_C, 0x2E, 0)])

    def test_a_letter_from_the_other_script_types_this_pcs_letter(self):
        self.assertEqual(plan("с", ENGLISH, ENGLISH_PLACES, us="c"), [(VK_C, 0x2E, 0)])
        self.assertEqual(plan("c", RUSSIAN, RUSSIAN_PLACES, us="c"), [(VK_C, 0x2E, 0)])
        self.assertEqual(plan("С", ENGLISH, ENGLISH_PLACES, {"shift"}, us="c"), [(VK_C, 0x2E, 0)])

    def test_a_capital_without_shift_is_the_key_this_pcs_caps_lock_decides(self):
        # Since GitHub #64 this PC's own Caps Lock sets the case, never the sender's.
        held = {}
        self.assertEqual(plan("С", ENGLISH, ENGLISH_PLACES, us="c", held=held), [(VK_C, 0x2E, 0)])
        self.assertEqual(plan("С", ENGLISH, ENGLISH_PLACES, us="c", down=False, held=held), [(VK_C, 0x2E, KEYEVENTF_KEYUP)])
        self.assertEqual(held, {})

    def test_a_repeat_after_a_layout_switch_stays_on_the_key_that_is_down(self):
        held = {}
        plan("с", ENGLISH, ENGLISH_PLACES, us="c", held=held)
        self.assertEqual(plan("с", RUSSIAN, {"c": (0x99, "с")}, us="c", held=held), [(VK_C, 0x2E, 0)])
        self.assertEqual(plan("с", RUSSIAN, {"c": (0x99, "с")}, us="c", down=False, held=held), [(VK_C, 0x2E, KEYEVENTF_KEYUP)])

    def test_the_release_lets_go_of_the_key_the_press_went_down_on(self):
        held = {}
        plan("с", ENGLISH, ENGLISH_PLACES, us="c", held=held)
        self.assertEqual(plan("с", ENGLISH, ENGLISH_PLACES, us="c", down=False, held=held), [(VK_C, 0x2E, KEYEVENTF_KEYUP)])
        self.assertEqual(held, {})

    def test_an_accent_from_the_same_script_is_still_typed_as_text(self):
        # French é sits on the US 2 key; an English PC has no é, and 2 is not what was meant.
        self.assertEqual(plan("é", ENGLISH, ENGLISH_PLACES, us="2"), [(0, ord("é"), KEYEVENTF_UNICODE)])

    def test_a_shortcut_on_an_accented_key_lands_on_its_place(self):
        self.assertEqual(plan("é", ENGLISH, ENGLISH_PLACES, {"cmd"}, us="2"), [(VK_2, 0x03, 0)])

    def test_a_key_with_no_place_keeps_the_old_answer(self):
        # A phone's keyboard, or a Mac on an older Beamer, sends no place.
        self.assertEqual(plan("с", ENGLISH, ENGLISH_PLACES, {"cmd"}), [(0, ord("с"), KEYEVENTF_UNICODE)])

    def test_english_punctuation_keys_that_are_russian_letters_land_on_their_russian_keys(self):
        # Russian places б, ю, ж, э, х, ъ, ё on the US , . ; ' [ ] ` keys, even though
        # ., ,, ;, :, " also exist elsewhere on the Russian layout (VK_OEM_2, VK_4, VK_6, VK_2).
        cases = (
            (",", "<", ",", VK_OEM_COMMA, 0x33),
            (".", ">", ".", VK_OEM_PERIOD, 0x34),
            (";", ":", ";", VK_OEM_1, 0x27),
            ("'", '"', "'", VK_OEM_7, 0x28),
            ("[", "{", "[", VK_OEM_4, 0x1A),
            ("]", "}", "]", VK_OEM_6, 0x1B),
            ("`", "~", "`", VK_OEM_3, 0x29),
        )
        for unshifted, shifted, us, vk, scan in cases:
            with self.subTest(us=us):
                held = {}
                self.assertEqual(plan(unshifted, RUSSIAN, RUSSIAN_PLACES, us=us, held=held), [(vk, scan, 0)])
                self.assertEqual(plan(unshifted, RUSSIAN, RUSSIAN_PLACES, us=us, down=False, held=held),
                                 [(vk, scan, KEYEVENTF_KEYUP)])
                self.assertEqual(plan(shifted, RUSSIAN, RUSSIAN_PLACES, {"shift"}, us=us, held=held), [(vk, scan, 0)])
                self.assertEqual(plan(shifted, RUSSIAN, RUSSIAN_PLACES, {"shift"}, us=us, down=False, held=held),
                                 [(vk, scan, KEYEVENTF_KEYUP)])

    def test_foreground_window_layout_is_queried_for_vk_scan_and_place(self):
        from types import SimpleNamespace
        from unittest import mock
        import input_injector

        calls = []

        def get_foreground_window():
            return 0x1234

        def get_window_thread_process_id(hwnd, _pid):
            calls.append(("thread", hwnd))
            return 77

        def get_keyboard_layout(thread):
            calls.append(("layout", thread))
            return 0x04190419

        def vk_key_scan_ex(ch, layout):
            calls.append(("vk_scan", ch, layout))
            return 0x0043

        def map_virtual_key_ex(code, mode, layout):
            calls.append(("map_vk", code, mode, layout))
            return VK_OEM_COMMA if mode == input_injector.MAPVK_VSC_TO_VK else 0x33

        def to_unicode_ex(vk, scan, _state, buf, _size, _flags, layout):
            calls.append(("to_unicode", vk, scan, layout))
            buf.value = "б"
            return 1

        fake_user32 = SimpleNamespace(
            GetForegroundWindow=get_foreground_window,
            GetWindowThreadProcessId=get_window_thread_process_id,
            GetKeyboardLayout=get_keyboard_layout,
            VkKeyScanExW=vk_key_scan_ex,
            MapVirtualKeyExW=map_virtual_key_ex,
            ToUnicodeEx=to_unicode_ex,
        )
        with mock.patch.object(input_injector, "user32", fake_user32):
            self.assertEqual(input_injector._vk_key_scan("с"), 0x0043)
            self.assertEqual(input_injector._map_virtual_key(VK_OEM_COMMA), 0x33)
            self.assertEqual(input_injector._key_at(","), (VK_OEM_COMMA, "б"))
        self.assertIn(("layout", 77), calls)
        self.assertNotIn(("layout", 0), calls)
        self.assertIn(("vk_scan", "с", 0x04190419), calls)
        self.assertIn(("to_unicode", VK_OEM_COMMA, 0x33, 0x04190419), calls)


class CaptureTests(unittest.TestCase):
    def test_scan_codes_name_the_us_place(self):
        self.assertEqual(capture_win.SCAN_TO_US[0x2E], "c")
        self.assertEqual(capture_win.SCAN_TO_US[0x10], "q")
        self.assertEqual(capture_win.SCAN_TO_US[0x02], "1")
        self.assertEqual(capture_win.SCAN_TO_US[0x29], "`")
        self.assertEqual(capture_win.SCAN_TO_US[0x2B], "\\")
        self.assertEqual(capture_win.SCAN_TO_US[0x35], "/")
        self.assertEqual(len(capture_win.SCAN_TO_US), 47)


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(cursor=(0, 500))
        self.sender = self.rig.sender
        self.sender.set_redirecting(True)
        self.rig.accept_take()

    def keys(self):
        return [(m["type"], m["data"]) for m in self.rig.sent(B) if m["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]

    def test_a_key_carries_its_place_both_ways(self):
        self.sender.on_key("с", True, VK_C, "c")
        self.sender.on_key("с", False, VK_C, "c")
        self.assertEqual(self.keys(), [
            (protocol.MSG_KEYDOWN, {"key": "с", "us": "c"}),
            (protocol.MSG_KEYUP, {"key": "с", "us": "c"}),
        ])

    def test_the_release_sent_as_input_comes_home_carries_it_too(self):
        self.sender.on_key("с", True, VK_C, "c")
        self.sender.set_redirecting(False)
        self.assertEqual(self.keys()[-1], (protocol.MSG_KEYUP, {"key": "с", "us": "c"}))

    def test_a_named_key_has_no_place(self):
        self.sender.on_key("enter", True, 0x0D, None)
        self.assertEqual(self.keys(), [(protocol.MSG_KEYDOWN, {"key": "enter"})])


if __name__ == "__main__":
    unittest.main()
