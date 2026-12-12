"""Native split capture and pointer ownership checks."""

from dataclasses import replace
import queue
from types import SimpleNamespace
import unittest
from unittest import mock

from core import protocol
from bridge_fakes import FakeClock, FakeQuartz, make_config, PAIRED_TOKEN
from fake_link import bring_up
from test_bridge import make_controller, drain


class SplitCaptureTests(unittest.TestCase):
    def setUp(self):
        FakeQuartz.reset_cursor_spies()

    def controller(self, mode):
        cfg = replace(make_config(PAIRED_TOKEN), input_mode=mode)
        controller = make_controller(FakeClock(), cfg, cleanup=self.addCleanup)
        link = bring_up(controller)
        self.assertTrue(controller.set_redirecting(True))
        controller._link_message(link, {"type": "accept", "data": {
            "route": controller.owner.route, "inputs": mode}})
        drain(controller)
        return controller

    def test_keyboard_only_keeps_local_pointer_visible_unpinned_and_unforwarded(self):
        controller = self.controller("keyboard")
        self.assertTrue(controller.keyboard_redirecting)
        self.assertFalse(controller.pointer_redirecting)
        self.assertIsNone(controller.cursor_pin_point)
        self.assertNotIn(False, FakeQuartz.associate_calls)
        event = {FakeQuartz.kCGMouseEventDeltaX: 500, FakeQuartz.kCGMouseEventDeltaY: 0}
        self.assertIs(controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, event, None), event)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self.assertEqual(drain(controller), [])

    def test_mouse_only_keeps_keys_local_and_still_sends_mouse(self):
        controller = self.controller("mouse")
        event = {FakeQuartz.kCGKeyboardEventKeycode: 0, FakeQuartz.kCGKeyboardEventAutorepeat: 0,
                 "unicode": "a"}
        self.assertIs(controller._event_tap_callback(None, FakeQuartz.kCGEventKeyDown, event, None), event)
        self.assertEqual(drain(controller), [])
        movement = {FakeQuartz.kCGMouseEventDeltaX: 2, FakeQuartz.kCGMouseEventDeltaY: 3}
        self.assertIsNone(controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, movement, None))
        self.assertTrue(any(message["type"] == "mousemove" for message in drain(controller)))

    def test_received_split_session_bypasses_local_pointer_crossing(self):
        controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        controller.receiving = True
        controller.responder = SimpleNamespace(split_inputs=True)
        event = {FakeQuartz.kCGMouseEventDeltaX: 500, FakeQuartz.kCGMouseEventDeltaY: 0}
        with mock.patch.object(controller, "_crossing_ready") as ready:
            self.assertIs(controller._handle_local_mouse(FakeQuartz.kCGEventMouseMoved, event), event)
        ready.assert_not_called()

    def test_changing_mode_ends_outgoing_session_before_capture_changes(self):
        controller = self.controller("keyboard")
        controller.apply_settings(replace(controller.cfg, input_mode="mouse"))
        self.assertFalse(controller.redirecting)
        self.assertIsNone(controller.owner.on)
        self.assertEqual(controller.owner.input_mode, "mouse")

    def key(self, controller, down, text="a", repeat=False):
        event = {FakeQuartz.kCGKeyboardEventKeycode: 0, FakeQuartz.kCGKeyboardEventAutorepeat: int(repeat),
                 "unicode": text}
        kind = FakeQuartz.kCGEventKeyDown if down else FakeQuartz.kCGEventKeyUp
        return event, controller._event_tap_callback(None, kind, event, None)

    def process(self, controller):
        for message in drain(controller):
            controller._process_outbound(message)

    def take(self, controller, mode):
        controller.apply_settings(replace(controller.cfg, input_mode=mode))
        self.assertTrue(controller.set_redirecting(True))
        controller._link_message(controller._primary_link, {"type": "accept", "data": {
            "route": controller.owner.route, "inputs": mode}})

    def test_remote_key_release_stays_suppressed_after_mode_layout_and_ignore_change(self):
        controller = self.controller("keyboard")
        self.assertIsNone(self.key(controller, True, "A")[1])
        self.process(controller)
        self.take(controller, "mouse")
        controller.ignore_gate.configure(["key:0"])
        self.assertIsNone(self.key(controller, False, "a")[1])
        self.process(controller)
        self.assertNotIn(("key", "A"), controller.owner._swallow)

    def test_remote_button_release_stays_suppressed_when_pointer_becomes_local(self):
        controller = self.controller("mouse")
        event = {}
        self.assertIsNone(controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseDown, event, None))
        self.process(controller)
        self.take(controller, "keyboard")
        controller.ignore_gate.configure(["button:left"])
        self.assertIsNone(controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseUp, event, None))
        self.process(controller)
        self.assertNotIn(("button", "left"), controller.owner._swallow)

    def test_local_key_repeat_and_release_stay_local_after_keyboard_moves(self):
        controller = self.controller("mouse")
        event, result = self.key(controller, True, "A")
        self.assertIs(result, event)
        self.take(controller, "keyboard")
        event, result = self.key(controller, True, "a", repeat=True)
        self.assertIs(result, event)
        event, result = self.key(controller, False, "a")
        self.assertIs(result, event)
        self.assertEqual(drain(controller), [])
        self.assertIsNone(self.key(controller, True, "a")[1])
        self.assertIsNone(self.key(controller, False, "a")[1])

    def test_ignored_key_release_clears_gate_after_keyboard_becomes_local(self):
        controller = self.controller("keyboard")
        controller.ignore_gate.configure(["key:0"])
        event, result = self.key(controller, True)
        self.assertIs(result, event)
        self.take(controller, "mouse")
        controller.ignore_gate.configure([])
        event, result = self.key(controller, False)
        self.assertIs(result, event)
        self.take(controller, "keyboard")
        self.assertIsNone(self.key(controller, True)[1])
        self.assertIsNone(self.key(controller, False)[1])

    def test_ignored_key_origin_survives_a_full_mode_cycle_before_release(self):
        controller = self.controller("keyboard")
        controller.ignore_gate.configure(["key:0"])
        event, result = self.key(controller, True, "A")
        self.assertIs(result, event)
        self.take(controller, "mouse")
        self.take(controller, "keyboard")
        controller.ignore_gate.configure([])
        event, result = self.key(controller, False, "a")
        self.assertIs(result, event)
        self.assertEqual(drain(controller), [])
        self.assertIsNone(self.key(controller, True)[1])
        self.assertIsNone(self.key(controller, False)[1])

    def test_ignored_button_origin_survives_a_full_mode_cycle_before_release(self):
        controller = self.controller("mouse")
        controller.ignore_gate.configure(["button:left"])
        event = {}
        self.assertIs(controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseDown, event, None), event)
        self.take(controller, "keyboard")
        self.take(controller, "mouse")
        controller.ignore_gate.configure([])
        self.assertIs(controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseUp, event, None), event)
        self.assertEqual(drain(controller), [])
        self.assertIsNone(controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseDown, event, None))
        self.assertIsNone(controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseUp, event, None))

    def test_captured_key_release_returns_home_when_outbound_queue_is_full(self):
        controller = self.controller("keyboard")
        self.key(controller, True)
        self.process(controller)
        controller.outbound = queue.Queue(maxsize=1)
        controller.outbound.put_nowait({"type": "mousemove", "data": {"dx": 1, "dy": 0}})
        self.assertIsNone(self.key(controller, False)[1])
        self.assertFalse(controller.redirecting)
        self.assertIsNone(controller.owner.on)

    def test_captured_button_release_returns_home_when_outbound_queue_is_full(self):
        controller = self.controller("mouse")
        controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseDown, {}, None)
        self.process(controller)
        controller.outbound = queue.Queue(maxsize=1)
        controller.outbound.put_nowait({"type": "mousemove", "data": {"dx": 1, "dy": 0}})
        self.assertIsNone(controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseUp, {}, None))
        self.assertFalse(controller.redirecting)
        self.assertIsNone(controller.owner.on)

    def test_retained_release_queues_after_its_press_without_taking_owner_lock(self):
        controller = self.controller("keyboard")
        self.key(controller, True)
        controller.ignore_gate.reset()
        controller.ignore_gate.configure(["key:0"])

        class ForbiddenLock:
            def __enter__(self):
                raise AssertionError("The event tap took the owner lock")

            def __exit__(self, *_args):
                return False

        lock = controller._owner_lock
        controller._owner_lock = ForbiddenLock()
        try:
            self.assertIsNone(self.key(controller, False)[1])
        finally:
            controller._owner_lock = lock
        queued = drain(controller)
        self.assertEqual([message["type"] for message in queued], ["keydown", "keyup"])
        self.assertTrue(queued[1].get("_retained"))
        for message in queued:
            controller._process_outbound(message)
        self.assertEqual(controller.owner.pressed_keys, frozenset())
