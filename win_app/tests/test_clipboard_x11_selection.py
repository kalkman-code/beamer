"""Exercise X11 clipboard selection between two Qt processes on an isolated Xvfb display."""

import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from core.tests import waiting

try:
    from PySide6.QtGui import QGuiApplication
except ImportError:
    QGuiApplication = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@unittest.skipUnless(QGuiApplication is not None and sys.platform == "linux"
                     and os.environ.get("BEAMER_TEST_XVFB") == "1",
                     "requires a job-owned Xvfb display")
class X11SelectionTests(unittest.TestCase):
    def test_first_stamp_observes_another_process_copy_without_echoing_our_write(self):
        import clipboard_x11

        app = QGuiApplication.instance() or QGuiApplication([])
        self.assertEqual(app.platformName(), "xcb")
        before = clipboard_x11.change_stamp()
        self.assertIsNotNone(before)
        owner = subprocess.Popen([
            sys.executable, "-c",
            "from PySide6.QtCore import QTimer\n"
            "from PySide6.QtGui import QGuiApplication\n"
            "app = QGuiApplication([])\n"
            "app.clipboard().setText('LINUXBUGS synthetic local copy')\n"
            "QTimer.singleShot(10000, app.quit)\n"
            "print('ready', flush=True)\n"
            "app.exec()\n",
        ], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(owner.stdout.readline().strip(), "ready")
            deadline = time.monotonic() + waiting.HANG_SECONDS
            while clipboard_x11.change_stamp() == before and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.001)
            self.assertGreater(clipboard_x11.change_stamp(), before)
            self.assertEqual(clipboard_x11.get_contents(), ("LINUXBUGS synthetic local copy", None))
            self.assertTrue(clipboard_x11.set_contents("LINUXBUGS synthetic remote copy", None))
            written = clipboard_x11.write_stamp()
            for _ in range(10):
                app.processEvents()
                time.sleep(0.001)
            self.assertEqual(clipboard_x11.change_stamp(), written)
            self.assertEqual(clipboard_x11.changed_contents(), (None, None))
        finally:
            if owner.poll() is None:
                owner.terminate()
            owner.wait(waiting.HANG_SECONDS)
            owner.stdout.close()
            app.clipboard().clear()


if __name__ == "__main__":
    unittest.main()
