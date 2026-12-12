"""Pairing stays above paired rows through real offscreen clicks and refresh."""
import tempfile
from pathlib import Path
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
import theme


class PairingPlacementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def test_pair_click_opens_above_rows_and_survives_delayed_refresh(self):
        with tempfile.TemporaryDirectory() as folder:
            window = SyntheticWindow(write_synthetic_settings(Path(folder)))
            try:
                window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
                window.show()
                for width in (640, 900, 1440):
                    with self.subTest(width=width):
                        window.resize(width, 720)
                        window._select_page('computers')
                        self.app.processEvents()
                        QTest.mouseClick(window.machines.pair_button, Qt.MouseButton.LeftButton)
                        try:
                            QTest.qWait(1200)
                            window._refresh_window()
                            self.app.processEvents()
                            self.assertTrue(window._pairing_open)
                            self.assertTrue(window.sheet.isVisibleTo(window))
                            origin = window.sheet.mapTo(window, QPoint())
                            bottom = origin.y() + window.sheet.height()
                            for row in window.machines.rows.values():
                                self.assertLessEqual(bottom, row.mapTo(window, QPoint()).y(),
                                    dict(width=width, sheet_bottom=bottom,
                                         row_top=row.mapTo(window, QPoint()).y()))
                        finally:
                            if window._pairing_open:
                                QTest.mouseClick(window.machines.pair_button, Qt.MouseButton.LeftButton)
                            self.app.processEvents()
                        self.assertFalse(window._pairing_open)
            finally:
                window.refresh_timer.stop()
                window.full_screen_timer.stop()
                window.update_checker.stop()
                if window.pairing:
                    window.pairing.stop()
                window.server.stop()
                window.sender.stop()
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
