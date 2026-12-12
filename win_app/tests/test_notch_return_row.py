import os
import unittest
from pathlib import Path

import app_config
from core import crossing_state, profiles
import test_crossing_page_parity as fixture


class NotchReturnRow(unittest.TestCase):
    setUp = fixture.CrossingPageParityTests.setUp
    tearDown = fixture.CrossingPageParityTests.tearDown
    _open_window = fixture.CrossingPageParityTests._open_window
    _close_window = fixture.CrossingPageParityTests._close_window
    _stop_patches = fixture.CrossingPageParityTests._stop_patches

    def test_remote_mac_row_matches_default_label_and_persists_the_toggle(self):
        window = self.window
        window._design_peer_caps = lambda: {peer["id"]: {"layout", "profiles"} for peer in self.peers}
        window._profile_event(crossing_state.set_same_ways, True)
        machine, destination = (peer["id"] for peer in self.peers)
        window._edit_profile_machine(machine)
        window._select_feature_capability("crossing-ways")
        window._write_ways(peer=destination, notch=True)
        fixture.settle(window)
        check = window.crossing_ledger.rows[destination].notch_return
        self.assertEqual(check.text(), "Come back through the notch")
        self.assertTrue(check.isChecked())
        self.assertTrue(check.isEnabled())
        for width in (640, 1000):
            window.resize(width, 800)
            fixture.settle(window)
            self.assertTrue(check.isVisible())
            self.assertGreaterEqual(check.width(), check.sizeHint().width())
            row = window.crossing_ledger.rows[destination]
            self.assertLessEqual(check.mapTo(row, check.rect().topRight()).x(), row.width())
            output = os.environ.get("NOTCHRETURN_SHOTS")
            if output:
                self.assertTrue(window.crossing_ledger.grab().save(str(Path(output) / f"qt-notch-return-{width}.png")))
        check.click()
        fixture.settle(window)
        self.assertFalse(profiles.view_row(app_config.load_settings(self.path), machine)[destination]["notch_return"])
        self.assertFalse(window.crossing_ledger.rows[destination].notch_return.isChecked())
