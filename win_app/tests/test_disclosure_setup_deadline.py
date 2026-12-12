"""A disclosure's 200 ms response includes preparing its natural height."""
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from grouped_settings import DisclosureRow
import motion


class DisclosureDeadlineTests(unittest.TestCase):
    def test_preparation_does_not_add_another_full_animation_interval(self):
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        layout = QVBoxLayout(window)
        row = DisclosureRow('Synthetic details', QLabel('Synthetic content'))
        layout.addWidget(row)
        window.resize(640, 400)
        window.show()
        app.processEvents()
        original = motion._natural_height

        def slow_height(widget):
            time.sleep(.110)
            return original(widget)

        try:
            with patch.object(motion, 'reduced', return_value=False), patch.object(
                    motion, '_natural_height', side_effect=slow_height):
                started = time.monotonic()
                QTest.mouseClick(row.button, Qt.MouseButton.LeftButton, delay=0)
                while motion.running(row.well, 'shown') and time.monotonic() - started < 1:
                    QTest.qWait(1)
                elapsed = (time.monotonic() - started) * 1000
                self.assertTrue(row.is_open)
                self.assertTrue(row.well.isVisibleTo(window))
                self.assertEqual(row.well.maximumHeight(), motion.QWIDGETSIZE_MAX)
                self.assertTrue(row.well.layout().isEnabled())
                self.assertLessEqual(elapsed, 250, f'Preparation plus animation took {elapsed:.1f} ms')
        finally:
            window.close()
            window.deleteLater()
