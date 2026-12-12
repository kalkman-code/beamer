import copy
import unittest

from core import crossing_state, physical_displays, profiles, protocol, screen_sizes, settings_sync, ways


def monitor(x, y, width, height):
    return dict(x=x, y=y, w=width, h=height)


class MapResolutionTests(unittest.TestCase):
    own = protocol.id_text(b"a" * 16)
    peer = protocol.id_text(b"b" * 16)

    def setUp(self):
        self.settings = dict(
            machine_id=self.own, peers=[dict(id=self.peer, side="right", port=24820, in_use=True)],
            layout={
                self.own: dict(x=0, y=0, w=320, h=90, displays={
                    "0": monitor(0, 0, 1920, 1080),
                    "1": monitor(1920, 0, 1920, 1080),
                }),
                self.peer: dict(x=320, y=0, w=160, h=90, displays={"0": monitor(0, 0, 1920, 1080)}),
            },
            zones=[],
        )

    def change(self, raw, machine, display, pixels):
        return crossing_state.set_screen_resolution(raw, machine, display, pixels, platform="pc",
                                                    live=None, gone=None, now=100,
                                                    capable={self.own, self.peer})

    def test_custom_and_auto_keep_seams_and_native_geometry(self):
        original = copy.deepcopy(self.settings)
        out = self.change(self.settings, self.own, "0", (1280, 720))
        self.assertTrue(out["accepted"], out["reason"])
        self.assertTrue(out["send_picture"])
        self.assertEqual(original, self.settings)
        saved = out["settings"]
        self.assertEqual(saved["layout"][self.peer], original["layout"][self.peer])
        tile = saved["layout"][self.own]
        first, second = ways._display_frames(tile)
        self.assertAlmostEqual(first["x"] + first["w"], second["x"])
        self.assertAlmostEqual(first["w"], 1280 / 12)
        self.assertEqual(second, ways._display_frames(original["layout"][self.own])[1])
        self.assertEqual(tile["displays"], original["layout"][self.own]["displays"])
        self.assertFalse(profiles.advanced_edges_on(saved))
        self.assertEqual(screen_sizes.saved_resolution(tile, "0"), (1280, 720))

        auto = self.change(saved, self.own, "0", None)
        self.assertTrue(auto["accepted"], auto["reason"])
        restored = auto["settings"]["layout"][self.own]
        self.assertIsNone(screen_sizes.saved_resolution(restored, "0"))
        self.assertEqual(ways._display_frames(restored), ways._display_frames(original["layout"][self.own]))

    def test_opposite_fixed_edges_and_new_overlaps_reject_atomically(self):
        for display, pixels in (("1", (1280, 720)), ("0", (2560, 1440))):
            with self.subTest(display=display):
                out = self.change(self.settings, self.own, display, pixels)
                if display == "0":  # A larger unoccupied outer edge can grow to the left.
                    self.assertTrue(out["accepted"])
                else:
                    self.assertFalse(out["accepted"])
                    self.assertEqual(out["settings"], self.settings)
        too_wide = self.change(self.settings, self.peer, "0", (screen_sizes.MAX_PIXELS + 1, 1080))
        self.assertFalse(too_wide["accepted"])
        self.assertEqual(too_wide["settings"], self.settings)

    def test_typed_resolution_for_missing_inventory_and_wire_round_trip(self):
        del self.settings["layout"][self.peer]["displays"]
        response = self.change(self.settings, self.peer, None, (1600, 900))
        self.assertTrue(response["accepted"], response["reason"])
        raw = response["settings"]
        self.assertEqual(screen_sizes.saved_resolution(raw["layout"][self.peer], None), (1600, 900))
        self.assertIsNone(screen_sizes.detected(raw["layout"][self.peer], None))
        envelope = dict(on=False, set_at=0, by=self.own,
                        layout=dict(set_at=100, by=self.own, tiles=raw["layout"]))
        parsed = settings_sync.read_layout_state(envelope, now=100)
        self.assertEqual(parsed["tiles"][self.peer], raw["layout"][self.peer])

    def test_manual_resolution_survives_first_detected_inventory(self):
        self.settings["peers"] = []
        self.settings["layout"] = {self.own: monitor(0, 0, 160, 90)}
        result = self.change(self.settings, self.own, None, (2560, 1440))
        self.assertTrue(result["accepted"], result["reason"])
        saved = result["settings"]
        rect = physical_displays.Rect(0, 0, 1920, 1080)
        self.assertTrue(ways.refresh_displays(saved, {"native": rect}, now=101))
        tile = saved["layout"][self.own]
        self.assertEqual(screen_sizes.saved_resolution(tile, "native"), (2560, 1440))
        self.assertEqual(screen_sizes.detected(tile, "native"), (1920, 1080))

    def test_os_rotation_or_scale_keeps_detected_pixels_separate_from_bounds(self):
        measured = physical_displays.MeasuredRect(0, 0, 1728, 1117, 344, 223, 3456, 2234)
        self.assertTrue(ways.refresh_displays(self.settings, {"0": measured}, now=100))
        tile = self.settings["layout"][self.own]
        self.assertEqual(screen_sizes.detected(tile, "0"), (3456, 2234))
        self.assertEqual(tile["displays"]["0"]["w"], 1728)
