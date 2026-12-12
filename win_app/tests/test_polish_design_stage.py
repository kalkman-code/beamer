"""The pinned Design preview ends where the sections under it end. Run offscreen."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[2]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication

import theme
from phone_features_fixture import phone_features
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


class DesignStageEdgeTests(unittest.TestCase):
    def test_pinned_stage_right_edge_matches_the_sections(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        app.setFont(theme.font(theme.TYPE["body"]))
        with phone_features(), tempfile.TemporaryDirectory(prefix="beamer-stage-") as folder:
            window = SyntheticWindow(write_synthetic_settings(Path(folder)), input_controller_available=False)
            window.full_screen_timer.stop()
            window.refresh_timer.stop()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            try:
                for width, height in ((1000, 800), (1300, 900), (1000, 800)):
                    window.resize(width, height)
                    window.show()
                    window.sidebar._buttons["design"].click()
                    for _ in range(10):
                        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                        app.processEvents()
                    ledger = window._page_ledgers["design"]
                    stage = ledger.preview
                    self.assertIs(stage.rows[0].content_only, window.design_preview_stage)
                    self.assertTrue(stage.isAncestorOf(window.design_preview_stage))
                    self.assertIn(stage.parentWidget(), (ledger.parentWidget(), window.stack.currentWidget()))
                    inner_left = window.design_preview_stage.mapTo(stage, QPoint()).x()
                    self.assertGreaterEqual(inner_left, 0)
                    self.assertLessEqual(inner_left + window.design_preview_stage.width(), stage.width())
                    stage_right = stage.mapTo(window, QPoint(stage.width(), 0)).x()
                    ledger_right = ledger.mapTo(window, QPoint(ledger.width(), 0)).x()
                    with self.subTest(width=width):
                        self.assertLessEqual(abs(stage_right - ledger_right), 2, (stage_right, ledger_right))
            finally:
                window.close()
                window.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
