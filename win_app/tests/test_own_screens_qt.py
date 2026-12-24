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
    from core import crossing_resistance, protocol, settings_sync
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
        if own_screens_resistance is None:
            del settings["own_screens_resistance"]
        app_config.write_settings(path, settings)
        if own_screens_resistance is None:
            self.assertFalse("own_screens_resistance" in json.loads(path.read_text()))
        return self.open(path, wayland=wayland), path

    def open(self, path, *, wayland=False):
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
        return window

    def own_screens_row(self, window):
        window._select_page("crossing")
        window.crossing_page.show_advanced_edges(True)
        self.app.processEvents()
        return window.crossing_page.own_screens_row

    def test_own_screens_switch_is_on_the_crossing_page_and_off_by_default(self):
        for stored in (None, False):
            with self.subTest(stored="missing" if stored is None else stored):
                window, _path = self.window(own_screens_resistance=stored)
                row = self.own_screens_row(window)
                switch = window.own_screens_switch
                page = window.crossing_page
                title = "Add resistance between this computer’s screens"

                self.assertIs(row.control, switch)
                self.assertEqual(row.title.text(), title)
                self.assertEqual(switch.accessibleName(), title)
                self.assertTrue(switch.isVisibleTo(window))
                self.assertTrue(row.isVisibleTo(window))
                self.assertTrue(switch.isEnabled())
                self.assertFalse(switch.isChecked())
                self.assertFalse(window._config.own_screens_resistance)
                self.assertFalse(crossing_resistance.own_screens_enabled(window.sender._config))
                self.assertIn(window.own_screens_note, row.notes)
                self.assertTrue(window.own_screens_note.isVisibleTo(window))
                rows = page.sections["ways"][0].rows
                drag = next(item for item in rows
                            if getattr(item, "control", None) is window.own_screens_drag_bypass_switch)
                self.assertEqual(rows.index(drag), rows.index(row) + 1)
                self.assertFalse(window.own_screens_strip.isVisibleTo(window))
                page.show_advanced_edges(False)
                self.app.processEvents()
                self.assertFalse(switch.isVisibleTo(window))

    def test_own_screens_switch_saves_applies_live_and_survives_a_restart(self):
        window, path = self.window(own_screens_resistance=None)
        self.own_screens_row(window)
        switch = window.own_screens_switch
        sender = window.sender
        self.enterContext(mock.patch.object(window, "_start_sending"))
        self.enterContext(mock.patch.object(window, "_stop_sending"))

        note = "No pairing needed. Your full-screen settings apply even with resistance off."
        self.assertEqual(window.own_screens_note.text(), note)
        switch.click()
        self.assertTrue(switch.isChecked())
        self.assertEqual(window.own_screens_note.text(), note)
        self.assertTrue(window._config.own_screens_resistance)
        self.assertIs(json.loads(path.read_text())["own_screens_resistance"], True)
        self.assertIs(window.sender, sender)
        self.assertTrue(crossing_resistance.own_screens_enabled(sender._config))

        reopened = self.open(path)
        self.own_screens_row(reopened)
        self.assertTrue(reopened.own_screens_switch.isChecked())
        self.assertTrue(reopened.own_screens_switch.isVisibleTo(reopened))
        self.assertTrue(reopened._config.own_screens_resistance)
        self.enterContext(mock.patch.object(QApplication, "screens", return_value=[object(), object()]))
        reopened.hooks.start = mock.Mock()
        reopened.sender.start = mock.Mock()
        self.assertTrue(reopened._needs_capture())
        reopened._start_sending(reopened._config)
        (started,), _kwargs = reopened.sender.start.call_args
        self.assertTrue(crossing_resistance.own_screens_enabled(started))

        self.enterContext(mock.patch.object(reopened, "_start_sending"))
        self.enterContext(mock.patch.object(reopened, "_stop_sending"))
        reopened.own_screens_switch.click()
        self.assertFalse(reopened._config.own_screens_resistance)
        self.assertIs(json.loads(path.read_text())["own_screens_resistance"], False)
        self.assertFalse(crossing_resistance.own_screens_enabled(reopened.sender._config))

    def test_own_screens_switch_leaves_the_map_distances_and_other_crossings_alone(self):
        window, path = self.window()
        self.own_screens_row(window)
        self.enterContext(mock.patch.object(window, "_start_sending"))
        self.enterContext(mock.patch.object(window, "_stop_sending"))
        window._persist()
        before = json.loads(path.read_text())

        window.own_screens_switch.click()
        after = json.loads(path.read_text())

        def changed(old, new, path=()):
            if isinstance(old, dict) and isinstance(new, dict):
                return [found for key in sorted(set(old) | set(new))
                        for found in changed(old.get(key), new.get(key), (*path, key))]
            return [] if old == new else [path]

        differences = changed(before, after)
        self.assertIn(("own_screens_resistance",), differences)
        self.assertEqual({path[-1] for path in differences}, {"own_screens_resistance"})
        self.assertEqual(after["crossing_resistance"], before["crossing_resistance"])
        self.assertEqual(after["crossing_resistance_px"], before["crossing_resistance_px"])
        self.assertTrue(window.crossing_page.same_resistance.isChecked())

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
        with mock.patch.object(kvm_bridge_win, "_NATIVE_PLATFORM", "win32"), \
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
