import unittest
from types import SimpleNamespace

from core import effects
from core import fx_swirl_gate


def _state(method="edge", departing=True, pressure=0.7, since=None, reduced=False, dark=False):
    region = SimpleNamespace(kind="edge", edge="right", corner=None)
    if method == "corner":
        region.kind, region.corner = "corner", "top_right"
    return effects.state(
        1728, 1117, "mac", method, ["#e8412c", "#f6c31c", "#2b6cb0"],
        region=region if departing else None,
        point=effects.point(1727 if departing else 2, 469), edge="left",
        along=0.5, pressure=pressure, tick=None, since=since, reduced=reduced, dark=dark,
    )


class SwirlGateTests(unittest.TestCase):
    def test_notch_portal_keeps_the_side_contours_and_no_stroke_follows_the_hardware(self):
        for width, height, notch_width in ((1512, 982, 185), (1728, 1117, 200)):
            for kind in ("depart", "arrive"):
                for reduced in (False, True):
                    for since in ((None, .12, .3) if kind == "depart" else (0, .18, .54)):
                        with self.subTest(width=width, kind=kind, reduced=reduced, since=since):
                            n = SimpleNamespace(x=(width - notch_width) / 2, y=20, w=notch_width, h=32, r=10)
                            state = effects.state(
                                width, height, "mac", "notch", [fx_swirl_gate.SIGNATURE],
                                notch=vars(n),
                                region=SimpleNamespace(kind="notch", edge="top", corner=None),
                                point=effects.point(width / 2, 20), edge="top", pressure=.7,
                                since=since, reduced=reduced, tick=None, dark=True)
                            pen = effects.draw(fx_swirl_gate.EFFECTS[0], kind, state)
                            if pen is None and kind == "depart" and since is not None and since >= .3:
                                continue  # closed into the notch, as the side closes to a dot
                            self.assertTrue(pen and pen.ops)
                            self.assertEqual({op[0] for op in pen.ops}, {"fill", "stroke"})
                            # A stroke may cross the visible hardware edge, as a curl leaving the
                            # notch does, but never run along it as the old rim did, the whole
                            # edge: no stroke follows half the flat bottom within 2 points of it.
                            # A closing ring under half opacity is the thin-ring fade's to judge.
                            for op in pen.ops:
                                if op[0] != "stroke" or op[3] < .5:
                                    continue
                                run, last = 0.0, None
                                for p in op[1]:
                                    if len(p) != 3:
                                        last = None
                                        continue
                                    along = (abs(p[1] - (n.x + n.w / 2)) < n.w / 2 - n.r
                                             and abs(p[2] - (n.y + n.h)) < 2)
                                    run = run + abs(p[1] - last[1]) if along and last else 0.0
                                    last = p if along else None
                                    self.assertLess(run, (n.w - 2 * n.r) / 2, p)

    def test_a_steady_push_winds_the_vortex_on_the_frame_clock_without_slipping_back(self):
        # A push as the Mac's engine reports it: a 120-point wall, pointer events at 90 Hz that
        # each add a step, and a 300-point-a-second drain between them, read at 120 Hz frames.
        seen = []
        recorder = effects.Effect("probe", "probe", "subtle", "",
                                  lambda pen, s: (seen.append(s.pressure_eased), pen.fillRect(0, 0, 1, 1)),
                                  lambda pen, s: None, 0.48, 0.72)
        player, step, raw, last = effects.Player(), (120 / .6 + 300) / 90, 0.0, 0.0
        events = [k / 90 for k in range(54)]
        for frame in range(1, 72):
            now = frame / 120
            while events and events[0] <= now:
                raw, last = max(0.0, raw - 300 * (events[0] - last)) + step, events.pop(0)
            pressure = min(1.0, max(0.0, raw - 300 * (now - last)) / 120)
            player.push(now, "edge", {"kind": "edge", "edge": "right", "x": 1727, "y": 0, "w": 1, "h": 1117},
                        (1727, 500), pressure)
            player.frames(now, recorder, (1728, 1117, "mac"), ["#4dba27"], False, True)
        steps = [b - a for a, b in zip(seen, seen[1:])]
        self.assertGreater(len(steps), 60)
        self.assertGreaterEqual(min(steps[6:]), 0)
        self.assertGreater(seen[-1], .8)

    def test_departure_starts_where_the_push_left_the_vortex(self):
        for method in ("edge", "notch"):
            for eased in (.6, .9, 1):
                with self.subTest(method=method, eased=eased):
                    frames = []
                    for since in (None, 0):
                        s = effects.state(1512, 982, "mac", method, [fx_swirl_gate.SIGNATURE],
                            notch={"x": 663.5, "y": 0, "w": 185, "h": 32, "r": 10},
                            region=SimpleNamespace(kind=method, edge="top", corner=None),
                            point=effects.point(756, 0), edge="top", pressure=eased, pressure_eased=eased,
                            since=since, reduced=False, tick=None, dark=True)
                        frames.append(effects.draw(fx_swirl_gate.EFFECTS[0], "depart", s).ops)
                    self.assertEqual([op[1] for op in frames[0]], [op[1] for op in frames[1]])

    def test_a_draining_push_fades_with_the_raw_pressure_that_ends_it(self):
        # Released at 0.6: the eased value trails the drain, so the push's last frames must not
        # take their opacity from it or the push is cut off still showing.
        for method in ("edge", "notch"):
            with self.subTest(method=method):
                s = effects.state(1512, 982, "mac", method, [fx_swirl_gate.SIGNATURE],
                    notch={"x": 663.5, "y": 0, "w": 185, "h": 32, "r": 10},
                    region=SimpleNamespace(kind=method, edge="top", corner=None),
                    point=effects.point(756, 0), edge="top", pressure=.2, pressure_eased=.3,
                    since=None, reduced=False, tick=None, dark=True)
                pen = effects.Pen()
                fx_swirl_gate.EFFECTS[0].depart(pen, s)
                # The notch's thin-ring fade can only lower it further.
                self.assertLessEqual(pen.ops[0][3], .55 + .45 * .2 + 1e-9)

    def test_registered_effect_and_packs_are_selectable(self):
        self.assertEqual(effects.effect("swirl_gate").intensity, "showpiece")
        self.assertIn("swirl_gate_sunday_print", effects.PACK_IDS)
        self.assertEqual(effects.pack("swirl_gate_felt_tip")[1], [fx_swirl_gate.SIGNATURE])

    def test_reduced_notch_geometry_is_still_and_only_opacity_fades(self):
        for kind in ("depart", "arrive"):
            frames = []
            for since in (.03, .2):
                state = _state("notch", departing=kind == "depart", since=since, reduced=True)
                state.notch = SimpleNamespace(x=771, y=20, w=185, h=32, r=10)
                state.edge = "top"
                state.region = SimpleNamespace(kind="notch", edge="top", corner=None)
                frames.append(effects.draw(fx_swirl_gate.EFFECTS[0], kind, state).ops)
            self.assertEqual([op[1] for op in frames[0]], [op[1] for op in frames[1]])
            self.assertTrue(all(a[3] > b[3] for a, b in zip(*frames)))

    def test_departure_is_empty_at_rest_and_draws_under_pressure(self):
        effect = fx_swirl_gate.EFFECTS[0]
        self.assertIsNone(effects.draw(effect, "depart", _state(pressure=0)))
        self.assertTrue(effects.draw(effect, "depart", _state()).ops)

    def test_arrivals_cover_edge_corner_notch_reduced_and_one_colour(self):
        effect = fx_swirl_gate.EFFECTS[0]
        for method in ("edge", "corner", "notch"):
            with self.subTest(method=method):
                state = _state(method, departing=False, since=0.2, reduced=True)
                if method == "corner":
                    state.point = effects.point(2, 2)
                if method == "notch":
                    state.method = "notch"
                    state.notch = SimpleNamespace(x=771, y=0, w=185, h=32, r=10)
                    state.edge = "top"
                    state.point = effects.point(880, 37)
                state.palette = ["#5fd4f4"]
                self.assertTrue(effects.draw(effect, "arrive", state).ops)

    def test_single_colour_departure_keeps_the_authored_vortex(self):
        state = _state()
        expected = effects.draw(fx_swirl_gate.EFFECTS[0], "depart", state).ops
        state.palette = ["#5fd4f4"]
        ops = effects.draw(fx_swirl_gate.EFFECTS[0], "depart", state).ops
        self.assertEqual(ops, expected)

    def test_reduced_motion_keeps_geometry_still_while_fading(self):
        for kind in ("depart", "arrive"):
            frames = [effects.draw(fx_swirl_gate.EFFECTS[0], kind,
                                   _state(since=t, reduced=True)).ops for t in (0.03, 0.2)]
            self.assertEqual([op[1] for op in frames[0]], [op[1] for op in frames[1]])
            self.assertGreater(frames[0][0][3], frames[1][0][3])

    def test_effect_expires_after_its_duration(self):
        effect = fx_swirl_gate.EFFECTS[0]
        self.assertIsNone(effects.draw(effect, "arrive", _state(departing=False, since=0.72)))
        self.assertIsNone(effects.draw(effect, "depart", _state(since=0.48)))


if __name__ == "__main__":
    unittest.main()
