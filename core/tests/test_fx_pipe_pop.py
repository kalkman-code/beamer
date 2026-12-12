import math
import unittest
from types import SimpleNamespace

from core import effects


W, H = 1728.0, 1117.0
NOTCH = {"x": 771.0, "y": 0.0, "w": 185.0, "h": 32.0, "r": 10.0}
PALETTE = effects.pack("pipe_pop_sunday_print")[1]


def state(method="edge", *, pressure=0.8, since=None, reduced=False, dark=True, arrival=False):
    if method == "corner":
        point = effects.point(W - 1, 0)
        region = SimpleNamespace(kind="corner", edge="right", corner="top_right", x=W - 8, y=0, w=8, h=8)
    elif method == "notch":
        point = effects.point(NOTCH["x"] + NOTCH["w"] / 2, 0)
        region = SimpleNamespace(kind="notch", edge="top", x=NOTCH["x"], y=0, w=NOTCH["w"], h=1)
    else:
        point = effects.point(W - 1, H * 0.42)
        region = SimpleNamespace(kind="edge", edge="right", x=W - 1, y=0, w=1, h=H)
    fields = {"point": point, "since": since}
    if arrival:
        fields["edge"] = "left" if method != "notch" else "top"
        point = effects.point(2, 4) if method == "corner" else (
            effects.point(NOTCH["x"] + NOTCH["w"] / 2, NOTCH["h"] + 5) if method == "notch"
            else effects.point(2, H * 0.42))
        fields["point"] = point
    else:
        fields.update(region=region, along=0.42, pressure=pressure, tick=None)
    return effects.state(W, H, "mac", method, PALETTE, reduced=reduced, dark=dark,
                         notch=NOTCH if method == "notch" else None, **fields)


class PipePopTests(unittest.TestCase):
    def test_registry_exposes_only_the_pipe_pop_effect_and_its_print_packs(self):
        fx = effects.effect("pipe_pop")
        self.assertEqual((fx.name, fx.intensity), ("Pipe pop", "medium"))
        self.assertEqual((fx.depart_seconds, fx.arrive_seconds), (0.44, 0.62))
        self.assertEqual([effects.pack(pack)[0] for pack in ("pipe_pop_sunday_print", "pipe_pop_halftone", "pipe_pop_felt_tip")],
                         ["Sunday print", "Halftone", "Felt tip"])

    def test_rest_and_completed_frames_draw_nothing(self):
        fx = effects.effect("pipe_pop")
        self.assertIsNone(effects.draw(fx, "depart", state(pressure=0)))
        self.assertIsNone(effects.draw(fx, "arrive", state(since=0.63, arrival=True)))

    def test_edge_corner_notch_and_return_edge_draw_bounded_frames(self):
        fx = effects.effect("pipe_pop")
        for method in ("edge", "corner", "notch"):
            with self.subTest(method=method):
                for kind, s in (("depart", state(method=method, pressure=0.9)),
                                ("arrive", state(method=method, since=0.12, arrival=True))):
                    pen = effects.draw(fx, kind, s)
                    self.assertGreater(len(pen.ops), 0)
                    self.assertLessEqual(len(pen.ops), 32)
                    self.assertIsNotNone(pen.bounds)
                    self.assertLessEqual(pen.bounds[2] - pen.bounds[0], 260)
                    self.assertLessEqual(pen.bounds[3] - pen.bounds[1], 260)
        returning = effects.state(W, H, "windows", "edge", PALETTE, point=effects.point(0, H / 2),
                                  region=SimpleNamespace(kind="edge", edge="left", x=0, y=0, w=1, h=H),
                                  along=0.5, pressure=0.5, tick=None, since=0.1)
        self.assertGreater(len(effects.draw(fx, "depart", returning).ops), 0)

    def test_reduced_motion_keeps_geometry_fixed(self):
        fx = effects.effect("pipe_pop")
        low = effects.draw(fx, "depart", state(pressure=0.2, reduced=True))
        high = effects.draw(fx, "depart", state(pressure=0.9, reduced=True))
        self.assertEqual([op[1:3] for op in low.ops], [op[1:3] for op in high.ops])
        early = effects.draw(fx, "arrive", state(since=0.08, reduced=True, arrival=True))
        late = effects.draw(fx, "arrive", state(since=0.42, reduced=True, arrival=True))
        self.assertEqual([op[1:3] for op in early.ops], [op[1:3] for op in late.ops])
        self.assertEqual(len(early.ops), len(late.ops))

    def test_one_colour_and_light_wallpaper_are_supported(self):
        fx = effects.effect("pipe_pop")
        for method in ("edge", "corner", "notch"):
            s = state(method=method, since=0.12, dark=False, arrival=True)
            s.palette = ["#5fd4f4"]
            self.assertGreater(len(effects.draw(fx, "arrive", s).ops), 0)

    def test_arrival_keeps_an_open_mouth_and_green_cylinder(self):
        from core import fx_pipe_pop
        fx = effects.effect("pipe_pop")
        for kind in ("depart", "arrive"):
            pen = effects.draw(fx, kind, state(since=0.16, arrival=kind == "arrive"))
            fills = [op for op in pen.ops if op[0] == "fill"]
            colours = {tuple(round(c * 255) for c in op[2][:3]) for op in fills}
            self.assertIn((54, 184, 63), colours)
            self.assertIn((178, 238, 96), colours)
            self.assertIn((20, 107, 45), colours)
            mouth_rgb = tuple(int(fx_pipe_pop.INK[i:i + 2], 16) / 255 for i in (1, 3, 5))
            mouth = [op for op in fills if op[2][:3] == mouth_rgb
                     and any(segment[0] == "C" for segment in op[1])]
            self.assertEqual(len(mouth), 1)

    def test_full_timelines_stay_contained_on_all_edges_and_corners(self):
        fx = effects.effect("pipe_pop")
        anchors = [("edge", "left", 0, H / 2), ("edge", "right", W, H / 2),
                   ("edge", "top", W / 2, 0), ("edge", "bottom", W / 2, H),
                   ("corner", "left", 0, 0), ("corner", "right", W, 0),
                   ("corner", "left", 0, H), ("corner", "right", W, H),
                   ("notch", "top", W / 2, 0)]
        for method, edge, x, y in anchors:
            for dark in (True, False):
                for reduced in (True, False):
                    for kind in ("depart", "arrive"):
                        duration = fx.depart_seconds if kind == "depart" else fx.arrive_seconds
                        for i in range(21):
                            s = state(method, since=i * duration / 20, dark=dark,
                                      reduced=reduced, arrival=kind == "arrive")
                            s.point = effects.point(x, y)
                            s.edge = edge
                            if kind == "depart":
                                s.region.edge = edge
                            pen = effects.draw(fx, kind, s)
                            if pen is None:
                                self.assertEqual(i, 20)
                                continue
                            self.assertTrue(all(math.isfinite(v) for v in pen.bounds))
                            self.assertLessEqual(pen.bounds[2] - pen.bounds[0], 260)
                            self.assertLessEqual(pen.bounds[3] - pen.bounds[1], 260)
                            self.assertLessEqual(len(pen.ops), 32)


if __name__ == "__main__":
    unittest.main()
