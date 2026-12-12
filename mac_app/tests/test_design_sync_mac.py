"""Per-crossing designs go through the Mac's own machine id when they are shared. Offscreen only."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config as mac_config
import settings_store
from core import crossing_designs as designs
from mac_app.tests.design_offscreen import offscreen_control_window

PEER = "P" * 22
ME = "M" * 22


class MacDesignSyncTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        patcher = mock.patch.object(self.control, "own_id", return_value=ME)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = mac_config.parse_config({
            "host": "h", "port": 24820, "auth_token": "t",
            "crossing": {"crossing_designs": {f"{PEER}:edge:right": {"glow_style": "beam"}}}})

    def test_a_crossing_design_set_on_the_mac_survives_the_receivers_cleaning(self):
        values = self.control._mac_values(settings_store.config_to_raw(self.cfg))
        sent = designs.clean(values["crossing_designs"])
        self.assertEqual(sent, {designs.directed_key(ME, PEER, "edge:right"):
                                {"glow_style": "beam", "_revision": 0}})

    def test_the_macs_own_seams_echoed_back_are_not_taken_as_a_peers(self):
        incoming = {f"{PEER}->{ME}:edge:left": {"glow_style": "beam"},
                    f"{ME}->{PEER}:edge:right": {"glow_style": "glow"}}
        raw = self.control._apply_mac(settings_store.config_to_raw(self.cfg), {"crossing_designs": incoming})
        held = raw["crossing"]["crossing_designs"]
        self.assertEqual(held.get(f"{PEER}->{ME}:edge:left"), {"glow_style": "beam"})
        self.assertNotIn(f"{ME}->{PEER}:edge:right", held)

    def test_a_reset_is_stamped_and_sent_like_any_other_design_edit(self):
        control = self.control
        control._design_target = (PEER, "edge:right")
        cfg = control.controller.cfg
        cfg.crossing["crossing_designs"] = {f"{PEER}:edge:right": {"glow_style": "beam"}}
        saved = []
        with mock.patch.object(control.settings_store, "save", side_effect=lambda raw: saved.append(raw) or cfg), \
                mock.patch.object(control.controller, "apply_settings"), \
                mock.patch.object(control, "_send_same") as send, \
                mock.patch.object(control, "_load_design_selection"), \
                mock.patch.object(control, "_update_design_override_enabled"):
            control.resetCrossingDesign_(None)
        reset = saved[0]["crossing"]["crossing_designs"]
        self.assertEqual(reset, {f"{PEER}:edge:right": {"_revision": 1, "_deleted": True}})
        self.assertFalse(designs.overridden(reset, PEER, "edge:right"))
        receiver = designs.merge_incoming({}, designs.export(reset, ME), PEER)
        self.assertEqual(designs.resolve_arrival({"glow_style": "glow"}, receiver,
                                                ME, PEER, "edge:right"), {"glow_style": "glow"})
        self.assertGreater(saved[0]["design_set_at"], cfg.design_set_at)
        self.assertEqual(saved[0]["design_by"], ME)
        send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
