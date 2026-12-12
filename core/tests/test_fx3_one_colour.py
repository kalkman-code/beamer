"""The authored portal palette survives saved palettes and every crossing mode."""
import unittest
from types import SimpleNamespace

from core import effects
from core import fx_swirl_gate as subject


class SignatureColourTests(unittest.TestCase):
    def test_saved_palettes_cannot_replace_the_green_vortex(self):
        allowed = {tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))
                   for h in ("#123b19", "#4dba27", "#9ee83a", "#e4f58b")}
        for method in ("edge", "corner", "notch"):
            for dark in (False, True):
                for reduced in (False, True):
                    for kind in ("depart", "arrive"):
                        for since in ((None, 0.15) if kind == "depart" else (0.08, 0.3)):
                            with self.subTest(method=method, dark=dark, reduced=reduced, kind=kind, since=since):
                                edge = "top" if method == "notch" else "right"
                                point = effects.point(880, 0) if method == "notch" else effects.point(1727, 0 if method == "corner" else 469)
                                region = SimpleNamespace(kind=method, edge=edge, corner="top_right")
                                state = effects.state(1728, 1117, "mac", method, ["#ff0000", "#00ff00", "#0000ff"],
                                                      dark=dark, reduced=reduced, point=point, region=region, edge=edge,
                                                      since=since, pressure=0.8, tick=None, along=0.5,
                                                      notch={"x": 771, "y": 0, "w": 185, "h": 32, "r": 10})
                                pen = effects.draw(subject.EFFECTS[0], kind, state)
                                self.assertTrue(pen and pen.ops)
                                paints = set()
                                for op in pen.ops:
                                    self.assertIsInstance(op[2], tuple)
                                    paints.add(op[2][:3])
                                # The notch keeps the side's ink contours as well as its greens.
                                self.assertEqual(paints, allowed)
        for _, palette in subject.PACKS.values():
            self.assertEqual(palette, [subject.SIGNATURE])


if __name__ == "__main__":
    unittest.main()
