"""Construct and inspect real Quartz events while replacing their final HID post."""
import unittest
from unittest import mock

import desktop_mac
import input_injector_mac as injector
from core import protocol
from core.return_edge import Rect


class NativeEventBehaviourTests(unittest.TestCase):
    def setUp(self):
        self.q = injector.Quartz
        self.events = []
        self.enterContext(mock.patch.object(self.q, "CGEventPost", side_effect=lambda tap, event: self.events.append(event)))
        self.enterContext(mock.patch.object(injector, "_HID_QUARTZ", None))
        for name, value in (("_mods_down", set()), ("_keys_down", set()), ("_held_codes", {}),
                            ("_buttons_down", set()), ("_last_click", {}), ("_warned_names", set()),
                            ("_scroll_remainders", {"line": [0.0, 0.0], "pixel": [0.0, 0.0]})):
            self.enterContext(mock.patch.object(injector, name, value))
        self.enterContext(mock.patch.object(desktop_mac, "cursor_position", return_value=(95, 95)))
        self.enterContext(mock.patch.object(desktop_mac, "monitors", return_value=[Rect(0, 0, 100, 100)]))
        self.enterContext(mock.patch.object(injector.keyboard_layout, "code_for", return_value=0))

    def field(self, event, field):
        return self.q.CGEventGetIntegerValueField(event, getattr(self.q, field))

    def test_every_post_is_marked_and_dragging_clamps_to_the_display(self):
        injector.inject_mouse_button("left", True)
        injector.inject_mouse_move(10, 20)
        moved = self.events[-1]
        self.assertEqual(self.q.CGEventGetType(moved), self.q.kCGEventLeftMouseDragged)
        position = self.q.CGEventGetLocation(moved)
        self.assertEqual((position.x, position.y), (99, 99))
        self.assertEqual(self.field(moved, "kCGMouseEventDeltaX"), 10)
        self.assertEqual(self.field(moved, "kCGMouseEventDeltaY"), 20)
        self.assertTrue(all(self.field(event, "kCGEventSourceUserData") == injector.INJECTED_MARK
                            for event in self.events))

    def test_double_click_count_survives_each_button_release(self):
        with mock.patch.object(injector.time, "monotonic", return_value=10):
            injector.inject_mouse_button("left", True)
            injector.inject_mouse_button("left", False)
        with mock.patch.object(injector.time, "monotonic", return_value=10.1):
            injector.inject_mouse_button("left", True)
            injector.inject_mouse_button("left", False)
        self.assertEqual([self.field(event, "kCGMouseEventClickState") for event in self.events], [1, 1, 2, 2])
        self.assertEqual(injector._buttons_down, set())

    def test_unicode_text_chunks_clear_modifier_flags_and_preserve_utf16_units(self):
        injector._mods_down.add("cmd")
        text = "x" * 15 + "\U0001f600" + "a"
        with mock.patch.object(self.q, "CGEventKeyboardSetUnicodeString",
                               wraps=self.q.CGEventKeyboardSetUnicodeString) as unicode:
            injector.inject_text(text)
        chunks = injector.text_chunks(text)
        self.assertEqual(len(self.events), 2 * len(chunks))
        self.assertEqual([call.args[2] for call in unicode.call_args_list],
                         [chunk for chunk in chunks for _ in (True, False)])
        self.assertEqual([call.args[1] for call in unicode.call_args_list], [15, 15, 3, 3])
        self.assertTrue(all(self.q.CGEventGetFlags(event) == 0 for event in self.events))
        self.assertEqual(injector._mods_down, {"cmd"})

    def test_fractional_peer_scroll_is_accumulated_before_posting(self):
        injector.inject_scroll_from_peer(.1, 0, peer_platform="windows")
        self.assertEqual(self.events, [])
        injector.inject_scroll_from_peer(.3, 0, peer_platform="windows")
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.field(self.events[0], "kCGScrollWheelEventDeltaAxis1"), 1)
        self.assertAlmostEqual(injector._scroll_remainders["line"][0], .2)
        injector.reset_scroll_remainders()
        self.assertEqual(injector._scroll_remainders, {"line": [0.0, 0.0], "pixel": [0.0, 0.0]})

    def test_gesture_preserves_a_modifier_the_remote_keyboard_already_holds(self):
        injector._mods_down.add("cmd")
        injector.inject_gesture(protocol.GESTURE_SWIPE_LEFT)
        self.assertEqual(injector._mods_down, {"cmd"})
        self.assertEqual(injector._keys_down, set())
        self.assertEqual(len(self.events), 4)
        flags = self.q.kCGEventFlagMaskCommand
        self.assertTrue(all(self.q.CGEventGetFlags(event) & flags for event in self.events))

    def test_release_all_continues_after_a_key_failure_and_clears_every_input_kind(self):
        injector._mods_down.add("cmd")
        injector._keys_down.add("a")
        injector._held_codes["a"] = 0
        injector._buttons_down.add("left")
        injector._scroll_remainders["pixel"][0] = .5
        with mock.patch.object(injector, "inject_key", side_effect=RuntimeError("event refused")) as key, \
                mock.patch.object(injector, "inject_mouse_button") as button, \
                self.assertLogs("Beamer", level="ERROR"):
            injector.release_all()
        self.assertEqual(key.call_args_list, [mock.call("cmd", down=False), mock.call("a", down=False)])
        button.assert_called_once_with("left", down=False)
        self.assertEqual((injector._mods_down, injector._keys_down, injector._held_codes, injector._buttons_down),
                         (set(), set(), {}, set()))
        self.assertEqual(injector._scroll_remainders["pixel"], [0.0, 0.0])

    def test_unallocated_text_and_mouse_events_do_not_reach_the_hid_boundary(self):
        with mock.patch.object(self.q, "CGEventCreateKeyboardEvent", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "failed for text"):
                injector.inject_text("hello")
        with mock.patch.object(self.q, "CGEventCreateMouseEvent", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "CGEventCreateMouseEvent failed"):
                injector.inject_mouse_button("left", True)
        self.assertEqual(self.events, [])
        self.assertEqual(injector._buttons_down, set())
