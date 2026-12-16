import unittest
from types import SimpleNamespace

from core import crossing_state, profile_preferences, profiles, protocol, return_edge, settings_catalogue, settings_sync


class CursorCenteringSchemaTests(unittest.TestCase):
    def test_catalogue_defaults_and_validators(self):
        self.assertEqual(settings_catalogue.CURSOR_CENTERING_MODES, ("off", "shortcut", "always"))
        self.assertEqual(settings_catalogue.CONTROL_DEFAULTS["cursor_centering"], "off")
        for mode in ("off", "shortcut", "always"):
            self.assertTrue(return_edge.valid_cursor_centering(mode))
            self.assertEqual(return_edge.normalise_cursor_centering(mode), mode)
        for bad in (None, "", "centre", "center", True, 1, ["always"]):
            with self.subTest(bad=bad):
                self.assertFalse(return_edge.valid_cursor_centering(bad))
                self.assertEqual(return_edge.normalise_cursor_centering(bad), "off")

    def test_should_centre_arrival_truth_table(self):
        self.assertFalse(return_edge.should_centre_arrival("off", via_edge=True))
        self.assertFalse(return_edge.should_centre_arrival("off", via_edge=False))
        self.assertFalse(return_edge.should_centre_arrival("shortcut", via_edge=True))
        self.assertTrue(return_edge.should_centre_arrival("shortcut", via_edge=False))
        self.assertTrue(return_edge.should_centre_arrival("always", via_edge=True))
        self.assertTrue(return_edge.should_centre_arrival("always", via_edge=False))
        self.assertFalse(return_edge.should_centre_arrival("invalid", via_edge=False))


class SingleMonitorCenteringTests(unittest.TestCase):
    MONITORS = [return_edge.Rect(0, 0, 1920, 1080)]

    def test_off_mode_preserves_edge_landing_with_clearance_and_leaves_shortcut_in_place(self):
        # Corner edge landing preserves LANDING_CLEAR_PX (10 px)
        self.assertEqual(return_edge.arrival_position(self.MONITORS, "left", 0.0, centering="off"), (0, 10))
        self.assertEqual(return_edge.arrival_position(self.MONITORS, "right", 1.0, centering="off"), (1919, 1069))
        self.assertEqual(return_edge.arrival_position(self.MONITORS, "top", 0.0, centering="off"), (10, 0))
        self.assertEqual(return_edge.arrival_position(self.MONITORS, "bottom", 1.0, centering="off"), (1909, 1079))

        self.assertEqual(
            return_edge.shortcut_arrival_position(self.MONITORS, (250, 310), centering="off"),
            (250, 310),
        )
        self.assertIsNone(return_edge.shortcut_arrival_position(self.MONITORS, None, centering="off"))

    def test_shortcut_mode_keeps_edge_landing_and_centres_shortcut_arrival(self):
        self.assertEqual(return_edge.arrival_position(self.MONITORS, "left", 0.0, centering="shortcut"), (0, 10))
        self.assertEqual(
            return_edge.shortcut_arrival_position(self.MONITORS, (10, 10), centering="shortcut"),
            (960, 540),
        )
        self.assertEqual(
            return_edge.landing_position(self.MONITORS, edge=None, current=(10, 10), centering="shortcut"),
            (960, 540),
        )
        self.assertEqual(
            return_edge.landing_position(self.MONITORS, edge="left", offset=0.0, centering="shortcut"),
            (0, 10),
        )

    def test_always_mode_centres_both_edge_and_shortcut_arrivals(self):
        for edge in return_edge.EDGES:
            for offset in (0.0, 0.5, 1.0):
                with self.subTest(edge=edge, offset=offset):
                    self.assertEqual(
                        return_edge.arrival_position(self.MONITORS, edge, offset, centering="always"),
                        (960, 540),
                    )
        self.assertEqual(
            return_edge.shortcut_arrival_position(self.MONITORS, (20, 30), centering="always"),
            (960, 540),
        )

    def test_centred_landing_preserves_return_edge_and_corner_clearance(self):
        point = return_edge.arrival_position(self.MONITORS, "left", 0.0, centering="always")
        mon = self.MONITORS[0]
        self.assertGreaterEqual(point[0] - mon.x, return_edge.LANDING_CLEAR_PX)
        self.assertGreaterEqual(mon.right - point[0], return_edge.LANDING_CLEAR_PX)
        self.assertGreaterEqual(point[1] - mon.y, return_edge.LANDING_CLEAR_PX)
        self.assertGreaterEqual(mon.bottom - point[1], return_edge.LANDING_CLEAR_PX)

        # Armed return edges, part edges and corners must never trigger on outward deltas from centre.
        deltas = {"left": (-40, 0), "right": (40, 0), "top": (0, -40), "bottom": (0, 40)}
        for side, delta in deltas.items():
            with self.subTest(side=side):
                edge = return_edge.ReturnEdge(side, resistance_px=10, clock=lambda: 10.0)
                self.assertEqual(edge.feed(self.MONITORS, point, *delta).action, return_edge.PASS)
                part = return_edge.PartEdge(side, return_edge.PARTS, resistance_px=10, clock=lambda: 10.0)
                self.assertEqual(part.feed(self.MONITORS, point, *delta).action, return_edge.PASS)
        for corner in return_edge.CORNERS:
            with self.subTest(corner=corner):
                push = return_edge.CornerPush(corner, "left", resistance_px=10, clock=lambda: 10.0)
                self.assertEqual(push.feed(self.MONITORS, point, -40, -40).action, return_edge.PASS)

    def test_tiny_and_degenerate_monitors_stay_inside_bounds(self):
        for rect in (
            return_edge.Rect(0, 0, 24, 24),
            return_edge.Rect(10, 20, 12, 12),
            return_edge.Rect(-5, -5, 1, 1),
        ):
            with self.subTest(rect=rect):
                cx, cy = return_edge.monitor_centre(rect)
                self.assertTrue(rect.x <= cx <= rect.right)
                self.assertTrue(rect.y <= cy <= rect.bottom)
                if rect.width > 2 * return_edge.LANDING_CLEAR_PX:
                    self.assertGreaterEqual(cx - rect.x, return_edge.LANDING_CLEAR_PX)
                    self.assertGreaterEqual(rect.right - cx, return_edge.LANDING_CLEAR_PX)


