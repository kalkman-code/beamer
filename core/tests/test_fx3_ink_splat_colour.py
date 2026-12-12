"""Comic print ink and palette override checks through actual Pen operations."""
import importlib.util
from pathlib import Path
import unittest

from core import fx_ink_splat as module

spec = importlib.util.spec_from_file_location(
    "signature_probe", Path(__file__).resolve().parents[2] /
    "docs/designs/crossing-effects/port_dump.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class PrintColourTests(unittest.TestCase):
    def test_all_modes_use_print_inks_and_ignore_palette_overrides(self):
        allowed = {probe.effects.parse_colour(c) for c in
                   ("#10c6cf", "#ed168c", "#ffe149", "#17152b", "#fff6df")}
        seen = set()
        visible = 0
        for fx in module.EFFECTS:
            for method, side, kind, bits in probe.probes():
                for reduced in (False, True):
                    for dark in (False, True):
                        state = probe.spec_for(method, side, kind, bits,
                                               ["#10c6cf"], reduced, dark)
                        original = probe.run(state, fx)
                        state["palette"] = ["#00ff00", "#ff00ff", "#ffff00"]
                        self.assertEqual(original, probe.run(state, fx))
                        for op in original:
                            r, g, b, alpha = op[2]
                            if alpha <= 0 or op[3] <= 0:
                                continue
                            self.assertIn(tuple(op[2]), allowed)
                            seen.add(tuple(op[2]))
                            visible += 1
        self.assertGreater(visible, 100)
        for colour in ("#10c6cf", "#ed168c", "#ffe149"):
            self.assertIn(probe.effects.parse_colour(colour), seen)


if __name__ == "__main__":
    unittest.main()

