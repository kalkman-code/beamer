import unittest

from PySide6.QtCore import QPointF, Qt, QEvent
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

import theme
from core import desk_zones
from zone_painter import PaintedZoneEditor


class ZoneRedrawTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def make_editor(self, document):
        settings = {"machine_id": "home", "crossing_desk": {
            "active": {"value": "default"},
            "profiles": {"default": {"zones": {"value": document}}}}}
        context = lambda: {"settings": settings, "computer": "home", "displays": [
            ("1", "Screen 1", 1920, 1080, None)], "targets": [], "labels": {},
            "atlas": {"home": {"displays": {"1": {"width_px": 1920, "height_px": 1080}}}},
            "read_only": False}

        def save(updated):
            settings["crossing_desk"]["profiles"]["default"]["zones"]["value"] = updated
            return True

        editor = PaintedZoneEditor(None, context, save)
        editor.refresh_context()
        editor.canvas.setFixedWidth(800)
        editor.resize(800, 800)
        editor.layout().activate()
        return editor

    def stroke(self, canvas, start, end):
        canvas.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, start, start,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, end, end,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseReleaseEvent(QMouseEvent(QEvent.Type.MouseButtonRelease, end, end,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        self.app.processEvents()

    def test_redraw_keeps_zone_id_and_job(self):
        job = {"kind": "wrap"}
        document = desk_zones.paint(desk_zones.empty(), "home", "1",
            [{"side": "left", "span": [.25, .65]}], job, zone_id="kept-zone")
        editor = self.make_editor(document)
        self.addCleanup(editor.deleteLater)
        canvas = editor.canvas
        rect = canvas._screen_rect()
        editor._set_mode("redraw")
        self.stroke(canvas, QPointF(rect.left(), rect.top() + rect.height() * .4),
                    QPointF(rect.left(), rect.top() + rect.height() * .6))
        zones = editor._document(editor._settings)["zones"]
        self.assertEqual([(zone["id"], zone["job"], zone["path"]) for zone in zones],
                         [("kept-zone", job, [{"side": "left", "span": [.4, .6]}])])

    def test_redraw_keeps_a_display_wide_zone_display_wide(self):
        job = {"kind": "wrap"}
        document = desk_zones.paint(desk_zones.empty(), "home", None,
            [{"side": "left", "span": [.25, .65]}], job, zone_id="every-display")
        editor = self.make_editor(document)
        self.addCleanup(editor.deleteLater)
        canvas = editor.canvas
        rect = canvas._screen_rect()
        editor._set_mode("redraw")
        self.stroke(canvas, QPointF(rect.left(), rect.top() + rect.height() * .4),
                    QPointF(rect.left(), rect.top() + rect.height() * .6))
        zones = editor._document(editor._settings)["zones"]
        self.assertEqual([(zone["id"], zone["display"], zone["job"]) for zone in zones],
                         [("every-display", None, job)])

    def test_redraw_off_zone_shows_note_and_saves_nothing(self):
        document = desk_zones.paint(desk_zones.empty(), "home", "1",
            [{"side": "left", "span": [.25, .65]}], {"kind": "wrap"}, zone_id="kept-zone")
        editor = self.make_editor(document)
        self.addCleanup(editor.deleteLater)
        canvas = editor.canvas
        rect = canvas._screen_rect()
        before = editor._document(editor._settings)
        editor._set_mode("redraw")
        # The compact map still needs a drag beyond the click threshold (3e6f082d0).
        self.stroke(canvas, QPointF(rect.left(), rect.top() + rect.height() * .75),
                    QPointF(rect.left(), rect.top() + rect.height() * .95))
        self.assertEqual(editor._document(editor._settings), before)
        self.assertEqual(editor.error.text(), "Start on a zone to redraw it.")
        self.assertFalse(editor.error.isHidden())

    def test_redraw_click_does_not_change_a_zone(self):
        document = desk_zones.paint(desk_zones.empty(), "home", "1",
            [{"side": "left", "span": [.25, .65]}], {"kind": "wrap"}, zone_id="kept-zone")
        editor = self.make_editor(document)
        self.addCleanup(editor.deleteLater)
        canvas = editor.canvas
        rect = canvas._screen_rect()
        point = QPointF(rect.left(), rect.top() + rect.height() * .4)
        before = editor._document(editor._settings)
        editor._set_mode("redraw")
        canvas.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, point, point,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseReleaseEvent(QMouseEvent(QEvent.Type.MouseButtonRelease, point, point,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(editor._document(editor._settings), before)


if __name__ == "__main__":
    unittest.main()
