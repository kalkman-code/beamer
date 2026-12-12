"""Captured trackpad boundaries use real Quartz fields, without posting any input."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "mac_app"), str(ROOT / "mac_app/tests")]

from bridge import KVMController, QuartzEventTranslator
from bridge_fakes import FakeClipboard, FakeClock, FakeQuartz, make_config, quiet_logger, redirect_to, stop_controller
from fake_link import FakeLink, bring_up
from core import protocol


class CapturedScrollPhases(unittest.TestCase):
    def setUp(self):
        self.translator = QuartzEventTranslator(FakeQuartz)

    def feed(self, phase=0, momentum=0, dy=0, dx=0, *, phases=True):
        q = FakeQuartz
        event = {q.kCGScrollWheelEventIsContinuous: 1, q.kCGScrollWheelEventPointDeltaAxis1: dy,
                 q.kCGScrollWheelEventPointDeltaAxis2: dx,
                 q.kCGScrollWheelEventScrollPhase: phase, q.kCGScrollWheelEventMomentumPhase: momentum}
        return self.translator.mouse_messages(q.kCGEventScrollWheel, event, phases=phases)

    def test_capture_preserves_zero_motion_end_and_momentum_end(self):
        actual = []
        for phase, momentum, dy in ((1, 0, 3.5), (2, 0, 1), (4, 0, 0),
                                     (0, 1, 2), (0, 2, 1), (0, 3, 0)):
            actual.extend(self.feed(phase, momentum, dy))
        self.assertEqual(actual, [
            protocol.scroll_msg(3.5, 0, "pixel", phase=1),
            protocol.scroll_msg(1, 0, "pixel", phase=2),
            protocol.scroll_msg(0, 0, "pixel", phase=4),
            protocol.scroll_msg(2, 0, "pixel", momentum=1),
            protocol.scroll_msg(1, 0, "pixel", momentum=2),
            protocol.scroll_msg(0, 0, "pixel", momentum=3),
        ])

    def test_cancel_is_delivered_but_later_momentum_is_not(self):
        self.assertEqual(self.feed(1, dy=4), [protocol.scroll_msg(4, 0, "pixel", phase=1)])
        self.assertEqual(self.feed(8), [protocol.scroll_msg(0, 0, "pixel", phase=8)])
        self.assertEqual(self.feed(momentum=1, dy=8), [])

    def test_legacy_peer_keeps_unphased_scroll_and_no_zero_boundaries(self):
        self.assertEqual(self.feed(1, dy=4, phases=False), [protocol.scroll_msg(4, 0, "pixel")])
        self.assertEqual(self.feed(4, phases=False), [])

    def test_late_peer_change_strips_phase_before_legacy_delivery(self):
        message = protocol.scroll_msg(4, -2, "pixel", phase=1)
        cap = protocol.SCROLL_PHASES_CAPABILITY
        for own, peer in (([cap], []), ([], [cap]), ([], [])):
            link = SimpleNamespace(caps=peer, _own_caps=own)
            self.assertEqual(KVMController._for_peer(None, message, link), protocol.scroll_msg(4, -2, "pixel"))
        link = SimpleNamespace(caps=[cap], _own_caps=[cap])
        self.assertEqual(KVMController._for_peer(None, message, link), message)

    def test_event_tap_keeps_pending_momentum_before_its_end(self):
        controller = KVMController(make_config(), quartz=FakeQuartz, clock=FakeClock(),
                                   clipboard=FakeClipboard(), link_factory=FakeLink, logger=quiet_logger(),
                                   desktop_bounds=lambda: (0, 0, 1920, 1080))
        self.addCleanup(stop_controller, controller)
        link = bring_up(controller)
        redirect_to(controller, link.peer_id)
        link.caps = frozenset((*link.caps, protocol.SCROLL_PHASES_CAPABILITY))
        link._own_caps = frozenset({protocol.SCROLL_PHASES_CAPABILITY})
        while not controller.outbound.empty():
            controller.outbound.get_nowait()
        q = FakeQuartz
        for momentum, dy in ((1, 4), (2, 2), (3, 0)):
            event = {q.kCGScrollWheelEventIsContinuous: 1, q.kCGScrollWheelEventMomentumPhase: momentum,
                     q.kCGScrollWheelEventPointDeltaAxis1: dy}
            self.assertIsNone(controller._event_tap_callback(None, q.kCGEventScrollWheel, event, None))
        actual = []
        while not controller.outbound.empty():
            actual.append(controller.outbound.get_nowait())
        self.assertEqual(actual, [protocol.scroll_msg(4, 0, "pixel", momentum=1),
                                  protocol.scroll_msg(2, 0, "pixel", momentum=2),
                                  protocol.scroll_msg(0, 0, "pixel", momentum=3)])


if __name__ == "__main__":
    unittest.main()
