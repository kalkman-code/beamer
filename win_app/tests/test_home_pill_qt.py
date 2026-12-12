"""Home control state, placement and config with a synthetic offscreen application."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

import app_config
import home_pill
import theme


class HomePillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def pill(self):
        send_home = mock.Mock()
        pill = home_pill.HomePill(send_home)
        self.addCleanup(pill.deleteLater)
        self.addCleanup(pill.shutdown)
        return pill, send_home

    def test_receiver_only_default_hidden_and_disabled_clicks_do_nothing(self):
        pill, send_home = self.pill()
        self.assertTrue(pill.isHidden())
        pill.click()
        with mock.patch.object(home_pill, "support_reason", return_value=""):
            pill.sync(False, "Studio")
            pill.click()
            pill.sync(True, "")
            pill.click()
        send_home.assert_not_called()
        self.assertTrue(pill.isHidden())

    def test_driven_pill_is_compact_nonfocusing_and_click_sends_owner_home(self):
        pill, send_home = self.pill()
        screen = mock.Mock()
        screen.availableGeometry.return_value = QRect(-1920, 0, 1920, 1080)
        with mock.patch.object(home_pill, "support_reason", return_value=""):
            pill.sync(True, "Studio", screen)
            self.app.processEvents()
        self.assertTrue(pill.isVisible())
        self.assertEqual((pill.width(), pill.height()), (220, 40))
        if pill._wayland:
            # Wayland gives clients no global window position; the desktop places the decorated pill.
            self.assertEqual(pill.toolTip(), home_pill.placement_hint())
        else:
            self.assertEqual((pill.x(), pill.y()), (-1070, 1016))
        self.assertTrue(pill.windowFlags() & Qt.WindowType.Tool)
        self.assertTrue(pill.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(pill.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(pill.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertEqual(pill.focusPolicy(), Qt.FocusPolicy.NoFocus)
        pill.click()
        send_home.assert_called_once_with()
        pill.sync(True, "")
        self.assertTrue(pill.isHidden())

    def test_long_driver_name_is_elided_and_accessible_without_expanding(self):
        pill, _ = self.pill()
        driver = "Upstairs design & audio workstation with an unusually long name"
        with mock.patch.object(home_pill, "support_reason", return_value=""):
            pill.sync(True, driver)
            self.app.processEvents()
            pill.grab()
        self.assertEqual(pill.accessibleName(), "Home — " + driver)
        self.assertEqual(pill.width(), 220)
        self.assertIn("…", pill.displayed_text())

    def test_wayland_uses_compositor_decorations_and_click_sends_home(self):
        self.assertEqual(home_pill.support_reason("windows"), "")
        self.assertEqual(home_pill.support_reason("xcb"), "")
        self.assertIn("unavailable", home_pill.support_reason("offscreen"))
        self.assertEqual(home_pill.support_reason("wayland-egl"), "")
        with mock.patch.object(QApplication, "platformName", return_value="wayland"):
            pill, send_home = self.pill()
            self.assertFalse(pill.windowFlags() & Qt.WindowType.FramelessWindowHint)
            self.assertTrue(pill.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
            self.assertTrue(pill.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
            move = mock.patch.object(pill, 'move')
            with move as place:
                pill.sync(True, 'Studio')
                self.app.processEvents()
                place.assert_not_called()
            self.assertTrue(pill.isVisible())
            self.assertEqual(pill.windowTitle(), 'Home — Studio')
            QTest.mouseClick(pill, Qt.MouseButton.LeftButton)
            send_home.assert_called_once_with()
            pill.sync(False, 'Studio')
            self.assertTrue(pill.isHidden())
            QTest.mouseClick(pill, Qt.MouseButton.LeftButton)
            send_home.assert_called_once_with()

    def test_wayland_owner_changes_keep_native_window_and_shutdown_clears_it(self):
        with mock.patch.object(QApplication, 'platformName', return_value='wayland'):
            pill, send_home = self.pill()
            for index in range(200):
                pill.sync(True, 'Studio' if index % 2 else 'Laptop')
                self.app.processEvents()
                self.assertTrue(pill.isVisible())
            pill.shutdown()
            pill.sync(True, "Studio")
            pill.click()
        self.assertTrue(pill.isHidden())
        send_home.assert_not_called()

    def test_shutdown_hides_and_prevents_later_sync_or_click(self):
        pill, send_home = self.pill()
        with mock.patch.object(home_pill, "support_reason", return_value=""):
            pill.sync(True, "Studio")
            pill.shutdown()
            pill.sync(True, "Studio")
            pill.click()
        self.assertTrue(pill.isHidden())
        send_home.assert_not_called()

    def test_home_pill_defaults_off_and_round_trips_local_settings(self):
        config = app_config.default_config()
        self.assertIs(config.home_pill, False)
        config.home_pill = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, config)
            loaded = app_config.load_config(path, unpaired_ok=True)
        self.assertIs(loaded.home_pill, True)
        self.assertIs(app_config.config_to_dict(loaded)["home_pill"], True)

    def test_home_pill_rejects_non_boolean_saved_values(self):
        raw = app_config.config_to_dict(app_config.default_config())
        for invalid in (1, "yes", None, []):
            with self.subTest(value=invalid), self.assertRaisesRegex(app_config.ConfigError, "home_pill"):
                app_config.config_from_dict({**raw, "home_pill": invalid})


if __name__ == "__main__":
    unittest.main()
