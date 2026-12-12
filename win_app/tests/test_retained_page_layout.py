"""Retained pages reuse geometry and still consume hidden content changes."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QVBoxLayout, QWidget
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
import kvm_bridge_win as kvm
import pages_win
import theme
import widgets


class RetainedPageLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.qt_errors = []
        previous = sys.excepthook
        sys.excepthook = lambda *error: self.qt_errors.append(error)
        self.addCleanup(setattr, sys, "excepthook", previous)

    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.settle()
        self.assertEqual(self.qt_errors, [], "an asynchronous Qt callback failed")

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_inactive_jump_cancellation_does_no_style_or_geometry_work(self):
        from crossing_ledger import _Jump
        jump = _Jump(lambda _value: None, lambda _armed: None)
        self.addCleanup(jump.deleteLater)
        jump.set_value("")
        with patch.object(jump, "setStyleSheet", wraps=jump.setStyleSheet) as styles, \
                patch.object(jump, "updateGeometry", wraps=jump.updateGeometry) as geometry:
            jump.cancel()
            self.assertEqual(styles.call_count, 0)
            self.assertEqual(geometry.call_count, 0)
        jump._toggle()
        self.assertTrue(jump.armed)
        jump.cancel()
        self.assertFalse(jump.armed)
        self.assertTrue(jump.hint.isHidden())

    def test_unchanged_page_revisits_keep_their_layout_budgets(self):
        with tempfile.TemporaryDirectory() as folder:
            window = SyntheticWindow(write_synthetic_settings(Path(folder)), start_after_first_paint=False)
            window.full_screen_timer.stop()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.resize(900, 700)
            window.show()
            try:
                self.settle()
                constructed_rows = set(window.findChildren(widgets.FormRow))
                for key in pages_win.KEYS:
                    window._select_page(key)
                    self.settle()
                    self.assertEqual(set(window.findChildren(widgets.FormRow)), constructed_rows,
                                     f"first activation constructed more controls on {key}")
                with patch.object(widgets, "fit_height_for_width", wraps=widgets.fit_height_for_width) as fits, \
                        patch.object(window, "_show_same", wraps=window._show_same) as shared:
                    for key in pages_win.KEYS:
                        before = fits.call_count
                        window._select_page(key)
                        self.settle()
                        self.assertEqual(window._page, key)
                        calls = fits.call_args_list[before:]
                        # 494dff875 retains only Overview's plain layout. Audio may
                        # refit its own plain column once when it is shown again.
                        if key == "audio":
                            self.assertLessEqual(len(calls), 1)
                            if calls:
                                column = window.stack.currentWidget().column_fit.column
                                self.assertIs(calls[0].args[0], column)
                        else:
                            self.assertEqual(len(calls), 0, f"{key} remeasured its retained column")
                    self.assertEqual(shared.call_count, 0, "page selection must use watched shared state")
                window.same_undo.offer("design", {})
                with patch.object(window, "_show_same", wraps=window._show_same) as shared:
                    window._select_page("features")
                    self.settle()
                    self.assertIsNone(window.same_undo.group)
                    self.assertEqual(shared.call_count, 1, "clearing live undo must refresh its marker")
            finally:
                window.server.stop()
                window.close()
                window.deleteLater()
                self.settle()

    def test_hidden_plain_page_text_grows_and_shrinks_before_reveal(self):
        scroll = QScrollArea()
        scroll.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        column = QWidget()
        body = QVBoxLayout(column)
        text = QLabel("Short")
        text.setWordWrap(True)
        body.addWidget(text)
        scroll.setWidget(column)
        scroll.column_fit = kvm.ColumnFit(scroll, column, retain_plain_fit=True)
        scroll.resize(400, 260)
        scroll.show()
        self.settle()
        short = column.minimumHeight()
        try:
            scroll.hide()
            text.setText("Long wrapped content " * 150)
            self.settle()
            self.assertFalse(scroll.column_fit.timer.isActive())
            scroll.show()
            self.settle()
            self.assertGreater(column.minimumHeight(), short + 200)
            scroll.hide()
            text.setText("Short")
            self.settle()
            self.assertFalse(scroll.column_fit.timer.isActive())
            scroll.show()
            self.settle()
            self.assertLessEqual(column.minimumHeight(), short + 2)

            scroll.hide()
            text.setMinimumHeight(short + 240)
            self.settle()
            self.assertFalse(scroll.column_fit.timer.isActive())
            scroll.show()
            self.settle()
            self.assertGreaterEqual(column.minimumHeight(), short + 240)
            scroll.hide()
            text.setMinimumHeight(0)
            self.settle()
            scroll.show()
            self.settle()
            self.assertLessEqual(column.minimumHeight(), short + 2)
        finally:
            scroll.close()
            scroll.deleteLater()
            self.settle()

    def test_hidden_crossing_deck_text_grows_shrinks_and_removes_without_hidden_timer(self):
        with tempfile.TemporaryDirectory() as folder:
            window = SyntheticWindow(write_synthetic_settings(Path(folder)), start_after_first_paint=False)
            window.full_screen_timer.stop()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.resize(900, 700)
            window.show()
            crossing = window.crossing_page
            try:
                for extra in (False, True):
                    window._select_page("crossing")
                    crossing.show_extras(extra)
                    deck = crossing.extras if extra else crossing.main
                    text = widgets.label("Brief explanation", "note", wrap=True)
                    deck.layout().addWidget(text)
                    self.settle()
                    short = crossing.natural_height()
                    window._select_page("advanced")
                    text.setText("Changed hidden Crossing content that must wrap. " * 150)
                    self.settle()
                    self.assertFalse(crossing.scroll.column_fit.timer.isActive())
                    window._select_page("crossing")
                    self.settle()
                    self.assertGreater(crossing.natural_height(), short + 200)
                    window._select_page("advanced")
                    text.setText("Brief explanation")
                    self.settle()
                    self.assertFalse(crossing.scroll.column_fit.timer.isActive())
                    window._select_page("crossing")
                    self.settle()
                    self.assertAlmostEqual(crossing.natural_height(), short, delta=2)
                    deck.layout().removeWidget(text)
                    text.setParent(None)
                    text.deleteLater()
                    self.settle()
                    self.assertLess(crossing.natural_height(), short)
            finally:
                window.server.stop()
                window.close()
                window.deleteLater()
                self.settle()


if __name__ == "__main__":
    unittest.main()
