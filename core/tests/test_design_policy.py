import math
import gc
import unittest
from types import SimpleNamespace

from core import design_policy as policy, effects, custom_colours


class PolicyTests(unittest.TestCase):
    def test_total_surface_pool_and_weak_owner_release(self):
        class Owner:
            pass
        pool = policy.SurfacePool()
        first, second = Owner(), Owner()
        pool.reserve(first, [(2048, 1024, 1, 2)])
        with self.assertRaises(policy.RenderLimit):
            pool.reserve(second, [(2048, 1024, 1, 3)])
        self.assertEqual(pool.used, 16 * 1024 * 1024)
        pool.reserve(second, [(2048, 1024, 1, 2)])
        self.assertEqual(pool.used, policy.SURFACE_BYTES)
        del first
        gc.collect()
        self.assertEqual(pool.used, 16 * 1024 * 1024)
        pool.release(second)
        self.assertEqual(pool.used, 0)

    def test_phase_locked_gate_preserves_rate_with_native_jitter(self):
        gate = policy.FrameGate(60)
        times = [i / 120 + (.0004 if i % 3 == 0 else -.0004) for i in range(240)]
        self.assertIn(sum(gate.ready(t) for t in times), (119, 120, 121))
        gate = policy.FrameGate(30)
        self.assertIn(sum(gate.ready(t) for t in times), (59, 60, 61))
        self.assertTrue(gate.ready(10))
        self.assertFalse(gate.ready(10.0001))

    def test_scaled_surfaces_count_all_backings(self):
        policy.check_surfaces([(2048, 1024, 2, 1)])
        with self.assertRaises(policy.RenderLimit):
            policy.check_surfaces([(2048, 1024, 2, 2)])
        for value in (math.inf, math.nan, -1):
            with self.assertRaises(policy.RenderLimit):
                policy.check_surfaces([(value, 100, 1)])

    def test_two_bad_windows_downgrade_and_good_window_breaks_streak(self):
        budget = policy.FrameBudget(preview=True)
        for _ in range(120):
            budget.observe(.009)
        self.assertEqual(budget.rate, 30)
        for _ in range(120):
            budget.observe(.001)
        for _ in range(240):
            budget.observe(.009)
        self.assertEqual(budget.rate, 15)
        for _ in range(240):
            budget.observe(.009)
        self.assertEqual(budget.rate, 15)

    def test_bounded_path_before_append_and_nan_rejection(self):
        pen = effects.Pen()
        pen.moveTo(0, 0)
        with self.assertRaises(policy.RenderLimit):
            pen.lineTo(math.nan, 1)
        for _ in range(policy.MAX_PATH - 1):
            pen.lineTo(1, 1)
        with self.assertRaises(policy.RenderLimit):
            pen.lineTo(1, 1)
        self.assertEqual(len(pen._path), policy.MAX_PATH)

    def test_cumulative_segments_before_replay_and_mutation_rechecked(self):
        pen = effects.Pen()
        pen.fillStyle = "#ffffff"
        pen.rect(0, 0, 10, 10)
        for _ in range(policy.MAX_OPS):
            pen.fill()
        with self.assertRaises(policy.RenderLimit):
            pen.fill()
        pen.ops[0][1][0] = ("M", math.inf, 0)
        with self.assertRaises(policy.RenderLimit):
            policy.validate_pens([pen])

    def test_every_offered_builtin_remains_within_checked_caps(self):
        ids = effects.EFFECT_IDS + ("glow", "beam")
        for effect_id in ids:
            fx = effects.preview_effect(effect_id)
            for reduced in (False, True):
                for dark in (False, True):
                    for where in ("edge", "corner", "notch"):
                        for t in (0.7, 1.5, 2.2, 2.35, 2.65):
                            with self.subTest(effect=effect_id, reduced=reduced, dark=dark, where=where, t=t):
                                scene = effects.preview_scene(fx, t, where, ["#114477", "#bb77cc"],
                                                              reduced=reduced, dark=dark)
                                policy.validate_pens(scene["pens"])

    def test_custom_gradient_one_and_eight_stops_all_offered_styles(self):
        for stops in (["#224466"], ["#112233", "#334455", "#556677", "#778899",
                                   "#99aabb", "#bbccdd", "#ddeeff", "#ffffff"]):
            for angle in (0, 45, 359):
                palette = custom_colours.Palette(stops, angle)
                for effect_id in effects.EFFECT_IDS + ("glow", "beam"):
                    for where in ("edge", "corner", "notch"):
                        for t in (.8, 2.25, 2.5):
                            with self.subTest(stops=len(stops), angle=angle, style=effect_id, where=where, t=t):
                                scene = effects.preview_scene(effects.preview_effect(effect_id), t, where, palette)
                                policy.validate_pens(scene["pens"])


if __name__ == "__main__":
    unittest.main()
