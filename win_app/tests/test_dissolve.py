"""Offscreen catalogue, preview and native replay regressions for Dissolve."""

import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from core import effects
from effect_previews import paint_scene
from pages_win import style_groups


class DissolveQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_design_catalogue_and_crossing_switch_previews_use_dissolve(self):
        self.assertIn("dissolve", [value for _title, rows in style_groups() for value, _name, _detail in rows])
        fx = effects.effect("dissolve")
        for place in ("edge", "corner", "notch", "switch"):
            for reduced in (False, True):
                with self.subTest(place=place, reduced=reduced):
                    at = effects.still_time(fx, place)
                    scene = effects.preview_still_scene(fx, at, place, ("#55d8f4",), reduced=reduced)
                    self.assertTrue(scene["pens"])
                    images = []
                    for pens in (scene["pens"], []):
                        image = QImage(320, 160, QImage.Format.Format_ARGB32_Premultiplied)
                        image.fill(QColor("#101010"))
                        painter = QPainter(image)
                        try:
                            view = QRectF(*effects.still_view(fx, place, resting=True))
                            paint_scene(painter, QRectF(0, 0, 320, 160), view,
                                        dict(scene, pens=pens), 11.0, labels=False)
                        finally:
                            painter.end()
                        images.append(image)
                    self.assertNotEqual(images[0], images[1], "Particles must change the rendered preview")


if __name__ == "__main__":
    unittest.main()
