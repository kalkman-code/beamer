import json
import math
from pathlib import Path
from types import SimpleNamespace
import unittest

from core import effects


PALETTE = ("#55d8f4", "#78ffbd", "#fbda69")


def state(*, since=None, pressure=0.7, reduced=False, edge="right", at=(799, 220)):
    return effects.state(800, 450, "windows", "edge", PALETTE, reduced=reduced,
                         region=SimpleNamespace(kind="edge", edge=edge, x=799, y=0, w=1, h=450),
                         point=effects.point(*at), edge=edge, pressure=pressure,
                         since=since, tick=None, along=0.5)


def marks(pen):
    return [op[:2] + ((op[2].kind, op[2].geometry, op[2].stops)
                      if isinstance(op[2], effects.Gradient) else op[2],) + op[3:]
            for op in pen.ops] if pen else []


class DissolveTests(unittest.TestCase):
    def test_selectable_for_crossing_switch_and_passive_presets(self):
        self.assertIn("dissolve", effects.EFFECT_IDS)
        self.assertIn("dissolve", effects.SWITCH_STYLES)
        self.assertEqual(effects.effect("dissolve").intensity, "quiet")
        schema = json.loads((Path(__file__).parents[1] / "design_preset.schema.json").read_text())
        for key in ("style", "arrival"):
            self.assertIn("dissolve", schema["properties"]["design"]["properties"][key]["enum"])

    def test_short_bounded_particles_finish_and_zero_pressure_is_empty(self):
        fx = effects.effect("dissolve")
        self.assertIsNotNone(fx)
        self.assertLess(fx.depart_seconds, 0.4)
        self.assertLess(fx.arrive_seconds, 0.4)
        self.assertLess(max(fx.depart_seconds, fx.arrive_seconds) * 2.5, 0.4)
        self.assertIsNone(effects.draw(fx, "depart", state(pressure=0)))
        for kind, duration in (("depart", fx.depart_seconds), ("arrive", fx.arrive_seconds)):
            for step in range(10):
                pen = effects.draw(fx, kind, state(since=duration * step / 10))
                self.assertIsNotNone(pen)
                self.assertLessEqual(len(pen.ops), 8)
                self.assertLessEqual(sum(len(op[1]) for op in pen.ops), 1200)
                self.assertTrue(all(math.isfinite(v) for v in pen.bounds))
            self.assertIsNone(effects.draw(fx, kind, state(since=duration)))

    def test_reduced_motion_changes_opacity_without_moving_particles(self):
        fx = effects.effect("dissolve")
        self.assertIsNotNone(fx)
        for kind in ("depart", "arrive"):
            frames = [effects.draw(fx, kind, state(since=t, reduced=True)) for t in (0.03, 0.10)]
            self.assertEqual([op[1] for op in frames[0].ops], [op[1] for op in frames[1].ops])
            self.assertNotEqual([op[3] for op in frames[0].ops], [op[3] for op in frames[1].ops])

    def test_departure_expands_and_arrival_reforms_without_overshoot(self):
        fx = effects.effect("dissolve")
        self.assertIsNotNone(fx)
        for kind, growing in (("depart", True), ("arrive", False)):
            areas = []
            for t in (0.01, 0.04, 0.08):
                pen = effects.draw(fx, kind, state(since=t, at=(400, 220)))
                x0, y0, x1, y1 = pen.bounds
                areas.append((x1 - x0) * (y1 - y0))
            self.assertEqual(areas, sorted(areas, reverse=not growing))

    def test_boundary_and_notch_particles_remain_visible_on_their_display(self):
        fx = effects.effect("dissolve")
        self.assertIsNotNone(fx)
        for edge, at in (("left", (0, 220)), ("right", (800, 220)),
                         ("top", (400, 0)), ("bottom", (400, 450))):
            for kind in ("depart", "arrive"):
                s = state(edge=edge, at=at, since=0.08)
                pen = effects.draw(fx, kind, s)
                self.assertTrue(pen and pen.bounds)
                x0, y0, x1, y1 = pen.bounds
                self.assertGreater(x1, 0)
                self.assertLess(x0, 800)
                self.assertGreater(y1, 0)
                self.assertLess(y0, 450)
        s = state(edge="top", at=(400, 0))
        s.method = s.region.kind = "notch"
        s.notch = SimpleNamespace(x=300, y=0, w=200, h=32, r=8)
        pen = effects.draw(fx, "depart", s)
        ys = [segment[2] for op in pen.ops for segment in op[1] if len(segment) > 2]
        self.assertGreaterEqual(min(ys), 32)

    def test_every_style_receives_the_same_live_resistance_pressure(self):
        region = dict(kind="edge", edge="right", x=799, y=0, w=1, h=450)
        for style in dict.fromkeys((*effects.CLASSIC, *effects.EFFECT_IDS)):
            fx = effects.preview_effect(style)
            frames = []
            for pressure in (0.2, 0.8):
                player = effects.Player()
                player.push(0, "edge", region, (799, 220), pressure)
                frame = player.frames(0, fx, (800, 450, "windows"), PALETTE, False, True)
                self.assertTrue(frame, style)
                self.assertEqual(player.depart["pressure"], pressure)
                frames.append([marks(pen) for pen in frame])
                player.push(1, "edge", region, (799, 220), 0)
                player.release()
                self.assertFalse(player.busy, style)
                self.assertEqual(player.frames(1, fx, (800, 450, "windows"), PALETTE, False, True), [])
            self.assertNotEqual(frames[0], frames[1], style)


if __name__ == "__main__":
    unittest.main()
