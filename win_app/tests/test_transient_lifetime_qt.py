"""Dismissed transient windows must release their persistent parent's children."""
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]
from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMenu, QVBoxLayout, QWidget
from shiboken6 import isValid

import widgets
from effect_library import EffectLibrary
import test_pages_win as pages_fixture


def drain():
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def dismiss(call):
    app = QApplication.instance()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: (app.activePopupWidget() or app.activeModalWidget()).close()
                          if (app.activePopupWidget() or app.activeModalWidget()) else None)
    timer.start(0)
    try:
        call()
    finally:
        timer.stop()


class TransientLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_dialog_values_survive_accept_until_caller_finishes(self):
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        dialog = QDialog(parent)
        label = QLabel("saved choice", dialog)
        QVBoxLayout(dialog).addWidget(label)
        with widgets.transient(dialog):
            QTimer.singleShot(0, dialog.accept)
            self.assertEqual(dialog.exec(), QDialog.DialogCode.Accepted)
            drain()
            self.assertEqual(label.text(), "saved choice")
        drain()
        self.assertFalse(isValid(dialog))
        self.assertEqual(parent.findChildren(QDialog), [])

    def test_transient_is_released_after_an_exception(self):
        dialog = QDialog()
        with self.assertRaisesRegex(ValueError, "synthetic"):
            with widgets.transient(dialog):
                raise ValueError("synthetic")
        drain()
        self.assertFalse(isValid(dialog))

    def test_shuffle_menus_do_not_accumulate(self):
        choice = EffectLibrary([("Family", [("glow", "Glow", "Light")])], "glow",
                               on_change=lambda: None, on_audition=lambda _value: None,
                               on_shuffle=lambda _value: None)
        self.addCleanup(choice.view.deleteLater)
        parent = choice.featured_buttons["__shuffle__"]
        before = len(parent.findChildren(QMenu))
        for _ in range(3):
            dismiss(choice._show_shuffle_menu)
            drain()
        self.assertEqual(len(parent.findChildren(QMenu)), before)


class LibraryCallerLifetimeTests(unittest.TestCase):
    def test_saved_design_dialogs_do_not_accumulate(self):
        fixture = pages_fixture.CrossingPageTest()
        try:
            fixture.setUp()
            parent = fixture.page
            before = len(parent.findChildren(QDialog))
            for _ in range(3):
                dismiss(parent._open_design_library)
                drain()
            self.assertEqual(len(parent.findChildren(QDialog)), before)
        finally:
            fixture.doCleanups()
            drain()


if __name__ == "__main__":
    unittest.main()