class MultiMonitorCenteringTests(unittest.TestCase):
    def test_side_by_side_monitors_centre_on_targeted_monitor(self):
        left = return_edge.Rect(0, 0, 1920, 1080)
        right = return_edge.Rect(1920, 0, 2560, 1440)
        monitors = [left, right]
        display_map = {"0": left, "1": right}

        # Edge arrivals land on the monitor that owns the arrival edge
        self.assertEqual(
            return_edge.arrival_position(monitors, "left", 0.5, centering="always"),
            (960, 540),
        )
        self.assertEqual(
            return_edge.arrival_position(monitors, "right", 0.5, centering="always"),
            (3200, 720),
        )
        # Explicit display + side selects that display even on a shared top edge
        self.assertEqual(
            return_edge.arrival_position(
                monitors, "top", 0.2, display="1", side="top", display_map=display_map, centering="always"
            ),
            (3200, 720),
        )
        # In shortcut mode, edge arrival still lands on the explicit display edge with clearance
        self.assertEqual(
            return_edge.arrival_position(
                monitors, "top", 0.0, display="1", side="top", display_map=display_map, centering="shortcut"
            ),
            (1930, 0),
        )

    def test_negative_coordinate_and_stacked_monitors(self):
        secondary = return_edge.Rect(-1920, -200, 1920, 1080)
        primary = return_edge.Rect(0, 0, 2560, 1440)
        monitors = [secondary, primary]

        # Shortcut without current pointer centres on the primary monitor containing (0, 0)
        self.assertEqual(
            return_edge.shortcut_arrival_position(monitors, None, centering="shortcut"),
            (1280, 720),
        )
        # Shortcut with pointer already on secondary centres on secondary
        self.assertEqual(
            return_edge.shortcut_arrival_position(monitors, (-500, 100), centering="shortcut"),
            (-960, 340),
        )
        # Shortcut with off-screen pointer falls back to primary
        self.assertEqual(
            return_edge.shortcut_arrival_position(monitors, (9999, 9999), centering="always"),
            (1280, 720),
        )
        # Edge arrival on left targets the negative-x monitor and clears its edges
        pt = return_edge.arrival_position(monitors, "left", 0.0, centering="always")
        self.assertEqual(pt, (-960, 340))
        self.assertEqual(
            return_edge.ReturnEdge("left", resistance_px=10, clock=lambda: 10.0).feed(monitors, pt, -50, 0).action,
            return_edge.PASS,
        )

        # Stacked monitors: top vs bottom stretch selects the corresponding monitor
        top_mon = return_edge.Rect(0, 0, 1920, 1080)
        bottom_mon = return_edge.Rect(0, 1080, 1280, 720)
        stacked = [top_mon, bottom_mon]
        self.assertEqual(return_edge.arrival_position(stacked, "left", 0.1, centering="always"), (960, 540))
        self.assertEqual(return_edge.arrival_position(stacked, "left", 0.9, centering="always"), (640, 1440))

    def test_empty_monitor_list_shortcut_returns_current(self):
        self.assertEqual(return_edge.shortcut_arrival_position([], (12, 34), centering="always"), (12, 34))


