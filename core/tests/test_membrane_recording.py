"""Membrane's halo and pigment must share their frame's exact recorded geometry."""

from types import SimpleNamespace
import unittest
from unittest import mock

from core import effects, fx_membrane


class MembraneRecordingTests(unittest.TestCase):
    def test_each_layer_builds_geometry_once_for_its_halo_and_pigment(self):
        pen = effects.Pen()
        layers = []
        for y in (2, 8):
            def path(ctx, y=y):
                ctx.beginPath()
                ctx.moveTo(1, y)
                ctx.lineTo(12, y)
            layers.append(SimpleNamespace(path=mock.Mock(side_effect=path), lw=1.5, halo=1,
                                          paint=lambda _ctx, under: '#000' if under else '#fed'))
        fx_membrane.render(pen, SimpleNamespace(dark=True), layers)
        self.assertEqual([layer.path.call_count for layer in layers], [1, 1])
        self.assertEqual(len(pen.ops), 4)
        for first, second in ((pen.ops[0], pen.ops[2]), (pen.ops[1], pen.ops[3])):
            self.assertEqual(first[1], second[1])
            self.assertIsNot(first[1], second[1])
            self.assertEqual(first[4], 'source-over')
            self.assertEqual(second[4], 'lighter')
        self.assertNotEqual(pen.ops[0][1], pen.ops[1][1])

    def test_colours_are_exactly_what_their_rgba_text_parsed_to(self):
        # The text form cost a format and a regex parse per gradient stop.
        import math
        for c in ((88.7, 200.2, 240.9), (0.0, 255.0, 254.999), (-3.2, 300.0, 17.5)):
            for a in (0.0, 0.0004, 0.0005, 0.1234, 0.5, 0.9996, 1.0, 1.7, -0.2):
                text = f"rgba({math.trunc(c[0])},{math.trunc(c[1])},{math.trunc(c[2])},{effects.clamp(a):.3f})"
                self.assertEqual(fx_membrane.rgba(c, a), effects.parse_colour(text))
                self.assertEqual(fx_membrane.ink(a), effects.parse_colour(f"rgba(0,0,0,{effects.clamp(a):.3f})"))

    def test_finite_keeps_its_range_and_types(self):
        from core import design_policy
        design_policy.finite((0, 1.5, -10_000_000, 10_000_000.0, True))
        for bad in (float("nan"), float("inf"), -float("inf"), 10_000_000.5, -10_000_001, "1", None, 1j):
            with self.subTest(bad=bad):
                with self.assertRaises(design_policy.RenderLimit):
                    design_policy.finite((1.0, bad))


if __name__ == '__main__':
    unittest.main()
