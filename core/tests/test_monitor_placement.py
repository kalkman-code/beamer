"""Independent monitor placement preserves siblings, native geometry and routes."""

import copy
import unittest

from core import crossing_state, settings_sync, ways
from core.tests.test_crossing_state import OWN, A, settings, tile


def desk():
    held = settings()
    held["layout"] = {
        OWN: tile(0, 0, 300, 100, {
            "0": dict(x=0, y=0, w=100, h=100),
            "1": dict(x=100, y=0, w=100, h=100),
            "2": dict(x=200, y=0, w=100, h=100),
        }),
        A: tile(100, 100, 100, 100, {"0": dict(x=0, y=0, w=100, h=100)}),
    }
    return held


class MonitorPlacement(unittest.TestCase):
    def test_snap_own_monitor_to_peer_without_moving_its_siblings(self):
        layout = desk()["layout"]
        layout[OWN]["display_offsets"] = {"2": dict(x=-96, y=205)}
        before = copy.deepcopy(layout)
        result = ways.snap_display(layout, OWN, "2", radius=12)
        self.assertEqual(result["display_offsets"], {"2": dict(x=-100, y=200)})
        self.assertEqual(result["displays"], before[OWN]["displays"])
        self.assertEqual([result[k] for k in ("x", "y", "w", "h")], [0, 0, 300, 100])
        self.assertEqual(layout, before)

    def test_snap_can_target_a_sibling_or_a_third_machine(self):
        for target in (OWN, "third"):
            with self.subTest(target=target):
                layout = desk()["layout"]
                layout[OWN]["display_offsets"] = {"2": dict(x=300, y=0)}
                layout[A]["x"], layout[A]["y"] = 403, 4
                if target == "third":
                    layout[target] = layout.pop(OWN)
                result = ways.snap_display(layout, A, "0", radius=12)
                frame = ways._display_frames(result)[0]
                self.assertEqual((frame["x"], frame["y"]), (400, 0))

    def test_screen_dropped_on_another_screen_lands_on_the_nearest_free_edge(self):
        layout = {"o": dict(x=0, y=0, w=115, h=74, displays={"0": dict(x=0, y=0, w=1728, h=1117)}),
                  "a": dict(x=130, y=0, w=160, h=60,
                            displays={"0": dict(x=0, y=0, w=3840, h=2160), "1": dict(x=3840, y=0, w=3440, h=1440)},
                            display_offsets={"0": dict(x=-60, y=5)})}
        self.assertTrue(ways.screens_overlap(layout))
        result = ways.snap_display(layout, "a", "0", radius=12)
        self.assertFalse(ways.screens_overlap({**layout, "a": result}))
        frame = next(f for f in ways._display_frames(result) if f["display"] == "0")
        self.assertIsNotNone(ways._rect_contact(layout["o"], frame, ways.DISPLAY_CONTACT_TOLERANCE))

    def test_distant_monitor_keeps_its_position(self):
        layout = desk()["layout"]
        # A lone display is its computer, so a distant one is a distant computer.
        layout[A]["x"], layout[A]["y"] = 1100, -900
        self.assertEqual(ways.snap_display(layout, A, "0", radius=12), layout[A])

    def test_fractional_display_scale_snaps_to_a_working_contact(self):
        held = desk()
        held["layout"][OWN]["w"] = 160
        held["layout"][A].update(x=57, y=-103)
        layout = held["layout"]
        layout[A] = ways.snap_display(layout, A, "0", radius=12)
        result = ways.compile_layout(held, layout, capable={OWN, A}, platform="pc", now=100)
        self.assertTrue(result["accepted"])
        zones = [z for z in result["settings"]["zones"] if z["kind"] in ("edge", "part")]
        self.assertTrue(zones)
        self.assertTrue(all(z["side"] == "top" for z in zones))

    def test_subunit_rounding_on_horizontal_contacts_does_not_make_a_gap(self):
        held = desk()
        held["layout"][OWN]["w"] = 160
        held["layout"][OWN]["display_offsets"] = {"1": dict(x=400, y=0), "2": dict(x=400, y=0)}
        held["layout"][A].update(x=57, y=0)
        held["layout"][A] = ways.snap_display(held["layout"], A, "0", radius=12)
        result = ways.compile_layout(held, held["layout"], capable={OWN, A}, platform="pc", now=100)
        self.assertTrue(result["accepted"])
        zones = [z for z in result["settings"]["zones"] if z["kind"] in ("edge", "part")]
        self.assertEqual([(z["display"], z["side"], z["target_display"]) for z in zones],
                         [("0", "right", "0")])

    def test_snap_does_not_land_over_a_sibling(self):
        layout = desk()["layout"]
        layout[A]["x"], layout[A]["y"] = 103, 4
        result = ways.snap_display(layout, A, "0", radius=12)
        # Every nearby contact is occupied by one of the three native monitors, so it lands on the
        # nearest free edge rather than staying on top of them.
        self.assertFalse(ways.screens_overlap({**layout, A: result}))
        self.assertNotEqual(result, layout[A])

    def test_rounding_tolerance_never_bridges_a_whole_map_unit(self):
        self.assertEqual(ways.display_contacts(tile(0, 0, 100, 100), tile(101, 0, 100, 100)), [])

    def test_snap_reaches_all_four_sides(self):
        for start, expected in (((-103, 4), (-100, 0)), ((103, 4), (100, 0)),
                                ((4, -103), (0, -100)), ((4, 103), (0, 100))):
            with self.subTest(start=start):
                layout = {OWN: tile(0, 0, 100, 100), A: tile(*start, 100, 100, {
                    "0": dict(x=0, y=0, w=100, h=100)})}
                frame = ways._display_frames(ways.snap_display(layout, A, "0", radius=12))[0]
                self.assertEqual((frame["x"], frame["y"]), expected)

    def test_offset_only_drop_does_not_snap_the_machine_box(self):
        held = desk()
        held["layout"][A]["x"], held["layout"][A]["y"] = 303, 0
        picture = copy.deepcopy(held["layout"])
        picture[A]["display_offsets"] = {"0": dict(x=-203, y=100)}
        out = crossing_state.drop(held, picture, A, platform="pc", capable={OWN, A},
                                  live=lambda _: True, gone=lambda _: False, now=100,
                                  snap_radius=12)
        self.assertTrue(out["accepted"])
        self.assertEqual(out["settings"]["layout"][A], picture[A])
        self.assertEqual(held["layout"][A]["x"], 303)

    def test_legacy_layout_and_migration_keep_the_same_display_positions(self):
        held = desk()
        before = copy.deepcopy(held["layout"])
        out = crossing_state.migrate(held, "pc", capable={OWN, A})
        self.assertEqual(out["settings"]["layout"], before)
        self.assertEqual(ways.derive_layout(out["settings"]), before)

    def test_display_drop_rejects_overlap_with_a_sibling_or_peer(self):
        for position in (dict(x=-100, y=0), dict(x=0, y=100)):
            with self.subTest(position=position):
                held = desk()
                picture = copy.deepcopy(held["layout"])
                picture[OWN]["display_offsets"] = {"1": position}
                out = crossing_state.drop(held, picture, OWN, platform="pc", capable={OWN, A},
                                          live=lambda _: True, gone=lambda _: False, now=100,
                                          snap_radius=12)
                self.assertFalse(out["accepted"])
                self.assertEqual(out["settings"], held)

    def test_aba_over_a_compiles_each_reciprocal_display_contact(self):
        held = desk()
        picture = held["layout"]
        picture[OWN]["display_offsets"] = {
            "1": dict(x=100, y=0), "2": dict(x=-100, y=100),
        }
        picture[A]["y"] = 0
        for home, remote, expected in (
                (OWN, A, {("0", "right", "0"), ("1", "left", "0"), ("2", "top", "0")}),
                (A, OWN, {("0", "left", "0"), ("0", "right", "1"), ("0", "bottom", "2")})):
            with self.subTest(home=home):
                config = {**held, "machine_id": home, "peers": [{"id": remote, "port": 24820}]}
                result = ways.compile_layout(config, picture, capable={OWN, A}, platform="pc", now=100)
                self.assertTrue(result["accepted"])
                zones = [z for z in result["settings"]["zones"] if z["kind"] in ("edge", "part")]
                self.assertEqual({(z["display"], z["side"], z["target_display"]) for z in zones}, expected)
                for zone in zones:
                    self.assertEqual(zone["contact_span"], [0, 1])
                    self.assertEqual(zone["target_span"], [0, 1])

    def test_picture_sync_keeps_offsets_even_when_same_ways_is_off(self):
        held = desk()
        held["layout"][OWN]["display_offsets"] = {"1": dict(x=100, y=0)}
        envelope = settings_sync.message_data(False, 1, by=OWN, layout_state={
            "set_at": 100, "by": OWN, "tiles": held["layout"]})
        parsed = settings_sync.read_layout_state(envelope, now=100)
        self.assertEqual(parsed["tiles"], held["layout"])


if __name__ == "__main__":
    unittest.main()
