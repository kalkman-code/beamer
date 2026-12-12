"""Construct native scroll events; never post an event or open a window."""

import os
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from core import protocol, receiver
from core.tests import test_linux_accents as accents
from core.tests.test_mac_key_repeat import load_injector
import capture_win


@unittest.skipUnless(sys.platform == "darwin", "constructs native Core Graphics events")
class ScrollEventFieldsTests(unittest.TestCase):
    def setUp(self):
        import Quartz
        self.quartz = Quartz
        self.injector = load_injector()
        self.injector.Quartz = Quartz
        self.events = []
        self.enterContext(patch.object(Quartz, "CGEventPost", side_effect=lambda tap, event: self.events.append(event)))
        self.responder = receiver.LinkResponder(None, lambda: {}, status_callback=None, injector=self.injector)
        self.link = SimpleNamespace(peer_platform="windows", pointer_gesture=[])

    def deliver_wheel(self, message, delta):
        sender = accents.AccentTests.link_sender()
        _, dy, dx = capture_win.mouse_event(message, (delta & 0xffff) << 16)
        self.assertTrue(sender.on_wheel(dy, dx))
        for wire in accents.AccentTests.messages(sender):
            self.responder._inject_locked(self.link, wire)

    def field(self, event, name):
        return self.quartz.CGEventGetDoubleValueField(event, getattr(self.quartz, name))

    def int_field(self, event, name):
        return self.quartz.CGEventGetIntegerValueField(event, getattr(self.quartz, name))

    def test_windows_wheel_reaches_native_line_point_and_fixed_point_fields(self):
        for message, delta, axis, expected in ((capture_win.WM_MOUSEWHEEL, 120, 1, 3),
                                               (capture_win.WM_MOUSEWHEEL, -120, 1, -3),
                                               (capture_win.WM_MOUSEHWHEEL, 120, 2, -3),
                                               (capture_win.WM_MOUSEHWHEEL, -120, 2, 3)):
            with self.subTest(message=message, delta=delta):
                self.events.clear()
                self.deliver_wheel(message, delta)
                self.assertEqual(len(self.events), 1)
                event = self.events[0]
                self.assertEqual(self.field(event, f"kCGScrollWheelEventDeltaAxis{axis}"), expected)
                self.assertEqual(self.field(event, f"kCGScrollWheelEventFixedPtDeltaAxis{axis}"), expected)
                self.assertGreater(self.field(event, f"kCGScrollWheelEventPointDeltaAxis{axis}") * expected, 0)
                self.assertEqual(self.field(event, "kCGScrollWheelEventIsContinuous"), 0)
                self.assertEqual(self.field(event, "kCGScrollWheelEventScrollPhase"), 0)
                self.assertEqual(self.field(event, "kCGScrollWheelEventMomentumPhase"), 0)
                self.assertEqual(self.int_field(event, "kCGEventSourceUserData"), 0)
                self.assertEqual(self.int_field(event, "kCGEventSourceUnixProcessID"), os.getpid())

    def test_small_windows_wheel_deltas_accumulate_before_native_construction(self):
        for _ in range(8):
            self.deliver_wheel(capture_win.WM_MOUSEWHEEL, 15)
        self.assertEqual(sum(self.field(event, "kCGScrollWheelEventDeltaAxis1") for event in self.events), 3)

    def test_pixel_scroll_keeps_continuous_units_without_claiming_trackpad_phases(self):
        message = protocol.scroll_msg(7, -4, "pixel")
        message["data"]["seq"] = 1
        self.responder._inject_locked(self.link, protocol.read_input(protocol.parse_message(protocol.dumps_message(message))))
        event = self.events[0]
        self.assertEqual(self.field(event, "kCGScrollWheelEventIsContinuous"), 1)
        self.assertEqual(self.field(event, "kCGScrollWheelEventPointDeltaAxis1"), 7)
        self.assertEqual(self.field(event, "kCGScrollWheelEventPointDeltaAxis2"), -4)
        self.assertEqual(self.field(event, "kCGScrollWheelEventScrollPhase"), 0)
        self.assertEqual(self.field(event, "kCGScrollWheelEventMomentumPhase"), 0)

    def test_negotiated_trackpad_phase_and_zero_motion_end_are_native(self):
        cap = {protocol.SCROLL_PHASES_CAPABILITY}
        self.link.caps = self.link.own_caps = cap
        for phase, momentum, dy in ((1, 0, 7), (2, 0, 4), (4, 0, 0),
                                     (0, 1, 3), (0, 2, 1), (0, 3, 0)):
            message = protocol.scroll_msg(dy, -2 if dy else 0, "pixel", 1, phase=phase, momentum=momentum)
            self.responder._inject_locked(self.link, protocol.read_input(message))
            event = self.events[-1]
            self.assertEqual(self.field(event, "kCGScrollWheelEventScrollPhase"), phase)
            self.assertEqual(self.field(event, "kCGScrollWheelEventMomentumPhase"), momentum)
            self.assertEqual(self.field(event, "kCGScrollWheelEventIsContinuous"), 1)
            self.assertEqual(self.int_field(event, "kCGEventSourceUserData"), 0)
            self.assertEqual(self.int_field(event, "kCGEventSourceUnixProcessID"), os.getpid())
        self.assertEqual(len(self.events), 6)


if __name__ == "__main__":
    unittest.main()
