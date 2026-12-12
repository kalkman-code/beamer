import unittest
import sys
import threading
from unittest import mock

import input_injector as injector
if sys.platform == "win32":
    from secure_desktop_win import SecureInjector
else:
    from core.tests.app_methods import load_methods
    SecureInjector = load_methods("win_app/secure_desktop_win.py", "SecureInjector",
                                  ["__init__", "_emit", "inject_key", "release_all"],
                                  {"keys": injector, "threading": threading,
                                   "bind_secure_desktop": lambda: False})


class FailedCharacterReleaseTests(unittest.TestCase):
    def setUp(self):
        injector._char_vk_down.clear()
        injector._mods_down.clear()
        injector._named_down.clear()
        injector._buttons_down.clear()
        self.sent = []
        self.fail_next = False
        self.enterContext(mock.patch.object(injector, "_vk_key_scan", return_value=0x43))
        self.enterContext(mock.patch.object(injector, "_map_virtual_key", return_value=0x2E))
        self.enterContext(mock.patch.object(injector, "_send_input", side_effect=self.send))

    def send(self, *events):
        if self.fail_next:
            self.fail_next = False
            raise OSError(5, "synthetic refused SendInput")
        self.sent.extend((event.union.ki.wVk, event.union.ki.wScan, event.union.ki.dwFlags)
                         for event in events)

    def test_retry_after_refused_release_sends_the_original_virtual_key_up(self):
        injector.inject_key("c", True)
        self.fail_next = True
        with self.assertRaises(OSError):
            injector.inject_key("c", False)
        injector.inject_key("c", False)
        self.assertEqual(self.sent[-1], (0x43, 0x2E, injector.KEYEVENTF_KEYUP))

    def test_release_all_retries_a_character_after_refused_release(self):
        injector.inject_key("c", True)
        self.fail_next = True
        with self.assertRaises(OSError):
            injector.inject_key("c", False)
        injector.release_all()
        self.assertIn((0x43, 0x2E, injector.KEYEVENTF_KEYUP), self.sent)

    def test_named_and_modifier_keys_preserve_a_held_characters_virtual_key_release(self):
        for name in ("tab", "shift"):
            with self.subTest(key=name):
                self.sent.clear()
                injector.inject_key("c", True)
                self.assertEqual(self.sent[-1], (0x43, 0x2E, 0))
                injector.inject_key(name, True)
                injector.inject_key(name, False)
                self.sent.clear()
                injector.inject_key("c", False)
                self.assertEqual(self.sent, [(0x43, 0x2E, injector.KEYEVENTF_KEYUP)])

    def test_release_all_releases_a_character_held_with_a_named_key_and_modifier(self):
        injector.inject_key("shift", True)
        injector.inject_key("tab", True)
        injector.inject_key("c", True)
        self.assertEqual(self.sent[-1], (0x43, 0x2E, 0))
        self.sent.clear()
        injector.release_all()
        self.assertCountEqual(self.sent, [
            (injector.VK_MAP["tab"], 0x2E, injector.KEYEVENTF_KEYUP),
            (injector.VK_MAP["shift"], 0x2E, injector.KEYEVENTF_KEYUP),
            (0x43, 0x2E, injector.KEYEVENTF_KEYUP),
        ])

    def test_secure_retry_keeps_the_original_virtual_key_after_refusal(self):
        secure = SecureInjector(bind=lambda: True, send=lambda events: self.send(*events))
        secure.inject_key("c", True)
        self.fail_next = True
        with self.assertRaises(OSError):
            secure.inject_key("c", False)
        secure.inject_key("c", False)
        self.assertEqual(self.sent[-1], (0x43, 0x2E, injector.KEYEVENTF_KEYUP))

    def test_secure_release_all_retries_a_character_after_refusal(self):
        secure = SecureInjector(bind=lambda: True, send=lambda events: self.send(*events))
        secure.inject_key("c", True)
        self.fail_next = True
        with self.assertRaises(OSError):
            secure.inject_key("c", False)
        secure.release_all()
        self.assertIn((0x43, 0x2E, injector.KEYEVENTF_KEYUP), self.sent)
