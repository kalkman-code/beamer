"""Five-monitor crossings use the touched display, including after an input switch."""

import copy
import unittest

from core import crossing_state, owner, protocol, receiver, return_edge, ways
from core.return_edge import Rect
from mac_app.crossing import CrossingEngine


MAC = protocol.id_text(b"m" * 16)
PC = protocol.id_text(b"w" * 16)
PUSH = {"left": (-160, 0), "right": (160, 0), "top": (0, -160), "bottom": (0, 160)}

# Mac coordinates are logical points (a 2x primary beside a 1x external display);
# Windows rectangles are in its pointer coordinate space, including mixed-DPI sizes.
MAC_SCREENS = {"0": Rect(0, 0, 1440, 900), "1": Rect(-1920, -180, 1920, 1080)}
PC_SCREENS = {"0": Rect(0, 0, 2560, 1440), "1": Rect(-1920, -240, 1920, 1080)}


def tile(x, y, screens):
    bounds = return_edge.union(screens.values())
    return dict(x=x, y=y, w=bounds.width, h=bounds.height,
                displays={key: dict(x=r.x, y=r.y, w=r.width, h=r.height)
                          for key, r in screens.items()})


def settings(layout, home=MAC):
    remote = PC if home == MAC else MAC
    return dict(machine_id=home, peers=[dict(id=remote, port=24820, ways=dict(
        edge=True, thirds=list(return_edge.PARTS), edges=[], corner=False,
        corner_at="top_left", corners=[], notch=False))], zones=[],
        layout=copy.deepcopy(layout), layout_set_at=1, layout_by=MAC)


def compile_layout(layout, home=MAC):
    result = ways.compile_layout(settings(layout, home), layout, capable={MAC, PC},
                                 platform="mac" if home == MAC else "pc", now=100)
    if not result["accepted"]:
        raise AssertionError(result)
    return result["settings"]


def mac_feed(config, screens, point, side):
    engine = CrossingEngine.from_zones(dict(resistance_px=120, block_while_dragging=True),
                                       config["zones"], config["peers"])
    bounds = return_edge.union(screens.values())
    return engine.feed(*point, *PUSH[side],
                       (bounds.x, bounds.y, bounds.right + 1, bounds.bottom + 1), 100,
                       displays=[(r.x, r.y, r.right + 1, r.bottom + 1)
                                 for r in screens.values()])


