"""The Keyboard page's "Input to send" control shows every label whole at each tested window width.

alpha.2 clipped the first segment to "Keyboard and" at every window width. This builds the real
window offscreen, opens the capability and measures each segment against the text it must hold:
tall enough for the wrapped text, and wide enough for its longest word.
"""
import os
import sys
import threading
import unittest
from unittest import mock

try:
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QFontMetrics
    from PySide6.QtWidgets import QApplication
except ImportError:  # PySide6 is only in the Windows venv
    QApplication = None

WIDTHS = (1000, 1400)


@unittest.skipIf(QApplication is None, "PySide6 is unavailable")
class InputModeSegmentsWinTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        import app_config
        import kvm_bridge_win
        import theme
        from core import protocol
        from core.tests import responder_harness as harness

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "settings.json"
        settings = app_config.migrate(None, machine_id=protocol.id_text(harness.HERE))
        settings["port"] = harness.free_port()
        app_config.write_settings(path, settings)
        if sys.platform == "win32":
            self.enterContext(mock.patch("file_drag_win.NativeFileDrag", return_value=mock.Mock(
                handing_off=False, native_running=threading.Event())))
        self.page = kvm_bridge_win.WindowsApplication(path)
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.server.stop)
        self.addCleanup(self.page.quit)
        self.page.show()

    def test_every_segment_label_is_whole_at_1000_and_1400(self):
        self.page._select_page("features")
        self.page.features_page.select("input-mode")
        for width in WIDTHS:
            self.page.resize(width, 900)
            self.app.processEvents()
            for value, button in self.page.input_mode_choice._buttons.items():
                with self.subTest(width=width, value=value):
                    chrome = button._chrome()
                    room = button.width() - chrome
                    metrics = QFontMetrics(button.font())
                    self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()),
                                            "%r is clipped at %d pt" % (button.text(), width))
                    longest = max(metrics.horizontalAdvance(word) for word in button.text().split())
                    self.assertGreaterEqual(room + 1, longest, "%r breaks mid-word at %d pt" % (button.text(), width))


if __name__ == "__main__":
    unittest.main()
