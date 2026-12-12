import math
import unittest
from types import SimpleNamespace

from core import effects


def departure(pressure=0.7, *, since=None, reduced=False, edge="right", kind="edge", corner="top_right", dark=True):
    w, h = 1200.0, 800.0
    x, y = (w - 1, h * 0.5) if edge in ("right", "left") else (w * 0.5, 0 if edge == "top" else h - 1)
    if edge == "left":
        x = 0
    region = SimpleNamespace(kind=kind, edge=edge, corner=corner, x=x, y=y, w=1, h=1)
    return effects.state(w, h, "windows", "corner" if kind == "corner" else "edge", ["#8a54d6", "#34d9ce", "#ffcc4f"],
                         reduced=reduced, dark=dark, region=region, point=effects.point(x, y), along=0.5,
                         pressure=pressure, tick=None, since=since)


def arrival(*, since=0.12, reduced=False, edge="left", x=0, y=400):
    return effects.state(1200, 800, "windows", "edge", ["#8a54d6", "#34d9ce", "#ffcc4f"],
                         reduced=reduced, dark=False, point=effects.point(x, y), edge=edge, since=since)


class ChargeOrbTests(unittest.TestCase):
    def test_effect_and_colour_pack_are_registered(self):
        self.assertIn("charge_orb", effects.EFFECT_IDS)
        fx = effects.effect("charge_orb")
        self.assertIsNotNone(fx)
        self.assertIsNotNone(effects.pack("ion_drive"))

    def test_pressure_draws_bounded_orb_and_zero_pressure_is_empty(self):
        fx = effects.effect("charge_orb")
        self.assertIsNone(effects.draw(fx, "depart", departure(0)))
        pen = effects.draw(fx, "depart", departure(0.8))
        self.assertTrue(pen.ops)
        self.assertLessEqual(len(pen.ops), 100)
        self.assertLessEqual(sum(len(op[1]) for op in pen.ops), 1200)
        self.assertTrue(all(math.isfinite(value) for value in pen.bounds))
        self.assertIsNone(effects.draw(fx, "depart", departure(since=fx.depart_seconds)))

    def test_arrival_finishes_and_reduced_motion_keeps_geometry_fixed(self):
        fx = effects.effect("charge_orb")
        self.assertIsNone(effects.draw(fx, "arrive", arrival(since=fx.arrive_seconds)))
        early = effects.draw(fx, "arrive", arrival(since=0.04, reduced=True))
        late = effects.draw(fx, "arrive", arrival(since=0.24, reduced=True))
        self.assertTrue(early.ops)
        self.assertEqual([op[1] for op in early.ops], [op[1] for op in late.ops])

    def test_departure_supports_every_edge_corner_notch_and_wallpaper_mode(self):
        fx = effects.effect("charge_orb")
        for edge in ("left", "right", "top", "bottom"):
            with self.subTest(edge=edge):
                self.assertTrue(effects.draw(fx, "depart", departure(edge=edge, dark=False)).ops)
        for corner in ("top_left", "top_right", "bottom_left", "bottom_right"):
            with self.subTest(corner=corner):
                self.assertTrue(effects.draw(fx, "depart", departure(kind="corner", corner=corner)).ops)
        notch_region = SimpleNamespace(kind="notch", edge="top", x=500, y=0, w=200, h=1)
        notch = effects.state(1200, 800, "mac", "notch", ["#8a54d6"], notch={"x": 500, "y": 0, "w": 200, "h": 32, "r": 10},
                              region=notch_region, point=effects.point(600, 0), along=0.5,
                              pressure=0.7, tick=None, since=None)
        self.assertTrue(effects.draw(fx, "depart", notch).ops)

    def test_reduced_motion_keeps_pressure_geometry_fixed(self):
        fx = effects.effect("charge_orb")
        light = effects.draw(fx, "depart", departure(0.3, reduced=True, dark=False))
        heavy = effects.draw(fx, "depart", departure(0.9, reduced=True, dark=False))
        self.assertEqual([op[1] for op in light.ops], [op[1] for op in heavy.ops])


if __name__ == "__main__":
    unittest.main()
