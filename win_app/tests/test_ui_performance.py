"""Regression checks for layout, idle and wheel hot paths."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox, QSlider, QTreeWidget, QTreeWidgetItem, QWidget

import theme
import widgets


class UIPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        widgets.keyboard_navigation()

    def test_segment_metrics_are_reused_until_labels_change(self):
        choice = widgets.Choice((("a", "One"), ("b", "Two")), 2, "a")
        self.addCleanup(choice.view.deleteLater)
        original = choice.view.cell_width()
        with patch.object(widgets, "QFontMetrics", side_effect=AssertionError("remeasured")):
            choice.view.heightForWidth(300)
            choice.view.cell_width()
            choice.set_width(300)
        choice._buttons["b"].setText("A considerably longer translated label")
        self.assertGreater(choice.view.cell_width(), original)

    def test_sidebar_only_repolishes_on_a_width_tier_change(self):
        sidebar = widgets.Sidebar([("overview", "Overview", "")], lambda _key: None, foot="Beamer")
        self.addCleanup(sidebar.deleteLater)
        for start, end, expected in ((900, 850, 176), (799, 680, 144), (679, 500, 56)):
            sidebar.set_window_width(start)
            with patch.object(theme, "repolish", side_effect=AssertionError("unchanged tier")):
                sidebar.set_window_width(end)
            self.assertEqual(sidebar.width(), expected)

    def test_hidden_recorders_disarm(self):
        for recorder in (widgets.InputRecorder("Key", lambda *_: None, lambda *_: 0),
                         widgets.JumpKeyRecorder(lambda *_: None)):
            self.addCleanup(recorder.deleteLater)
            recorder.show()
            recorder._toggle()
            self.assertTrue(recorder.armed)
            recorder.hide()
            self.assertFalse(recorder.armed)

    def test_all_native_sliders_and_combos_require_focus_for_wheel(self):
        for control in (QSlider(Qt.Orientation.Horizontal), QComboBox()):
            self.addCleanup(control.deleteLater)
            control.ensurePolished()
            self.assertIn(control.focusPolicy(), (Qt.FocusPolicy.TabFocus, Qt.FocusPolicy.StrongFocus))
            if isinstance(control, QSlider):
                control.setRange(0, 10)
                control.setValue(5)
                read = control.value
            else:
                control.addItems(["One", "Two", "Three"])
                control.setCurrentIndex(1)
                read = control.currentIndex
            previous = read()
            control.clearFocus()
            wheel = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(control, wheel)
            self.assertEqual(read(), previous)
            self.assertFalse(wheel.isAccepted())
            control.show()
            QApplication.setActiveWindow(control)
            control.setFocus()
            self.assertTrue(control.hasFocus())
            wheel.setAccepted(False)
            QApplication.sendEvent(control, wheel)
            self.assertNotEqual(read(), previous)
            control.hide()

    def test_tree_wheel_reaches_page_only_at_scroll_boundary(self):
        class Page(QWidget):
            wheels = 0

            def wheelEvent(self, event):
                self.wheels += 1
                event.accept()

        page = Page()
        self.addCleanup(page.deleteLater)
        container = QWidget(page)
        container.setGeometry(10, 10, 200, 150)
        tree = QTreeWidget(container)
        tree.setGeometry(0, 0, 180, 120)
        for index in range(60):
            QTreeWidgetItem(tree, [str(index)])
        page.show()
        self.app.processEvents()
        bar = tree.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        for position, delta, expected in ((0, 120, 1), (bar.maximum(), -120, 2),
                                          (bar.maximum() // 2, -120, 2)):
            bar.setValue(position)
            point = QPointF(5, 5)
            wheel = QWheelEvent(point, tree.viewport().mapToGlobal(point), QPoint(), QPoint(0, delta),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(tree.viewport(), wheel)
            self.assertEqual(page.wheels, expected)
        page.hide()


if __name__ == "__main__":
    unittest.main()
