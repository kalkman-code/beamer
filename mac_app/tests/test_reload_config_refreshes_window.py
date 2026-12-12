import logging
import unittest

from kvm_bridge_app import TrayApp
from settings_store import config_to_raw, editable_default_config


class _FakeControlWindow:
    def __init__(self):
        self.loaded_raw = []
        self.profile_refreshes = 0
        self.privacy_refreshes = 0
        self.visibility_reflections = 0

    def _load(self, raw):
        self.loaded_raw.append(raw)

    def _refresh_profile_pages(self):
        # Profile-scoped pages re-read the reloaded config after the window has loaded it.
        self.profile_refreshes += 1

    def _refresh_privacy(self):
        # Only when Hide addresses changed between the old and the reloaded config.
        self.privacy_refreshes += 1

    def _reflect_app_visibility(self):
        # Dock, menu bar and response-time keys that _load never sees.
        self.visibility_reflections += 1


class _FakeController:
    def __init__(self):
        # The real controller always holds the config it started with; reload compares
        # Hide addresses against it (ad408baf2).
        self.cfg = editable_default_config()
        self.audio_changes = []

    def update_config(self, cfg):
        self.cfg = cfg

    def audio_settings_changed(self):
        # Reload re-applies audio routing from the new config after the controller holds it.
        self.audio_changes.append(self.cfg)


class _FakeSettingsStore:
    def __init__(self, cfg):
        self._cfg = cfg

    def load(self):
        return self._cfg


class _FakeTrayApp:
    """Stand-in with just what TrayApp.reload_config reads from self."""

    reload_config = TrayApp.reload_config

    def __init__(self, cfg):
        self.logger = logging.getLogger("test-reload-config")
        self.settings_store = _FakeSettingsStore(cfg)
        self.control_window = _FakeControlWindow()
        self.controller = _FakeController()
        self.notified = []
        self.activation_policies = []
        self.status_refreshes = 0

    def notify_user(self, title, detail):
        self.notified.append((title, detail))

    def apply_activation_policy(self, window_open=None):
        # Reload re-applies the Dock choice from the reloaded file (e19330e1b).
        self.activation_policies.append(window_open)

    def request_status_refresh(self):
        # ...and redraws the menu bar item, which may have been switched on or off.
        self.status_refreshes += 1


class ReloadConfigRefreshesWindowTest(unittest.TestCase):
    def test_reload_config_repopulates_the_open_window(self):
        """reload_config once only pushed the new config into the controller,
        so a page already open (Crossing's ways-in ticks, among others) kept
        showing whatever was on screen when the window was built, not what
        config.json now says."""
        cfg = editable_default_config()
        cfg.crossing["methods"] = ["edge"]
        app = _FakeTrayApp(cfg)

        app.reload_config(None)

        self.assertEqual(app.control_window.loaded_raw, [config_to_raw(cfg)])
        self.assertIs(app.controller.cfg, cfg)
        self.assertEqual(app.controller.audio_changes, [cfg])
        self.assertEqual(app.control_window.profile_refreshes, 1)
        self.assertEqual(app.control_window.privacy_refreshes, 0)
        self.assertEqual(app.control_window.visibility_reflections, 1)
        self.assertEqual(app.activation_policies, [None])
        self.assertEqual(app.status_refreshes, 1)
        self.assertEqual(len(app.notified), 1)


if __name__ == "__main__":
    unittest.main()
