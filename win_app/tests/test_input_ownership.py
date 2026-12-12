"""Refused native key events must not change ownership used for retry and cleanup."""
import unittest
from unittest import mock

import input_injector as injector
from tests import test_refused_input_retry as fixture


class InputOwnershipTests(unittest.TestCase):
    setUp = fixture.FailedCharacterReleaseTests.setUp
    send = fixture.FailedCharacterReleaseTests.send

    def test_refused_modifier_press_does_not_claim_ownership(self):
        self.fail_next = True
        with self.assertRaises(OSError):
            injector.inject_key("ctrl", True)
        self.assertEqual(injector._mods_down, set())

    def test_refused_modifier_release_keeps_ownership_for_disconnect_cleanup(self):
        injector.inject_key("ctrl", True)
        self.fail_next = True
        with self.assertRaises(OSError):
            injector.inject_key("ctrl", False)
        self.assertEqual(injector._mods_down, {"ctrl"})
        injector.release_all()
        self.assertEqual(self.sent[-1], (injector.VK_MAP["ctrl"], 0x2E, injector.KEYEVENTF_KEYUP))

    def test_refused_named_key_press_does_not_claim_ownership(self):
        self.fail_next = True
        with self.assertRaises(OSError):
            injector.inject_key("tab", True)
        self.assertEqual(injector._named_down, {})

    def test_refused_named_key_release_keeps_original_mapping_for_retry(self):
        injector.inject_key("tab", True)
        self.fail_next = True
        with self.assertRaises(OSError):
            injector.inject_key("tab", False)
        self.assertIn("tab", injector._named_down)
        with mock.patch.object(injector, "_map_virtual_key", return_value=0x99):
            injector.inject_key("tab", False)
        self.assertEqual(self.sent[-1], (injector.VK_MAP["tab"], 0x2E, injector.KEYEVENTF_KEYUP))
