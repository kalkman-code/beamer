"""A Mac saved to the left of this PC and a newly paired laptop on the right must have
their own correctly sized tiles instead of a small vertical stack in an almost empty map."""

import copy
import unittest

import app_config
import test_crossing_page_parity as parity
from core import pairing, peerlist


class RigMapRc13(unittest.TestCase):
    setUp = parity.CrossingPageParityTests.setUp
    tearDown = parity.CrossingPageParityTests.tearDown
    _open_window = parity.CrossingPageParityTests._open_window
    _close_window = parity.CrossingPageParityTests._close_window
    _stop_patches = parity.CrossingPageParityTests._stop_patches

    def _rig(self, stacked=False):
        self._close_window()
        settings = app_config.migrate({"appearance": "dark", "name": "Desk PC", "peers": [], "check_updates": False})
        settings.update(name="Desk PC", check_updates=False)
        self.peers = []
        for index, (name, platform) in enumerate((("Studio Mac", "macos"), ("Loan laptop", "windows"))):
            entry = pairing.peer_entry(bytes([index + 7]) * 16, name, platform, 24820 + index,
                                       "A" * 43, f"192.0.2.{20 + index}", 1791321600 + index)
            entry["linked"] = True
            peerlist.add_peer(settings, entry)
            self.peers.append(entry)
        app_config.write_settings(self.path, settings)
        mac, loaner = (entry["id"] for entry in self.peers)
        app_config.set_ways(self.path, mac, side="left", methods=["part", "corner"], parts=["start", "end"],
                            corner="bottom_right")
        app_config.set_ways(self.path, loaner, side="" if stacked else "right",
                            methods=["edge"], parts=[], corner="")
        settings = app_config.load_settings(self.path)
        own = settings["machine_id"]
        settings["peers"][0]["side"] = "left"
        settings["peers"][1]["side"] = "" if stacked else "right"
        settings["layout"] = {own: {"x": -500, "y": 149, "w": 160, "h": 100, "name": "Desk PC"},
                              mac: {"x": -500 if stacked else -660,
                                    "y": 249 if stacked else 149, "w": 160, "h": 100, "name": "Studio Mac"}}
        settings["layout_by"] = own
        app_config.write_settings(self.path, settings)
        self._open_window()
        self.window.resize(1100, 760)
        parity.settle(self.window)
        self.assertTrue(self.window.atlas_canvas.isVisibleTo(self.window))
        return own, mac, loaner

    def test_the_rig_arrangement_draws_as_saved(self):
        own, mac, loaner = self._rig()
        before = self.path.read_bytes()
        self.window._reflect_ways()
        parity.settle(self.window)
        self.assertEqual(self.path.read_bytes(), before)
        self.window._select_feature_capability("crossing-overview")
        parity.settle(self.window)
        canvas = self.window.atlas_canvas
        ledger = self.window.crossing_page
        self.assertEqual(ledger._active_capability.key, "crossing-overview")
        self.assertTrue(self.window.crossing_stage.isAncestorOf(canvas))
        map_width = (max(tile["x"] + tile["w"] for tile in canvas.tiles.values())
                     - min(tile["x"] for tile in canvas.tiles.values()))
        self.assertEqual(map_width, 480)
        self.assertTrue(ledger.main.isVisible())
        self.assertFalse(ledger.extras.isVisible())
        self.assertLessEqual(canvas.width(), self.window.crossing_stage.width())
        parity.settle(self.window)
        self.assertTrue(canvas.isVisibleTo(self.window))
        self.assertGreaterEqual(canvas.width(), 0.75 * map_width + 24)
        rects = {key: canvas.tile_rect(key) for key in (mac, own, loaner)}
        self.assertEqual(set(canvas.tiles), {mac, own, loaner})
        self.assertLess(rects[mac].right(), rects[own].left() + 1)
        self.assertLess(rects[own].right(), rects[loaner].left() + 1,
                        f"tiles={ {key: (rect.x(), rect.y(), rect.width(), rect.height()) for key, rect in rects.items()} }")
        self.assertEqual(len({round(rect.y()) for rect in rects.values()}), 1)
        for key, rect in rects.items():
            for other in rects:
                if other != key:
                    # Scaled shared edges differ by float round-off (~1e-13 px), not a drawn overlap.
                    overlap = rect.intersected(rects[other])
                    self.assertFalse(overlap.width() > 1e-6 and overlap.height() > 1e-6)
        left = min(rect.left() for rect in rects.values())
        right = max(rect.right() for rect in rects.values())
        top = min(rect.top() for rect in rects.values())
        bottom = max(rect.bottom() for rect in rects.values())
        self.assertAlmostEqual((left+right)/2, canvas.width()/2, delta=1)
        self.assertAlmostEqual((top+bottom)/2, canvas.height()/2, delta=1)
        self.assertGreaterEqual(canvas._scale, 0.75)
        self.assertNotIn(loaner, app_config.load_settings(self.path)["layout"])
        self.assertTrue(self.window._layout_dropped(copy.deepcopy(canvas.tiles), loaner))
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["layout"][loaner]["x"], -340)
        self.assertEqual(next(peer["side"] for peer in saved["peers"] if peer["id"] == loaner), "right")

    def test_stacked_rig_arrangement_does_not_overlap(self):
        own, mac, loaner = self._rig(stacked=True)
        canvas = self.window.atlas_canvas
        rects = [canvas.tile_rect(peer) for peer in (own, mac, loaner)]
        for index, rect in enumerate(rects):
            for other in rects[index+1:]:
                self.assertFalse(rect.intersects(other))


if __name__ == "__main__":
    unittest.main()
