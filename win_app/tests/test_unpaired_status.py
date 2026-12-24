"""A first launch with no pairings points at a page that exists; run offscreen, one module per
process. The settings file here is a fresh, empty one in a temporary folder."""

import tempfile
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import kvm_bridge_win as kvm
from kvm_bridge_win import ServerState
from PySide6.QtWidgets import QApplication
from phone_features_fixture import phone_features


class UnpairedStatusTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        self.app = QApplication.instance() or QApplication([])
        patches = [patch.object(kvm.platform_parts, "WAYLAND", False)]
        if sys.platform == "win32":
            patches.append(patch("file_drag_win.NativeFileDrag", return_value=Mock(
                handing_off=False, native_running=threading.Event())))
        if sys.platform.startswith("linux"):
            import capture_x11
            patches.append(patch.object(kvm, "capture_win", capture_x11))
        for name, value in (("installed_exe", lambda: Path("Beamer.exe")),
                            ("is_enabled", lambda: False),
                            ("can_run_for_current_user", lambda: False)):
            patches.append(patch.object(kvm.autostart_win, name, value))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        root = Path(__file__).resolve().parents[1] / ".test-tmp"
        root.mkdir(parents=True, exist_ok=True)
        tempdir = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(tempdir.cleanup)
        self.window = kvm.WindowsApplication(Path(tempdir.name) / "settings.json")
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.addCleanup(self.window.quit)

    def test_the_status_names_a_page_that_exists(self):
        self.assertEqual(self.window._status, ServerState.WAITING)
        self.assertEqual(self.window._status_detail, 'Not paired yet: choose Pair a computer in Computers')
        self.assertTrue(self.window.sidebar.foot.font().underline())
        self.assertNotIn('readiness', kvm.pages_win.dots(False, None))
        self.assertFalse(self.window.same_switches["names"].isEnabled())

    def test_unpaired_state_preserves_the_firewall_attention_marker(self):
        self.assertEqual(self.window._status, ServerState.WAITING)
        with patch.object(self.window, '_settings_window_active', return_value=True), \
                patch.object(self.window, '_firewall_busy', False), \
                patch.object(self.window, '_firewall_tone', 'note-amber'):
            self.window._refresh_window()
        self.assertEqual(self.window.sidebar._buttons['readiness']._dot, 'amber')

    def test_a_configuration_error_explains_the_readiness_marker(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / ".test-tmp") as folder:
            with patch.object(kvm, "load_config", side_effect=kvm.ConfigError("invalid setting")):
                window = kvm.WindowsApplication(Path(folder) / "settings.json")
            self.addCleanup(window.quit)
        self.assertEqual(window._status, ServerState.ERROR)
        self.assertEqual(window._status_detail,
                         "Settings need attention. Open Readiness to review this PC's settings.")

    def test_a_restore_keeps_the_page_the_window_was_on_and_only_the_first_open_picks_one(self):
        self.addCleanup(self.window.hide)
        self.window._select_page("design")
        self.window.show_window()
        self.assertEqual(self.window._page, "readiness")
        self.window._select_page("mobile")
        self.window.showMinimized()
        self.window.show_window()
        self.assertEqual(self.window._page, "mobile")

    def test_a_paired_phone_counts_as_paired(self):
        phone = [{"id": "p", "port": 0, "platform": "ios"}]
        with patch.object(self.window.book, "read", return_value=phone):
            self.assertEqual(self.window._opening_page("design"), "design")

    def test_an_unreadable_book_opens_on_readiness_not_on_the_last_page(self):
        with patch.object(self.window.book, "read", side_effect=OSError("locked by a scanner")):
            self.assertEqual(self.window._opening_page("design"), "readiness")


class LinuxGuidanceTests(unittest.TestCase):
    def test_guidance_applies_only_on_the_desktops_it_describes(self):
        for platform, desktop, expected in (("linux", "kde", True), ("linux", "gnome", True),
                                            ("linux", "other", False), ("win32", "kde", False)):
            with patch.object(kvm.sys, "platform", platform), patch.object(kvm.linux_desktop, "desktop", return_value=desktop):
                self.assertEqual(kvm.linux_guidance_applies(), expected, (platform, desktop))


if __name__ == "__main__":
    unittest.main()
