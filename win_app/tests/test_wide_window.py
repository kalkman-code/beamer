"""Every shared Windows/Linux settings page keeps a bounded column and actions."""
from pathlib import Path
import os
import sys
import unittest

# The contract tests can create the application before the matrix imports its offscreen fixture.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import tools.wide_window_matrix as matrix


class WideWindowTests(matrix.WideWindowMatrix):
    platform = "qt"


class WideWindowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def button(self, text, width, *, fixed=False):
        from PySide6.QtWidgets import QPushButton
        button = QPushButton(text)
        button.ensurePolished()
        button.resize(width, 80)
        if fixed:
            button.setFixedWidth(width)
        self.addCleanup(button.deleteLater)
        return matrix.qt_button_measurement(button)

    def test_explicit_fixed_button_width_is_the_declared_contract(self):
        button = self.button('Go', 156, fixed=True)
        self.assertEqual((button['minimum'], button['maximum'], button['width']), (156, 156, 156))
        self.assertFalse(matrix.button_geometry_failures(button))

    def test_unconstrained_stretched_button_still_fails(self):
        self.assertTrue(matrix.button_geometry_failures(self.button('Go', 156)))

    def test_fixed_button_with_clipped_text_still_fails(self):
        button = self.button('A destination label that cannot fit', 40, fixed=True)
        self.assertGreater(button['text_width'], button['contents_width'])
        self.assertTrue(matrix.button_geometry_failures(button))

    def test_stage_uses_its_native_parent_column_and_detects_displacement(self):
        from PySide6.QtWidgets import QWidget
        root = QWidget()
        self.addCleanup(root.deleteLater)
        root.resize(1200, 600)
        parent = QWidget(root)
        parent.setGeometry(30, 0, 550, 400)
        stage = QWidget(parent)
        stage.setGeometry(0, 0, 550, 200)
        measurement = matrix.qt_stage_measurement(stage, root, 'map')
        self.assertEqual(measurement['parent_width'], 550)
        self.assertEqual(measurement['parent_centre_error'], 0)
        self.assertEqual(measurement['centre_error'], 0)
        stage.move(30, 0)
        self.assertGreater(abs(matrix.qt_stage_measurement(stage, root, 'map')['centre_error']), 9)
