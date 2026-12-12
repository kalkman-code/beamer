"""#18/PR80: a computer snapped under the smaller of two screens keeps its crossing in Easy mode.

The map scales a 2560 + 1920 px desk into a 240 pt tile, so the contact under the smaller screen
ends a float hair past its edge (1.0000000000000002). Easy mode's mask then read the span as
invalid and dropped the zone: Mac and Windows showed "Edge off". Without `crossing_own` the mask
never ran, which is why PR #80's own test passed.
"""

import copy
import unittest

from core import crossing_state, profiles, protocol, ways


OWN, PEER = (protocol.id_text(bytes([number]) * 16) for number in (1, 2))
OWN_TILE = {"x": 0, "y": 0, "w": 240, "h": 77,
            "displays": {"0": {"x": 0, "y": 0, "w": 2560, "h": 1440},
                         "1": {"x": 2560, "y": 0, "w": 1920, "h": 1080}}}
RIGHT_TILE = {"x": 240, "y": 0, "w": 100, "h": 60}


def _easy_settings():
    raw = {"machine_id": OWN, "name": "Mac", "zones": [],
           "peers": [{"id": PEER, "name": "Desktop PC", "port": 24820, "linked": True,
                      "send": True, "allow_drive": True, "side": "right"}],
           "layout": {OWN: copy.deepcopy(OWN_TILE), PEER: dict(RIGHT_TILE)},
           "layout_set_at": 100, "layout_by": OWN}
    loaded, _ = profiles.before_load(raw, now=100)
    return profiles.after_load(loaded, platform="mac", now=100, capable={OWN, PEER})[0]


def _drop(settings, tile):
    tiles = copy.deepcopy(settings["layout"])
    tiles[PEER] = tile
    return crossing_state.drop(settings, tiles, PEER, platform="mac", capable={OWN, PEER},
                               live=lambda _peer: True, gone=lambda _peer: False, now=200,
                               snap_radius=12)


def _zones(settings):
    return [(zone["kind"], zone.get("display"), zone.get("side"))
            for zone in settings["zones"] if zone.get("peer") == PEER]


class SnapUnderSmallerScreenTests(unittest.TestCase):
    def test_easy_settings_exist(self):
        self.assertIn("crossing_own", _easy_settings())

    def test_under_the_smaller_screen_saves_a_crossing(self):
        out = _drop(_easy_settings(), {"x": 140, "y": 60, "w": 100, "h": 60})
        saved = out["settings"]
        self.assertTrue(out["accepted"])
        self.assertEqual(saved["layout"][PEER], {"x": 140, "y": 58, "w": 100, "h": 60})
        self.assertEqual(_zones(saved), [("edge", "1", "bottom")])
        self.assertTrue(ways.crosses_on_map(saved, PEER))

    def test_overhanging_the_smaller_screen_saves_a_crossing(self):
        out = _drop(_easy_settings(), {"x": 150, "y": 60, "w": 100, "h": 60})
        self.assertTrue(out["accepted"])
        self.assertTrue(_zones(out["settings"]))
        self.assertTrue(ways.crosses_on_map(out["settings"], PEER))

    def test_beside_the_smaller_screen_still_crosses(self):
        out = _drop(_easy_settings(), {"x": 243, "y": 0, "w": 100, "h": 60})
        self.assertEqual(_zones(out["settings"]), [("edge", "1", "right")])

    def test_compiled_spans_stay_inside_the_edge(self):
        layout = {OWN: copy.deepcopy(OWN_TILE), PEER: {"x": 140, "y": 58, "w": 100, "h": 60}}
        result = ways.compile_layout(_easy_settings(), layout, platform="mac", capable={OWN, PEER},
                                     live=lambda _peer: True, gone=lambda _peer: False, now=200)
        spans = [zone[key] for zone in result["settings"]["zones"]
                 for key in ("contact_span", "target_span") if key in zone]
        self.assertTrue(spans)
        for low, high in spans:
            self.assertTrue(0.0 <= low < high <= 1.0, (low, high))


if __name__ == "__main__":
    unittest.main()
