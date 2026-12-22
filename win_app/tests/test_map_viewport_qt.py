import copy
import itertools
import math
import unittest

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from diagram import AtlasCanvas


class MapViewportQtTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.canvas = AtlasCanvas()
        self.canvas.setFixedSize(640, 260)
        self.addCleanup(self.canvas.deleteLater)

    def layout(self, count):
        # Each machine has one or two screens, with gaps and mixed sizes.
        tiles = {}
        for i in range(0, count, 2):
            displays = {"0": dict(x=0, y=0, w=800, h=600)}
            if i + 1 < count:
                displays["1"] = dict(x=800, y=0, w=1200, h=750)
            tiles[str(i)] = dict(x=(i % 6) * 1500, y=(i // 6) * 1500,
                                 w=2000 if len(displays) == 2 else 800,
                                 h=750 if len(displays) == 2 else 600, displays=displays)
        self.canvas.set_tiles(tiles, {key: "Long computer name " + key for key in tiles},
                              {}, "0", own_id="0")
        return tiles

    def test_fit_and_bounded_labels(self):
        for count in (1, 2, 6, 30):
            with self.subTest(count=count):
                tiles = self.layout(count)
                self.canvas.render(QImage(self.canvas.size(), QImage.Format.Format_ARGB32))
                for key, tile in tiles.items():
                    for display in tile["displays"]:
                        rect = self.canvas.display_rect(key, display)
                        self.assertTrue(self.canvas.rect().contains(rect.toAlignedRect()))
                labels = [*self.canvas.screen_title_rects.values(),
                          *self.canvas.screen_label_rects.values(),
                          *(box for _, _, _, box in self.canvas.display_number_rects),
                          *self.canvas.footer_pill_rects.values()]
                for a, b in itertools.combinations(labels, 2):
                    self.assertFalse(a.intersects(b), (count, a, b))

    def test_wheel_anchor_fit_and_drag(self):
        tiles = self.layout(4)
        original = copy.deepcopy(self.canvas.tiles)
        canvas = self.canvas
        canvas.show()
        anchor = canvas.tile_rect("2").center()
        wheel = QWheelEvent(anchor, anchor, QPoint(), QPoint(0, 120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        old_scale = canvas._scale
        canvas.wheelEvent(wheel)
        self.assertTrue(wheel.isAccepted())
        self.assertAlmostEqual(canvas._scale / old_scale, math.exp(.2))
        self.assertAlmostEqual(canvas.tile_rect("2").center().x(), anchor.x())
        self.assertAlmostEqual(canvas.tile_rect("2").center().y(), anchor.y())
        self.assertEqual(canvas.tiles, original)
        # Drag an individual display by a known view distance at the zoomed scale.
        start = canvas.display_rect("2", "0").center().toPoint()
        scale = canvas._scale
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, start + QPoint(12, 8))
        self.assertEqual(canvas._scale, scale)
        offset = canvas.tiles["2"]["display_offsets"]["0"]
        self.assertEqual(offset, {"x": round(12 / scale), "y": round(8 / scale)})
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=start + QPoint(12, 8))
        canvas.fit_map()
        self.assertEqual(canvas.viewport.zoom, 1)
