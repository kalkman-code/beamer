import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# The Mac exercises the Windows serial raster path, including on Darwin.
os.environ['QT_NO_GUI_THREADPOOL'] = '1'
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication
from effect_overlay import replay
from core.tests import high_refresh_cost_probe as probe


class HighRefreshCostTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('BEAMER_HIGH_REFRESH_COST') == '1', 'Controlled native render cost gate')
    def test_heaviest_catalogue_style_fits_240_hz(self):
        app = QApplication.instance() or QApplication(['cost-gate', '-platform', 'offscreen'])
        self.assertIsNotNone(app)
        def render(pen):
            left, top, width, height = probe.viewport(pen)
            image = QImage(width*2, height*2, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(0)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.scale(2, 2)
            painter.translate(-left, -top)
            try:
                replay(painter, [pen])
            finally:
                painter.end()
        probe.check(self, 'qt', render)
