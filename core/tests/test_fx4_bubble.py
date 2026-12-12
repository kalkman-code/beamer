import unittest
from types import SimpleNamespace

from core import effects, fx_bubble


class BubbleContainmentTests(unittest.TestCase):
    def test_all_edges_corners_and_notch_stay_local_through_the_pop(self):
        cases = [("edge", edge, None, xy) for edge, xy in (
            ("left", (0, 400)), ("right", (1200, 400)),
            ("top", (600, 0)), ("bottom", (600, 800)),
        )]
        cases += [("corner", "right" if "right" in corner else "left", corner, xy)
                  for corner, xy in (("top_left", (0, 0)), ("top_right", (1200, 0)),
                                     ("bottom_left", (0, 800)), ("bottom_right", (1200, 800)))]
        cases.append(("notch", "top", None, (600, 0)))
        for method, edge, corner, xy in cases:
            for dark in (True, False):
                for reduced in (True, False):
                    for kind in ("depart", "arrive"):
                        for frame in range(31):
                            t = frame / 60
                            s = effects.state(1200, 800, "mac", method, ["#ff0000"],
                                dark=dark, reduced=reduced, point=effects.point(*xy),
                                region=SimpleNamespace(kind=method, edge=edge, corner=corner),
                                notch={"x": 500, "y": 0, "w": 200, "h": 32, "r": 10},
                                edge=edge, since=t, pressure=0.8)
                            pen = effects.draw(fx_bubble.EFFECTS[0], kind, s)
                            if pen is None:
                                continue
                            with self.subTest(method=method, corner=corner, edge=edge,
                                              dark=dark, reduced=reduced, kind=kind, frame=frame):
                                left, top, right, bottom = pen.bounds
                                self.assertLessEqual(right - left, 100)
                                self.assertLessEqual(bottom - top, 100)
                                self.assertLessEqual(max(abs(left - xy[0]), abs(right - xy[0])), 80)
                                self.assertLessEqual(max(abs(top - xy[1]), abs(bottom - xy[1])), 100)
                                self.assertLessEqual(len(pen.ops), 10)

    def test_both_halves_are_empty_at_their_lifetime(self):
        for kind, seconds in (("depart", fx_bubble.DEPART_SECONDS),
                              ("arrive", fx_bubble.ARRIVE_SECONDS)):
            s = effects.state(1200, 800, "mac", "edge", [],
                point=effects.point(1200, 400), edge="right", since=seconds,
                region=SimpleNamespace(kind="edge", edge="right"))
            self.assertIsNone(effects.draw(fx_bubble.EFFECTS[0], kind, s))
