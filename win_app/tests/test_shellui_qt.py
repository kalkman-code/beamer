"""Phone permission and feedback geometry through real Qt callbacks, without native services."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QWidget

import app_config
import machines_win
import theme
from test_desktop_context_ui import OFF, phone
from phone_features_fixture import phone_features


class ShellUiPhoneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.enterContext(phone_features())
        self.previous_dark = theme.is_dark()
        self.addCleanup(self.restore_theme)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "settings.json"
        settings = app_config.load_settings(self.path)
        settings["peers"] = [phone()]
        app_config.write_settings(self.path, settings)
        self.changes = []
        self.state = SimpleNamespace(tone="signal", word="Connected", detail="")
        self.row = machines_win.PeerRow("synthetic-token", mock.Mock(), mock.Mock(), mock.Mock(),
                                       mock.Mock(), mock.Mock(), self.change_permission)
        self.row.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.row.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.addCleanup(self.dispose)

    def restore_theme(self):
        theme.set_dark(self.previous_dark)
        theme.apply_stylesheet(self.app)

    def dispose(self):
        self.row.close()
        self.row.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def settle(self):
        for _ in range(5):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def refresh(self):
        self.row.refresh(app_config.load_settings(self.path)["peers"][0],
                         "Synthetic phone", self.state, "Android")
        self.settle()

    def change_permission(self, token, field, enabled):
        self.changes.append((field, enabled))
        app_config.set_peer_desktop_context(self.path, phone()["id"], **{field: enabled})
        self.refresh()

    def fit(self, width):
        self.row.resize(width, 900)
        self.row.show()
        self.settle()
        self.assertEqual(self.row.width(), width)
        self.assertTrue(self.row.context_group.isVisibleTo(self.row))
        for widget in self.row.findChildren(QWidget):
            if not widget.isVisibleTo(self.row):
                continue
            with self.subTest(widget=type(widget).__name__, text=widget.text() if hasattr(widget, "text") else ""):
                self.assertGreaterEqual(widget.mapTo(self.row, widget.rect().topLeft()).x(), 0)
                self.assertLessEqual(widget.mapTo(self.row, widget.rect().bottomRight()).x(), width - 1)
                if isinstance(widget, QLabel) and widget.wordWrap() and widget.text():
                    required = widget.fontMetrics().boundingRect(0, 0, max(1, widget.contentsRect().width()),
                        10000, int(Qt.TextFlag.TextWordWrap), widget.text()).height()
                    self.assertGreaterEqual(widget.height(), required)

    def test_all_five_permissions_toggle_and_persist_at_both_widths_and_appearances(self):
        for dark in (False, True):
            theme.set_dark(dark)
            theme.apply_stylesheet(self.app)
            for width in (640, 1100):
                with self.subTest(dark=dark, width=width):
                    self.refresh()
                    self.fit(width)
                    for field in ("enabled", "window_titles", "media", "presentation", "notes"):
                        switch = self.row.context_switches[field]
                        self.assertTrue(switch.isEnabled(), field)
                        self.assertFalse(switch.isChecked(), field)
                        switch.click()
                    self.assertEqual(app_config.load_settings(self.path)["peers"][0]["desktop_context"],
                                     dict.fromkeys(OFF, True))
                    self.fit(width)
                    for field in ("notes", "presentation", "media", "window_titles", "enabled"):
                        self.row.context_switches[field].click()
                    self.assertEqual(app_config.load_settings(self.path)["peers"][0]["desktop_context"], OFF)
                    self.assertFalse(self.row.context_switches["notes"].isEnabled())
                    self.fit(width)
        self.assertEqual(len(self.changes), 40)

    def test_synthetic_access_failure_feedback_wraps_inside_phone_row(self):
        feedback = ("Desktop context access is unavailable. Allow desktop access in system settings "
                    "and try again. No private window titles or presentation notes were sent. " * 2).strip()
        self.state = SimpleNamespace(tone="fault", word="Unavailable", detail=feedback)
        for dark in (False, True):
            theme.set_dark(dark)
            theme.apply_stylesheet(self.app)
            for width in (640, 1100):
                with self.subTest(dark=dark, width=width):
                    self.refresh()
                    self.fit(width)
                    self.assertTrue(self.row.detail.isVisibleTo(self.row))
                    self.assertEqual(self.row.detail.text(), feedback)
                    self.assertTrue(self.row.detail.wordWrap())
        self.assertEqual(self.changes, [])


if __name__ == "__main__":
    unittest.main()
