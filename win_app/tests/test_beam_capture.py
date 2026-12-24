import json
import unittest
from pathlib import Path
from threading import Event, current_thread

from core.beam_gestures import CaptureContext, CaptureResult, GateEvent, MODEL_VERSION, RecognitionResult
from core.tests import waiting
from win_app.beam_capture import BeamCaptureController, beam_gesture_capability


VECTORS = Path(__file__).resolve().parents[2] / "tools" / "beam_gesture_vectors.json"


class BeamCaptureControllerTests(unittest.TestCase):
    def setUp(self):
        self.context = CaptureContext("source", "target", 3, 8, (400.0, 300.0))
        self.results = []
        self.finished = Event()
        self.controller = BeamCaptureController(
            "button:back", context=lambda: self.context, held_inputs=lambda: (),
            on_result=lambda result: (self.results.append(result), self.finished.set()),
        )

    def tearDown(self):
        self.controller.close()

    def circle_deltas(self):
        vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
        points = next(row["points"] for row in vectors["positive"] if row["id"] == "circle-template")
        return [(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])]

    def test_capture_is_off_by_default(self):
        self.assertFalse(self.controller.button_event("back", True))
        self.assertFalse(self.controller.active)

    def test_dedicated_trigger_and_trace_are_consumed_and_recognised_off_callback(self):
        self.controller.enabled = True
        self.assertTrue(self.controller.button_event("back", True))
        self.assertTrue(self.controller.active)
        for dx, dy in self.circle_deltas():
            self.assertTrue(self.controller.motion(dx, dy))
        self.assertTrue(self.controller.button_event("back", False))
        self.assertFalse(self.controller.active)
        self.assertTrue(waiting.happened(self.finished))
        self.assertEqual(self.results[0].event, GateEvent.RECOGNISED)
        self.assertEqual(self.results[0].shape, "circle")
        self.assertEqual(self.results[0].context, self.context)

    def test_arming_is_reported_from_the_worker_without_a_feedback_consumer(self):
        armed, threads = Event(), []
        self.controller._on_armed = lambda: (threads.append(current_thread().name), armed.set())
        self.controller.enabled = True
        self.assertTrue(self.controller.button_event("back", True))
        self.assertTrue(waiting.happened(armed))
        self.assertEqual(set(threads), {"Beamer-beam-recogniser"})

    def test_arming_is_reported_when_a_full_results_queue_drops_the_armed_result(self):
        entered, release, armed = Event(), Event(), Event()
        self.addCleanup(release.set)
        self.controller._on_feedback = lambda _result: (entered.set(), release.wait())
        self.controller._on_armed = armed.set
        self.controller.enabled = True
        filler = CaptureResult(GateEvent.CANCELLED)
        self.controller._feedback(filler)
        self.assertTrue(waiting.happened(entered))
        for _ in range(self.controller._results.maxsize):
            self.controller._feedback(filler)
        self.assertTrue(self.controller._results.full())
        self.assertTrue(self.controller.button_event("back", True))
        self.assertFalse(armed.is_set())
        release.set()
        self.assertTrue(waiting.happened(armed))

    def test_held_nontrigger_input_prevents_capture_and_trigger_is_not_suppressed(self):
        self.controller.enabled = True
        self.controller._held_inputs = lambda: ("button:left",)
        self.assertFalse(self.controller.button_event("back", True))
        self.assertFalse(self.controller.active)
        self.assertFalse(self.controller.button_event("back", False))

    def test_menu_revision_change_cancels_before_release_can_publish_a_shape(self):
        self.controller.enabled = True
        self.assertTrue(self.controller.button_event("back", True))
        self.context = CaptureContext("source", "target", 3, 9, (400.0, 300.0))
        self.assertTrue(self.controller.button_event("back", False))
        self.assertFalse(self.controller.active)
        self.assertEqual(self.results, [])

    def test_timeout_cancels_recognition_but_keeps_pointer_frozen_until_trigger_release(self):
        self.controller.enabled = True
        self.assertTrue(self.controller.button_event("back", True))
        self.controller.gate._started_at = 0.0
        self.controller.gate._last_time = 0.0
        self.assertEqual(self.controller.expire(now=6.0).event, GateEvent.CANCELLED)
        self.assertTrue(self.controller.blocking)
        self.assertTrue(self.controller.motion(30, 10))
        self.assertTrue(self.controller.button_event("back", False))
        self.assertFalse(self.controller.blocking)
        self.assertEqual(self.results, [])

    def test_motion_does_not_read_route_or_menu_state_on_the_hook_path(self):
        reads = []
        self.controller._context = lambda: (reads.append(True) or self.context)
        self.controller.enabled = True
        self.assertTrue(self.controller.button_event("back", True))
        for _ in range(50):
            self.assertTrue(self.controller.motion(1, -1))
        self.assertEqual(len(reads), 1)
        self.assertTrue(self.controller.button_event("back", False))
        self.assertEqual(len(reads), 2)

    def test_escape_cancels_without_recognition_and_swallows_trigger_release(self):
        self.controller.enabled = True
        self.assertTrue(self.controller.button_event("back", True))
        self.assertFalse(self.controller.key_event("esc", True))
        self.assertFalse(self.controller.active)
        self.assertTrue(self.controller.button_event("back", False))
        self.assertEqual(self.results, [])

    def test_slow_recognition_never_blocks_the_hook_release(self):
        started, release, gave_up = Event(), Event(), Event()

        class SlowRecogniser:
            def recognise(self, *_args, **_kwargs):
                started.set()
                if not release.wait(waiting.HANG_SECONDS):
                    gave_up.set()
                return RecognitionResult("circle", MODEL_VERSION)

        self.controller.gate.recogniser = SlowRecogniser()
        self.controller.enabled = True
        self.assertTrue(self.controller.button_event("back", True))
        self.assertTrue(self.controller.motion(50, 0))
        self.assertTrue(self.controller.button_event("back", False))
        self.assertTrue(waiting.happened(started))
        self.assertFalse(self.controller.active)
        self.assertFalse(gave_up.is_set(), "the hook release waited for the recogniser")
        release.set()
        self.assertTrue(waiting.happened(self.finished))

    def test_capture_keeps_release_epoch_across_slow_recognition(self):
        started, release, gave_up = Event(), Event(), Event()
        epoch = [7]
        class SlowRecogniser:
            def recognise(self, *_args, **_kwargs):
                started.set()
                if not release.wait(waiting.HANG_SECONDS):
                    gave_up.set()
                return RecognitionResult('circle', MODEL_VERSION)
        self.controller._input_epoch = lambda: epoch[0]
        self.controller.gate.recogniser = SlowRecogniser()
        self.controller.enabled = True
        self.assertTrue(self.controller.button_event('back', True))
        self.assertTrue(self.controller.motion(50, 0))
        self.assertTrue(self.controller.button_event('back', False))
        self.assertTrue(waiting.happened(started))
        self.assertFalse(gave_up.is_set(), "the hook release waited for the recogniser")
        epoch[0] = 8; release.set()
        self.assertTrue(waiting.happened(self.finished))
        self.assertEqual(self.results[0].intervention_epoch, 7)

    def test_unsupported_trigger_choices_are_rejected(self):
        for trigger in ("button:right", "key:a", "key:shift", "key:f017"):
            with self.subTest(trigger=trigger), self.assertRaises(ValueError):
                BeamCaptureController(trigger, context=lambda: self.context)

    def test_wayland_has_a_specific_global_trigger_capability_fallback(self):
        supported, reason = beam_gesture_capability("linux", {"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"})
        self.assertFalse(supported)
        self.assertIn("Wayland", reason)
        self.assertNotIn("phone", reason)
        supported, reason = beam_gesture_capability("linux", {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"})
        self.assertTrue(supported)
        self.assertEqual(reason, "")


if __name__ == "__main__":
    unittest.main()
