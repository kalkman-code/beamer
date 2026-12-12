import json
import math
import unittest
from pathlib import Path

from core.beam_gestures import (
    BeamCaptureGate,
    CaptureContext,
    GateEvent,
    MODEL_COMPATIBILITY,
    MODEL_VERSION,
    UnistrokeRecogniser,
)


VECTORS = Path(__file__).resolve().parents[2] / "tools" / "beam_gesture_vectors.json"


class RecogniserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vectors = json.loads(VECTORS.read_text(encoding="utf-8"))

    def test_declared_model_versions_are_explicit(self):
        self.assertEqual(self.vectors["model_versions"], [MODEL_COMPATIBILITY, MODEL_VERSION])

    def test_template_and_deterministic_variants_conform(self):
        recogniser = UnistrokeRecogniser()
        self.assertEqual(len(self.vectors["positive"]), 30)
        for vector in self.vectors["positive"]:
            for model in self.vectors["model_versions"]:
                with self.subTest(case=vector["id"], model=model):
                    result = recogniser.recognise(vector["points"], model=model)
                    self.assertEqual(result.shape, vector["shape"])

    def test_rejection_fixtures_do_not_return_a_shape(self):
        recogniser = UnistrokeRecogniser()
        for vector in self.vectors["rejections"]:
            with self.subTest(case=vector["id"], model=MODEL_COMPATIBILITY):
                compatibility = recogniser.recognise(vector["points"], model=MODEL_COMPATIBILITY)
                self.assertEqual(compatibility.shape, vector.get("compatibility_shape"))
            with self.subTest(case=vector["id"], model=MODEL_VERSION):
                strict = recogniser.recognise(vector["points"], model=MODEL_VERSION)
                self.assertIsNone(strict.shape)

    def test_default_margin_rejects_numeric_near_tie(self):
        recogniser = UnistrokeRecogniser()
        for vector in self.vectors["near_ties"]:
            with self.subTest(case=vector["id"]):
                compatibility = recogniser.recognise(vector["points"], model=MODEL_COMPATIBILITY)
                strict = recogniser.recognise(vector["points"], model=MODEL_VERSION)
                self.assertEqual(compatibility.shape, vector["compatibility_shape"])
                self.assertIsNone(strict.shape)
                self.assertEqual(strict.reason, vector["strict_reason"])
                self.assertAlmostEqual(strict.best_score, vector["best_score"], places=6)
                self.assertAlmostEqual(strict.runner_up_score, vector["runner_up_score"], places=6)
                self.assertLess(strict.best_score, 0.36)
                self.assertLess(strict.runner_up_score - strict.best_score, 0.02)

    def test_language_neutral_transform_cases_match_fixed_oracles(self):
        recogniser = UnistrokeRecogniser()
        for vector in self.vectors["transformed_cases"]:
            source = next(item for item in self.vectors["positive"] if item["id"] == f"{vector['source_shape']}-template")
            points = _transform(source["points"], vector["transform"])
            for model in self.vectors["model_versions"]:
                with self.subTest(case=vector["id"], model=model):
                    result = recogniser.recognise(points, model=model)
                    expected = vector["expected_by_model"][model]
                    self.assertEqual(result.shape, expected)
                    if expected is None:
                        self.assertEqual(result.reason, vector["strict_reason"])
                        self.assertAlmostEqual(result.best_score, vector["best_score"], places=6)
                        self.assertAlmostEqual(result.runner_up_score, vector["runner_up_score"], places=6)

    def test_invalid_and_oversized_samples_are_rejected_without_raising(self):
        recogniser = UnistrokeRecogniser()
        invalid = [
            [[0, 0], [1]],
            [[0, 0], ["x", 1]],
            [[0, 0], [math.nan, 1]],
            [[0, 0], [1, math.inf]],
            [[0, 0], [1e12, 0]],
            [[0, 0], [10**1000, 0]],
            [[0, 0]] * 1025,
        ]
        for points in invalid:
            with self.subTest(points=repr(points[:2])):
                self.assertIsNone(recogniser.recognise(points, model=MODEL_VERSION).shape)

    def test_versioned_ambiguity_margin_rejects_near_tie_but_compatibility_does_not(self):
        recogniser = UnistrokeRecogniser(ambiguity_margin=2.0)
        circle = next(v["points"] for v in self.vectors["positive"] if v["id"] == "circle-template")
        compatible = recogniser.recognise(circle, model=MODEL_COMPATIBILITY)
        strict = recogniser.recognise(circle, model=MODEL_VERSION)
        self.assertEqual(compatible.shape, "circle")
        self.assertIsNone(strict.shape)
        self.assertEqual(strict.reason, "ambiguous")


