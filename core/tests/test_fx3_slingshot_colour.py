"""The authored material palette remains independent of a user's colour pack."""
import importlib.util
from pathlib import Path
import unittest

from core import fx_slingshot as module

spec = importlib.util.spec_from_file_location(
    "signature_probe", Path(__file__).resolve().parents[2] /
    "docs/designs/crossing-effects/port_dump.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class SignatureColourTests(unittest.TestCase):
    def test_all_modes_keep_wood_elastic_and_cream_and_ignore_palette_overrides(self):
        allowed = {probe.effects.parse_colour(c)[:3] for c in
                   ("#302017", "#a95f2b", "#d59548", "#d5ac74", "#8b4b27", "#fff4d8")}
        visible = 0
        colours = set()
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
                            self.assertIn((r, g, b), allowed)
                            colours.add((r, g, b))
                            visible += 1
        self.assertGreater(visible, 100)
        self.assertEqual(colours, allowed)


if __name__ == "__main__":
    unittest.main()