class FiveMonitorLayouts(unittest.TestCase):
    def test_left_above_and_below_cross_at_the_corresponding_windows_position(self):
        # PC tile positions align PC0 with the Mac's left screen. Landings are hand-derived
        # in PC0's native coordinates, rather than computed using map helpers.
        left_primary = {"0": Rect(0, 0, 1920, 1080), "1": Rect(1920, 180, 1440, 900)}
        cases = (
            ("left", (-6400, -420), (-1920, 360), (2559, 540), "right"),
            ("top", (-3840, -1860), (-960, -180), (960, 1439), "bottom"),
            ("bottom", (-3840, 660), (-960, 899), (960, 0), "top"),
        )
        primary_left_cases = (
            ("left", (-4480, -240), (0, 540), (2559, 540), "right"),
            ("top", (-1920, -1680), (960, 0), (960, 1439), "bottom"),
            ("bottom", (-1920, 840), (960, 1079), (960, 0), "top"),
        )
        matrix = [(MAC_SCREENS, (-1920, -180), "1", case) for case in cases]
        matrix += [(left_primary, (0, 0), "0", case) for case in primary_left_cases]
        for native, mac_origin, source_display, case in matrix:
            side, pc_origin, point, landing, target_side = case
            for map_scale in (1, .1):
                with self.subTest(side=side, primary_left=native is left_primary, map_scale=map_scale):
                    self.check_crossing(native, mac_origin, source_display, side, pc_origin,
                                        point, landing, target_side, map_scale)

    def check_crossing(self, native, mac_origin, source_display, side, pc_origin,
                       point, landing, target_side, map_scale):
        layout = {MAC: tile(*mac_origin, native), PC: tile(*pc_origin, PC_SCREENS)}
        for surface in layout.values():
            for key in ("x", "y", "w", "h"):
                surface[key] = round(surface[key] * map_scale)
        config = compile_layout(layout)
        step = mac_feed(config, native, point, side)
        self.assertTrue(step.crossed, config["zones"])
        self.assertEqual((step.peer, step.source_display, step.display, step.side),
                         (PC, source_display, "0", target_side))
        actual = return_edge.arrival_position(list(PC_SCREENS.values()), step.edge,
                                              step.offset, step.display, step.side, PC_SCREENS)
        self.assertLessEqual(abs(actual[0] - landing[0]), 2)
        self.assertLessEqual(abs(actual[1] - landing[1]), 2)
        hand = owner.Owner(MAC, lambda: 100)
        hand.link_up(PC, True)
        actions = hand.go(step.peer, step.edge, step.offset, step.display, step.side)
        take = next(a.message["data"] for a in actions if isinstance(a, owner.Send)
                    and a.message["type"] == "focus" and a.message["data"].get("target") == PC)
        self.assertEqual((take["display"], take["side"]), ("0", target_side))
        hand.accept(PC, {"route": hand.route})
        self.assertEqual(hand.on, PC)

    def test_gap_and_covered_seam_have_no_peer_wall(self):
        screens = {"0": Rect(0, 0, 1440, 900), "1": Rect(-1920, -180, 1820, 1080)}
        layout = {MAC: tile(-1920, -180, screens), PC: tile(-6400, -420, PC_SCREENS)}
        config = compile_layout(layout)
        for point, side in (((-100, 360), "right"), ((0, 360), "left"), ((-50, 360), "left")):
            with self.subTest(point=point, side=side):
                self.assertFalse(mac_feed(config, screens, point, side).crossed)

    def test_reciprocal_windows_wall_uses_its_named_display(self):
        layout = {MAC: tile(-1920, -180, MAC_SCREENS), PC: tile(-6400, -420, PC_SCREENS)}
        config = compile_layout(layout, PC)
        models = receiver.zone_models(config["zones"], config["peers"], {b"m" * 16}, 120)
        edge_models = [model for _, model in models if model.edge == "right"]
        self.assertTrue(edge_models)
        for model in edge_models:
            result = model.feed(list(PC_SCREENS.values()), (2559, 540), 160, 0,
                                display_map=PC_SCREENS)
            self.assertEqual(result.action, return_edge.CROSS)
            self.assertEqual((result.display, result.side), ("1", "left"))
            self.assertAlmostEqual(result.offset, .5, delta=.002)

    def test_fifth_display_appears_disappears_and_returns_on_either_machine(self):
        for home, native, fifth in (
                (MAC, MAC_SCREENS, Rect(1440, 0, 1280, 720)),
                (PC, PC_SCREENS, Rect(2560, 0, 1280, 720))):
            with self.subTest(home=home):
                layout = {MAC: tile(-1920, -180, MAC_SCREENS),
                          PC: tile(-6400, -420, PC_SCREENS)}
                config = compile_layout(layout, home)
                before = copy.deepcopy(config)
                for index, screens in enumerate(({**native, "2": fifth}, native,
                                                  {**native, "2": fifth})):
                    result = crossing_state.displays_changed(config,
                        platform="mac" if home == MAC else "pc", own_displays=screens,
                        now=200 + index, capable={MAC, PC})
                    self.assertTrue(result["changed"])
                    self.assertTrue(result["send_picture"])
                    config = result["settings"]
                    self.assertEqual(set(config["layout"][home]["displays"]), set(screens))
                    self.assertGreater(config["layout_set_at"], before["layout_set_at"])
                    zones = [z for z in config["zones"] if z["kind"] in ("edge", "part")]
                    self.assertTrue(zones, "Input switching removed the existing Mac-left/PC-right route")
                    self.assertEqual({(z.get("display"), z.get("side"), z.get("target_display"))
                                      for z in zones},
                                     {("1", "left", "0")} if home == MAC else
                                     {("2" if "2" in screens else "0", "right", "1")})
                    if home == MAC:
                        step = mac_feed(config, screens, (-1920, 360), "left")
                        self.assertTrue(step.crossed)
                        self.assertEqual((step.display, step.side), ("0", "right"))
                        actual = return_edge.arrival_position(list(PC_SCREENS.values()), step.edge,
                            step.offset, step.display, step.side, PC_SCREENS)
                        self.assertEqual(actual[0], 2559)
                        self.assertLessEqual(abs(actual[1] - 540), 2)
                    else:
                        models = receiver.zone_models(config["zones"], config["peers"], {b"m" * 16}, 120)
                        point = (3839, 360) if "2" in screens else (2559, 540)
                        outcomes = [model.feed(list(screens.values()), point, 160, 0,
                                               display_map=screens) for _, model in models]
                        crossed = [outcome for outcome in outcomes if outcome.action == return_edge.CROSS]
                        self.assertEqual(len(crossed), 1)
                        self.assertEqual((crossed[0].display, crossed[0].side), ("1", "left"))
                unchanged = crossing_state.displays_changed(config,
                    platform="mac" if home == MAC else "pc", own_displays=screens,
                    now=300, capable={MAC, PC})
                self.assertFalse(unchanged["changed"])


