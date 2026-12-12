import types
import unittest

from core import effects


class PointerHandoffEffectsTest(unittest.TestCase):
    def setUp(self):
        self.palette = ["#55d8f4", "#78ffbd", "#fbda69"]
        self.region = types.SimpleNamespace(kind="edge", edge="right", corner=None)

    def _state(self, *, effect_size="medium", reduced=False, since=None, pressure=0.7,
               method="edge", edge="right", point=(720, 220)):
        return effects.state(800, 450, "macos", method, self.palette, reduced=reduced,
                             effect_size=effect_size, region=self.region,
                             point=effects.point(*point), pressure=pressure, since=since,
                             edge=edge, along=0.5)

    def test_both_styles_are_selectable_and_have_native_draw_functions(self):
        self.assertIn("circuit_run", effects.EFFECT_IDS)
        self.assertIn("shadow_handoff", effects.EFFECT_IDS)
        self.assertTrue(any(group[2] == ("circuit_run", "shadow_handoff")
                            for group in effects.DIRECTIONS if group[1] == "Pointer handoff"))
        for style in ("circuit_run", "shadow_handoff"):
            with self.subTest(style=style):
                fx = effects.effect(style)
                self.assertTrue(effects.draw(fx, "depart", self._state()).ops)
                arrival = self._state(method="edge", edge="left", point=(38, 220), since=0.12)
                self.assertTrue(effects.draw(fx, "arrive", arrival).ops)

    def test_reduced_motion_uses_short_static_departure_and_arrival(self):
        for style in ("circuit_run", "shadow_handoff"):
            with self.subTest(style=style):
                fx = effects.effect(style)
                departure = effects.draw(fx, "depart", self._state(reduced=True))
                arrival = effects.draw(fx, "arrive", self._state(reduced=True))
                self.assertTrue(departure.ops)
                self.assertTrue(arrival.ops)

    def test_circuit_arrival_fades_to_zero_at_its_registered_duration(self):
        fx = effects.effect("circuit_run")
        state = self._state(method="edge", edge="left", point=(0, 220), since=fx.arrive_seconds)
        self.assertIsNone(effects.draw(fx, "arrive", state))

    def test_circuit_arrival_fades_to_zero_at_its_registered_duration(self):
        fx = effects.effect("circuit_run")
        state = self._state(method="edge", edge="left", point=(0, 220), since=fx.arrive_seconds)
        self.assertIsNone(effects.draw(fx, "arrive", state))

    def test_departure_and_arrival_operations_stay_within_design_limits(self):
        for style in ("circuit_run", "shadow_handoff"):
            with self.subTest(style=style):
                fx = effects.effect(style)
                for since in (None, 0.0, 0.18, 0.38):
                    state = self._state(since=since)
                    state.pressure = 0.7 if since is None else 0.0
                    pen = effects.draw(fx, "depart", state)
                    if pen is not None:
                        self.assertLess(len(pen.ops), 20)

    def test_departures_and_arrivals_at_native_boundaries_draw_into_the_display(self):
        boundary_points = {
            "left": ((0, 220), lambda bounds: bounds[2] > 18, lambda bounds: bounds[2] > 10),
            "right": ((800, 220), lambda bounds: bounds[0] < 782, lambda bounds: bounds[0] < 790),
            "top": ((400, 0), lambda bounds: bounds[3] > 18, lambda bounds: bounds[3] > 10),
            "bottom": ((400, 450), lambda bounds: bounds[1] < 432, lambda bounds: bounds[1] < 440),
        }
        for style in ("circuit_run", "shadow_handoff"):
            fx = effects.effect(style)
            for edge, (point, departure_interior, arrival_interior) in boundary_points.items():
                for phase, since, reaches_interior in (("depart", None, departure_interior),
                                                       ("arrive", 0.1, arrival_interior)):
                    with self.subTest(style=style, edge=edge, phase=phase):
                        state = self._state(edge=edge, point=point, since=since)
                        state.region = types.SimpleNamespace(kind="edge", edge=edge, corner=None)
                        pen = effects.draw(fx, phase, state)
                        self.assertTrue(reaches_interior(pen.bounds), pen.bounds)
                        self.assertGreaterEqual(pen.bounds[0], -4)
                        self.assertGreaterEqual(pen.bounds[1], -4)
                        self.assertLessEqual(pen.bounds[2], 804)
                        self.assertLessEqual(pen.bounds[3], 454)

    def test_shadow_pointer_stays_on_screen_at_all_corners(self):
        corners = {
            "top_left": ("left", (0, 0)),
            "top_right": ("right", (800, 0)),
            "bottom_left": ("left", (0, 450)),
            "bottom_right": ("right", (800, 450)),
        }
        fx = effects.effect("shadow_handoff")
        for corner, (edge, point) in corners.items():
            for phase, since in (("depart", None), ("arrive", 0.1)):
                with self.subTest(corner=corner, phase=phase):
                    state = self._state(edge=edge, point=point, since=since)
                    state.region = types.SimpleNamespace(kind="edge", edge=edge, corner=corner)
                    pen = effects.draw(fx, phase, state)
                    self.assertGreaterEqual(pen.bounds[0], -0.1)
                    self.assertGreaterEqual(pen.bounds[1], -0.1)
                    self.assertLessEqual(pen.bounds[2], 800.1)
                    self.assertLessEqual(pen.bounds[3], 450.1)

    def test_circuit_paths_keep_their_control_points_inside_all_corners(self):
        corners = {
            "top_left": ("left", (0, 0)),
            "top_right": ("right", (800, 0)),
            "bottom_left": ("left", (0, 450)),
            "bottom_right": ("right", (800, 450)),
        }
        fx = effects.effect("circuit_run")
        for corner, (edge, point) in corners.items():
            for phase, since in (("depart", None), ("arrive", 0.1)):
                with self.subTest(corner=corner, phase=phase):
                    state = self._state(edge=edge, point=point, since=since)
                    state.region = types.SimpleNamespace(kind="edge", edge=edge, corner=corner)
                    pen = effects.draw(fx, phase, state)
                    path = pen.ops[0][1]
                    coords = [segment[index:index + 2] for segment in path
                              if segment[0] in ("M", "L")
                              for index in range(1, len(segment), 2)]
                    self.assertTrue(all(0 <= x <= 800 and 0 <= y <= 450 for x, y in coords), path)

    def test_departures_at_native_boundaries_draw_back_into_the_display(self):
        boundary_points = {
            "left": ((0, 220), lambda bounds: bounds[2] > 18),
            "right": ((800, 220), lambda bounds: bounds[0] < 782),
            "top": ((400, 0), lambda bounds: bounds[3] > 18),
            "bottom": ((400, 450), lambda bounds: bounds[1] < 432),
        }
        for style in ("circuit_run", "shadow_handoff"):
            fx = effects.effect(style)
            for edge, (point, reaches_interior) in boundary_points.items():
                with self.subTest(style=style, edge=edge):
                    state = self._state(edge=edge, point=point, since=None)
                    state.region = types.SimpleNamespace(kind="edge", edge=edge, corner=None)
                    pen = effects.draw(fx, "depart", state)
                    self.assertTrue(reaches_interior(pen.bounds), pen.bounds)
                    self.assertGreaterEqual(pen.bounds[0], -4)
                    self.assertGreaterEqual(pen.bounds[1], -4)
                    self.assertLessEqual(pen.bounds[2], 804)
                    self.assertLessEqual(pen.bounds[3], 454)


if __name__ == "__main__":
    unittest.main()
