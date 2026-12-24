"""Plan and replay gestures against an inert user32 seam, without desktop input."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import touchpad_injector as touchpad
from core.tests import waiting


class TouchpadTests(unittest.TestCase):
    def test_swipe_plans_preserve_finger_spacing_and_direction(self):
        for fingers in (1, 3, 5):
            for direction, distance in touchpad._DISTANCE.items():
                with self.subTest(fingers=fingers, direction=direction):
                    frames = touchpad.contact_frames(fingers, direction)
                    self.assertEqual(len(frames), touchpad.SWIPE_STEPS + 1)
                    for frame in frames:
                        self.assertEqual(len(frame), fingers)
                        self.assertTrue(all(0 <= x <= touchpad.PAD_WIDTH and
                                            0 <= y <= touchpad.PAD_HEIGHT for x, y in frame))
                        self.assertTrue(all(frame[i + 1][0] - frame[i][0] == touchpad.FINGER_SPACING
                                            for i in range(fingers - 1)))
                    self.assertEqual(tuple(frames[-1][0][i] - frames[0][0][i] for i in (0, 1)), distance)

    def test_replay_lifts_every_contact_with_increasing_timestamps(self):
        recorded = []
        def inject(device, contacts, count):
            recorded.append([(item.touchInfo.pointerInfo.dwTime,
                              item.touchInfo.pointerInfo.pointerFlags,
                              item.touchInfo.pointerInfo.ptHimetricLocation.x,
                              item.touchInfo.pointerInfo.ptHimetricLocation.y)
                             for item in contacts[:count]])
            self.assertEqual(device, 42)
            return 1
        user32 = SimpleNamespace(InjectSyntheticPointerInput=inject)
        with patch.object(touchpad, "_get_device", return_value=42), \
                patch.object(touchpad, "_load", return_value=user32), patch.object(touchpad.time, "sleep"):
            self.assertTrue(touchpad.swipe(3, "left"))
        self.assertEqual(len(recorded), touchpad.SWIPE_STEPS + 2)
        self.assertTrue(all(frame[0][1] & touchpad.POINTER_FLAG_INCONTACT for frame in recorded[:-1]))
        self.assertTrue(all(not item[1] & touchpad.POINTER_FLAG_INCONTACT for item in recorded[-1]))
        self.assertEqual([frame[0][0] for frame in recorded], sorted({frame[0][0] for frame in recorded}))
        self.assertEqual([item[2:] for item in recorded[-1]], touchpad.contact_frames(3, "left")[-1])

    def test_invalid_request_or_missing_device_never_injects(self):
        with patch.object(touchpad, "_get_device", return_value=None) as device, \
                patch.object(touchpad, "_load") as load:
            for fingers, direction in ((0, "up"), (6, "up"), (3, "diagonal")):
                self.assertFalse(touchpad.swipe(fingers, direction))
            device.assert_not_called()
            self.assertFalse(touchpad.swipe(3, "up"))
            load.assert_not_called()

    def test_refused_injection_returns_fallback_status(self):
        user32 = SimpleNamespace(InjectSyntheticPointerInput=Mock(return_value=0))
        with patch.object(touchpad, "_get_device", return_value=42), \
                patch.object(touchpad, "_load", return_value=user32), \
                patch.object(touchpad.ctypes, "get_last_error", return_value=5, create=True), \
                self.assertLogs(touchpad.LOGGER, level="WARNING") as logged:
            self.assertFalse(touchpad.swipe(4, "right"))
        self.assertEqual(user32.InjectSyntheticPointerInput.call_count, 1)
        self.assertEqual(
            [(record.name, record.levelname, record.msg, len(record.args), record.exc_info)
             for record in logged.records],
            [("Beamer", "WARNING", "Touchpad swipe injection failed: %s", 1, None)])
        error = logged.records[0].args[0]
        self.assertIsInstance(error, OSError)
        self.assertEqual((error.errno, error.strerror), (5, "InjectSyntheticPointerInput failed"))

    def test_device_creation_requests_gesture_only_and_is_cached(self):
        params = []
        def create(value):
            params.append(value._obj)
            return 42
        with patch.object(touchpad, "_device", None), patch.object(touchpad, "_unavailable", False), \
                patch.object(touchpad, "_load", return_value=SimpleNamespace(CreateSyntheticPointerDevice2=create)):
            self.assertEqual(touchpad._get_device(), 42)
            self.assertEqual(touchpad._get_device(), 42)
        self.assertEqual(len(params), 1)
        self.assertTrue(params[0].options & touchpad.SDCO_TOUCHPAD_GESTURE_ONLY)
        self.assertEqual(params[0].maxCount, touchpad.MAX_CONTACTS)

    def test_missing_api_is_latched_without_retrying_native_creation(self):
        error = AttributeError("API absent")
        with patch.object(touchpad, "_device", None), patch.object(touchpad, "_unavailable", False), \
                patch.object(touchpad, "_load", side_effect=error) as load, \
                self.assertLogs(touchpad.LOGGER, level="WARNING") as logged:
            self.assertIsNone(touchpad._get_device())
            self.assertIsNone(touchpad._get_device())
        load.assert_called_once()
        self.assertEqual(
            [(record.name, record.levelname, record.msg, record.args, record.exc_info)
             for record in logged.records],
            [("Beamer", "WARNING", "Synthetic touchpad unavailable; gestures fall back to shortcuts: %s",
              (error,), None)])

    def test_swipe_async_serializes_swipes_off_the_caller_thread(self):
        import threading

        active = 0
        max_active = 0
        order = []
        gate = threading.Event()
        done = threading.Event()

        def fake_swipe(fingers, direction):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            order.append((fingers, direction))
            if len(order) == 1:
                gate.wait(waiting.HANG_SECONDS)
            active -= 1
            if len(order) == 2:
                done.set()
            return True

        with patch.object(touchpad, "_unavailable", False), \
                patch.object(touchpad, "swipe", side_effect=fake_swipe):
            self.assertTrue(touchpad.swipe_async(3, "up"))
            self.assertTrue(touchpad.swipe_async(4, "left"))
            gate.set()
            self.assertTrue(waiting.happened(done))
        self.assertEqual(order, [(3, "up"), (4, "left")])
        self.assertEqual(max_active, 1)

    def test_swipe_async_returns_false_immediately_when_unavailable_or_invalid(self):
        with patch.object(touchpad, "_unavailable", True):
            self.assertFalse(touchpad.swipe_async(3, "up"))
        with patch.object(touchpad, "_unavailable", False):
            self.assertFalse(touchpad.swipe_async(0, "up"))
            self.assertFalse(touchpad.swipe_async(3, "diagonal"))
