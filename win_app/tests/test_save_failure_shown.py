
import errno
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import test_crossing_page_parity as fixture
import app_config
import kvm_bridge_win as kvm
from PySide6.QtWidgets import QApplication

UNSAVED = "The setting could not be saved. Try again."


class SaveFailureShown(unittest.TestCase):
    def setUp(self):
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
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-unsaved-"))
        self.path = Path(folder) / "settings.json"
        app_config.load_settings(self.path)
        self.window = kvm.WindowsApplication(self.path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.addCleanup(self.window.close)
        self.window.show()
        self.window._select_page("crossing")
        fixture.settle(self.window)

    def saved(self):
        return json.loads(self.path.read_text(encoding="utf-8")).get("mouse_back_home", False)

    def test_a_full_disk_is_said_and_a_later_save_clears_it(self):
        before = self.saved()
        full = OSError(errno.ENOSPC, "No space left on device")
        with patch.object(app_config.tempfile, "NamedTemporaryFile", side_effect=full), \
                self.assertLogs(kvm.LOGGER, level="ERROR"):
            self.window.mouse_back_home_switch.click()
        self.assertEqual(self.saved(), before)
        self.assertEqual(self.window.footer_note.text(), UNSAVED)
        self.assertFalse(self.window.footer_note.parentWidget().isHidden())

        self.window.mouse_back_home_switch.click()
        self.window.mouse_back_home_switch.click()
        self.assertEqual(self.saved(), not before)
        self.assertNotEqual(self.window.footer_note.text(), UNSAVED)


if __name__ == "__main__":
    unittest.main()