class CursorCenteringSyncAndProfileTests(unittest.TestCase):
    KEYS = {"alt_r", "cmd_r", "f13"}

    def _mac_raw(self, **crossing):
        base = {
            "methods": ["edge", "shortcut"],
            "resistance_px": 120,
            "block_while_dragging": True,
            "cursor_centering": "off",
            "glow_style": "glow",
            "glow_colour": "signal",
            "effect_length": "normal",
            "effect_size": "medium",
            "frame_rate": "display",
            "shortcut_arrival": True,
            "shortcut_goes_to": "last",
            "media_policy": "local",
            "home_chord": "alt+shift+cmd+f12",
            "pause_chord": "",
            "shortcut_arrival_style": "match",
            "surprise_style": False,
            "surprise_style_pool": "all",
            "surprise_styles": [],
            "surprise_colour": False,
            "surprise_size": False,
            "surprise_length": False,
        }
        base.update(crossing)
        return {
            "trigger_key": "alt_r",
            "trigger_style": "double_tap",
            "double_tap_ms": 300,
            "crossing": base,
        }

    def _pc_config(self, **fields):
        base = dict(
            crossing_methods=["edge", "shortcut"],
            crossing_resistance_px=120,
            block_while_dragging=True,
            cursor_centering="off",
            trigger_key="cmd_r",
            trigger_style="double_tap",
            shortcut_goes_to="last",
            media_policy="local",
            home_chord="alt+shift+cmd+f12",
            pause_chord="",
            double_tap_ms=300,
            glow_style="glow",
            glow_colour="signal",
            effect_length="normal",
            effect_size="medium",
            shortcut_arrival=True,
            shortcut_arrival_style="match",
            frame_rate="display",
            surprise_style=False,
            surprise_style_pool="all",
            surprise_styles=[],
            surprise_colour=False,
            surprise_size=False,
            surprise_length=False,
        )
        base.update(fields)
        return SimpleNamespace(**base)

    def test_settings_sync_round_trips_cursor_centering_between_mac_and_pc(self):
        for mode in ("off", "shortcut", "always"):
            with self.subTest(mode=mode):
                raw = self._mac_raw(cursor_centering=mode)
                values = settings_sync.mac_values(raw)
                self.assertEqual(values["cursor_centering"], mode)
                data = settings_sync.message_data(True, 50, values, groups=("crossing",))
                self.assertEqual(data["crossing"]["cursor_centering"], mode)
                parsed = settings_sync.read(data, self.KEYS)
                self.assertEqual(parsed[2]["cursor_centering"], mode)

                pc = self._pc_config()
                settings_sync.apply_pc(pc, parsed[2])
                self.assertEqual(pc.cursor_centering, mode)

                returned = settings_sync.message_data(True, 51, settings_sync.pc_values(pc), groups=("crossing",))
                back = settings_sync.apply_mac(self._mac_raw(), settings_sync.read(returned, self.KEYS)[2])
                self.assertEqual(back["crossing"]["cursor_centering"], mode)

    def test_settings_sync_rejects_invalid_cursor_centering_and_defaults_missing(self):
        data = settings_sync.message_data(
            True, 50, {"cursor_centering": "bogus", "resistance_px": 80}, groups=("crossing",)
        )
        parsed = settings_sync.read(data, self.KEYS)[2]
        self.assertNotIn("cursor_centering", parsed)
        self.assertEqual(parsed["resistance_px"], 80)

        # Missing attribute / key defaults cleanly to "off"
        raw_missing = self._mac_raw()
        raw_missing["crossing"].pop("cursor_centering")
        self.assertEqual(settings_sync.mac_values(raw_missing)["cursor_centering"], "off")
        pc_missing = self._pc_config()
        delattr(pc_missing, "cursor_centering")
        self.assertEqual(settings_sync.pc_values(pc_missing)["cursor_centering"], "off")

    def test_profile_preferences_switches_cursor_centering_per_profile(self):
        own = protocol.id_text(bytes([1]) * 16)
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                first = (
                    {"crossing": {"cursor_centering": "always", "methods": ["edge", "shortcut"]}}
                    if platform == "mac"
                    else {"cursor_centering": "always"}
                )
                raw = {"schema": 6, "machine_id": own, "peers": [], "zones": [], "layout": {}, **first}
                loaded, _ = profiles.before_load(raw, now=10)
                settled, _ = profiles.after_load(loaded, platform=platform, now=10)
                created = crossing_state.new_profile(settled, "Gaming", platform=platform, now=20)
                gaming_id = next(item["id"] for item in profiles.profile_list(created["settings"]) if item["name"] == "Gaming")
                on_gaming = crossing_state.switch_profile(created["settings"], gaming_id, platform=platform, now=30)["settings"]
                if platform == "mac":
                    on_gaming["crossing"]["cursor_centering"] = "shortcut"
                else:
                    on_gaming["cursor_centering"] = "shortcut"
                back_desk = crossing_state.switch_profile(on_gaming, profiles.DESK_ID, platform=platform, now=40)
                self.assertTrue(back_desk["accepted"])
                self.assertTrue(back_desk["send_preferences"])
                saved = back_desk["settings"]
                val = saved["crossing"]["cursor_centering"] if platform == "mac" else saved["cursor_centering"]
                self.assertEqual(val, "always")
                back_gaming = crossing_state.switch_profile(saved, gaming_id, platform=platform, now=50)["settings"]
                val2 = back_gaming["crossing"]["cursor_centering"] if platform == "mac" else back_gaming["cursor_centering"]
                self.assertEqual(val2, "shortcut")


