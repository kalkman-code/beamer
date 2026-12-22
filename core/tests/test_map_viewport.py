import unittest

from core.map_viewport import MapViewport


class MapViewportTests(unittest.TestCase):
    def test_fit_mixed_and_distant_screens(self):
        for count in (1, 2, 6, 30):
            with self.subTest(count=count):
                frames = [(i % 6 * 1700 - 4000, i // 6 * 1200 - 2000,
                           800 + i % 3 * 300, 600 + i % 2 * 400) for i in range(count)]
                viewport = MapViewport()
                for width, height in ((640, 208), (1200, 400)):
                    cx, cy, w, h, scale, ox, oy = viewport.fit(frames, width, height)
                    self.assertAlmostEqual(ox, width / 2)
                    self.assertAlmostEqual(oy, height / 2)
                    self.assertAlmostEqual(scale, min((width - 24) / w, (height - 54) / h))
                    for x, y, w, h in frames:
                        self.assertGreaterEqual((x - cx) * scale + ox, 12 - 1e-8)
                        self.assertGreaterEqual((y - cy) * scale + oy, 27 - 1e-8)
                        self.assertLessEqual((x + w - cx) * scale + ox, width - 12 + 1e-8)
                        self.assertLessEqual((y + h - cy) * scale + oy, height - 27 + 1e-8)

    def test_zoom_anchor_and_drag_round_trip(self):
        viewport = MapViewport()
        frames = [(0, 0, 160, 100), (160, 0, 160, 100)]
        cx, cy, _, _, scale, ox, oy = viewport.fit(frames, 640, 260)
        x, y = 430, 120
        world = ((x - ox) / scale + cx, (y - oy) / scale + cy)
        for amount in (.2, .6, -1.4, 50, -50):
            viewport.zoom_at(x, y, 640, 260, amount)
            cx, cy, _, _, scale, ox, oy = viewport.fit(frames, 640, 260)
            self.assertAlmostEqual((world[0] - cx) * scale + ox, x)
            self.assertAlmostEqual((world[1] - cy) * scale + oy, y)
            self.assertAlmostEqual((x + 37 * scale - ox) / scale + cx, world[0] + 37)
            self.assertGreaterEqual(viewport.zoom, .5)
            self.assertLessEqual(viewport.zoom, 32)
        viewport.reset()
        self.assertEqual(viewport.fit(frames, 640, 260)[-2:], (320, 130))

    def test_resize_and_arrangement_changes_reset_zoom(self):
        viewport = MapViewport()
        frames = [(0, 0, 160, 100), (160, 0, 160, 100), (50, 0, 40, 40)]
        viewport.fit(frames, 640, 260)
        viewport.zoom_at(50, 50, 640, 260, .6)
        viewport.fit(frames, 640, 260)
        self.assertGreater(viewport.zoom, 1)
        viewport.fit([*frames[:2], (80, 0, 40, 40)], 640, 260)
        self.assertEqual(viewport.zoom, 1)
        viewport.zoom_at(50, 50, 640, 260, .6)
        viewport.fit(frames, 800, 260)
        self.assertEqual(viewport.zoom, 1)
