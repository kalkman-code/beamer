"""A refused map drop restores the map with the machine names and link states intact."""

import unittest
from unittest import mock

from test_crossing_page_machines import BEE, Page, token
from wake import WakingController
from design_offscreen import settle


class RefusedDrop(Page):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(WakingController, "start_input_capture")
        patch.start()
        self.addCleanup(patch.stop)

    def test_refused_drop_keeps_this_mac_name_and_peer_link_state(self):
        window = self.build([(BEE, token(100), "DESK-WIN11", {"side": "right"})])
        window._select_page("crossing")
        window._show_arrangement()
        settle(window.window)
        own = self.store.current()["machine_id"]
        refused = {"accepted": False, "settings": self.store.current(), "tiles": {}}
        with mock.patch.object(window.controller, "crossing_event", return_value=refused):
            window._atlas_layout_changed(dict(window.atlas_canvas.tiles), BEE, snap=False)
        settle(window.window)
        canvas = window.atlas_canvas
        self.assertEqual(canvas.labels[own], "This Mac")
        self.assertEqual(canvas.labels[BEE], "DESK-WIN11")
        self.assertTrue(canvas.states[BEE].get("linked"))


if __name__ == "__main__":
    unittest.main()
