"""A disclosure's 200 ms response includes preparing its natural height."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

sys.path.append(str(Path(__file__).resolve().parents[2]))

from core.tests import waiting
import grouped_settings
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

        now = [1000.0]
        clock = SimpleNamespace(monotonic=lambda: now[0])

        def slow_height(widget):
            now[0] += .110
            return original(widget)

        try:
            with patch.object(motion, 'reduced', return_value=False), patch.object(
                    motion, '_natural_height', side_effect=slow_height), patch.object(
                    motion, 'time', clock), patch.object(grouped_settings, 'time', clock):
                QTest.mouseClick(row.button, Qt.MouseButton.LeftButton, delay=0)
                slide = motion._runs(row.well)['shown']
                self.assertEqual([timer.interval() for timer in slide.findChildren(QTimer)],
                                 [motion.DURATION - 110], 'preparation did not come out of the animation')
                self.assertGreaterEqual(slide.currentTime(), 110)
                waiting.until(lambda: QTest.qWait(1) or not motion.running(row.well, 'shown'))
                self.assertTrue(row.is_open)
                self.assertTrue(row.well.isVisibleTo(window))
                self.assertEqual(row.well.maximumHeight(), motion.QWIDGETSIZE_MAX)
                self.assertTrue(row.well.layout().isEnabled())
        finally:
            window.close()
            window.deleteLater()
