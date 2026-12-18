import unittest

from core import local_screens, return_edge


class LocalScreenCrossing(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.engine = local_screens.LocalScreens(clock=lambda: self.now)
        self.monitors = [return_edge.Rect(0, 0, 100, 100),
                         return_edge.Rect(100, 0, 100, 100)]

    def feed(self, point=(99, 50), dx=20, dy=0, **settings):
        settings.setdefault("enabled", True)
        return self.engine.feed(self.monitors, point, dx, dy, **settings)

    def test_disabled_by_default(self):
        result = self.engine.feed(self.monitors, (99, 50), 200, 0)
        self.assertEqual(result.action, return_edge.PASS)

    def test_unequal_edges_map_proportionally_when_resistance_is_active_and_pass_when_off(self):
        for target, point, delta, expected in (
                (return_edge.Rect(100, 0, 100, 200), (99, 25), (1, 0), (104, 50)),
                (return_edge.Rect(-100, -50, 100, 200), (0, 25), (-1, 0), (-5, 0)),
                (return_edge.Rect(-50, -100, 200, 100), (25, 0), (0, -1), (0, -5)),
                (return_edge.Rect(0, 100, 200, 100), (25, 99), (0, 1), (50, 104))):
            with self.subTest(target=target):
                self.monitors[1] = target
                self.assertEqual(self.feed(point, *delta, enabled=False).action, return_edge.PASS)
                self.assertEqual(self.feed(point, *delta, enabled=True, resistance_px=0).action, return_edge.PASS)
                result = self.feed(point, *delta, enabled=True, resistance_px=1)
                self.assertEqual(result.action, return_edge.CROSS)
                self.assertEqual(result.position, expected)

    def test_large_to_small_maps_from_the_source_edge(self):
        self.monitors = [return_edge.Rect(0, -100, 100, 400),
                         return_edge.Rect(100, 0, 100, 200)]
        result = self.feed(point=(99, 0), dx=120)
        self.assertEqual(result.position[1], 50)

    def test_proportional_landing_includes_tangential_motion_and_clamps(self):
        self.monitors[1] = return_edge.Rect(100, 0, 100, 200)
        self.assertEqual(self.feed(point=(99, 25), dx=120, dy=10).position[1], 70)
        self.assertEqual(self.feed(point=(99, 90), dx=120, dy=100).position[1], 199)

    def test_high_resistance_requires_the_whole_push(self):
        result = self.feed(dx=500, resistance_px=2000)
        self.assertEqual(result.action, return_edge.HOLD)
        self.assertEqual(result.pressure, .25)
        self.assertEqual(self.feed(dx=1500, resistance_px=2000).action, return_edge.CROSS)

    def test_unpaired_seam_holds_then_crosses(self):
        first = self.feed()
        self.assertEqual(first.action, return_edge.HOLD)
        self.assertEqual(first.position, (99, 50))
        self.assertAlmostEqual(first.pressure, 20 / 120)
        crossed = self.feed(dx=100)
        self.assertEqual(crossed.action, return_edge.CROSS)
        self.assertEqual(crossed.edge, "right")
        self.assertTrue(100 <= crossed.position[0] <= 199)

    def test_crossing_is_local_not_an_ownership_transfer(self):
        result = self.feed(dx=120)
        self.assertIsNone(result.offset)
        self.assertEqual(result.position[1], 50)

    def test_only_travel_beyond_the_seam_builds_pressure(self):
        result = self.feed(point=(10, 50), dx=100)
        self.assertEqual(result.action, return_edge.HOLD)
        self.assertAlmostEqual(result.pressure, 11 / 120)

    def test_landing_is_clear_of_seam_even_at_exact_threshold(self):
        result = self.feed(dx=120)
        self.assertGreaterEqual(result.position[0], 104)
        reverse = self.feed(point=result.position, dx=-1)
        self.assertEqual(reverse.action, return_edge.PASS)

    def test_all_four_directions_and_negative_origins(self):
        for other, point, delta, edge in (
                (return_edge.Rect(100, 0, 100, 100), (99, 50), (120, 0), "right"),
                (return_edge.Rect(-100, 0, 100, 100), (0, 50), (-120, 0), "left"),
                (return_edge.Rect(0, -100, 100, 100), (50, 0), (0, -120), "top"),
                (return_edge.Rect(0, 100, 100, 100), (50, 99), (0, 120), "bottom")):
            with self.subTest(edge=edge):
                self.engine.reset()
                self.monitors = [return_edge.Rect(0, 0, 100, 100), other]
                result = self.feed(point, *delta)
                self.assertEqual(result.action, return_edge.CROSS)
                self.assertEqual(result.edge, edge)
                x, y = result.position
                self.assertTrue(other.x <= x <= other.right)
                self.assertTrue(other.y <= y <= other.bottom)

    def test_outer_edges_single_screen_and_gaps_are_untouched(self):
        for monitors, point, dx in ((self.monitors, (0, 50), -120),
                                    ([self.monitors[0]], (99, 50), 120),
                                    ([self.monitors[0], return_edge.Rect(110, 0, 100, 100)],
                                     (99, 50), 120)):
            with self.subTest(monitors=monitors):
                self.monitors = monitors
                self.assertEqual(self.feed(point=point, dx=dx).action, return_edge.PASS)

    def test_staggered_monitor_only_holds_the_contact_span(self):
        self.monitors[1] = return_edge.Rect(100, 50, 100, 100)
        self.assertEqual(self.feed(point=(99, 20)).action, return_edge.PASS)
        self.assertEqual(self.feed(point=(99, 70)).action, return_edge.HOLD)

    def test_tangential_slide_stays_on_the_contact_span(self):
        self.monitors[1] = return_edge.Rect(100, 50, 100, 100)
        result = self.feed(point=(99, 60), dx=20, dy=-100)
        self.assertEqual(result.position, (99, 50))
        result = self.feed(point=(99, 60), dx=20, dy=15)
        self.assertEqual(result.position, (99, 75))

    def test_diagonal_uses_first_seam_on_actual_motion_path(self):
        self.monitors.append(return_edge.Rect(0, 100, 100, 100))
        result = self.feed(point=(80, 90), dx=40, dy=30)
        self.assertEqual(result.edge, "bottom")
        self.assertEqual(result.action, return_edge.HOLD)
        self.assertTrue(0 <= result.position[0] <= 99)

    def test_full_screen_hold_works_with_resistance_off(self):
        for _ in range(3):
            result = self.feed(enabled=False, hold=True, dx=1000)
            self.assertEqual(result.action, return_edge.HOLD)
            self.assertEqual(result.pressure, 0)
        self.assertEqual(self.feed(enabled=False).action, return_edge.PASS)

    def test_releasing_full_screen_hold_starts_with_fresh_pressure(self):
        self.feed(dx=100)
        self.feed(hold=True, dx=100)
        result = self.feed(dx=20)
        self.assertEqual(result.action, return_edge.HOLD)
        self.assertAlmostEqual(result.pressure, 20 / 120)

    def test_slow_push_decays_at_the_existing_fixed_rate(self):
        self.feed(dx=100)
        self.now += 0.4
        result = self.feed(dx=20)
        self.assertAlmostEqual(result.pressure, 20 / 120)

    def test_retreat_and_pause_drop_pressure(self):
        self.feed(dx=100)
        self.assertEqual(self.feed(dx=-1).action, return_edge.PASS)
        self.assertAlmostEqual(self.feed().pressure, 20 / 120)
        self.assertEqual(self.feed(paused=True).action, return_edge.PASS)
        self.assertAlmostEqual(self.feed().pressure, 20 / 120)

    def test_changed_monitor_geometry_drops_pressure(self):
        self.feed(dx=100)
        self.monitors[1] = return_edge.Rect(100, 20, 100, 100)
        self.assertAlmostEqual(self.feed().pressure, 20 / 120)

    def test_changed_resistance_drops_pressure(self):
        self.feed(dx=100)
        result = self.feed(resistance_px=200)
        self.assertAlmostEqual(result.pressure, 20 / 200)

    def test_moving_to_another_seam_drops_pressure(self):
        self.monitors.append(return_edge.Rect(200, 0, 100, 100))
        self.feed(dx=100)
        result = self.feed(point=(199, 50))
        self.assertEqual(result.action, return_edge.HOLD)
        self.assertAlmostEqual(result.pressure, 20 / 120)

    def test_tiny_target_and_large_delta_never_land_outside_target(self):
        self.monitors[1] = return_edge.Rect(100, 0, 2, 100)
        result = self.feed(dx=1000)
        self.assertEqual(result.action, return_edge.CROSS)
        self.assertTrue(100 <= result.position[0] <= 101)

    def test_invalid_pointer_or_empty_monitors_passes(self):
        self.assertEqual(self.feed(point=(-500, -500)).action, return_edge.PASS)
        self.monitors = []
        self.assertEqual(self.feed().action, return_edge.PASS)

    def test_retina_fractional_pointer_can_push_a_seam(self):
        result = self.feed(point=(99.5, 50.25))
        self.assertEqual(result.action, return_edge.HOLD)
        self.assertAlmostEqual(result.pressure, 20 / 120)

    def test_zero_resistance_passes_without_warp_or_push(self):
        self.assertEqual(self.feed(dx=1, resistance_px=0).action, return_edge.PASS)
        # Unequal displays (e.g. MacBook Retina 1440x900 + external 1920x1080) also pass without warp at 0.
        self.monitors = [return_edge.Rect(0, 0, 1440, 900), return_edge.Rect(1440, 0, 1920, 1080)]
        self.assertEqual(self.feed(point=(1439, 450), dx=10, resistance_px=0).action, return_edge.PASS)
        # Explicit centre-on-landing still centres the target display even at threshold 0.
        centred = self.feed(point=(1439, 450), dx=10, resistance_px=0, centre_landing=lambda *_: True)
        self.assertEqual(centred.action, return_edge.CROSS)
        self.assertEqual(centred.position, (1440 + 960, 540))

    def test_non_finite_motion_fails_open_and_drops_pressure(self):
        self.feed(dx=100)
        self.assertEqual(self.feed(dx=float("nan")).action, return_edge.PASS)
        self.assertAlmostEqual(self.feed().pressure, 20 / 120)

    def test_mirrored_or_overlapping_topology_does_not_hold(self):
        for extra in (return_edge.Rect(0, 0, 100, 100),
                      return_edge.Rect(50, 0, 100, 100)):
            with self.subTest(extra=extra):
                self.monitors = [return_edge.Rect(0, 0, 100, 100),
                                 return_edge.Rect(100, 0, 100, 100), extra]
                self.assertEqual(self.feed().action, return_edge.PASS)

    def test_fractional_motion_covers_the_last_part_of_a_contact_pixel(self):
        self.monitors[1] = return_edge.Rect(100, 50, 100, 100)
        result = self.feed(point=(99.5, 99.5))
        self.assertEqual(result.action, return_edge.HOLD)
        self.assertEqual(result.position, (99, 99))

    def test_window_drag_bypasses_resistance_and_clears_accumulated_pressure(self):
        first = self.feed(dx=100)
        self.assertEqual(first.action, return_edge.HOLD)
        dragged = self.feed(dx=30, dragging=True)
        self.assertEqual(dragged.action, return_edge.PASS)
        self.assertIsNone(dragged.edge)
        # Pressure built before the drag was dropped cleanly.
        after = self.feed(dx=20)
        self.assertEqual(after.action, return_edge.HOLD)
        self.assertAlmostEqual(after.pressure, 20 / 120)

    def test_window_drag_bypasses_proportional_warp_unless_bypass_is_disabled(self):
        self.monitors[1] = return_edge.Rect(100, 0, 100, 200)
        self.assertEqual(self.feed(point=(99, 25), dx=10, enabled=False, dragging=True).action,
                         return_edge.PASS)
        held = self.feed(point=(99, 25), dx=20, enabled=True, dragging=True,
                         bypass_while_dragging=False)
        self.assertEqual(held.action, return_edge.HOLD)
        self.assertAlmostEqual(held.pressure, 20 / 120)

    def test_full_screen_hold_keeps_drags_inside_the_monitor(self):
        result = self.feed(enabled=False, hold=True, dx=200, dragging=True)
        self.assertEqual(result.action, return_edge.HOLD)
        self.assertEqual(result.position, (99, 50))
        self.assertEqual(result.seam_position, (99, 50))

    def test_exact_seam_coordinate_reported_for_hold_cross_and_diagonal_approach(self):
        # Diagonal approach from inside hits the right seam at y = 20 + (89/200)*40 = 37.8
        crossed = self.feed(point=(10, 20), dx=200, dy=40, resistance_px=10)
        self.assertEqual(crossed.action, return_edge.CROSS)
        self.assertEqual(crossed.edge, "right")
        self.assertEqual(crossed.side, "left")
        self.assertEqual(crossed.display, "0")
        self.assertEqual(crossed.target_display, "1")
        self.assertEqual(crossed.seam_position[0], 99)
        self.assertAlmostEqual(crossed.seam_position[1], 37.8, places=4)
        self.assertEqual(crossed.position, (199, 60))

        # Unequal displays: seam_position stays at source crossing coordinate while position maps proportionally.
        self.monitors[1] = return_edge.Rect(100, 0, 100, 200)
        unequal = self.feed(point=(99, 25), dx=1, dy=0, enabled=True, resistance_px=1)
        self.assertEqual(unequal.action, return_edge.CROSS)
        self.assertEqual(unequal.seam_position, (99, 25))
        self.assertEqual(unequal.position, (104, 50))
        self.assertEqual(unequal.side, "left")
        self.assertEqual(unequal.target_display, "1")

        # Sliding along the seam while pinned tracks the pinned coordinate.
        self.monitors[1] = return_edge.Rect(100, 50, 100, 100)
        sliding = self.feed(point=(99, 60), dx=20, dy=15)
        self.assertEqual(sliding.action, return_edge.HOLD)
        self.assertEqual(sliding.seam_position, (99, 75))
        self.assertEqual(sliding.target_display, "1")


if __name__ == "__main__":
    unittest.main()
