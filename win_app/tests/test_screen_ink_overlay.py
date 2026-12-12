import unittest
from unittest import mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QApplication

import screen_ink_overlay as overlay_module
from screen_ink_overlay import InkWindow, ScreenInkOverlay


class _Signal:
    def connect(self, callback):
        self.callback = callback

    def emit(self):
        self.callback()


class _Timer:
    def __init__(self, _parent=None):
        self.timeout = _Signal()
        self.active = False

    def setInterval(self, _interval):
        pass

    def start(self):
        self.active = True

    def stop(self):
        self.active = False


class ScreenInkOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_overlay_paints_scaled_ink_and_rejects_input_and_focus(self):
        screen = QGuiApplication.primaryScreen()
        window = InkWindow(screen, (((2500, 6000),),), (800, 600))
        window.setGeometry(0, 0, 800, 600)
        image = QImage(800, 600, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            window.render(painter, QPoint(0, 0))
        finally:
            painter.end()
        pixel = image.pixelColor(200, 360)
        self.assertGreater(pixel.alpha(), 0)
        self.assertEqual((pixel.red(), pixel.green(), pixel.blue()), (255, 214, 10))
        self.assertTrue(window.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        self.assertEqual(window.focusPolicy(), Qt.FocusPolicy.NoFocus)
        window.close()

    def test_timer_fades_then_closes_and_new_drawing_replaces_old(self):
        now = [0.0]
        drawing = dict(display="", width=800, height=600, strokes=(((5000, 5000),),))
        with mock.patch.object(overlay_module, "QTimer", _Timer):
            overlay = ScreenInkOverlay(clock=lambda: now[0], reduce_motion=lambda: False)
            overlay.show(drawing)
            first = overlay.window
            self.assertIsNotNone(first)
            self.assertTrue(first.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose))
            overlay.show(drawing)
            self.assertIsNot(first, overlay.window)
            self.assertFalse(first.isVisible())
            now[0] = 7.75
            overlay._timer.timeout.emit()
            self.assertAlmostEqual(overlay.window.windowOpacity(), 0.5, delta=0.08)
            now[0] = 8.0
            overlay._timer.timeout.emit()
            self.assertIsNone(overlay.window)
            self.assertFalse(overlay._timer.active)


    def test_ink_carries_a_dark_edge_for_light_desktops(self):
        screen = QGuiApplication.primaryScreen()
        window = InkWindow(screen, (((5000, 5000),),), (800, 600))
        window.setGeometry(0, 0, 800, 600)
        image = QImage(800, 600, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        try:
            window.render(painter, QPoint(0, 0))
        finally:
            painter.end()
        radius = overlay_module.stroke_width(800, 600) / 2
        edge = image.pixelColor(400 + int(radius + overlay_module.HALO_DIP / 2), 300)
        self.assertLess(edge.red(), 200)
        self.assertEqual(image.pixelColor(400, 300).name(), "#ffd60a")
        self.assertEqual(image.pixelColor(400 + int(radius) + 6, 300).name(), "#ffffff")
        window.close()

    def test_reduced_motion_keeps_the_ink_solid_until_it_goes(self):
        now = [0.0]
        drawing = dict(display="", width=800, height=600, strokes=(((5000, 5000),),))
        with mock.patch.object(overlay_module, "QTimer", _Timer):
            overlay = ScreenInkOverlay(clock=lambda: now[0], reduce_motion=lambda: True)
            overlay.show(drawing)
            now[0] = 7.9
            overlay._timer.timeout.emit()
            self.assertEqual(overlay.window.windowOpacity(), 1.0)
            now[0] = 8.0
            overlay._timer.timeout.emit()
            self.assertIsNone(overlay.window)

if __name__ == "__main__":
    unittest.main()
