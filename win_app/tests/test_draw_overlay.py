"""Draw the crossing on the PC: the ledger's Draw it, Redraw and Clear through saved settings, edges
held while the overlay is up, and the overlay's own click, follow and click."""

import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app_config
import capture_portal
import draw_overlay
import kvm_bridge_win as kvm
import theme
from core import return_edge
import test_crossing_page_parity as parity

WRAPPED = {"display": "0", "path": [{"side": "right", "span": [0.0, 0.6]}, {"side": "top", "span": [0.8, 1.0]}]}


class FakeOverlay:
    """Stands in for the overlay: records what it was opened with and finishes when told."""

    opened = []

    def __init__(self, displays, name, on_done, *, parent=None):
        self.displays, self.name, self.on_done = displays, name, on_done
        FakeOverlay.opened.append(self)

    def open(self):
        return True

    def finish(self, drawing):
        self.on_done(drawing)


class LedgerDrawTests(unittest.TestCase):
    setUp = parity.CrossingPageParityTests.setUp
    tearDown = parity.CrossingPageParityTests.tearDown
    _open_window = parity.CrossingPageParityTests._open_window
    _close_window = parity.CrossingPageParityTests._close_window
    _stop_patches = parity.CrossingPageParityTests._stop_patches

    def row(self):
        return self.window.crossing_ledger.rows[self.peers[0]["id"]]

    def entry(self):
        settings = app_config.load_settings(self.path)
        return next(item for item in settings["peers"] if item["id"] == self.peers[0]["id"]), settings

    def test_draw_holds_the_edges_and_saves_the_line_as_the_way(self):
        FakeOverlay.opened.clear()
        row = self.row()
        self.assertTrue(row.draw.isVisibleTo(row))
        self.assertFalse(row.drawn_note.isVisibleTo(row))
        with patch.object(kvm, "DrawCrossing", FakeOverlay):
            row.draw.click()
            overlay = FakeOverlay.opened[-1]
            self.assertEqual(overlay.name, "MacBook Pro")
            self.assertTrue(self.window.sender.drawing_hold)
            self.assertTrue(self.window.sender.edges_held)
            overlay.on_done(WRAPPED)
        self.assertFalse(self.window.sender.drawing_hold)
        self.assertFalse(self.window.sender.crossing_paused, "the user's own pause is left alone")
        entry, settings = self.entry()
        self.assertEqual(entry["drawn"], WRAPPED)
        self.assertEqual([(zone["side"], zone["contact_span"]) for zone in settings["zones"] if zone.get("drawn")],
                         [("right", [0.0, 0.6]), ("top", [0.8, 1.0])])
        row = self.row()
        self.assertTrue(row.drawn_note.isVisibleTo(row))
        self.assertTrue(row.redraw.isVisibleTo(row))
        self.assertFalse(row.edge_chips.isVisibleTo(row), "the drawing stands in for the side chips")
        self.assertFalse(row.draw.isVisibleTo(row))
        row.undraw.click()
        entry, settings = self.entry()
        self.assertNotIn("drawn", entry)
        self.assertFalse(any(zone.get("drawn") for zone in settings["zones"]))
        row = self.row()
        self.assertTrue(row.edge_chips.isVisibleTo(row))
        self.assertTrue(row.draw.isVisibleTo(row))

    def test_cancel_saves_nothing_and_lets_the_edges_go(self):
        FakeOverlay.opened.clear()
        with patch.object(kvm, "DrawCrossing", FakeOverlay):
            self.row().draw.click()
            FakeOverlay.opened[-1].on_done(None)
        self.assertFalse(self.window.sender.drawing_hold)
        self.assertNotIn("drawn", self.entry()[0])

    def test_an_overlay_that_cannot_open_lets_the_edges_go(self):
        failure = RuntimeError("no screens")

        class Broken(FakeOverlay):
            def open(self):
                raise failure

        with patch.object(kvm, "DrawCrossing", Broken):
            with self.assertLogs(kvm.LOGGER, level="ERROR") as logged:
                self.window._ledger_draw(self.peers[0]["id"])
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(logged.records[0].getMessage(), "Draw the crossing: the overlay could not open")
        self.assertIs(logged.records[0].exc_info[1], failure)
        self.assertFalse(self.window.sender.drawing_hold)
        self.assertIsNone(self.window._drawing)
        self.assertNotIn("drawn", self.entry()[0])

    def test_a_left_out_machine_offers_no_drawing(self):
        self.window._canvas_left_out(self.peers[0]["id"], True)
        row = self.row()
        self.assertFalse(row.draw.isVisibleTo(row))
        with patch.object(kvm, "DrawCrossing", FakeOverlay):
            FakeOverlay.opened.clear()
            self.window._ledger_draw(self.peers[0]["id"])
            self.assertEqual(FakeOverlay.opened, [])


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        screen = QGuiApplication.primaryScreen()
        geometry = screen.geometry()
        self.size = (geometry.width(), geometry.height())
        self.displays = {"0": return_edge.Rect(geometry.x(), geometry.y(), geometry.width(), geometry.height())}
        self.results = []
        self.session = draw_overlay.DrawCrossing(self.displays, "Desk", self.results.append, screens=[screen])
        self.assertTrue(self.session.open())
        self.window = self.session.windows[0]
        self.addCleanup(lambda: self.session.finish(None) if not self.session._done else None)

    def at(self, x, y):
        return QPoint(round(x), round(y))

    def test_the_display_is_matched_by_its_key_and_one_unkeyed_screen_is_still_drawable(self):
        self.assertEqual(self.window.key, "0")
        self.assertEqual(draw_overlay.display_screens([QGuiApplication.primaryScreen()], {}),
                         [(None, QGuiApplication.primaryScreen())])
        self.assertEqual(draw_overlay.display_screens([], {}), [])

    def test_click_follow_round_the_corner_and_click_again(self):
        width, height = self.size
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=self.at(width - 3, height * 0.6))
        self.assertIsNotNone(self.session.stroke)
        self.assertEqual(self.results, [])
        for fraction in (0.5, 0.4, 0.3, 0.2, 0.1, 0.02):
            self.session.moved(self.window, self.window_global(width - 40, height * fraction))
        self.session.moved(self.window, self.window_global(width * 0.9, 20))
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=self.at(width * 0.8, 30))
        self.assertEqual(len(self.results), 1)
        drawing = self.results[0]
        self.assertEqual(drawing["display"], "0")
        self.assertEqual([piece["side"] for piece in drawing["path"]], ["right", "top"])
        self.assertAlmostEqual(drawing["path"][0]["span"][1], 0.6, delta=0.01)
        self.assertAlmostEqual(drawing["path"][1]["span"][0], 0.8, delta=0.01)
        self.assertEqual(self.session.windows, [])

    def window_global(self, x, y):
        point = self.window.mapToGlobal(self.at(x, y))
        return float(point.x()), float(point.y())

    def test_a_second_click_on_the_spot_carries_on_and_escape_cancels(self):
        width, height = self.size
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=self.at(width / 2, 2))
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=self.at(width / 2 + 5, 2))
        self.assertEqual(self.results, [])
        QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.assertEqual(self.results, [None])

    def test_the_line_is_painted_in_the_signal_colour_along_the_edge(self):
        width, height = self.size
        self.session.clicked(self.window, self.window_global(width * 0.2, 2))
        self.session.moved(self.window, self.window_global(width * 0.6, 2))
        image = QImage(self.window.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        self.window.render(image)
        pixel = image.pixelColor(round(width * 0.4), round(draw_overlay.INSET))
        signal = QColor(theme.colour("signal"))
        self.assertLess(abs(pixel.red() - signal.red()) + abs(pixel.green() - signal.green())
                        + abs(pixel.blue() - signal.blue()), 40)


class PortalBarrierTests(unittest.TestCase):
    def test_a_drawn_piece_puts_a_barrier_only_along_its_span(self):
        monitor = return_edge.Rect(0, 0, 1000, 600)
        model = return_edge.ReturnEdge("right", display="0", contact_span=[0.0, 0.5])
        found = capture_portal.barriers([model], [monitor], display_map={"0": monitor})
        self.assertEqual(len(found), 1)
        wall, (x1, y1, x2, y2) = found[0]
        self.assertEqual(wall, "right")
        self.assertEqual((min(y1, y2), max(y1, y2)), (0, 299))


if __name__ == "__main__":
    unittest.main()
