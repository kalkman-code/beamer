"""Notch silhouette contracts exercised by each production bitmap replay."""
import unittest
from types import SimpleNamespace

from core import effects


class SwirlGateRasterTests(unittest.TestCase):
    def raster(self, pen, rgba=False):
        width, height, scale = 460, 180, 2
        if self.backend == "mac":
            import Quartz as cg
            from effects_overlay import replay
            data = bytearray(width * height * scale * scale * 4)
            context = cg.CGBitmapContextCreate(data, width * scale, height * scale, 8,
                width * scale * 4, cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB),
                cg.kCGImageAlphaPremultipliedLast | cg.kCGBitmapByteOrder32Big)
            cg.CGContextTranslateCTM(context, 0, height * scale)
            cg.CGContextScaleCTM(context, scale, -scale)
            replay(cg, context, [pen])
            raw = bytes(data)
        else:
            from PySide6.QtGui import QImage, QPainter
            from PySide6.QtWidgets import QApplication
            from effect_overlay import replay
            app = QApplication.instance() or QApplication([])
            image = QImage(width * scale, height * scale, QImage.Format.Format_RGBA8888_Premultiplied)
            image.fill(0)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.scale(scale, scale)
            replay(painter, [pen])
            painter.end()
            raw = bytes(image.bits())

        def alpha(x, y):
            px, py = int(x * scale), int(y * scale)
            offset = (py * width * scale + px) * 4
            return tuple(raw[offset:offset + 4]) if rgba else raw[offset + 3]
        return alpha

    def test_a_closing_notch_portal_fades_instead_of_leaving_a_line_round_the_hardware(self):
        for width in (185, 200):
            for since in (.3, .36, .43):
                with self.subTest(width=width, since=since):
                    n = {"x": 90, "y": 12, "w": width, "h": 32, "r": 10}
                    s = effects.state(400, 140, "mac", "notch", ["#4dba27"], notch=n,
                        point=effects.point(90 + width / 2, 12), edge="top", pressure=1,
                        region=SimpleNamespace(kind="notch", edge="top", corner=None),
                        since=since, reduced=False, tick=None, dark=True)
                    pen = effects.draw(effects.effect("swirl_gate"), "depart", s)
                    if pen is None:
                        continue
                    alpha = self.raster(pen)
                    for x in range(92, 88 + width, 3):
                        for y in range(45, 60):
                            self.assertLess(alpha(x, y), 128, (x, y))

    def test_the_field_curls_and_contours_all_show_past_the_hardware(self):
        from core import fx_swirl_gate
        paints = {name: tuple(round(v * 255) for v in effects.parse_colour(colour)[:3])
                  for name, colour in (("field", fx_swirl_gate.SIGNATURE), ("curl", fx_swirl_gate.MID),
                                       ("highlight", fx_swirl_gate.WHITE), ("contour", fx_swirl_gate.INK))}
        for reduced in (False, True):
            # Early in the arrival, before translucent curls blend into the field below them.
            for kind, since in (("depart", None), ("arrive", .02)):
                with self.subTest(reduced=reduced, kind=kind):
                    n = {"x": 90, "y": 12, "w": 200, "h": 32, "r": 10}
                    s = effects.state(400, 140, "mac", "notch", ["#4dba27"], notch=n,
                        point=effects.point(190, 12), edge="top", pressure=1,
                        region=SimpleNamespace(kind="notch", edge="top", corner=None),
                        since=since, reduced=reduced, tick=None, dark=True)
                    rgba = self.raster(effects.draw(effects.effect("swirl_gate"), kind, s), True)
                    seen = set()
                    for x in range(20, 380):
                        for y in range(0, 140):
                            if 90 <= x <= 290 and y <= 44:
                                continue
                            pixel = rgba(x, y)
                            if pixel[3] < 128:
                                continue
                            # Premultiplied: a fading frame's paint is its colour times alpha.
                            plain = [v * 255 / pixel[3] for v in pixel[:3]]
                            for name, colour in paints.items():
                                if max(abs(a - b) for a, b in zip(plain, colour)) <= 8:
                                    seen.add(name)
                    self.assertEqual(seen, set(paints))

    def test_the_portal_opens_from_the_rounded_hardware_with_no_gap(self):
        # (kind, since, wraps): a full push and an arrival at its peak reach round the hardware;
        # a closing portal is a lens swelling from under the bottom edge.
        for width in (185, 200):
            for radius in (6, 10, 14):
                for kind, since, wraps in (("depart", None, True), ("arrive", .18, True), ("depart", .12, False)):
                    for reduced in (False, True):
                        with self.subTest(width=width, radius=radius, kind=kind, since=since, reduced=reduced):
                            n = {"x": 90, "y": 12, "w": width, "h": 32, "r": radius}
                            s = effects.state(400, 140, "mac", "notch", ["#4dba27"], notch=n,
                                point=effects.point(90 + width / 2, 12), edge="top", pressure=.8,
                                region=SimpleNamespace(kind="notch", edge="top", corner=None),
                                since=since, reduced=reduced, tick=None, dark=True)
                            pen = effects.draw(effects.effect("swirl_gate"), kind, s)
                            self.assertTrue(pen and pen.ops)
                            alpha = self.raster(pen)
                            for x in (90 + width * 3 / 8, 90 + width / 2, 90 + width * 5 / 8):
                                self.assertGreater(alpha(x, 46), 0, (x, "gap below the notch"))
                            sides = ((88, 16), (92 + width, 16), (89, 12 + 32 - radius / 2),
                                     (91 + width, 12 + 32 - radius / 2))
                            for x, y in sides:
                                if wraps or reduced:
                                    self.assertGreater(alpha(x, y), 0, (x, y, "gap beside the notch"))
                                else:
                                    self.assertEqual(alpha(x, y), 0, (x, y, "a closing portal hugging the sides"))
