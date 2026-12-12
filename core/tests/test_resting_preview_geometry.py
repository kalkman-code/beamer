"""Legible sparse idle specimens keep their animated pointer's complete camera."""

import unittest

from core import effects


class RestingPreviewGeometryTests(unittest.TestCase):
    def test_notch_tiles_show_effects_without_zooming_into_a_black_slab(self):
        for effect_id in ('lightning_hop', 'shadow_handoff', 'circuit_run', 'dissolve'):
            with self.subTest(effect=effect_id):
                resting = effects.still_view(effect_id, 'notch', resting=True)
                full = effects.still_view(effect_id, 'notch')
                self.assertGreaterEqual(resting[2], 840)
                self.assertNotEqual(resting[2], full[2])
                self.assertEqual(resting[3], resting[2] / 2)

    def test_sparse_resting_specimens_fit_marks_while_default_holds_journey(self):
        for effect_id in ('lightning_hop', 'rocket_spark', 'circuit_run', 'shadow_handoff', 'dissolve', 'rule'):
            places = ('switch',) if effect_id == 'rule' else (
                ('edge', 'switch') if effect_id in ('circuit_run', 'shadow_handoff', 'dissolve') else ('edge',))
            for place in places:
                with self.subTest(effect=effect_id, place=place):
                    fx = effects.effect(effect_id)
                    full = effects.still_view(fx, place)
                    resting = effects.still_view(fx, place, resting=True)
                    self.assertLess(resting[2], full[2])
                    if place == 'switch':
                        self.assertLess(resting[2], effects.PREVIEW_TILE_VIEW[place][0])
                        scene = effects.preview_still_scene(
                            fx, effects.still_time(fx, place), place, ['#ffffff'], view_width=resting[2])
                        boxes = list(effects._op_boxes(scene))
                        self.assertTrue(boxes)
                        for (x0, y0, x1, y1), _alpha in boxes:
                            self.assertLessEqual(resting[0], x0)
                            self.assertLessEqual(resting[1], y0)
                            self.assertGreaterEqual(resting[0] + resting[2], x1)
                            self.assertGreaterEqual(resting[1] + resting[3], y1)
                    elif effect_id == 'dissolve':
                        self.assertLess(resting[2], 150)
                    else:
                        self.assertEqual(resting[2], 150)
                    left, top, width, height = full
                    for step in range(89):
                        scene = effects.preview_still_scene(fx, step * .05, place, ['#ffffff'], live=True)
                        x, y, _os = scene['pointer']
                        self.assertLessEqual(left, x)
                        self.assertLessEqual(x, left + width - 20)
                        self.assertLessEqual(top, y)
                        self.assertLessEqual(y, top + height - 20)
                    self.assertEqual(effects.still_view(fx, place), full)

    def test_only_known_sparse_specimens_use_a_separate_resting_camera(self):
        for effect_id in (*effects.CLASSIC, *effects.EFFECT_IDS):
            fx = effects.preview_effect(effect_id)
            for place in ('edge', 'corner', 'notch', 'switch'):
                if (effect_id in ('circuit_run', 'shadow_handoff', 'dissolve')
                        or (effect_id == 'rule' and place == 'switch')
                        or (effect_id in ('lightning_hop', 'rocket_spark') and place != 'switch')):
                    continue
                with self.subTest(effect=effect_id, place=place):
                    self.assertEqual(effects.still_view(fx, place, resting=True),
                                     effects.still_view(fx, place))

    def test_resting_cache_does_not_depend_on_request_order_or_pace(self):
        for effect_id in ('lightning_hop', 'rocket_spark', 'circuit_run', 'shadow_handoff', 'dissolve', 'rule'):
            places = ('switch',) if effect_id == 'rule' else (
                ('edge', 'switch') if effect_id in ('circuit_run', 'shadow_handoff', 'dissolve') else ('edge',))
            for place in places:
                for resting in (False, True):
                    with self.subTest(effect=effect_id, place=place, resting=resting):
                        effects._still_view.cache_clear()
                        first = effects.still_view(effect_id, place, resting=resting)
                        other = effects.still_view(effect_id, place, resting=not resting)
                        self.assertNotEqual(first, other)
                        for pace in (.25, 1, 2.5):
                            self.assertEqual(effects.still_view(effect_id, place, pace=pace, resting=resting), first)


if __name__ == '__main__':
    unittest.main()
