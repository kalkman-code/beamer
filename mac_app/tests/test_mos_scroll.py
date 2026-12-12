"""Windows wheel, real CGEvent construction and synthetic Mos replay; no desktop input."""

import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "mac_app"), str(ROOT / "mac_app" / "tests"),
                str(ROOT / "win_app"), str(ROOT)]

from core import protocol, receiver
from core.tests import test_linux_accents as accents
from core.tests.test_mac_key_repeat import load_injector
import capture_win
sys.path[:0] = [str(ROOT / "mac_app"), str(ROOT / "mac_app" / "tests")]
from bridge import KVMController, QuartzEventTranslator
from bridge_fakes import FakeClipboard, FakeClock, FakeQuartz, make_config, quiet_logger, redirect_to, stop_controller
from fake_link import FakeLink
from mos_scroll_harness import Frame, MOS_MARK, MosPoster, callback_event, fields


@unittest.skipUnless(sys.platform == "darwin", "constructs native Core Graphics scroll events")
class MosScrollTests(unittest.TestCase):
    def setUp(self):
        import Quartz
        self.q = Quartz
        self.injector = load_injector()
        self.injector.Quartz = Quartz
        self.events = []
        self.trace = []
        self.enterContext(patch.object(Quartz, "CGEventPost", side_effect=self.record_post))
        for name in ("CGEventPostToPid", "CGEventTapPostEvent", "CGEventTapCreate",
                     "CGWarpMouseCursorPosition", "CGAssociateMouseAndMouseCursorPosition"):
            self.enterContext(patch.object(Quartz, name, side_effect=AssertionError("live input forbidden")))
        self.responder = receiver.LinkResponder(None, lambda: {}, status_callback=None, injector=self.injector)
        self.link = SimpleNamespace(peer_platform="windows", pointer_gesture=[])
        self.controller = KVMController(make_config(), quartz=FakeQuartz, clock=FakeClock(),
            clipboard=FakeClipboard(), link_factory=FakeLink, logger=quiet_logger(),
            desktop_bounds=lambda: (0, 0, 1920, 1080))
        self.addCleanup(stop_controller, self.controller)
        self.controller.receiving = True
        self.addCleanup(self.controller.stop_event.set)

    def tearDown(self):
        output = os.environ.get("BEAMER_MOS_TRACE")
        if output:
            with Path(output).open("a") as stream:
                stream.write(json.dumps({"test": self.id(), "trace": self.trace}) + "\n")

    def record_post(self, tap, event):
        self.assertEqual(tap, self.q.kCGHIDEventTap)
        self.events.append(event)
        self.trace.append({"boundary": "beamer-pre-post", "fields": fields(self.q, event)})

    def wheel(self, message=capture_win.WM_MOUSEWHEEL, delta=120):
        sender = accents.AccentTests.link_sender()
        _, dy, dx = capture_win.mouse_event(message, (delta & 0xffff) << 16)
        self.assertTrue(sender.on_wheel(dy, dx))
        for wire in accents.AccentTests.messages(sender):
            self.trace.append({"boundary": "wire", "message": wire})
            self.responder._inject_locked(self.link, wire)
        return self.events[-1] if self.events else None

    def callback(self, event):
        surrogate = callback_event(self.q, FakeQuartz, event)
        result = self.controller._event_tap_callback(None, FakeQuartz.kCGEventScrollWheel, surrogate, None)
        self.assertIs(result, surrogate)
        self.assertTrue(self.controller.outbound.empty())
        self.trace.append({"boundary": "beamer-session-callback", "returned": "event",
                           "injected": self.controller._was_injected(surrogate)})

    def test_smoothing_off_preserves_both_signed_axes_and_beamer_marker(self):
        for message, delta, axis, expected in ((capture_win.WM_MOUSEWHEEL, 120, 1, 3),
                (capture_win.WM_MOUSEWHEEL, -120, 1, -3),
                (capture_win.WM_MOUSEHWHEEL, 120, 2, -3),
                (capture_win.WM_MOUSEHWHEEL, -120, 2, 3)):
            with self.subTest(message=message, delta=delta):
                event = self.wheel(message, delta)
                snapshot = fields(self.q, event)
                self.assertEqual(snapshot[f"kCGScrollWheelEventDeltaAxis{axis}"], expected)
                self.assertEqual(snapshot["kCGScrollWheelEventIsContinuous"], 0)
                self.assertEqual(snapshot["kCGEventSourceUserData"], 0)
                self.assertEqual(snapshot["kCGEventSourceUnixProcessID"], os.getpid())
                self.assertTrue(self.controller._was_injected(callback_event(self.q, FakeQuartz, event)))
                self.callback(event)

    def test_beamer_scroll_tap_runs_after_mos_can_consume_the_wheel(self):
        class TapQuartz(FakeQuartz):
            kCGSessionEventTap = 1
            kCGHeadInsertEventTap = 0
            kCGTailAppendEventTap = 1
            kCGEventTapOptionDefault = 0
            kCFRunLoopCommonModes = 0

            def __init__(self):
                self.tap_calls = []

            def CGEventMaskBit(self, event_type):
                return 1 << event_type

            def CGEventTapCreate(self, *args):
                self.tap_calls.append(args)
                return "tap"

            @staticmethod
            def CFMachPortCreateRunLoopSource(*args):
                return "source"

            @staticmethod
            def CFRunLoopGetCurrent():
                return "run-loop"

            @staticmethod
            def CFRunLoopAddSource(*args):
                pass

            @staticmethod
            def CGEventTapEnable(*args):
                pass

            @staticmethod
            def CFRunLoopRun():
                pass

        quartz = TapQuartz()
        controller = KVMController(make_config(), quartz=quartz, clock=FakeClock(),
            clipboard=FakeClipboard(), link_factory=FakeLink, logger=quiet_logger(),
            desktop_bounds=lambda: (0, 0, 1920, 1080))
        self.addCleanup(stop_controller, controller)
        controller._drag19_install_annotated_tap = lambda _run_loop: None
        controller.stop_event.set()
        controller._input_thread_entry()
        self.assertEqual(len(quartz.tap_calls), 1)
        self.assertEqual(quartz.tap_calls[0][1], quartz.kCGTailAppendEventTap)

    def test_legacy_replay_keeps_beamer_identity_through_receiving_and_later_redirection(self):
        event = self.wheel()
        poster = MosPoster(self.q, event, version="3.5.0")
        for state in ("receiving", "home", "redirecting"):
            self.controller.receiving = state == "receiving"
            if state == "redirecting":
                redirect_to(self.controller)
            replay = poster.post(Frame(2, -1), lambda e, route, pid: self.callback(e))
            snapshot = fields(self.q, replay)
            self.assertEqual(snapshot["kCGEventSourceUserData"], 0)
            self.assertEqual(snapshot["kCGEventSourceUnixProcessID"], os.getpid())
            self.assertEqual(snapshot["kCGScrollWheelEventFixedPtDeltaAxis1"], 0)
            self.assertEqual(snapshot["kCGScrollWheelEventPointDeltaAxis1"], 2)
        self.assertEqual([step["destination"] for step in poster.trace], ["tap-proxy"] * 3)
        self.trace.extend(poster.trace)

    def test_modern_frames_reach_two_synthetic_targets_with_and_without_trackpad_phases(self):
        for pid in (101, 202):
            for trackpad in (False, True):
                with self.subTest(target=pid, trackpad=trackpad):
                    event = self.wheel()
                    self.q.CGEventSetIntegerValueField(event, self.q.kCGEventTargetUnixProcessID, pid)
                    poster = MosPoster(self.q, event, version="4.2.1", simulate_trackpad=trackpad)
                    received = []
                    for frame in (Frame(12, -6, 1), Frame(4, -2, 2),
                                  Frame(2, -1, 0, 1), Frame(0, 0, 0, 3)):
                        poster.post(frame, lambda e, route, target: received.append((fields(self.q, e), route, target)))
                    self.assertEqual([(route, target) for _, route, target in received], [("pid", pid)] * 4)
                    self.assertEqual(sum(s["kCGScrollWheelEventPointDeltaAxis1"] for s, _, _ in received), 18)
                    self.assertEqual(sum(s["kCGScrollWheelEventPointDeltaAxis2"] for s, _, _ in received), -9)
                    self.assertEqual([s["kCGScrollWheelEventScrollPhase"] for s, _, _ in received],
                                     [1, 2, 0, 0] if trackpad else [0, 0, 0, 0])
                    self.assertEqual([s["kCGScrollWheelEventMomentumPhase"] for s, _, _ in received],
                                     [0, 0, 1, 3] if trackpad else [0, 0, 0, 0])
                    self.assertTrue(all(s["kCGScrollWheelEventIsContinuous"] == 1 for s, _, _ in received))
                    self.trace.extend(poster.trace)

    def test_modern_mos_frames_are_forwarded_to_the_peer_after_the_source_tap(self):
        self.controller.receiving = False
        redirect_to(self.controller)
        source = self.q.CGEventCreateScrollWheelEvent(None, self.q.kCGScrollEventUnitLine, 2, 1, 0)
        self.q.CGEventSetIntegerValueField(source, self.q.kCGEventTargetUnixProcessID, 101)
        poster = MosPoster(self.q, source, version="4.2.1")
        frames = []
        for frame in (Frame(2, -1), Frame(1, 0)):
            poster.post(frame, lambda event, _route, _pid: frames.append(event))
        results = []
        for frame in frames:
            surrogate = callback_event(self.q, FakeQuartz, frame)
            results.append(self.controller._event_tap_callback(
                None, FakeQuartz.kCGEventScrollWheel, surrogate, None))
        messages = list(self.controller.outbound.queue)
        self.assertEqual(results, [None, None])
        self.assertEqual([(message["type"], message["data"]["dy"], message["data"]["dx"])
                          for message in messages],
                         [(protocol.MSG_SCROLL, 2, -1), (protocol.MSG_SCROLL, 1, 0)])

    def test_modern_missing_target_stays_an_explicit_unqualified_boundary(self):
        event = self.wheel()
        self.q.CGEventSetIntegerValueField(event, self.q.kCGEventTargetUnixProcessID, 0)
        poster = MosPoster(self.q, event, version="4.2.1")
        received = []
        self.assertIsNone(poster.post(Frame(1, 0), lambda *args: received.append(args)))
        self.assertEqual(received, [])
        self.assertEqual(poster.trace, [{"boundary": "mos-no-target", "target_pid": 0}])
        self.trace.extend(poster.trace)

    def test_mos_marked_frames_pass_if_observed_by_the_receiving_callback(self):
        event = self.wheel()
        self.q.CGEventSetIntegerValueField(event, self.q.kCGEventTargetUnixProcessID, 101)
        poster = MosPoster(self.q, event, version="4.2.1")
        replay = poster.post(Frame(2, -1), lambda *args: None)
        self.assertEqual(fields(self.q, replay)["kCGEventSourceUserData"], MOS_MARK)
        self.callback(replay)
        surrogate = callback_event(self.q, FakeQuartz, replay)
        self.assertEqual(surrogate[FakeQuartz.kCGEventSourceUserData], MOS_MARK)
        self.assertFalse(self.controller._was_injected(surrogate))
        self.assertIs(self.controller._event_tap_callback(None, FakeQuartz.kCGEventScrollWheel, surrogate, None), surrogate)
        self.assertTrue(self.controller.outbound.empty())

    def test_local_mos_frames_capture_point_deltas_without_trackpad_simulation(self):
        source = self.q.CGEventCreateScrollWheelEvent(None, self.q.kCGScrollEventUnitLine, 2, 1, 0)
        translator = QuartzEventTranslator(FakeQuartz)
        poster = MosPoster(self.q, source, version="3.5.0")
        messages = []
        for frame in (Frame(2, -1), Frame(1, 0), Frame(0, 0)):
            event = poster.post(frame, lambda *args: None)
            messages.extend(translator.mouse_messages(FakeQuartz.kCGEventScrollWheel,
                                                     callback_event(self.q, FakeQuartz, event)))
        self.assertEqual(messages, [protocol.scroll_msg(2, -1, "pixel"),
                                    protocol.scroll_msg(1, 0, "pixel")])

    def test_fractional_pixel_wire_frames_accumulate_before_native_quantisation(self):
        for seq in range(1, 5):
            message = protocol.scroll_msg(0.25, -0.25, "pixel")
            message["data"]["seq"] = seq
            self.responder._inject_locked(self.link, protocol.read_input(
                protocol.parse_message(protocol.dumps_message(message))))
        self.assertEqual(len(self.events), 1)
        snapshot = fields(self.q, self.events[0])
        self.assertEqual(snapshot["kCGScrollWheelEventPointDeltaAxis1"], 1)
        self.assertEqual(snapshot["kCGScrollWheelEventPointDeltaAxis2"], -1)

    def test_fine_windows_wheel_input_produces_smoothable_native_events(self):
        for _ in range(8):
            self.wheel(delta=15)
        self.assertEqual(len(self.events), 3)
        self.assertEqual(sum(fields(self.q, e)["kCGScrollWheelEventDeltaAxis1"] for e in self.events), 3)
        source = self.events[0]
        self.assertEqual(fields(self.q, source)["kCGScrollWheelEventDeltaAxis1"], 1)
        poster = MosPoster(self.q, source, version="3.5.0")
        received = []
        for frame in (Frame(12, 0), Frame(6, 0), Frame(3, 0), Frame(1, 0)):
            poster.post(frame, lambda e, route, pid: received.append(fields(self.q, e)))
        self.assertEqual([s["kCGScrollWheelEventPointDeltaAxis1"] for s in received], [12, 6, 3, 1])
        self.trace.extend(poster.trace)

    def test_trackpad_momentum_cancels_then_a_new_unphased_mos_scroll_recovers(self):
        translator = QuartzEventTranslator(FakeQuartz)
        source = self.q.CGEventCreateScrollWheelEvent(None, self.q.kCGScrollEventUnitLine, 2, 1, 0)
        self.q.CGEventSetIntegerValueField(source, self.q.kCGEventTargetUnixProcessID, 101)
        poster = MosPoster(self.q, source, version="4.2.1", simulate_trackpad=True)
        def capture(frame):
            event = poster.post(frame, lambda *args: None)
            return translator.mouse_messages(FakeQuartz.kCGEventScrollWheel,
                                            callback_event(self.q, FakeQuartz, event))
        self.assertEqual(capture(Frame(4, 0, 1)), [protocol.scroll_msg(4, 0, "pixel")])
        self.assertEqual(capture(Frame(2, 0, 0, 1)), [protocol.scroll_msg(2, 0, "pixel")])
        translator.mouse_messages(FakeQuartz.kCGEventLeftMouseDown, {})
        self.assertEqual(capture(Frame(1, 0, 0, 2)), [])
        self.assertEqual(capture(Frame(0, 0, 0, 3)), [])
        self.assertEqual(capture(Frame(-4, 0)), [protocol.scroll_msg(-4, 0, "pixel")])


if __name__ == "__main__":
    unittest.main()
