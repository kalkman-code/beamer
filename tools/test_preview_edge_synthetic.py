"""Native monitor-frame checks with synthetic unequal displays and both edge orientations."""

import os
import unittest

from tools import render_style_previews as render

BACKEND = os.environ.get("BEAMER_PREVIEW_BACKEND", "mac")
render.configure_backend(BACKEND)


class SyntheticPreviewEdgeTests(unittest.TestCase):
    def _pixels(self, screens, seam, width, height, dark):
        scene = {"screens": screens, "seam": seam, "pens": [], "pointer": None, "notch": None}
        if BACKEND == "qt":
            from PySide6.QtCore import QRectF
            from PySide6.QtGui import QColor, QImage, QPainter
            import theme
            from effect_previews import paint_scene

            theme.set_dark(dark)
            image = QImage(width, height, QImage.Format.Format_RGBA8888)
            image.fill(QColor(theme.colour("ground")))
            painter = QPainter(image)
            try:
                paint_scene(painter, QRectF(0, 0, width, height), QRectF(0, 0, width, height), scene, 11, False)
            finally:
                painter.end()
            return lambda x, y: image.pixelColor(x, y).getRgb()[:3]

        import Quartz as cg
        import theme
        from effects_overlay import draw_scene

        theme.set_dark(dark)
        data = bytearray(width * height * 4)
        context = cg.CGBitmapContextCreate(data, width, height, 8, width * 4,
                                           cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB),
                                           cg.kCGImageAlphaPremultipliedLast | cg.kCGBitmapByteOrder32Big)
        cg.CGContextTranslateCTM(context, 0, height)
        cg.CGContextScaleCTM(context, 1, -1)
        cg.CGContextSetRGBFillColor(context, *theme.rgb(theme.T["ground"]), 1)
        cg.CGContextFillRect(context, ((0, 0), (width, height)))
        draw_scene(cg, context, scene, width, height, "edge", theme.is_dark(), crop=(0, 0, width, height))

        def pixel(x, y):
            offset = (y * width + x) * 4
            return tuple(data[offset:offset + 3])

        return pixel

    @staticmethod
    def _contrast(first, second):
        def luminance(rgb):
            channels = [value / 255 for value in rgb]
            channels = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                        for value in channels]
            return sum(value * weight for value, weight in zip(channels, (0.2126, 0.7152, 0.0722)))

        high, low = sorted((luminance(first), luminance(second)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    def test_unequal_horizontal_displays_touch_in_both_orders(self):
        seam = (120, 20, 120, 100)
        mac = (0, 0, 120, 120, "mac")
        windows = (120, 20, 190, 80, "windows")
        for dark in (False, True):
            for screens in ((mac, windows), (windows, mac)):
                with self.subTest(dark=dark, order=screens):
                    pixel = self._pixels(screens, seam, 310, 140, dark)
                    self.assertGreaterEqual(max(self._contrast(pixel(x, 60), pixel(60, 60)) for x in range(6)), 1.5)
                    self.assertGreaterEqual(max(self._contrast(pixel(x, 60), pixel(220, 60))
                                                for x in range(304, 310)), 1.5)
                    seam_hits = sum(pixel(120, y) != pixel(118, y) for y in range(22, 98))
                    self.assertGreaterEqual(seam_hits, 68)

    def test_unequal_vertical_displays_touch_in_both_orders(self):
        seam = (40, 80, 190, 80)
        mac = (0, 0, 190, 80, "mac")
        windows = (40, 80, 160, 80, "windows")
        for dark in (False, True):
            for screens in ((mac, windows), (windows, mac)):
                with self.subTest(dark=dark, order=screens):
                    pixel = self._pixels(screens, seam, 220, 180, dark)
                    self.assertGreaterEqual(max(self._contrast(pixel(100, y), pixel(100, 40))
                                                for y in range(6)), 1.5)
                    self.assertGreaterEqual(max(self._contrast(pixel(100, y), pixel(100, 120))
                                                for y in range(154, 160)), 1.5)
                    seam_hits = sum(pixel(x, 80) != pixel(x, 78) for x in range(42, 188))
                    self.assertGreaterEqual(seam_hits, 131)


if __name__ == "__main__":
    unittest.main()