class CentrePointerOnLeaveTests(unittest.TestCase):
    def test_catalogue_defaults_and_validators(self):
        self.assertFalse(return_edge.CENTRE_POINTER_ON_LEAVE_DEFAULT)
        self.assertFalse(settings_catalogue.CONTROL_DEFAULTS["centre_pointer_on_leave"])
        self.assertTrue(return_edge.valid_centre_pointer_on_leave(False))
        self.assertTrue(return_edge.valid_centre_pointer_on_leave(True))
        self.assertFalse(return_edge.normalise_centre_pointer_on_leave(False))
        self.assertTrue(return_edge.normalise_centre_pointer_on_leave(True))
        for bad in (None, 0, 1, "true", "on", "always", [], {}):
            with self.subTest(bad=bad):
                self.assertFalse(return_edge.valid_centre_pointer_on_leave(bad))
                self.assertFalse(return_edge.normalise_centre_pointer_on_leave(bad))

    def test_leave_park_position_single_and_multi_monitor(self):
        left = return_edge.Rect(0, 0, 1920, 1080)
        right = return_edge.Rect(1920, 0, 2560, 1440)
        negative = return_edge.Rect(-1920, -200, 1920, 1080)
        monitors = [left, right]

        # Picks the exact screen the pointer left from.
        self.assertEqual(return_edge.leave_park_position(monitors, (0, 500)), (960, 540))
        self.assertEqual(return_edge.leave_park_position(monitors, (4479, 100)), (3200, 720))
        # Boundary rounding 1px past the exclusive right/bottom edge still resolves to that screen.
        self.assertEqual(return_edge.leave_park_position(monitors, (4480, 1440)), (3200, 720))
        # Negative-coordinate monitor centres on that monitor.
        self.assertEqual(return_edge.leave_park_position([negative, left], (-1920, 300)), (-960, 340))
        # Missing pointer falls back to primary monitor; empty monitor list returns None.
        self.assertEqual(return_edge.leave_park_position([negative, left], None), (960, 540))
        self.assertIsNone(return_edge.leave_park_position([], (100, 100)))

    def test_leave_park_position_never_triggers_edge_crossing_or_corner(self):
        monitors = [return_edge.Rect(0, 0, 1920, 1080)]
        parked = return_edge.leave_park_position(monitors, (0, 0))
        self.assertEqual(parked, (960, 540))
        deltas = {"left": (-40, 0), "right": (40, 0), "top": (0, -40), "bottom": (0, 40)}
        for side, delta in deltas.items():
            with self.subTest(side=side):
                edge = return_edge.ReturnEdge(side, resistance_px=10, clock=lambda: 10.0)
                self.assertEqual(edge.feed(monitors, parked, *delta).action, return_edge.PASS)
                part = return_edge.PartEdge(side, return_edge.PARTS, resistance_px=10, clock=lambda: 10.0)
                self.assertEqual(part.feed(monitors, parked, *delta).action, return_edge.PASS)
        for corner in return_edge.CORNERS:
            with self.subTest(corner=corner):
                push = return_edge.CornerPush(corner, "left", resistance_px=10, clock=lambda: 10.0)
                self.assertEqual(push.feed(monitors, parked, -40, -40).action, return_edge.PASS)

    def test_centre_pointer_on_leave_is_per_computer_and_not_paired_synced(self):
        self.assertNotIn("centre_pointer_on_leave", settings_sync.CROSSING_GROUP_KEYS)
        self.assertNotIn("centre_pointer_on_leave", settings_sync.PC_FIELDS)
        self.assertNotIn("centre_pointer_on_leave", settings_sync.FOLLOW_KEYS)

        raw = {
            "trigger_key": "alt_r",
            "trigger_style": "double_tap",
            "double_tap_ms": 300,
            "crossing": {"centre_pointer_on_leave": True, "resistance_px": 120, "methods": ["edge"]},
        }
        self.assertNotIn("centre_pointer_on_leave", settings_sync.mac_values(raw))
        pc = CursorCenteringSyncAndProfileTests()._pc_config(centre_pointer_on_leave=True)
        self.assertNotIn("centre_pointer_on_leave", settings_sync.pc_values(pc))

    def test_profile_preferences_keeps_centre_pointer_on_leave_per_profile(self):
        own = protocol.id_text(bytes([2]) * 16)
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                first = (
                    {"crossing": {"centre_pointer_on_leave": True, "methods": ["edge", "shortcut"]}}
                    if platform == "mac"
                    else {"centre_pointer_on_leave": True}
                )
                raw = {"schema": 6, "machine_id": own, "peers": [], "zones": [], "layout": {}, **first}
                loaded, _ = profiles.before_load(raw, now=10)
                settled, _ = profiles.after_load(loaded, platform=platform, now=10)
                created = crossing_state.new_profile(settled, "Work", platform=platform, now=20)
                work_id = next(item["id"] for item in profiles.profile_list(created["settings"]) if item["name"] == "Work")
                on_work = crossing_state.switch_profile(created["settings"], work_id, platform=platform, now=30)["settings"]
                if platform == "mac":
                    on_work["crossing"]["centre_pointer_on_leave"] = False
                else:
                    on_work["centre_pointer_on_leave"] = False
                back = crossing_state.switch_profile(on_work, profiles.DESK_ID, platform=platform, now=40)["settings"]
                val = back["crossing"]["centre_pointer_on_leave"] if platform == "mac" else back["centre_pointer_on_leave"]
                self.assertTrue(val)
                again = crossing_state.switch_profile(back, work_id, platform=platform, now=50)["settings"]
                val2 = again["crossing"]["centre_pointer_on_leave"] if platform == "mac" else again["centre_pointer_on_leave"]
                self.assertFalse(val2)


if __name__ == "__main__":
    unittest.main()
