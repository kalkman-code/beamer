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

    def _mac_and_ultrawide(self, *, peer_displays=True):
        layout = {
            self.own: dict(x=0, y=0, w=160, h=100, displays={
                "0": dict(x=0, y=0, w=1728, h=1117, pixel_w=3456, pixel_h=2234),
            }),
            self.peer: dict(x=160, y=0, w=160, h=100),
        }
        if peer_displays:
            layout[self.peer]["displays"] = {"0": dict(x=0, y=0, w=3440, h=1440, pixel_w=3440, pixel_h=1440)}
        return dict(
            machine_id=self.own,
            peers=[dict(id=self.peer, side="right", port=24820, in_use=True)],
            layout=layout,
            zones=[],
        )

    def test_tall_resolution_trap_can_return_to_native_and_smaller(self):
        # Without detected dimensions, 3440x14400 is in range and returning to 3440x1440 must succeed.
        undetected = self._mac_and_ultrawide(peer_displays=False)
        tall = self.change(undetected, self.peer, None, (3440, 14400))
        self.assertTrue(tall["accepted"], tall["reason"])
        recovered = self.change(tall["settings"], self.peer, None, (3440, 1440))
        self.assertTrue(recovered["accepted"], recovered["reason"])
        self.assertEqual(screen_sizes.saved_resolution(recovered["settings"]["layout"][self.peer], None), (3440, 1440))
        self.assertEqual(
            ways.display_contacts(recovered["settings"]["layout"][self.own],
                                  recovered["settings"]["layout"][self.peer])[0][1][0],
            "right",
        )

        # With detected 3440x1440, a previously saved 3440x14400 state can recover via Apply or Auto.
        trapped = self._mac_and_ultrawide(peer_displays=True)
        own_tile = trapped["layout"][self.own]
        peer_tile = trapped["layout"][self.peer]
        scale = screen_sizes.pixel_scale(own_tile, ways._display_frames(own_tile))
        trapped["layout"][self.peer] = screen_sizes.resized(
            peer_tile, ways._display_frames(peer_tile)[0], "0", (3440, 14400), {"left"},
            auto=False, desk_scale=scale,
        )
        back = self.change(trapped, self.peer, "0", (3440, 1440))
        self.assertTrue(back["accepted"], back["reason"])
        self.assertEqual(screen_sizes.saved_resolution(back["settings"]["layout"][self.peer], "0"), (3440, 1440))
        self.assertEqual(
            ways.display_contacts(back["settings"]["layout"][self.own],
                                  back["settings"]["layout"][self.peer])[0][1][0],
            "right",
        )
        auto = self.change(trapped, self.peer, "0", None)
        self.assertTrue(auto["accepted"], auto["reason"])
        self.assertIsNone(screen_sizes.saved_resolution(auto["settings"]["layout"][self.peer], "0"))
        self.assertEqual(auto["settings"]["layout"][self.peer]["h"], back["settings"]["layout"][self.peer]["h"])

        # Applying an in-range 4x tall size then shrinking back to native and smaller also succeeds.
        fresh = self._mac_and_ultrawide(peer_displays=True)
        quad = self.change(fresh, self.peer, "0", (3440, 5760))
        self.assertTrue(quad["accepted"], quad["reason"])
        native = self.change(quad["settings"], self.peer, "0", (3440, 1440))
        self.assertTrue(native["accepted"], native["reason"])
        smaller = self.change(native["settings"], self.peer, "0", (1920, 1080))
        self.assertTrue(smaller["accepted"], smaller["reason"])
        self.assertEqual(screen_sizes.saved_resolution(smaller["settings"]["layout"][self.peer], "0"), (1920, 1080))

    def test_range_check_rejects_absurd_custom_sizes_before_applying(self):
        raw = self._mac_and_ultrawide(peer_displays=True)
        for pixels, expected_reason in (
            ((0, 1440), "invalid_resolution"),
            ((319, 1440), "resolution_range"),
            ((3440, 319), "resolution_range"),
            ((16385, 1440), "resolution_range"),
            ((3440, 20000), "resolution_range"),
            ((3440, 14400), "resolution_too_large"),
            ((13761, 1440), "resolution_too_large"),
        ):
            with self.subTest(pixels=pixels):
                out = self.change(raw, self.peer, "0", pixels)
                self.assertFalse(out["accepted"])
                self.assertEqual(out["reason"], expected_reason)
                self.assertEqual(out["settings"], raw)

    def test_resize_replaces_screen_to_avoid_overlap_and_keep_crossing(self):
        peer2 = protocol.id_text(b"c" * 16)
        raw = self._mac_and_ultrawide(peer_displays=True)
        raw["peers"].append(dict(id=peer2, side="bottom", port=24820, in_use=True))
        raw["layout"][self.peer] = dict(x=160, y=0, w=154, h=64, displays={
            "0": dict(x=0, y=0, w=3440, h=1440, pixel_w=3440, pixel_h=1440),
        })
        raw["layout"][peer2] = dict(x=160, y=80, w=160, h=90, displays={"0": monitor(0, 0, 1920, 1080)})
        out = crossing_state.set_screen_resolution(
            raw, self.peer, "0", (3440, 2880), platform="mac", live=None, gone=None,
            now=100, capable={self.own, self.peer, peer2},
        )
        self.assertTrue(out["accepted"], out["reason"])
        layout = out["settings"]["layout"]
        self.assertFalse(ways.screens_overlap(layout))
        self.assertEqual(ways.display_contacts(layout[self.own], layout[self.peer])[0][1][0], "right")
        self.assertLess(layout[self.peer]["y"], 0)

    def test_auto_always_restores_detected_size_even_when_blocked_by_neighbour(self):
        peer2 = protocol.id_text(b"c" * 16)
        raw = dict(
            machine_id=self.own,
            peers=[
                dict(id=self.peer, side="right", port=24820, in_use=True),
                dict(id=peer2, side="right", port=24820, in_use=True),
            ],
            layout={
                self.own: dict(x=0, y=0, w=160, h=90, displays={"0": monitor(0, 0, 1920, 1080)}),
                self.peer: dict(x=160, y=0, w=160, h=90, displays={"0": monitor(0, 0, 1920, 1080)}),
            },
            zones=[],
        )
        shrunk = crossing_state.set_screen_resolution(
            raw, self.peer, "0", (1280, 720), platform="pc", live=None, gone=None,
            now=100, capable={self.own, self.peer, peer2},
        )
        self.assertTrue(shrunk["accepted"], shrunk["reason"])
        blocked = shrunk["settings"]
        peer_tile = blocked["layout"][self.peer]
        # Place another screen right against peer's outer edge so restoring 1920x1080 in place overlaps it.
        blocked["layout"][peer2] = dict(
            x=peer_tile["x"] + peer_tile["w"], y=0, w=160, h=90,
            displays={"0": monitor(0, 0, 1920, 1080)},
        )
        auto = crossing_state.set_screen_resolution(
            blocked, self.peer, "0", None, platform="pc", live=None, gone=None,
            now=101, capable={self.own, self.peer, peer2},
        )
        self.assertTrue(auto["accepted"], auto["reason"])
        restored = auto["settings"]["layout"]
        self.assertIsNone(screen_sizes.saved_resolution(restored[self.peer], "0"))
        self.assertEqual((restored[self.peer]["w"], restored[self.peer]["h"]), (160, 90))
        self.assertFalse(ways.screens_overlap(restored))
