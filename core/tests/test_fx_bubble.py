import unittest
from types import SimpleNamespace

from core import effects


class BubbleEffectTests(unittest.TestCase):
    def state(self, method="edge", *, reduced=False, dark=True, since=None, pressure=0.65):
        region = SimpleNamespace(kind=method, edge="right", corner="top_right", x=1199, y=0, w=8, h=8)
        notch = {"x": 500, "y": 0, "w": 200, "h": 32, "r": 10}
        return effects.state(
            1200, 800, "mac", method, ["#88b9d1"], reduced=reduced, dark=dark, notch=notch,
            region=region, point=effects.point(1199, 0), along=0.5,
            pressure=pressure, since=since, edge="left",
        )

    def test_bubble_is_registered_with_its_colour_pack(self):
        bubble = effects.effect("bubble")

        self.assertIsNotNone(bubble)
        self.assertEqual(bubble.intensity, "quiet")
        self.assertIsNotNone(effects.pack("bubble_print"))

    def test_departure_and_arrival_draw_across_all_ways_and_appearances(self):
        bubble = effects.effect("bubble")

        for method in ("edge", "corner", "notch"):
            for dark in (True, False):
                with self.subTest(method=method, dark=dark):
                    self.assertTrue(effects.draw(bubble, "depart", self.state(method, dark=dark)).ops)
                    arrival = self.state(method, dark=dark, since=0.12)
                    self.assertTrue(effects.draw(bubble, "arrive", arrival).ops)

    def test_reduced_motion_keeps_geometry_fixed_as_pressure_and_time_change(self):
        bubble = effects.effect("bubble")
        before = effects.draw(bubble, "depart", self.state("edge", reduced=True, pressure=0.2)).ops
        after = effects.draw(bubble, "depart", self.state("edge", reduced=True, pressure=0.9)).ops
        self.assertEqual([op[1] for op in before], [op[1] for op in after])

        early = effects.draw(bubble, "arrive", self.state("edge", reduced=True, since=0.08)).ops
        late = effects.draw(bubble, "arrive", self.state("edge", reduced=True, since=0.3)).ops
        self.assertEqual([op[1] for op in early], [op[1] for op in late])

    def test_corner_arrival_spray_spreads_along_the_incoming_edge(self):
        bubble = effects.effect("bubble")
        ops = effects.draw(bubble, "arrive", self.state("corner", since=0.12)).ops
        dots = [op for op in ops[5:] if op[0] == "fill"]
        centres = {
            (round(op[1][0][1] - 1.6 - (index % 2) * 0.4, 3), round(op[1][0][2], 3))
            for index, op in enumerate(dots)
        }

        self.assertEqual(len(dots), 5)
        self.assertEqual(len(centres), 5)

    def test_light_bubble_has_a_dark_keyline_around_the_pastel_fill(self):
        bubble = effects.effect("bubble")
        ops = effects.draw(bubble, "arrive", self.state("edge", dark=False, since=0.12)).ops
        strokes = [op[2] for op in ops if op[0] == "stroke"]
        self.assertIn(effects.parse_colour("#168d83"), strokes)

    def test_pop_replaces_the_sphere_with_five_droplets(self):
        bubble = effects.effect("bubble")
        early = effects.draw(bubble, "arrive", self.state(since=0.08)).ops
        popped = effects.draw(bubble, "arrive", self.state(since=0.30)).ops
        self.assertEqual(len([op for op in early if op[0] == "stroke"]), 4)
        self.assertEqual(len([op for op in popped if op[0] == "stroke"]), 0)
        self.assertEqual(len([op for op in popped if op[0] == "fill"]), 5)


if __name__ == "__main__":
    unittest.main()
