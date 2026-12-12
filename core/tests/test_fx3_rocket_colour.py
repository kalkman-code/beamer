"""Smoke, ignition and distant-glint behaviour through actual Pen operations."""
import colorsys
import importlib.util
from pathlib import Path
import unittest

from core import fx_rocket as module
from core.tests.test_effect_sets import edge_departure

spec = importlib.util.spec_from_file_location(
    "signature_probe", Path(__file__).resolve().parents[2] /
    "docs/designs/crossing-effects/port_dump.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class RocketColourTests(unittest.TestCase):
    def test_source_palette_ignores_overrides_without_tinting_smoke_like_fire(self):
        smoke = fire = 0
        for fx in module.EFFECTS:
            for method, side, kind, bits in probe.probes():
                for reduced in (False, True):
                    for dark in (False, True):
                        state = probe.spec_for(method, side, kind, bits,
                                               [module.SIGNATURE], reduced, dark)
                        original = probe.run(state, fx)
                        state["palette"] = ["#00ff00", "#ff00ff", "#ffff00"]
                        self.assertEqual(original, probe.run(state, fx))
                        for op in original:
                            r, g, b, alpha = op[2]
                            if alpha <= 0 or op[3] <= 0:
                                continue
                            hue, lightness, saturation = colorsys.rgb_to_hls(r, g, b)
                            if op[0] == "fill":
                                smoke += saturation < 0.2 and lightness > 0.5
                                fire += saturation > 0.6 and 0.02 < hue < 0.18
        self.assertGreater(smoke, 100)
        self.assertGreater(fire, 50)

    def test_launch_contracts_to_one_distant_glint_before_expiring(self):
        for fx in module.EFFECTS:
            frames = []
            for fraction in (0.12, 0.35, 0.84):
                state = edge_departure("top", 0.5, 0, since=fx.depart_seconds * fraction)
                frames.append(probe.effects.draw(fx, "depart", state))
            early, middle, glint = frames
            self.assertGreater(early.bounds[3] - early.bounds[1], middle.bounds[3] - middle.bounds[1])
            self.assertGreater(middle.bounds[3] - middle.bounds[1], glint.bounds[3] - glint.bounds[1])
            self.assertEqual(len(glint.ops), 2)
            self.assertTrue(any(op[0] == "fill" and min(op[2][:3]) > 0.8 for op in glint.ops))

    def test_arrival_smoke_ring_fades_before_its_lifetime_ends(self):
        for fx in module.EFFECTS:
            spec = probe.spec_for("edge", "pc", "arrive", {"since": fx.arrive_seconds * 0.99}, [], False, True)
            ops = probe.run(spec, fx)
            self.assertGreater(ops[0][3], 0)
            self.assertLess(ops[0][3], 0.02)


if __name__ == "__main__":
    unittest.main()

