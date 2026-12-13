import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from core import feature_flags

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class WinzoneCanvasTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication
        from diagram import AtlasCanvas

        self.app = QApplication.instance() or QApplication([])
        self.canvas = AtlasCanvas()
        self.addCleanup(self.canvas.deleteLater)
        self.canvas.setFixedSize(900, 268)
        displays = {"left": {"x": 0, "y": 0, "w": 1920, "h": 1080},
                    "right": {"x": 1920, "y": 0, "w": 1920, "h": 1080}}
        self.canvas.set_tiles(
            {"home": {"x": 0, "y": 0, "w": 320, "h": 100, "displays": displays},
             "peer": {"x": 340, "y": 0, "w": 320, "h": 100, "displays": displays}},
            {"home": "This PC", "peer": "Studio Mac with a long name"},
            {"home": {"detail": "Windows"}, "peer": {"detail": "macOS", "linked": True}},
            "peer", own_id="home")

    def event(self, x, y, modifiers=None):
        from PySide6.QtCore import QPointF, Qt

        return mock.Mock(position=lambda: QPointF(x, y), button=lambda: Qt.MouseButton.LeftButton,
                         modifiers=lambda: modifiers or Qt.KeyboardModifier.NoModifier)

    def drag(self, start, end, modifiers=None):
        self.canvas.mousePressEvent(self.event(*start, modifiers))
        self.canvas.mouseMoveEvent(self.event(*end, modifiers))
        self.canvas.mouseReleaseEvent(self.event(*end, modifiers))

    def test_clear_and_reset_double_clicks_do_not_rename_peers(self):
        canvas = self.canvas
        rect = canvas.tile_rect("peer")
        rename = canvas.begin_rename = mock.Mock()
        for set_mode in (canvas.set_clear_mode, canvas.set_reset_mode):
            set_mode(True)
            event = self.event(rect.center().x(), rect.center().y())
            canvas.mouseDoubleClickEvent(event)
            event.accept.assert_called_once_with()
            rename.assert_not_called()
            set_mode(False)

    def recorded_words(self):
        """Render the canvas and return every (rect, text) it draws in a rect."""
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QImage
        import diagram

        texts = []
        original = diagram.QPainter

        class RecordingPainter(original):
            def drawText(self, *args):
                if len(args) == 3 and isinstance(args[0], QRectF) and args[2]:
                    texts.append((QRectF(args[0]), args[2]))
                return super().drawText(*args)

        image = QImage(self.canvas.size(), QImage.Format.Format_ARGB32)
        with mock.patch.object(diagram, "QPainter", RecordingPainter):
            self.canvas.render(image)
        return texts

    @staticmethod
    def names_machine(text, name):
        return text == name or (text.endswith("\u2026") and len(text) > 1 and name.startswith(text[:-1]))

    def assert_words_stay_with_their_machine(self, names, context):
        # A machine with several screens names itself once in a header above them, each screen
        # carries its own "Screen N" label, and the status pill sits below the machine.
        from PySide6.QtCore import QRectF

        canvas = self.canvas
        texts = self.recorded_words()
        for peer, name in names.items():
            screens = [canvas.display_rect(peer, display) for display in canvas.tiles[peer]["displays"]]
            header = canvas.cluster_header_rects[peer]
            self.assertLessEqual(header.bottom(), min(screen.top() for screen in screens) + 1, (context, peer))
            # The header is centred on the screens and may run 12 px past them each side before the
            # name elides (max_w = cluster + 24 in both apps' diagram, 464584752); a long name reaches
            # that allowance where text renders wider, as at Windows' 96 dpi. It never reaches another
            # machine or its header, and stays on the canvas.
            self.assertGreaterEqual(header.left(), min(screen.left() for screen in screens) - 12, (context, peer))
            self.assertLessEqual(header.right(), max(screen.right() for screen in screens) + 12, (context, peer))
            self.assertTrue(QRectF(canvas.rect()).contains(header), (context, peer, header))
            for other in canvas.tiles:
                if other != peer:
                    self.assertFalse(header.intersects(canvas.tile_rect(other)), (context, peer, other))
                    if other in canvas.cluster_header_rects:
                        self.assertFalse(header.intersects(canvas.cluster_header_rects[other]), (context, peer, other))
            # A name too long for the allowance elides, as the layout intends at narrow widths.
            drawn = [room for room, text in texts if self.names_machine(text, name)]
            self.assertEqual(len(drawn), 1, (context, name))
            self.assertTrue(header.contains(drawn[0]), (context, name, drawn[0]))
            for display, screen in zip(canvas.tiles[peer]["displays"], screens):
                self.assertTrue(screen.contains(canvas.screen_label_rects[(peer, display)]), (context, peer, display))
            pill = canvas.footer_pill_rects.get(peer)
            if pill is not None:
                self.assertGreaterEqual(pill.top(), canvas.tile_rect(peer).bottom(), (context, peer))
        tiles = [canvas.tile_rect(peer) for peer in canvas.tiles]
        headers = [(name, canvas.cluster_header_rects[peer]) for peer, name in names.items()]
        for room, text in texts:
            # Every word sits over its machine; a multi-screen name in its header, checked above.
            self.assertTrue(any(tile.left() <= room.left() and room.right() <= tile.right() for tile in tiles)
                            or any(self.names_machine(text, name) and header.contains(room) for name, header in headers),
                            (context, text, room))
            for name in names.values():
                self.assertNotIn(" · " + name, text)
        return texts

    def test_machine_names_sit_once_above_their_screens_and_each_screen_is_labelled(self):
        canvas = self.canvas
        for width in (640, 900, 1400):
            with self.subTest(width=width):
                canvas.setFixedSize(width, 268)
                canvas._geometry()
                for peer in canvas.tiles:
                    first = canvas.display_rect(peer, "left")
                    self.assertLessEqual(canvas._title_rect(peer, canvas.tile_rect(peer)).right(), first.right())
                texts = self.assert_words_stay_with_their_machine(
                    {"home": "This PC", "peer": "Studio Mac with a long name"}, width)
                self.assertEqual(sorted(text for _, text in texts if text.startswith("Screen")),
                                 ["Screen 1", "Screen 1", "Screen 2", "Screen 2"])

    def test_stacked_and_staggered_displays_contain_all_computer_words(self):
        canvas = self.canvas
        for arrangement in ("stacked", "staggered"):
            for height in (100, 200):
                with self.subTest(arrangement=arrangement, height=height):
                    displays = {"left": {"x": 0, "y": 1080 if arrangement == "staggered" else 0,
                                          "w": 1920, "h": 1080},
                                "right": {"x": 1920 if arrangement == "staggered" else 0,
                                           "y": 0 if arrangement == "staggered" else 1080,
                                           "w": 1920, "h": 1080}}
                    canvas.set_tiles(
                        {"home": {"x": 0, "y": 0, "w": 320, "h": height, "displays": displays},
                         "peer": {"x": 340, "y": 0, "w": 320, "h": height, "displays": displays}},
                        {"home": "First computer", "peer": "Second computer"},
                        {"home": {"detail": "Windows"}, "peer": {"detail": "macOS", "linked": False}},
                        "peer", own_id="home")
                    texts = self.assert_words_stay_with_their_machine(
                        {"home": "First computer", "peer": "Second computer"}, (arrangement, height))
                    offline = [room for room, text in texts if text == "Offline"]
                    self.assertEqual(len(offline), 1)
                    self.assertGreaterEqual(offline[0].top(), canvas.tile_rect("peer").bottom())

    def test_zone_colours_match_the_job_in_the_mac_map(self):
        from PySide6.QtGui import QColor, QImage, QPainter
        import theme

        image = QImage(self.canvas.size(), QImage.Format.Format_ARGB32)
        painter = QPainter(image)
        try:
            # With Beam and the desktop actions off, a saved action reads as Blocked on the map.
            for kind, tone, actions in ((None, "ink_3", False), ("cross", "signal", False),
                                        ("wrap", "ink_3", False), ("next", "ink_3", False),
                                        ("previous", "ink_3", False), ("desktop", "ink_3", False),
                                        ("shell", "ink_3", False), ("wrap", "amber", True),
                                        ("next", "amber", True), ("previous", "amber", True),
                                        ("desktop", "amber", True)):
                with self.subTest(kind=kind, actions=actions), \
                        mock.patch.multiple(feature_flags, BEAM_ENABLED=actions, EDGE_ACTIONS_ENABLED=actions):
                    zone = {"id": "colour", "computer": "home", "display": "left",
                            "path": [{"side": "top", "span": [0.25, 0.75]}],
                            "job": {"kind": kind} if kind else None}
                    self.canvas.set_desk_zones({"zones": [zone]})
                    self.canvas._paint_zone_paths(painter)
                    self.assertEqual(painter.pen().color(), QColor(theme.colour(tone)))
        finally:
            painter.end()


if __name__ == "__main__":
    unittest.main()
