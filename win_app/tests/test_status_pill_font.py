"""A status pill must hold its word after the interface font changes (Waiting was cut at High readability)."""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QHBoxLayout, QSizePolicy, QWidget
import theme
import widgets
from grouped_settings import StatusPill


class StatusPillFontTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        theme.init_fonts("default")
        self.app.setFont(theme.font(theme.TYPE["body"]))

    def test_aligned_pill_still_fits_its_word_after_a_wider_font(self):
        theme.init_fonts("default")
        self.app.setFont(theme.font(theme.TYPE["body"]))
        host = QWidget()
        layout = QHBoxLayout(host)
        label = widgets.label("Waiting", "body")
        pill = StatusPill(label)
        pill.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        layout.addWidget(pill)
        layout.addStretch(1)
        host.resize(400, 80)
        host.show()
        pill.set_floor(pill.sizeHint().width())
        theme.apply_ui_font("readable", app=self.app, windows=[host])
        host.ensurePolished()
        self.app.processEvents()
        host.resize(401, 80)
        self.app.processEvents()
        layout.activate()
        pill.layout().activate()
        need = label.fontMetrics().horizontalAdvance("Waiting")
        self.assertGreaterEqual(label.width(), need)
        self.assertGreaterEqual(pill.width(), need + 16)

    def test_floor_never_narrows_the_pill_below_its_word(self):
        label = widgets.label("Waiting", "body")
        pill = StatusPill(label)
        natural = pill.sizeHint().width()
        pill.set_floor(5)
        self.assertEqual(pill.sizeHint().width(), natural)
        pill.set_floor(natural + 20)
        self.assertEqual(pill.sizeHint().width(), natural + 20)


if __name__ == "__main__":
    unittest.main()
