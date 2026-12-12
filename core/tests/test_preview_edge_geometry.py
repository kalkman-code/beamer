"""Every crossing preview shares display ownership and clipping with the live player."""

import unittest
from unittest import mock

from core import effects


STYLES = tuple(dict.fromkeys((*effects.CLASSIC, *effects.EFFECT_IDS)))
PALETTE = ("#49b59c", "#db8d4b")


class PreviewEdgeGeometryTests(unittest.TestCase):
    def test_every_style_has_adjacent_screens_and_owned_clipped_pens(self):
        for style in STYLES:
            for place in ("edge", "corner", "notch"):
                for at in (1.2, 2.15, 2.2, 2.3, 2.5, 2.75):
                    for specimen in (False, True):
                        with self.subTest(style=style, place=place, at=at, specimen=specimen):
                            make = effects.preview_still_scene if specimen else effects.preview_scene
                            scene = make(effects.preview_effect(style), at, place, PALETTE)
                            mac, pc = scene["screens"]
                            if place == "notch":
                                self.assertEqual(pc[1] + pc[3], mac[1])
                            else:
                                self.assertEqual(mac[0] + mac[2], pc[0])
                            for pen in scene["pens"]:
                                self.assertIsNotNone(pen.clip)
                                screen = pc if pen.on_pc else mac
                                x, y, w, h = screen[:4]
                                self.assertEqual(pen.clip, (x, y, x + w, y + h))
                                self.assertGreaterEqual(pen.bounds[0], x)
                                self.assertGreaterEqual(pen.bounds[1], y)
                                self.assertLessEqual(pen.bounds[2], x + w)
                                self.assertLessEqual(pen.bounds[3], y + h)

    def test_ownership_does_not_depend_on_artwork_bounds(self):
        original = effects.draw

        def asymmetric(*args, **kwargs):
            pen = original(*args, **kwargs)
            if pen is not None:
                pen.bounds = (-10000, -10000, 10000, 10000)
            return pen

        with mock.patch.object(effects, "draw", side_effect=asymmetric):
            scene = effects.preview_still_scene(effects.preview_effect("swirl_gate"), 2.3, "edge", PALETTE)
        self.assertEqual([pen.on_pc for pen in scene["pens"]], [False, True])
        self.assertEqual([pen.clip for pen in scene["pens"]], [(0, 0, 800, 450), (800, 0, 1600, 450)])

    def test_every_style_uses_the_live_display_clipper(self):
        for style in STYLES:
            for place in ("edge", "corner", "notch"):
                with self.subTest(style=style, place=place):
                    with mock.patch.object(effects, "_clipped", wraps=effects._clipped) as clip:
                        scene = effects.preview_scene(effects.preview_effect(style), 2.3, place, PALETTE)
                    self.assertEqual(clip.call_count, 2)
                    self.assertEqual([call.args[1] for call in clip.call_args_list],
                                     [screen[:4] for screen in scene["screens"]])

    def test_every_style_is_anchored_at_the_shared_edge_before_native_replay(self):
        for style in STYLES:
            for place in ("edge", "corner", "notch"):
                with self.subTest(style=style, place=place):
                    with mock.patch.object(effects, "draw", wraps=effects.draw) as draw:
                        effects.preview_scene(effects.preview_effect(style), 2.3, place, PALETTE)
                    centres = []
                    for call in draw.call_args_list:
                        _fx, _kind, state, origin, scale = call.args
                        centres.append((origin[0] + state.point.x * scale,
                                        origin[1] + state.point.y * scale))
                        self.assertEqual(state.screen.w * scale, effects.PREVIEW_SCREEN[0])
                        self.assertEqual(state.screen.h * scale, effects.PREVIEW_SCREEN[1])
                    axis, edge = (1, 450) if place == "notch" else (0, 800)
                    self.assertTrue(all(abs(centre[axis] - edge) <= 2 for centre in centres))
                    self.assertLessEqual(abs(centres[0][axis] - centres[1][axis]), 3)


if __name__ == "__main__":
    unittest.main()