class DisplayWalls(unittest.TestCase):
    def test_named_wall_never_captures_far_into_a_different_display_or_a_gap(self):
        stacked = {"0": Rect(0, 0, 2560, 1440), "1": Rect(-240, -1080, 1920, 1080)}
        cases = (
            ("left", PC_SCREENS, "0", (-1920, 400)),
            ("right", PC_SCREENS, "1", (2559, 400)),
            ("top", stacked, "0", (500, -1080)),
            ("bottom", stacked, "1", (500, 1439)),
            ("left", PC_SCREENS, "0", (-100, 1200)),
            ("right", PC_SCREENS, "1", (100, -120)),
            ("top", stacked, "0", (2000, -500)),
            ("bottom", stacked, "1", (-100, 500)),
        )
        for side, screens, display, point in cases:
            with self.subTest(side=side, display=display, point=point):
                model = return_edge.ReturnEdge(side, display=display, clock=lambda: 100)
                result = model.feed(list(screens.values()), point, *PUSH[side], display_map=screens)
                self.assertEqual(result.action, return_edge.PASS)

    def test_named_wall_holds_on_its_own_seam_and_ignores_adjacent_display(self):
        screens = {"0": Rect(-1920, 0, 1920, 1080), "1": Rect(0, 0, 1440, 900)}
        model = return_edge.ReturnEdge("right", display="0", clock=lambda: 100)
        on_neighbour = model.feed(list(screens.values()), (0, 400), 20, 0, display_map=screens)
        self.assertEqual((on_neighbour.action, on_neighbour.position), (return_edge.PASS, None))
        on_wall = model.feed(list(screens.values()), (-1, 400), 20, 0, display_map=screens)
        self.assertEqual((on_wall.action, on_wall.position), (return_edge.HOLD, (-1, 400)))

    def test_removed_display_wall_does_not_fall_back_to_the_desktop_edge(self):
        for model_type, args in ((return_edge.ReturnEdge, ()),
                                 (return_edge.PartEdge, (return_edge.PARTS,))):
            for side, point in (("left", (-1920, 400)), ("right", (2559, 400)),
                                ("top", (1000, 0)), ("bottom", (1000, 1439))):
                with self.subTest(model=model_type.__name__, side=side):
                    model = model_type(side, *args, display="2", clock=lambda: 100)
                    result = model.feed(list(PC_SCREENS.values()), point, *PUSH[side],
                                        display_map=PC_SCREENS)
                    self.assertEqual(result.action, return_edge.PASS)

    def test_pressure_on_a_staggered_edge_holds_on_that_screen(self):
        for side, point, delta, expected, offset in (
                ("right", (-1, -120), (20, 0), (-1, -120), 1 / 14),
                ("left", (0, 1200), (-20, 0), (0, 1200), 6 / 7),
                ("top", (-960, -240), (0, -20), (-960, -240), 3 / 14),
                ("bottom", (-960, 839), (0, 20), (-960, 839), 3 / 14)):
            with self.subTest(side=side):
                model = return_edge.ReturnEdge(side, clock=lambda: 100)
                result = model.feed(list(PC_SCREENS.values()), point, *delta)
                self.assertEqual(result.action, return_edge.HOLD)
                self.assertEqual(result.position, expected)
                crossed = model.feed(list(PC_SCREENS.values()), result.position, *PUSH[side])
                self.assertEqual(crossed.action, return_edge.CROSS)
                self.assertAlmostEqual(crossed.offset, offset)


if __name__ == "__main__":
    unittest.main()
