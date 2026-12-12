"""Real scroll boundaries survive serialisation, backlog handling and native dispatch."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "win_app"))

from core import protocol, receiver
from core.tests.test_mac_key_repeat import load_injector, QuartzRecorder


class ScrollQuartz(QuartzRecorder):
    kCGScrollEventUnitPixel = 0
    kCGScrollWheelEventScrollPhase = 99
    kCGScrollWheelEventMomentumPhase = 123
    kCGScrollWheelEventIsContinuous = 88

    def CGEventCreateScrollWheelEvent(self, source, unit, count, y, x):
        return {"unit": unit, "y": y, "x": x}


class ScrollPhaseTests(unittest.TestCase):
    def test_phase_and_momentum_survive_wire_and_receiver(self):
        injector = load_injector()
        quartz = ScrollQuartz()
        injector.Quartz = quartz
        responder = receiver.LinkResponder(None, lambda: {}, status_callback=None, injector=injector)
        caps = {protocol.SCROLL_PHASES_CAPABILITY}
        link = SimpleNamespace(peer_platform="windows", pointer_gesture=[], caps=caps, own_caps=caps)
        for phase, momentum, dy in ((1, 0, 1.5), (2, 0, 2), (4, 0, 0), (0, 1, 3), (0, 2, 1), (0, 3, 0)):
            message = protocol.scroll_msg(dy, -1 if dy else 0, "pixel", 1, phase=phase, momentum=momentum)
            read = protocol.read_input(protocol.parse_message(protocol.dumps_message(message)))
            self.assertIsNotNone(read)
            responder._inject_locked(link, read)
            self.assertEqual(quartz.events[-1][99], phase)
            self.assertEqual(quartz.events[-1][123], momentum)
            self.assertEqual(quartz.events[-1][88], 1)
        self.assertEqual(len(quartz.events), 6)

    def test_boundaries_never_coalesce_away(self):
        for phase, momentum in ((1, 0), (4, 0), (8, 0), (128, 0), (0, 1), (0, 3)):
            boundary = protocol.scroll_msg(0, 0, "pixel", phase=phase, momentum=momentum)
            changed = protocol.scroll_msg(1, 0, "pixel", phase=2)
            self.assertIsNone(protocol.coalesce_scroll(boundary, changed))
            self.assertIsNone(protocol.coalesce_scroll(changed, boundary))

    def test_only_matching_continuation_phases_coalesce(self):
        first = protocol.scroll_msg(1.5, -2, "pixel", phase=2)
        second = protocol.scroll_msg(2.5, -1, "pixel", phase=2)
        self.assertEqual(protocol.coalesce_scroll(first, second), protocol.scroll_msg(4, -3, "pixel", phase=2))
        self.assertIsNone(protocol.coalesce_scroll(first, protocol.scroll_msg(1, 0, "pixel", momentum=2)))

    def test_reject_invalid_or_ambiguous_phases(self):
        for phase, momentum, mode in ((True, 0, "pixel"), (3, 0, "pixel"), (0, 4, "pixel"),
                                      (1, 1, "pixel"), (1, 0, "line")):
            message = {"type": protocol.MSG_SCROLL,
                       "data": {"dy": 1, "dx": 0, "mode": mode, "seq": 1, "phase": phase, "momentum": momentum}}
            self.assertIsNone(protocol.read_input(message))

    def test_ordinary_wheel_keeps_legacy_wire(self):
        self.assertEqual(protocol.scroll_msg(1), {"type": "scroll", "data": {"dy": 1, "dx": 0, "mode": "line"}})

    def test_phase_injection_requires_mutual_negotiation(self):
        calls = []
        injector = SimpleNamespace(inject_scroll=lambda *args: calls.append(("plain", args)),
                                   inject_scroll_phased=lambda *args: calls.append(("phased", args)))
        responder = receiver.LinkResponder(None, lambda: {}, status_callback=None, injector=injector)
        cap = {protocol.SCROLL_PHASES_CAPABILITY}
        for own, peer in ((cap, ()), ((), cap), ((), ())):
            link = SimpleNamespace(peer_platform="windows", pointer_gesture=[], caps=peer, own_caps=own)
            responder._inject_locked(link, protocol.read_input(protocol.scroll_msg(2, 1, "pixel", 1, phase=1)))
        self.assertEqual(calls, [("plain", (2, 1, "pixel"))] * 3)

    def test_link_loss_cancels_injected_scroll_or_momentum(self):
        for phase, momentum, final_phase, final_momentum in ((1, 0, 8, 0), (0, 1, 0, 3)):
            injector = load_injector()
            quartz = ScrollQuartz()
            injector.Quartz = quartz
            injector.inject_scroll_phased(3, 0, phase, momentum)
            injector.release_all()
            self.assertEqual(quartz.events[-1][99], final_phase)
            self.assertEqual(quartz.events[-1][123], final_momentum)
            self.assertEqual(len(quartz.events), 2)
            injector.release_all()
            self.assertEqual(len(quartz.events), 2)


if __name__ == "__main__":
    unittest.main()
