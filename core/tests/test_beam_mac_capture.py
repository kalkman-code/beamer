import unittest

from mac_app.beam_capture import BeamInputEvent, BeamInputResult, BeamMacCapture, CaptureDisposition
from core.beam_gestures import CaptureContext, GateEvent


class BeamMacCaptureTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.context = CaptureContext("source", "destination", 1, 4, (400.0, 300.0))
        self.capture = BeamMacCapture(clock=lambda: self.now)
        self.capture.configure("button", 3, enabled=True)

    def send(self, kind, identifier=None, down=None, point=None, **kwargs):
        return self.capture.handle(
            BeamInputEvent(kind, identifier, down, point, **kwargs),
            context=self.context,
            held_inputs=(),
            now=self.now,
        )

    def bridge_send(self, kind, identifier=None, down=None, point=None, **kwargs):
        event = BeamInputEvent(kind, identifier, down, point, **kwargs)
        if not self.capture.should_filter(event):
            return BeamInputResult(CaptureDisposition.PASS)
        return self.capture.handle(
            event,
            context=self.context,
            held_inputs=self.capture.held_inputs,
            now=self.now,
        )

    def test_dedicated_button_captures_trace_and_consumes_trigger_pair(self):
        self.assertEqual(self.send("button", 3, True).disposition, CaptureDisposition.CONSUME)
        for point in ((450, 304), (472, 322), (476, 350), (459, 372), (430, 378),
                      (406, 361), (399, 333), (410, 309), (435, 300), (450, 304)):
            self.now += 0.02
            result = self.send("move", point=point)
            self.assertEqual(result.disposition, CaptureDisposition.CONSUME)
        self.now += 0.02
        result = self.send("button", 3, False)
        self.assertEqual(result.disposition, CaptureDisposition.CONSUME)
        self.assertEqual(result.capture.event, GateEvent.RECOGNISED)
        self.assertEqual(result.capture.shape, "circle")

    def test_deferred_release_freezes_trace_until_worker_recognises_it(self):
        self.send("button", 3, True)
        points = ((450, 304), (472, 322), (476, 350), (459, 372), (430, 378),
                  (406, 361), (399, 333), (410, 309), (435, 300), (450, 304))
        for point in points:
            self.now += 0.02
            self.send("move", point=point)
        self.now += 0.02
        released = self.capture.handle(
            BeamInputEvent("button", 3, False), context=self.context,
            held_inputs=(), now=self.now, defer_completion=True,
        )
        self.assertTrue(released.release_pending)
        self.now += 0.01
        self.assertEqual(self.send("move", point=(900, 700)).disposition, CaptureDisposition.CONSUME)
        self.now += 0.01
        result = self.capture.finish(now=self.now)
        self.assertEqual(result.event, GateEvent.RECOGNISED)
        self.assertEqual(result.shape, "circle")

    def test_second_input_cancels_and_is_not_replayed(self):
        self.send("button", 3, True)
        result = self.send("key", 0x00, True)
        self.assertEqual(result.disposition, CaptureDisposition.CONSUME)
        self.assertEqual(result.capture.event, GateEvent.CANCELLED)
        self.now += 0.01
        self.assertEqual(self.send("key", 0x00, False).disposition, CaptureDisposition.CONSUME)

    def test_drag_prevents_capture_from_arming(self):
        result = self.capture.handle(
            BeamInputEvent("button", 3, True), context=self.context,
            held_inputs=(), dragging=True, now=self.now,
        )
        self.assertEqual(result.disposition, CaptureDisposition.PASS)
        self.assertFalse(self.capture.gate.is_active)

    def test_trigger_is_swallowed_when_another_input_prevents_arming(self):
        result = self.capture.handle(
            BeamInputEvent("button", 3, True), context=self.context,
            held_inputs=("key:0",), now=self.now,
        )
        self.assertEqual(result.disposition, CaptureDisposition.CONSUME)
        self.assertEqual(result.capture.event, GateEvent.CANCELLED)
        released = self.send("button", 3, False)
        self.assertEqual(released.disposition, CaptureDisposition.CONSUME)

    def test_trigger_is_swallowed_while_waiting_for_neutral_rearm(self):
        self.send("button", 3, True)
        self.now += 0.01
        self.send("button", 3, False)
        self.assertTrue(self.capture.gate.needs_rearm)
        result = self.send("button", 3, True)
        self.assertEqual(result.disposition, CaptureDisposition.CONSUME)
        self.assertEqual(result.capture.event, GateEvent.IGNORED)
        released = self.send("button", 3, False)
        self.assertEqual(released.disposition, CaptureDisposition.CONSUME)

    def test_disabled_trigger_is_passed_to_the_application(self):
        self.capture.configure("button", 3, enabled=False)
        self.assertEqual(self.send("button", 3, True).disposition, CaptureDisposition.PASS)

    def test_modifier_release_while_disabled_clears_held_state_for_next_gesture(self):
        modifier_down = self.bridge_send("key", 0x38, True)
        self.assertEqual(modifier_down.disposition, CaptureDisposition.PASS)
        self.assertIn("key:56", self.capture.held_inputs)

        self.capture.configure("button", 3, enabled=False)
        modifier_up = self.bridge_send("key", 0x38, False)
        self.assertEqual(modifier_up.disposition, CaptureDisposition.PASS)
        self.assertNotIn("key:56", self.capture.held_inputs)

        self.capture.configure("button", 3, enabled=True)
        trigger = self.bridge_send("button", 3, True)
        self.assertEqual(trigger.disposition, CaptureDisposition.CONSUME)
        self.assertEqual(trigger.capture.event, GateEvent.ARMED)

    def test_swallowed_second_input_release_is_consumed_while_disabled(self):
        self.assertEqual(self.bridge_send("button", 3, True).capture.event, GateEvent.ARMED)
        second_down = self.bridge_send("key", 0x00, True)
        self.assertEqual(second_down.disposition, CaptureDisposition.CONSUME)
        self.assertEqual(second_down.capture.event, GateEvent.CANCELLED)

        self.capture.configure("button", 3, enabled=False)
        second_up = self.bridge_send("key", 0x00, False)
        self.assertEqual(second_up.disposition, CaptureDisposition.CONSUME)
        self.assertNotIn("key:0", self.capture.held_inputs)
        self.assertFalse(self.capture.should_filter(BeamInputEvent("key", 0x00, True)))

        self.assertEqual(self.bridge_send("key", 0x00, True).disposition, CaptureDisposition.PASS)
        self.assertEqual(self.bridge_send("key", 0x00, False).disposition, CaptureDisposition.PASS)

    def test_modifier_held_across_disable_and_reenable_still_prevents_gesture(self):
        modifier_down = self.bridge_send("key", 0x38, True)
        self.assertEqual(modifier_down.disposition, CaptureDisposition.PASS)
        self.assertIn("key:56", self.capture.held_inputs)

        self.capture.configure("button", 3, enabled=False)
        self.capture.configure("button", 3, enabled=True)
        trigger = self.bridge_send("button", 3, True)
        self.assertEqual(trigger.disposition, CaptureDisposition.CONSUME)
        self.assertEqual(trigger.capture.event, GateEvent.CANCELLED)

    def test_trigger_must_be_a_dedicated_button_or_nonreserved_key(self):
        with self.assertRaises(ValueError):
            self.capture.configure("button", 0, enabled=True)
        with self.assertRaises(ValueError):
            self.capture.configure("key", 0x35, enabled=True)
        with self.assertRaises(ValueError):
            self.capture.configure("key", 0x3D, enabled=True, switch_keycode=0x3D)

    def test_escape_cancels_without_becoming_a_second_capture_event(self):
        self.send("button", 3, True)
        result = self.send("escape", 0x35, True)
        self.assertEqual(result.disposition, CaptureDisposition.PASS)
        self.assertEqual(result.capture.event, GateEvent.CANCELLED)
        self.now += 0.01
        self.assertEqual(self.send("button", 3, False).disposition, CaptureDisposition.CONSUME)

    def test_route_change_cancels_and_still_swallows_trigger_release(self):
        self.send("button", 3, True)
        changed = CaptureContext("source", "other-destination", 2, 4, (400.0, 300.0))
        self.assertEqual(self.capture.context_changed(changed), GateEvent.CANCELLED)
        self.now += 0.01
        result = self.capture.handle(
            BeamInputEvent("button", 3, False), context=changed,
            held_inputs=(), now=self.now,
        )
        self.assertEqual(result.disposition, CaptureDisposition.CONSUME)

    def test_non_trigger_drag_cancels_active_capture(self):
        self.send("button", 3, True)
        result = self.send("drag", point=(420, 310))
        self.assertEqual(result.disposition, CaptureDisposition.CONSUME)
        self.assertEqual(result.capture.event, GateEvent.CANCELLED)

    def test_timeout_cancels_on_worker_and_swallows_late_trigger_release(self):
        self.send("button", 3, True)
        self.now = 6.1
        result = self.capture.expire(now=self.now)
        self.assertEqual(result.event, GateEvent.CANCELLED)
        released = self.send("button", 3, False)
        self.assertEqual(released.disposition, CaptureDisposition.CONSUME)


if __name__ == "__main__":
    unittest.main()
