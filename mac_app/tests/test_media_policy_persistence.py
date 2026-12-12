"""Real offscreen controls and disk settings; no hooks, windows or user settings."""

import tempfile
import unittest
from pathlib import Path

from mac_app.tests.test_window_geometry import offscreen_control_window
from settings_store import SettingsStore, config_to_raw


class MediaPolicyPersistenceTests(unittest.TestCase):
    def assert_shown(self, window, labels, policy):
        # The grouped Features page mounts the segmented control itself and detaches the old
        # ledger rows, whose state labels are no longer refreshed; the marked cell is what shows.
        control = window.media_policy
        self.assertIs(control.view.window(), window.window)
        self.assertTrue(control.view.isDescendantOf_(window.page_bodies["features"]))
        shown = [labels[value] for value, cell, _words in control.cells if cell.accessibilityValue() == 1]
        self.assertEqual(shown, [labels[policy]])

    def test_every_media_choice_survives_page_reopen_and_fresh_store(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(window.window.close)
        del window._apply_settings
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            window.settings_store = store
            window.controller.cfg = store.save(config_to_raw(window.controller.cfg))
            window._load(config_to_raw(window.controller.cfg))
            labels = dict(window.media_policy.choices)
            for policy in ("local", "follow", "send", "receive", "follow"):
                with self.subTest(policy=policy):
                    window._select_page("features")
                    window.feature_ledger.select("media-keys")
                    cell, words = next((cell, words) for value, cell, words in window.media_policy.cells
                                       if value == policy)
                    mid = words.view.convertPoint_toView_(
                        (words.view.bounds().size.width / 2, words.view.bounds().size.height / 2),
                        cell.superview(),
                    )
                    self.assertIs(cell.hitTest_(mid), cell)
                    self.assertTrue(cell.accessibilityPerformPress())
                    self.assertEqual(window.controller.cfg.crossing["media_policy"], policy)
                    self.assert_shown(window, labels, policy)
                    fresh = SettingsStore(path)
                    self.assertEqual(fresh.current()["crossing"]["media_policy"], policy)
                    window._select_page("computers")
                    window._load(config_to_raw(fresh.load()))
                    window._select_page("features")
                    window.feature_ledger.select("media-keys")
                    self.assertEqual(window.media_policy.value, policy)
                    self.assert_shown(window, labels, policy)
                    self.assertFalse(window.window.isVisible())


if __name__ == "__main__":
    unittest.main()
