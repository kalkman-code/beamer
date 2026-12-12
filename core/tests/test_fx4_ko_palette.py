"""Saved palettes cannot replace the authored smoke, star and impact colours."""
import unittest
from types import SimpleNamespace

from core import effects
from core import fx_ko_burst as subject


class SourcePaletteTests(unittest.TestCase):
    def test_saved_palettes_do_not_change_the_source_colours(self):
        for method in ("edge", "corner", "notch"):
            for dark in (False, True):
                for reduced in (False, True):
                    for kind in ("depart", "arrive"):
                        for since in ((None, 0.15) if kind == "depart" else (0.08, 0.36)):
                            frames = []
                            for palette in (["#ff00ff"], ["#00ff00", "#0000ff"]):
                                edge = "top" if method == "notch" else "right"
                                point = effects.point(880, 0) if method == "notch" else effects.point(1727, 0 if method == "corner" else 469)
                                region = SimpleNamespace(kind=method, edge=edge, corner="top_right")
                                state = effects.state(1728, 1117, "mac", method, palette,
                                                      dark=dark, reduced=reduced, point=point, region=region, edge=edge,
                                                      since=since, pressure=0.8, tick=None, along=0.5,
                                                      notch={"x": 771, "y": 0, "w": 185, "h": 32, "r": 10})
                                pen = effects.draw(subject.EFFECTS[0], kind, state)
                                self.assertTrue(pen and pen.ops)
                                frames.append(pen.ops)
                            self.assertEqual(frames[0], frames[1])
        for _, palette in subject.PACKS.values():
            self.assertEqual(palette, list(subject.PALETTE))


if __name__ == "__main__":
    unittest.main()