class CaptureGateTests(unittest.TestCase):
    def setUp(self):
        self.context = CaptureContext(
            source_id="source-a",
            destination_id="desktop-a",
            route_generation=7,
            menu_revision=12,
            anchor=(400.0, 300.0),
        )
        self.gate = BeamCaptureGate(enabled=False, clock=lambda: self.now)
        self.now = 0.0

    def start(self):
        return self.gate.trigger_down(self.context, now=self.now)

    def add_circle(self):
        vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
        points = next(v["points"] for v in vectors["positive"] if v["id"] == "circle-template")
        for x, y in points:
            self.now += 0.01
            self.gate.pointer((x, y), now=self.now)

    def test_capture_is_off_by_default_and_needs_explicit_enable(self):
        self.assertEqual(self.start(), GateEvent.IGNORED)
        self.gate.enabled = True
        self.assertEqual(self.start(), GateEvent.ARMED)

    def test_recognises_once_on_release_with_frozen_context(self):
        self.gate.enabled = True
        self.assertEqual(self.start(), GateEvent.ARMED)
        self.add_circle()
        self.now += 0.01
        result = self.gate.trigger_up(now=self.now)
        self.assertEqual(result.event, GateEvent.RECOGNISED)
        self.assertEqual(result.shape, "circle")
        self.assertEqual(result.context, self.context)
        self.assertEqual(self.gate.trigger_up(now=self.now).event, GateEvent.IGNORED)

    def test_release_can_snapshot_a_trace_without_running_recognition(self):
        class NoInlineRecogniser:
            def recognise(self, *_args, **_kwargs):
                raise AssertionError("recognition ran on the input callback")

        self.gate.enabled = True
        self.assertEqual(self.start(), GateEvent.ARMED)
        self.add_circle()
        self.gate.recogniser = NoInlineRecogniser()
        self.now += 0.01
        trace = self.gate.trigger_up_deferred(now=self.now)
        self.assertEqual(trace.context, self.context)
        self.assertEqual(trace.points[0], (50.0, 4.0))
        self.assertEqual(len(trace.points), 13)
        self.assertFalse(self.gate.is_active)
        self.assertEqual(self.gate.trigger_up_deferred(now=self.now), None)

    def test_latch_completes_once_and_tiny_stroke_is_noop(self):
        self.gate.enabled = True
        self.assertEqual(self.gate.latch(self.context, now=self.now), GateEvent.ARMED)
        self.gate.pointer((1, 1), now=self.now + 0.02)
        result = self.gate.complete_latched(now=self.now + 0.03)
        self.assertEqual(result.event, GateEvent.NO_MATCH)
        self.assertEqual(self.gate.complete_latched(now=self.now + 0.04).event, GateEvent.IGNORED)

    def test_nontrigger_held_input_and_self_injected_events_cannot_arm_or_feed_capture(self):
        self.gate.enabled = True
        self.assertEqual(self.gate.trigger_down(self.context, held_inputs={"left_button"}, now=0), GateEvent.CANCELLED)
        self.assertEqual(self.gate.trigger_down(self.context, injected=True, now=0), GateEvent.IGNORED)
        self.assertEqual(self.gate.trigger_up(now=0.05).event, GateEvent.IGNORED)
        self.assertEqual(self.gate.trigger_down(self.context, now=0), GateEvent.ARMED)
        self.assertEqual(self.gate.pointer((1, 1), injected=True, now=0.1), GateEvent.IGNORED)

    def test_same_trigger_repeat_does_not_cancel_but_second_trigger_does(self):
        self.gate.enabled = True
        self.assertEqual(self.gate.trigger_down(self.context, trigger_id="button-4", now=0), GateEvent.ARMED)
        self.gate.pointer((10, 10), now=0.1)
        self.assertEqual(self.gate.trigger_down(self.context, trigger_id="button-4", now=0.2), GateEvent.IGNORED)
        self.assertTrue(self.gate.is_active)
        self.assertEqual(self.gate.trigger_down(self.context, trigger_id="button-5", now=0.3), GateEvent.CANCELLED)
        self.assertFalse(self.gate.is_active)

    def test_capture_context_snapshots_anchor_and_rejects_boolean_revisions(self):
        self.gate.enabled = True
        anchor = [400.0, 300.0]
        context = CaptureContext("source-a", "desktop-a", 7, 12, anchor)
        self.assertEqual(self.gate.trigger_down(context, now=0), GateEvent.ARMED)
        anchor[0] = 900.0
        self.add_circle()
        result = self.gate.trigger_up(now=self.now + 0.01)
        self.assertEqual(result.context.anchor, (400.0, 300.0))

        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=2), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=2.151), GateEvent.READY)
        invalid = CaptureContext("source-a", "desktop-a", True, 12, (400, 300))
        self.assertEqual(self.gate.trigger_down(invalid, now=3), GateEvent.CANCELLED)
        invalid_menu = CaptureContext("source-a", "desktop-a", 7, True, (400, 300))
        other_gate = BeamCaptureGate(enabled=True, clock=lambda: self.now)
        self.assertEqual(other_gate.trigger_down(invalid_menu, now=4), GateEvent.CANCELLED)

    def test_context_changed_accepts_the_same_mutable_anchor_after_snapshot(self):
        self.gate.enabled = True
        context = CaptureContext("source-a", "desktop-a", 7, 12, [400.0, 300.0])
        self.assertEqual(self.gate.trigger_down(context, now=0), GateEvent.ARMED)
        self.assertEqual(self.gate.context_changed(context), GateEvent.IGNORED)
        self.assertTrue(self.gate.is_active)

    def test_huge_timestamp_and_coordinate_values_cancel_without_raising(self):
        self.gate.enabled = True
        self.assertEqual(self.gate.trigger_down(self.context, now=10**1000), GateEvent.CANCELLED)
        other_gate = BeamCaptureGate(enabled=True, clock=lambda: self.now)
        self.assertEqual(other_gate.trigger_down(self.context, now=0), GateEvent.ARMED)
        self.assertEqual(other_gate.pointer((10**1000, 20), now=0.1), GateEvent.CANCELLED)

    def test_latched_capture_expires_without_input_and_exposes_one_shot_deadline(self):
        self.gate.enabled = True
        self.assertEqual(self.gate.latch(self.context, now=1.25), GateEvent.ARMED)
        self.assertEqual(self.gate.deadline, 7.25)
        self.assertEqual(self.gate.expire(now=7.249).event, GateEvent.IGNORED)
        self.assertTrue(self.gate.is_active)
        self.assertEqual(self.gate.expire(now=7.25).event, GateEvent.CANCELLED)
        self.assertFalse(self.gate.is_active)

    def test_timeout_overflow_and_explicit_cancellation_discard_capture(self):
        self.gate.enabled = True
        self.start()
        self.now = 6.1
        self.assertEqual(self.gate.trigger_up(now=self.now).event, GateEvent.CANCELLED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=6.2), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=6.351), GateEvent.READY)
        self.assertEqual(self.gate.trigger_down(self.context, now=7), GateEvent.ARMED)
        for i in range(1025):
            event = self.gate.pointer((float(i * 3), 20.0), now=7 + i / 10000)
        self.assertEqual(event, GateEvent.CANCELLED)

    def test_contextual_interruptions_cancel_and_do_not_invoke(self):
        self.gate.enabled = True
        for reason in ("route_change", "menu_change", "disconnect", "sleep", "permission_loss", "escape", "second_input", "modal", "drag"):
            with self.subTest(reason=reason):
                self.assertEqual(self.gate.trigger_down(self.context, now=self.now), GateEvent.ARMED)
                self.assertEqual(self.gate.cancel(reason), GateEvent.CANCELLED)
                self.assertEqual(self.gate.trigger_up(now=self.now + 0.1).event, GateEvent.IGNORED)
                self.now += 1
                self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=self.now), GateEvent.IGNORED)
                self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=self.now + 0.151), GateEvent.READY)

    def test_frozen_context_change_cancels_and_capture_can_begin_near_edge(self):
        self.gate.enabled = True
        self.assertEqual(self.gate.trigger_down(self.context, near_edge=True, now=0), GateEvent.ARMED)
        changed = CaptureContext("source-a", "desktop-b", 8, 12, (400.0, 300.0))
        self.assertEqual(self.gate.context_changed(changed), GateEvent.CANCELLED)
        self.assertFalse(self.gate.is_active)

    def test_latch_can_begin_near_edge_and_needs_neutral_rearm_after_cancel(self):
        self.gate.enabled = True
        self.assertEqual(self.gate.latch(self.context, near_edge=True, now=0), GateEvent.ARMED)
        self.assertEqual(self.gate.cancel("escape"), GateEvent.CANCELLED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=0.2), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=0.351), GateEvent.READY)

    def test_rearm_deadline_completes_after_pause_without_pointer_polling(self):
        self.gate.enabled = True
        self.start()
        self.gate.cancel("escape")
        self.gate.trigger_up(now=0.1)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=0.2), GateEvent.IGNORED)
        self.assertEqual(self.gate.rearm_deadline, 0.35)
        self.assertEqual(self.gate.complete_rearm(now=0.349), GateEvent.IGNORED)
        self.assertEqual(self.gate.complete_rearm(now=0.351), GateEvent.READY)

    def test_late_movement_after_quiet_interval_can_rearm_and_backwards_time_resets(self):
        self.gate.enabled = True
        self.start()
        self.gate.cancel("escape")
        self.gate.trigger_up(now=0.1)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=0.2), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((110, 100), away_from_edge=True, now=0.351), GateEvent.READY)

        self.assertEqual(self.gate.cancel("escape"), GateEvent.IGNORED)
        self.assertEqual(self.gate.trigger_down(self.context, now=1), GateEvent.ARMED)
        self.gate.cancel("escape")
        self.gate.trigger_up(now=1.1)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=1.2), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=1.1), GateEvent.IGNORED)
        self.assertIsNone(self.gate.rearm_deadline)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=-1), GateEvent.IGNORED)
        self.assertIsNone(self.gate.rearm_deadline)

    def test_nonmonotonic_time_cancels_active_capture(self):
        self.gate.enabled = True
        self.assertEqual(self.gate.trigger_down(self.context, now=2.0), GateEvent.ARMED)
        self.assertEqual(self.gate.pointer((50, 50), now=2.2), GateEvent.ARMED)
        self.assertEqual(self.gate.pointer((55, 55), now=2.1), GateEvent.CANCELLED)

    def test_rearm_requires_neutral_away_from_edge_and_150ms_quiet(self):
        self.gate.enabled = True
        self.start()
        self.gate.cancel("escape")
        self.gate.trigger_up(now=0.1)
        self.assertEqual(self.gate.neutral((3, 100), away_from_edge=False, now=1.0), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=1.0), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=1.151), GateEvent.READY)

    def test_capture_cannot_rearm_until_neutral_quiet_interval_completes(self):
        self.gate.enabled = True
        self.start()
        self.gate.cancel("escape")
        self.assertEqual(self.gate.trigger_down(self.context, now=0.1), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((100, 100), away_from_edge=True, now=0.2), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((110, 100), away_from_edge=True, now=0.3), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((110, 100), away_from_edge=True, now=0.451), GateEvent.IGNORED)
        self.assertEqual(self.gate.trigger_up(now=0.5).event, GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((110, 100), away_from_edge=True, now=0.6), GateEvent.IGNORED)
        self.assertEqual(self.gate.neutral((110, 100), away_from_edge=True, now=0.751), GateEvent.READY)


def _transform(points, recipe):
    centre = (sum(point[0] for point in points) / len(points), sum(point[1] for point in points) / len(points))
    scale = recipe["scale"]
    angle = math.radians(recipe["clockwise_degrees"])
    cosine, sine = math.cos(angle), math.sin(angle)
    translate_x, translate_y = recipe["translate"]
    return [
        [
            centre[0] + (x - centre[0]) * scale * cosine - (y - centre[1]) * scale * sine + translate_x,
            centre[1] + (x - centre[0]) * scale * sine + (y - centre[1]) * scale * cosine + translate_y,
        ]
        for x, y in points
    ]


if __name__ == "__main__":
    unittest.main()
