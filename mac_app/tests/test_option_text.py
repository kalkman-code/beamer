"""Option text capture uses synthetic events and never posts native input."""

import unittest
from unittest import mock

import config
import keyboard_layout
import test_mac_links as links_tests
from bridge import QuartzEventTranslator
from bridge_fakes import FakeQuartz as Q, settle
from core import feature_flags, protocol
from core.capture_types import DeadKey


class OptionTextTests(unittest.TestCase):
    def setUp(self):
        self.saved = keyboard_layout._chars.copy(), keyboard_layout._translations.copy()
        self.addCleanup(keyboard_layout.install, *self.saved)
        patcher = mock.patch.object(feature_flags, "INTERNATIONAL_TYPING_ENABLED", True, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        keyboard_layout.install({9: "v", 14: "e"}, {
            (9, 8): "√", (9, 10): "◊", (14, 8): DeadKey("´"), (14, 0): "e", (0, 8): "a"})
        self.translator = QuartzEventTranslator(Q)
        self.key_map = dict(config.DEFAULT_KEY_MAP)

    def feed(self, code=9, down=True, flags=Q.kCGEventFlagMaskAlternate, repeat=False, compose=True):
        return self.translator.key_result(Q.kCGEventKeyDown if down else Q.kCGEventKeyUp,
            {9: code, 8: int(repeat), "flags": flags, "unicode": "√"},
            61, self.key_map, compose=compose).messages

    def texts(self, messages):
        return [message["data"]["text"] for message in messages if message["type"] == protocol.MSG_TEXT]

    def test_option_text_and_repeats_survive_modifier_and_layout_changes(self):
        self.assertEqual(self.texts(self.feed()), ["√"])
        keyboard_layout.install({9: "x"}, {(9, 8): "ø"})
        self.assertEqual(self.texts(self.feed(repeat=True)), ["√"])
        self.assertEqual(self.feed(down=False, flags=0), [])
        self.assertEqual(self.texts(self.feed()), ["ø"])

    def test_shift_option_requests_bracketing_after_ownership_filtering(self):
        self.translator.modifier_down.update((58, 56, 61))
        messages = self.feed(flags=Q.kCGEventFlagMaskAlternate | Q.kCGEventFlagMaskShift)
        self.assertEqual(messages, [{"type": "text", "data": {"text": "◊"}, "_bracket_modifiers": True}])
        self.assertEqual(self.feed(down=False), [])

    def test_command_and_control_option_remain_balanced_shortcuts(self):
        for mask in (Q.kCGEventFlagMaskCommand, Q.kCGEventFlagMaskControl):
            with self.subTest(mask=mask):
                messages = self.feed(flags=Q.kCGEventFlagMaskAlternate | mask)
                self.assertEqual(messages[0]["type"], "keydown")
                self.assertEqual(messages[0]["data"]["key"], "v")
                self.assertEqual(self.feed(down=False, flags=0)[0]["type"], "keyup")

    def test_shortcut_started_during_text_hold_gets_its_own_release(self):
        self.assertEqual(self.texts(self.feed()), ["√"])
        self.assertEqual(self.feed(flags=Q.kCGEventFlagMaskControl, repeat=True)[0]["type"], "keydown")
        self.assertEqual(self.feed(down=False, flags=0)[0]["type"], "keyup")

    def test_ordinary_hold_does_not_turn_into_text(self):
        self.assertEqual(self.feed(flags=0)[0]["type"], "keydown")
        self.assertEqual(self.feed(repeat=True)[0]["type"], "keydown")
        self.assertEqual(self.feed(down=False)[0]["type"], "keyup")

    def test_default_off_and_local_input_keep_key_events(self):
        with mock.patch.object(feature_flags, "INTERNATIONAL_TYPING_ENABLED", False):
            self.assertEqual(self.feed(), [{"type": "keydown", "data": {"key": "v", "us": "v"}}])
            self.assertEqual(self.feed(down=False)[0]["type"], "keyup")
        self.assertEqual(self.feed(compose=False)[0]["type"], "keydown")

    def test_two_option_keys_mapping_to_one_remote_modifier_are_bracketed_once(self):
        self.translator.modifier_down.update((58, 61))
        result = self.translator.key_result(Q.kCGEventKeyDown,
            {9: 9, "flags": Q.kCGEventFlagMaskAlternate}, None, self.key_map)
        self.assertEqual([message["type"] for message in result.messages], ["text"])
        self.assertEqual(self.translator.modifier_down, {58, 61})

    def test_layout_text_round_trips_without_a_physical_key_identity(self):
        keyboard_layout.install({9: "v"}, {(9, 8): "e\u0301"})
        messages = self.feed()
        self.assertEqual(self.texts(messages), ["e\u0301"])
        message = dict(messages[0], data=dict(messages[0]["data"], seq=1))
        self.assertEqual(protocol.read_input(protocol.parse_message(protocol.dumps_message(message))),
                         {"type": "text", "text": "e\u0301", "seq": 1})
        self.assertEqual(self.feed(down=False), [])

    def test_option_dead_key_composition_brackets_option_on_the_base(self):
        self.translator.modifier_down.add(58)
        self.assertEqual(self.feed(14), [])
        self.assertEqual(self.feed(14, down=False), [])
        messages = self.feed(0)
        self.assertEqual(self.texts(messages), ["á"])
        self.assertEqual([message["type"] for message in messages], ["text"])
        self.assertEqual(self.feed(0, down=False), [])

    def test_layout_change_preserves_dead_composition_release(self):
        self.assertEqual(self.feed(14), [])
        self.assertEqual(self.feed(14, down=False), [])
        self.assertEqual(self.texts(self.feed(14, flags=0)), ["é"])
        keyboard_layout.install({14: "e"})
        self.assertEqual(self.feed(14, down=False, flags=0), [])


class OptionOwnershipTests(unittest.TestCase):
    def setUp(self):
        fixture = links_tests.Base()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.up()
        self.controller, self.link = fixture.controller, fixture.link
        patch = mock.patch.object(feature_flags, "INTERNATIONAL_TYPING_ENABLED", True)
        patch.start()
        self.addCleanup(patch.stop)
        saved = keyboard_layout._chars.copy(), keyboard_layout._translations.copy()
        self.addCleanup(keyboard_layout.install, *saved)
        keyboard_layout.install({9: "v"}, {(9, 8): "√"})

    def tap(self, event_type, code, flags=0):
        event = {Q.kCGKeyboardEventKeycode: code, "flags": flags, "unicode": "v"}
        self.controller._event_tap_callback(None, event_type, event, None)
        while not self.controller.outbound.empty():
            self.controller._process_outbound(self.controller.outbound.get_nowait())
        settle(self.controller)

    def leave(self):
        self.controller.set_redirecting(True)
        settle(self.controller)
        self.link.sent.clear()

    def test_option_pressed_at_home_never_becomes_a_remote_modifier(self):
        self.tap(Q.kCGEventFlagsChanged, 58, Q.kCGEventFlagMaskAlternate)
        self.leave()
        self.tap(Q.kCGEventKeyDown, 9, Q.kCGEventFlagMaskAlternate)
        self.tap(Q.kCGEventKeyUp, 9, Q.kCGEventFlagMaskAlternate)
        self.assertIn(("key", "alt"), self.controller._home_presses)
        self.tap(Q.kCGEventKeyDown, 11, Q.kCGEventFlagMaskAlternate)
        self.tap(Q.kCGEventKeyUp, 11, Q.kCGEventFlagMaskAlternate)
        self.tap(Q.kCGEventFlagsChanged, 58)
        self.assertEqual(self.link.sent[0], {"type": "text", "data": {"text": "√"}})
        self.assertFalse(any(message.get("data", {}).get("key") == "alt" for message in self.link.sent))
        self.assertNotIn(("key", "alt"), self.controller._home_presses)

    def test_forwarded_option_is_restored_without_changing_press_ownership(self):
        self.leave()
        self.tap(Q.kCGEventFlagsChanged, 58, Q.kCGEventFlagMaskAlternate)
        before = dict(self.controller._sent_names)
        self.link.sent.clear()
        self.tap(Q.kCGEventKeyDown, 9, Q.kCGEventFlagMaskAlternate)
        self.assertEqual(self.link.sent, [
            {"type": "keyup", "data": {"key": "alt"}},
            {"type": "text", "data": {"text": "√"}},
            {"type": "keydown", "data": {"key": "alt"}},
        ])
        self.assertEqual(self.controller._sent_names, before)
        self.tap(Q.kCGEventKeyUp, 9)
        self.tap(Q.kCGEventFlagsChanged, 58)
        self.assertEqual(self.link.sent[-1], {"type": "keyup", "data": {"key": "alt"}})
        self.assertFalse(self.controller._sent_names)


if __name__ == "__main__":
    unittest.main()
