"""The local-screen controls and capture path need no paired machine."""

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

try:
    from PySide6.QtWidgets import QApplication, QPushButton
    import app_config
    import kvm_bridge_win
    import theme
    from core import protocol, settings_sync
    from core.tests import responder_harness as harness
except ImportError:
    kvm_bridge_win = None


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class OwnScreensQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def window(self, *, wayland=False, own_screens_resistance=False, own_screens_hold_full_screen=False):
        folder = tempfile.TemporaryDirectory(prefix="beamer-own-screens-")
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "settings.json"
        settings = app_config.migrate(None, machine_id=protocol.id_text(harness.HERE))
        settings.update(
            own_screens_resistance=own_screens_resistance,
            own_screens_resistance_px=120,
            own_screens_hold_full_screen=own_screens_hold_full_screen,
        )
        app_config.write_settings(path, settings)
        patch = mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", wayland)
        patch.start()
        self.addCleanup(patch.stop)
        if sys.platform.startswith("linux"):
            import capture_portal
            import capture_x11
            self.enterContext(mock.patch.object(kvm_bridge_win, "capture_win",
                                               capture_portal if wayland else capture_x11))
        if sys.platform == "win32":
            self.enterContext(mock.patch("file_drag_win.NativeFileDrag", return_value=mock.Mock(
                handing_off=False, native_running=threading.Event())))
        window = kvm_bridge_win.WindowsApplication(path)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.server.stop)
        self.addCleanup(window.quit)
        self.addCleanup(window.full_screen_timer.stop)
        return window, path

    def test_first_run_has_an_unpaired_setup_path_and_uniform_resistance(self):
        window, _path = self.window()

        self.assertEqual(window._peer_entries, [])
        self.assertTrue(window.crossing_page.same_resistance.isChecked())
        self.assertEqual(window._config.own_screens_resistance_px, 120)
        self.assertFalse(window._config.own_screens_hold_full_screen)
        self.assertIsNotNone(window.single_machine_module)
        self.assertTrue(any(button.text() == "Set up own screens"
                            for button in window.single_machine_module.findChildren(QPushButton)))
        self.assertFalse(window.own_screens_switch.isChecked())
        self.assertTrue(window.own_screens_strip.isHidden())
        self.assertTrue(window.own_screens_readout.isHidden())
        self.assertIn("full-screen settings", window.own_screens_note.text())

    def test_local_settings_are_persisted_here_and_excluded_from_shared_pc_values(self):
        window, path = self.window()
        window._config.own_screens_resistance = True
        window._config.crossing_resistance_px = 180
        window._config.own_screens_resistance_px = 180
        window._config.hold_full_screen = True
        window._config.own_screens_hold_full_screen = True

        app_config.save_config(path, window._config)
        saved = json.loads(path.read_text())
        shared = settings_sync.pc_values(window._config)

        self.assertTrue(saved["own_screens_resistance"])
        self.assertEqual(saved["own_screens_resistance_px"], 180)
        self.assertEqual(saved["crossing_resistance_px"], 180)
        self.assertTrue(saved["hold_full_screen"])
        self.assertTrue(saved["own_screens_hold_full_screen"])
        self.assertNotIn("own_screens_resistance", shared)
        self.assertNotIn("own_screens_resistance_px", shared)
        self.assertNotIn("own_screens_hold_full_screen", shared)

    def test_local_options_start_capture_without_a_peer(self):
        window, _path = self.window()
        self.enterContext(mock.patch.object(QApplication, "screens", return_value=[object(), object()]))
        window.hooks.start = mock.Mock()
        window.sender.start = mock.Mock()

        self.assertTrue(window._needs_capture())
        window._start_sending(window._config)

        window.hooks.start.assert_called_once_with()
        window.sender.start.assert_called_once_with(window._config)

    def test_local_full_screen_hold_polls_even_when_peer_hold_is_off(self):
        window, _path = self.window(own_screens_hold_full_screen=True)
        with mock.patch.object(kvm_bridge_win.platform, "system", return_value="Windows"), \
                mock.patch.object(kvm_bridge_win.desktop_win, "full_screen_app", return_value="Game"):
            window._check_full_screen()

        self.assertTrue(window._config.hold_full_screen)
        self.assertEqual(window.sender._full_screen_app, "Game")
        self.assertTrue(window.sender._local_full_screen_active)

    def test_wayland_discloses_that_local_seam_control_is_unavailable(self):
        window, _path = self.window(wayland=True, own_screens_resistance=True)

        self.assertFalse(window.own_screens_switch.isEnabled())
        self.assertFalse(window.own_screens_strip.isEnabled())
        self.assertIn("unavailable on Wayland", window.own_screens_platform_note.text())
        self.assertFalse(window._needs_capture())


if __name__ == "__main__":
    unittest.main()
