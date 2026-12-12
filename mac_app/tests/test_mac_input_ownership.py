"""Event allocation failure must not invent or forget remotely held keys."""
import unittest
from unittest import mock

import input_injector_mac as injector


class InputOwnershipTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("_mods_down", set()), ("_held_codes", {}), ("_keys_down", set())):
            self.enterContext(mock.patch.object(injector, name, value))
        self.create = self.enterContext(mock.patch.object(injector.Quartz, "CGEventCreateKeyboardEvent", return_value=None))
        self.post = self.enterContext(mock.patch.object(injector, "_post"))
        self.enterContext(mock.patch.object(injector.keyboard_layout, "code_for", return_value=0))

    def test_failed_modifier_press_does_not_remember_an_unposted_key(self):
        with self.assertRaises(RuntimeError):
            injector.inject_key("cmd", True)
        self.assertEqual(injector._mods_down, set())
        self.post.assert_not_called()

    def test_failed_modifier_release_retains_the_key_for_disconnect_cleanup(self):
        injector._mods_down.add("cmd")
        with self.assertRaises(RuntimeError):
            injector.inject_key("cmd", False)
        self.assertEqual(injector._mods_down, {"cmd"})

    def test_failed_character_press_does_not_remember_a_layout_key(self):
        with self.assertRaises(RuntimeError):
            injector.inject_key("a", True)
        self.assertEqual(injector._held_codes, {})
        self.assertEqual(injector._keys_down, set())

    def test_failed_character_release_keeps_the_original_layout_key_for_retry(self):
        injector._held_codes["a"] = 7
        injector._keys_down.add("a")
        with self.assertRaises(RuntimeError):
            injector.inject_key("a", False)
        self.assertEqual(injector._held_codes, {"a": 7})
        self.assertEqual(injector._keys_down, {"a"})
