"""Source palette, motion continuity and physical cutout bounds for Charge orb."""

import unittest
from types import SimpleNamespace

from core import effects, fx_charge_orb
from core.tests.test_fx_charge_orb import arrival, departure


class FaithfulOrbTests(unittest.TestCase):
    def test_arrival_overshoot_has_no_radius_jump(self):
        fx = fx_charge_orb.EFFECTS[0]
        before = effects.draw(fx, "arrive", arrival(since=0.38 * 0.32 - 0.00001))
        after = effects.draw(fx, "arrive", arrival(since=0.38 * 0.32 + 0.00001))
        self.assertLess(max(abs(a - b) for a, b in zip(before.bounds, after.bounds)), 0.01)

    def test_notch_artwork_stays_below_physical_cutout(self):
        notch = {"x": 500, "y": 0, "w": 200, "h": 32, "r": 10}
        region = SimpleNamespace(kind="notch", edge="top", x=500, y=0, w=200, h=1)
        for kind in ("depart", "arrive"):
            for reduced in (False, True):
                for dark in (False, True):
                    for t in (None, 0.0, 0.03, 0.1216, 0.3, 0.45, 0.61):
                        if kind == "arrive" and t is None:
                            continue
                        for pressure in (0.05, 0.3, 0.7, 1.0):
                            s = effects.state(1200, 800, "mac", "notch", [], notch=notch,
                                              reduced=reduced, dark=dark, point=effects.point(600, 0),
                                              region=region, edge="top", since=t,
                                              pressure=pressure, along=0.5, tick=None)
                            pen = effects.draw(fx_charge_orb.EFFECTS[0], kind, s)
                            if pen:
                                self.assertGreaterEqual(pen.bounds[1], notch["h"], (kind, t, pressure, pen.bounds))
                                self.assertLess(max(pen.bounds[2] - pen.bounds[0], pen.bounds[3] - pen.bounds[1]), 160)

    def test_reduced_departure_geometry_stays_fixed_after_crossing(self):
        fx = fx_charge_orb.EFFECTS[0]
        frames = [effects.draw(fx, "depart", departure(since=t, reduced=True)) for t in (0.03, 0.2, 0.4)]
        self.assertEqual([op[1] for op in frames[0].ops], [op[1] for op in frames[-1].ops])
        self.assertGreater(frames[0].ops[0][3], frames[-1].ops[0][3])

    def test_low_pressure_uses_shared_drain_fade(self):
        s = departure(0.05, reduced=True)
        raw = effects.Pen()
        fx_charge_orb.EFFECTS[0].depart(raw, s)
        faded = effects.draw(fx_charge_orb.EFFECTS[0], "depart", s)
        for direct, wrapped in zip(raw.ops, faded.ops):
            self.assertAlmostEqual(wrapped[3], direct[3] * 0.5)
