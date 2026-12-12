"""Shared native replay gates, imported only by platform GUI test modules."""
import unittest

from core import cursor_dissolve, effects
from core.tests.test_fx_dissolve import state


class DissolveRasterTests(unittest.TestCase):
    def raster(self, pens):
        if self.backend == "mac":
            import Quartz as cg
            import effects_overlay
            data = bytearray(80 * 80 * 4)
            context = cg.CGBitmapContextCreate(data, 80, 80, 8, 320,
                cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB),
                cg.kCGImageAlphaPremultipliedLast | cg.kCGBitmapByteOrder32Big)
            cg.CGContextTranslateCTM(context, 0, 80)
            cg.CGContextScaleCTM(context, 1, -1)
            effects_overlay.replay(cg, context, pens)
            return bytes(data)
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtWidgets import QApplication
        import effect_overlay
        app = QApplication.instance() or QApplication([])
        image = QImage(80, 80, QImage.Format.Format_RGBA8888_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        try:
            effect_overlay.replay(painter, pens)
        finally:
            painter.end()
        return bytes(image.bits())

    def test_captured_pixels_replace_pointer_at_hotspot_then_disperse_and_expire(self):
        fx = effects.effect("dissolve")
        # Two distinct pigments and a transparent hole expose a fallback fake pointer,
        # a lost hotspot, or an incorrectly sized device-pixel copy.
        snapshot = cursor_dissolve.Snapshot(4, 2,
            bytes((255, 0, 0, 255, 255, 0, 0, 255, 0, 0, 0, 0, 0, 0, 0, 0,
                   0, 255, 0, 255, 0, 255, 0, 255, 0, 0, 0, 0, 0, 0, 0, 0)),
            hotspot=(2, 0), scale=1)
        def frame(kind, since):
            s = state(at=(40, 40), since=since)
            s.cursor_snapshot = snapshot
            pen = effects.draw(fx, kind, s)
            return self.raster([pen] if pen else [])
        raw = frame("depart", 0)
        def pixel(x, y):
            return raw[(y * 80 + x) * 4:(y * 80 + x + 1) * 4]
        # Core Graphics' bitmap storage is bottom-up after the production flip.
        rows = [y for y in range(80) if pixel(38, y)[3]]
        self.assertEqual(len(rows), 2)
        colours = {tuple(pixel(38, y)) for y in rows}
        self.assertEqual(colours, {(255, 0, 0, 255), (0, 255, 0, 255)})
        self.assertEqual(sum(a > 0 for a in raw[3::4]), 4)
        self.assertTrue(all(pixel(40, y)[3] == 0 for y in range(80)))
        moving = frame("depart", 0.07)
        self.assertTrue(any(moving[3::4]))
        self.assertNotEqual(raw, moving)
        self.assertFalse(any(frame("depart", fx.depart_seconds)[3::4]))
        self.assertTrue(any(frame("arrive", fx.arrive_seconds * 0.8)[3::4]))
        self.assertFalse(any(frame("arrive", fx.arrive_seconds)[3::4]))

    def test_dissolve_leaves_native_pointer_visible_during_resistance(self):
        s = state(at=(40, 40), pressure=0.8)
        s.cursor_snapshot = cursor_dissolve.Snapshot(1, 1, bytes((255, 0, 0, 255)))
        self.assertIsNone(effects.draw(effects.effect("dissolve"), "depart", s))

    def test_other_style_paints_more_resistance_before_crossing(self):
        frames = []
        for pressure in (0.2, 0.8):
            s = state(at=(40, 40), pressure=pressure)
            s.screen.w, s.screen.h = 80, 80
            s.region.x, s.region.h = 79, 80
            s.point.x = 79
            pen = effects.draw(effects.effect("aperture"), "depart", s)
            self.assertIsNotNone(pen)
            raw = self.raster([pen])
            self.assertTrue(any(raw[3::4]))
            frames.append(raw)
        self.assertNotEqual(*frames)
