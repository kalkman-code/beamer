"""Native pixel and hover-event acceptance for joined crossing previews.

Run once per process with BEAMER_PREVIEW_BACKEND=mac or qt and a synthetic HOME.
"""

import logging
import os
from types import SimpleNamespace
import unittest
from unittest import mock

from tools import render_style_previews as render

BACKEND = os.environ.get("BEAMER_PREVIEW_BACKEND", "mac")
render.configure_backend(BACKEND)

from core import effects
import theme

STYLES = tuple(dict.fromkeys((*effects.CLASSIC, *effects.EFFECT_IDS)))
PALETTE = ("#49b59c", "#db8d4b")
WIDTH, HEIGHT = 180, 100


def replay_pixels(pens, crop, scene=None, background="magenta"):
    camera = tuple(crop)
    if len(camera) == 2:
        camera = (*camera, WIDTH, HEIGHT)
    if len(camera) != 4:
        raise ValueError("camera must be (x, y) or (x, y, width, height)")
    if BACKEND == "qt":
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QImage, QPainter
        from effect_overlay import replay
        image = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGBA8888)
        image.fill(QColor(theme.colour("ground")) if background == "ground" else
                   QColor("#ff00ff") if scene is not None else Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            if scene is None:
                painter.translate(-camera[0], -camera[1])
                replay(painter, pens)
            else:
                from PySide6.QtCore import QRectF
                from effect_previews import paint_scene
                paint_scene(painter, QRectF(0, 0, WIDTH, HEIGHT), QRectF(*camera), scene, 11, False)
        finally:
            painter.end()
        return bytes(image.constBits())
    import Quartz as cg
    from effects_overlay import replay
    data = bytearray(WIDTH * HEIGHT * 4)
    ctx = cg.CGBitmapContextCreate(data, WIDTH, HEIGHT, 8, WIDTH * 4,
                                  cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB),
                                  cg.kCGImageAlphaPremultipliedLast | cg.kCGBitmapByteOrder32Big)
    cg.CGContextTranslateCTM(ctx, 0, HEIGHT)
    cg.CGContextScaleCTM(ctx, 1, -1)
    if scene is None:
        cg.CGContextTranslateCTM(ctx, -camera[0], -camera[1])
        replay(cg, ctx, pens)
    else:
        from effects_overlay import draw_scene
        fill = theme.rgb(theme.T["ground"]) + (1.0,) if background == "ground" else (1, 0, 1, 1)
        cg.CGContextSetRGBFillColor(ctx, *fill)
        cg.CGContextFillRect(ctx, ((0, 0), (WIDTH, HEIGHT)))
        draw_scene(cg, ctx, scene, WIDTH, HEIGHT, "edge", theme.is_dark(), crop=camera)
    return bytes(data)


class PreviewEdgeNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if BACKEND == "qt":
            from PySide6.QtWidgets import QApplication
            cls.app = QApplication.instance() or QApplication([])
        else:
            import AppKit
            cls.app = AppKit.NSApplication.sharedApplication()

    def test_every_style_native_pixels_stay_inside_their_own_monitor(self):
        measured = 0
        for dark in (False, True):
            for style in STYLES:
                for place in ("edge", "corner", "notch"):
                    fx = effects.preview_effect(style)
                    for live in (False, True):
                        at = effects.still_time(fx, place) if not live else 2.3
                        scene = effects.preview_still_scene(fx, at, place, PALETTE, dark=dark,
                                                            live=live, halves=not live)
                        crop = ((310, 400) if place == "notch" else
                                (710, -50) if place == "corner" else (710, 150))
                        for pen in scene["pens"]:
                            with self.subTest(style=style, place=place, dark=dark, live=live, pc=pen.on_pc):
                                pixels = replay_pixels([pen], crop)
                                self.assertIsNotNone(pen.clip)
                                x0, y0, x1, y1 = pen.clip
                                for y in range(HEIGHT):
                                    for x in range(WIDTH):
                                        if pixels[(y * WIDTH + x) * 4 + 3] == 0:
                                            continue
                                        # A native rasteriser may cover the boundary pixel.
                                        self.assertTrue(x0 - 1 <= crop[0] + x + .5 <= x1 + 1)
                                        self.assertTrue(y0 - 1 <= crop[1] + y + .5 <= y1 + 1)
                                measured += 1
        self.assertGreater(measured, 500)
        print(f"{BACKEND}: measured {measured} clipped native pen frames across {len(STYLES)} styles")

    def test_screen_backgrounds_reach_the_seam_in_both_palettes(self):
        for dark in (False, True):
            theme.set_dark(dark)
            for place in ("edge", "corner", "notch"):
                fx = effects.preview_effect("swirl_gate")
                scene = effects.preview_still_scene(fx, 2.3, place, PALETTE, dark=dark)
                scene.update(pens=[], pointer=None, notch=None)
                crop = (310, 400) if place == "notch" else (710, 100)
                data = replay_pixels([], crop, scene)
                locations = ([(90, y) for y in range(47, 54)] if place == "notch" else
                             [(x, 50) for x in range(87, 94)])
                for x, y in locations:
                    colour = data[(y * WIDTH + x) * 4:(y * WIDTH + x) * 4 + 3]
                    self.assertNotEqual(colour, bytes((255, 0, 255)), (dark, place, x, y))

    def test_classic_notch_feedback_stays_on_the_departing_screen(self):
        if BACKEND == "qt":
            from PySide6.QtGui import QImage, QPainter
            import effect_previews
            for style in ("glow", "beam"):
                picture = effect_previews.LibraryPreview(style, PALETTE)
                image = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGBA8888)
                painter = QPainter(image)
                try:
                    with mock.patch.object(effect_previews, "paint_scene") as paint:
                        picture._paint_notch_specimen(painter, 2.3, False)
                    scene = paint.call_args.args[3]
                    pen = scene["pens"][-1]
                    self.assertEqual(pen.clip, (0, 450, 800, 900))
                    self.assertFalse(pen.on_pc)
                finally:
                    painter.end()
                    picture.deleteLater()
        else:
            import Quartz as cg
            import previews
            import notch_beam
            import notch_island
            crop = (310, 400, WIDTH, HEIGHT)
            scene = effects.preview_still_scene(effects.preview_effect("glow"), 2.3, "notch", PALETTE)
            owner = SimpleNamespace(notch_after_select=SimpleNamespace(value=1200),
                                    notch_style_select=SimpleNamespace(value="island"),
                                    glow_colour_select=SimpleNamespace(value="signal"))
            for variant in ("beam", "island", "library-beam", "library-island"):
                data = bytearray(WIDTH * HEIGHT * 4)
                ctx = cg.CGBitmapContextCreate(data, WIDTH, HEIGHT, 8, WIDTH * 4,
                                              cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB),
                                              cg.kCGImageAlphaPremultipliedLast | cg.kCGBitmapByteOrder32Big)
                cg.CGContextTranslateCTM(ctx, 0, HEIGHT)
                cg.CGContextScaleCTM(ctx, 1, -1)
                with mock.patch.object(previews.effects_overlay, "draw_scene"):
                    if variant.startswith("library"):
                        owner.notch_style_select.value = variant.removeprefix("library-")
                        previews._paint_library_notch(ctx, WIDTH, HEIGHT, crop, scene, 2.3, owner, (185, 32))
                    else:
                        base = notch_beam.NotchBeam if variant == "beam" else notch_island.NotchIsland
                        canvas = previews.notch_crossing_still(base, lambda: "signal", logging.getLogger("preview-edge"))
                        with mock.patch.object(effects, "still_view", return_value=crop):
                            canvas.paint_frame(ctx, WIDTH, HEIGHT, 2.3, False)
                outside = sum(data[(y * WIDTH + x) * 4 + 3] > 0
                              for y in range(49) for x in range(WIDTH))
                self.assertEqual(outside, 0, variant)

    def test_bezel_stops_at_the_monitor_boundary(self):
        scene = effects.preview_still_scene(effects.preview_effect("swirl_gate"), 2.3, "corner", PALETTE)
        scene.update(pens=[], pointer=None, notch=None)
        data = replay_pixels([], (710, -50), scene)
        self.assertEqual(data[(20 * WIDTH + 90) * 4:(20 * WIDTH + 90) * 4 + 3], bytes((255, 0, 255)))

    def test_two_monitor_frames_have_contrast_and_a_full_height_seam(self):
        def luminance(rgb):
            channels = [value / 255 for value in rgb]
            channels = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                        for value in channels]
            return sum(value * weight for value, weight in zip(channels, (0.2126, 0.7152, 0.0722)))

        def contrast(first, second):
            high, low = sorted((luminance(first), luminance(second)), reverse=True)
            return (high + 0.05) / (low + 0.05)

        def geometry(screen, camera):
            scale = min(WIDTH / camera[2], HEIGHT / camera[3])
            x0, y0 = max(screen[0], camera[0]), max(screen[1], camera[1])
            x1 = min(screen[0] + screen[2], camera[0] + camera[2])
            y1 = min(screen[1] + screen[3], camera[1] + camera[3])
            x = (WIDTH - camera[2] * scale) / 2 + (x0 - camera[0]) * scale
            y = (HEIGHT - camera[3] * scale) / 2 + (y0 - camera[1]) * scale
            return round(x), round(y), round(x + (x1 - x0) * scale), round(y + (y1 - y0) * scale)

        def assert_frame(scene, camera, dark, place, size):
            data = replay_pixels([], camera, scene, background="ground")

            def pixel(x, y):
                offset = (y * WIDTH + x) * 4
                return data[offset:offset + 3]

            bounds = [geometry(screen, camera) for screen in scene["screens"]]
            centres = [pixel((left + right) // 2, (top + bottom) // 2)
                       for left, top, right, bottom in bounds]
            self.assertGreaterEqual(contrast(*centres), 1.2,
                                    (dark, place, size, "monitor fill separation"))
            for index, (left, top, right, bottom) in enumerate(bounds):
                xs = range(left + max(5, (right - left) // 5), right - max(5, (right - left) // 5))
                ys = range(top + max(5, (bottom - top) // 5), bottom - max(5, (bottom - top) // 5))
                perimeter = (
                    [max(contrast(pixel(x, max(0, min(HEIGHT - 1, top + dy))), pixel(x, min(HEIGHT - 1, top + 3)))
                         for dy in (-1, 0, 1)) for x in xs],
                    [max(contrast(pixel(x, max(0, min(HEIGHT - 1, bottom + dy))), pixel(x, max(0, bottom - 3)))
                         for dy in (-1, 0, 1)) for x in xs],
                    [max(contrast(pixel(max(0, min(WIDTH - 1, left + dx)), y), pixel(min(WIDTH - 1, left + 3), y))
                         for dx in (-1, 0, 1)) for y in ys],
                    [max(contrast(pixel(max(0, min(WIDTH - 1, right + dx)), y), pixel(max(0, right - 3), y))
                         for dx in (-1, 0, 1)) for y in ys],
                )
                for side, ratios in enumerate(perimeter):
                    hits = sum(ratio >= 1.5 for ratio in ratios)
                    self.assertGreaterEqual(hits, int(len(ratios) * 0.9),
                                            (dark, place, size, index, side, hits))

            if place == "notch":
                seam_y = bounds[1][3]
                seam_hits = sum(contrast(pixel(x, seam_y), pixel(x, seam_y - 2)) >= 1.5
                                for x in range(bounds[0][0] + 2, bounds[0][2] - 2))
                seam_length = bounds[0][2] - bounds[0][0] - 4
                corners = (((bounds[1][0], bounds[1][1]), (20, 20)),
                           ((bounds[1][2] - 1, bounds[1][1]), (-20, 20)),
                           ((bounds[0][0], bounds[0][3] - 1), (20, -20)),
                           ((bounds[0][2] - 1, bounds[0][3] - 1), (-20, -20)))
            else:
                seam_x = bounds[0][2]
                seam_hits = sum(contrast(pixel(seam_x, y), pixel(seam_x - 2, y)) >= 1.5
                                for y in range(bounds[0][1] + 2, bounds[0][3] - 2))
                seam_length = bounds[0][3] - bounds[0][1] - 4
                corners = (((bounds[0][0], bounds[0][1]), (20, 20)),
                           ((bounds[0][0], bounds[0][3] - 1), (20, -20)),
                           ((bounds[1][2] - 1, bounds[1][1]), (-20, 20)),
                           ((bounds[1][2] - 1, bounds[1][3] - 1), (-20, -20)))
            self.assertGreaterEqual(seam_hits, int(seam_length * 0.9), (dark, place, size, seam_hits))
            if size == "card":
                for corner, inward in corners:
                    self.assertLess(contrast(pixel(*corner), pixel(corner[0] + inward[0], corner[1] + inward[1])),
                                    1.5, (dark, place, size, corner))

        for dark in (False, True):
            theme.set_dark(dark)
            for place in ("edge", "corner", "notch"):
                fx = effects.preview_effect("swirl_gate")
                at = effects.still_time(fx, place)
                card_camera = effects.still_view(fx, place, resting=True)
                card_scene = effects.preview_still_scene(fx, at, place, PALETTE, dark=dark)
                card_scene.update(pens=[], pointer=None, notch=None)
                large_scene = effects.preview_scene(fx, at, place, PALETTE, dark=dark)
                large_scene.update(pens=[], pointer=None, notch=None)
                large_camera = (0, 0, *effects.preview_size(place))
                assert_frame(large_scene, large_camera, dark, place, "large")
                assert_frame(card_scene, card_camera, dark, place, "card")

    def test_hover_event_plays_at_the_seam_then_offscreen_stops_frames(self):
        if BACKEND == "qt":
            from PySide6.QtCore import QEvent
            from PySide6.QtWidgets import QApplication, QWidget
            import effect_previews as previews
            host = QWidget()
            picture = previews.EffectStill("swirl_gate", PALETTE, host)
            hover = previews.TileHover(mock.Mock(), host)
            hover.track(picture, picture)
            host.resize(320, 180)
            picture.resize(300, 150)
            host.show()
            self.app.processEvents()
            try:
                with mock.patch.object(previews, "system_reduced_motion", return_value=False):
                    QApplication.sendEvent(picture, QEvent(QEvent.Type.Enter))
                    self.assertIsNotNone(picture.playing_since)
                    self.assertTrue(hover._timer.isActive())
                    host.hide()
                    with mock.patch.object(picture, "update") as update:
                        hover._tick()
                        # Stopping may request the resting picture once; no subsequent
                        # offscreen tick may produce an animation frame.
                        update.reset_mock()
                        hover._tick()
                    update.assert_not_called()
                    self.assertFalse(hover._timer.isActive())
                    self.assertIsNone(picture.playing_since)
            finally:
                hover.stop()
                host.close()
                host.deleteLater()
        else:
            import AppKit
            import previews
            import widgets
            view = previews.effect_still("swirl_gate", lambda: "signal", logging.getLogger("preview-edge"))
            loop = previews.PreviewLoop(SimpleNamespace())
            hover = previews.TileHover(loop)
            tile = widgets.Pressable.alloc().initWithFrame_(((0, 0), (320, 160)))
            hover.track(tile, view)
            event = AppKit.NSEvent.enterExitEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_trackingNumber_userData_(
                AppKit.NSEventTypeMouseEntered, (10, 10), 0, 1, 0, None, 1, 0, None)
            try:
                with mock.patch.object(previews.effects_overlay, "reduce_motion", return_value=False):
                    tile._tile_hover_owner.mouseEntered_(event)
                    self.assertIsNotNone(view.playing_since)
                    with mock.patch.object(view, "setNeedsDisplay_") as repaint:
                        hover._tick()
                    repaint.assert_not_called()
                    self.assertFalse(hover.clock.is_alive())
                    tile._tile_hover_owner.mouseExited_(event)
                    self.assertIsNone(view.playing_since)
            finally:
                hover.stop()


if __name__ == "__main__":
    unittest.main()
