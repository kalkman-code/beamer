"""Draw the crossing on the Mac: the overlay's coordinates and gesture, its ledger controls and the
edge hold, all without putting a window on screen."""

import logging
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit

AppKit.NSApplication.sharedApplication()

import draw_overlay
from core.return_edge import Rect
from test_crossing_page_machines import BEE, SEA, Page, press

PRIMARY = Rect(0, 0, 1512, 982)
LEFT = Rect(-1920, 0, 1920, 1080)
ABOVE = Rect(0, -1080, 1920, 1080)
DRAWING = {"display": "0", "path": [{"side": "right", "span": [0.2, 1.0]}]}


class Coordinates(unittest.TestCase):
    def test_a_display_left_of_or_above_the_primary_has_a_frame_at_negative_or_raised_origin(self):
        self.assertEqual(draw_overlay.window_frame(PRIMARY, 982), ((0, 0), (1512, 982)))
        self.assertEqual(draw_overlay.window_frame(LEFT, 982), ((-1920, -98), (1920, 1080)))
        self.assertEqual(draw_overlay.window_frame(ABOVE, 982), ((0, 982), (1920, 1080)))

    def test_a_window_point_is_one_global_top_left_point_and_back_to_display_local(self):
        for rect, local, expected in ((LEFT, (100, 1000), (-1820, 80)),
                                      (ABOVE, (10, 1070), (10, -1070)),
                                      (PRIMARY, (5, 982), (5, 0))):
            origin = draw_overlay.window_frame(rect, 982)[0]
            point = draw_overlay.global_point(origin, local, 982)
            self.assertEqual(point, expected)
            self.assertEqual(draw_overlay.local_point(rect, *point), (local[0], rect.height - local[1]))

    def test_the_display_under_a_point_is_picked_and_a_point_just_off_an_edge_picks_the_nearest(self):
        displays = {"0": PRIMARY, "1": LEFT, "2": ABOVE}
        for point, key in (((10, 10), "0"), ((-5, 500), "1"), ((100, -5), "2"), ((1511, 981), "0")):
            self.assertEqual(draw_overlay.display_at(displays, *point), key)
        self.assertEqual(draw_overlay.display_at(displays, 1512, 981), "0", "the far edge is outside every rect")
        self.assertEqual(draw_overlay.display_at(displays, 1700, 500), "0")
        self.assertEqual(draw_overlay.display_at(displays, -2500, 500), "1")

    def test_a_shared_edge_belongs_to_the_display_it_starts(self):
        displays = {"0": PRIMARY, "1": LEFT}
        self.assertEqual(draw_overlay.display_at(displays, 0, 500), "0")
        self.assertEqual(draw_overlay.display_at(displays, -1, 500), "1")


class FakeWindow:
    def __init__(self, rect, primary_height):
        (x, y), _size = draw_overlay.window_frame(rect, primary_height)
        self._origin = SimpleNamespace(x=x, y=y)
        self.view = mock.Mock()
        self.closed = []

    def frame(self):
        return SimpleNamespace(origin=self._origin)

    def contentView(self):
        return self.view

    def orderOut_(self, _sender):
        self.closed.append("out")

    def close(self):
        self.closed.append("close")


class Gesture(unittest.TestCase):
    def setUp(self):
        self.overlay = draw_overlay.DrawOverlay(logging.getLogger("test-draw-overlay"))
        self.overlay.displays = {"0": PRIMARY, "1": LEFT}
        self.overlay.primary_height = 982
        self.overlay.strokes = {key: draw_overlay.drawn.Stroke(rect.width, rect.height)
                                for key, rect in self.overlay.displays.items()}
        self.overlay.windows = {key: FakeWindow(rect, 982) for key, rect in self.overlay.displays.items()}
        self.windows = list(self.overlay.windows.values())
        self.overlay.name = "Bee"
        self.done = []
        self.overlay._on_done = self.done.append

    def at(self, key, x, y):
        """A window-local AppKit point (y up) for display-local top-left (x, y)."""
        return SimpleNamespace(x=x, y=self.overlay.displays[key].height - y)

    def click(self, key, x, y):
        self.overlay.pointer_down(self.overlay.windows[key], self.at(key, x, y))

    def move(self, key, x, y):
        self.overlay.pointer_moved(self.overlay.windows[key], self.at(key, x, y))

    def test_the_first_click_picks_the_display_it_lands_on_and_the_second_ends_the_line(self):
        self.click("1", 960, 3)
        self.assertEqual(self.overlay.chosen, "1")
        self.move("1", 1500, 3)
        self.click("1", 1500, 3)
        self.assertEqual(len(self.done), 1)
        self.assertEqual(self.done[0]["display"], "1")
        self.assertEqual(self.done[0]["path"][0]["side"], "top")
        self.assertFalse(self.overlay.active)
        self.assertEqual([w.closed for w in self.windows], [["out", "close"]] * 2)

    def test_the_pointer_on_another_display_still_drives_the_chosen_displays_line(self):
        self.click("0", 756, 2)
        self.move("1", 1900, 500)
        travel = self.overlay.strokes["0"].travel
        self.assertNotEqual(travel, 0.0)
        self.assertEqual(self.overlay.strokes["1"].start, None)

    def test_a_second_click_too_close_to_the_first_carries_on_drawing(self):
        self.click("0", 756, 2)
        self.click("0", 758, 2)
        self.assertEqual(self.done, [])
        self.assertTrue(self.overlay.active)
        self.move("0", 1400, 2)
        self.click("0", 1400, 2)
        self.assertEqual(len(self.done), 1)

    def test_cancel_ends_once_with_none_and_a_later_hide_or_click_does_nothing(self):
        self.click("0", 756, 2)
        self.overlay.cancel()
        self.overlay.hide()
        self.overlay.pointer_down(self.windows[0], self.at("0", 1400, 2))
        self.assertEqual(self.done, [None])

    def test_hint_text_follows_the_gesture(self):
        self.assertIn("Bee", self.overlay.hint_text())
        self.click("0", 756, 2)
        self.assertNotIn("Bee", self.overlay.hint_text())

    def test_a_failing_done_is_logged_and_the_overlay_is_still_closed(self):
        self.overlay._on_done = mock.Mock(side_effect=RuntimeError("boom"))
        with self.assertLogs("test-draw-overlay", "ERROR"):
            self.overlay.cancel()
        self.assertFalse(self.overlay.active)


class Windows(unittest.TestCase):
    def setUp(self):
        self.overlay = draw_overlay.DrawOverlay(logging.getLogger("test-draw-overlay"))
        self.overlay.displays = {"0": PRIMARY}
        self.overlay.primary_height = 982
        self.overlay.name = "Bee"
        self.overlay.strokes = {"0": draw_overlay.drawn.Stroke(PRIMARY.width, PRIMARY.height)}
        self.overlay.pointer = (700, 400)
        self.window = self.overlay._window("0", PRIMARY)
        self.addCleanup(self.window.close)

    def test_the_window_covers_the_display_above_the_menu_bar_and_can_take_the_key(self):
        self.assertTrue(self.window.canBecomeKeyWindow())
        self.assertGreater(self.window.level(), AppKit.NSMainMenuWindowLevel)
        self.assertTrue(self.window.acceptsMouseMovedEvents())
        self.assertEqual(self.window.frame().size.width, 1512)
        self.assertFalse(self.window.isVisible())

    def paint(self):
        view = self.window.contentView()
        bounds = view.bounds()
        picture = view.bitmapImageRepForCachingDisplayInRect_(bounds)
        view.cacheDisplayInRect_toBitmapImageRep_(bounds, picture)
        return picture

    def test_the_guide_and_the_drawn_line_paint_without_error(self):
        self.assertIsNotNone(self.paint())
        self.overlay.chosen = "0"
        self.overlay.strokes["0"].begin(756, 2)
        self.overlay.strokes["0"].move(1500, 400)
        self.window.contentView().layout_card()
        self.assertIsNotNone(self.paint())

    def test_the_hint_card_sits_in_the_middle_clear_of_the_edge(self):
        view = self.window.contentView()
        frame = view.card.frame()
        self.assertAlmostEqual(frame.origin.x + frame.size.width / 2, 756, delta=1)
        self.assertAlmostEqual(frame.origin.y + frame.size.height / 2, 491, delta=1)

    def test_the_other_displays_card_is_hidden_once_one_is_chosen(self):
        view = self.window.contentView()
        self.overlay.chosen = "1"
        view.layout_card()
        self.assertTrue(view.card.isHidden())


class LedgerDraw(Page):
    def row(self, peer=BEE):
        return self.window.crossing_ledger.rows[peer]

    def refresh(self, **options):
        self.window.crossing_ledger.refresh(self.store.current(), self.window.chosen_peer, **options)

    def test_a_row_offers_draw_it_with_its_chips_until_a_crossing_is_drawn(self):
        self.two()
        row = self.row()
        self.assertFalse(row.draw_button.isHidden())
        self.assertTrue(row.redraw.isHidden() and row.clear_drawing.isHidden() and row.drawn_note.view.isHidden())
        self.assertFalse(all(chip.isHidden() for chip in row.chips.values()))
        self.assertIn("Bee", row.draw_button.toolTip())

    def test_a_drawn_row_shows_the_note_redraw_and_clear_in_place_of_the_chips(self):
        self.two()
        self.assertTrue(self.window._write_drawing(BEE, DRAWING) is None)
        self.assertIn("drawn", self.store.current()["peers"][0])
        row = self.row()
        self.assertTrue(row.draw_button.isHidden())
        self.assertFalse(row.drawn_note.view.isHidden() or row.redraw.isHidden() or row.clear_drawing.isHidden())
        self.assertTrue(all(chip.isHidden() for chip in row.chips.values()))
        self.assertTrue(row.edge_note.view.isHidden())
        self.assertEqual(row.clear_drawing.accessibilityLabel(), "Clear the drawn crossing")
        other = self.row(SEA)
        self.assertFalse(other.draw_button.isHidden(), "the other machine's row is its own")

    def test_the_buttons_call_the_window(self):
        self.two()
        with mock.patch.object(self.window, "_ledger_draw") as draw, \
                mock.patch.object(self.window, "_ledger_clear_drawing") as clear:
            press(self.row().draw_button)
            press(self.row().redraw)
            press(self.row().clear_drawing)
        self.assertEqual(draw.call_args_list, [mock.call(BEE), mock.call(BEE)])
        clear.assert_called_once_with(BEE)

    def test_nothing_to_draw_with_while_the_row_is_remote_read_only_or_left_out(self):
        self.two()
        for options in ({"remote": True}, {"read_only": True}):
            with self.subTest(options):
                self.refresh(**options)
                row = self.row()
                self.assertTrue(row.draw_button.isHidden())
        self.refresh()
        self.window._set_atlas_left_out(BEE, True)
        self.assertTrue(self.row().draw_button.isHidden())

    def test_clear_gives_the_drawing_back(self):
        self.two()
        self.window._write_drawing(BEE, DRAWING)
        self.window._ledger_clear_drawing(BEE)
        self.assertNotIn("drawn", self.store.current()["peers"][0])
        self.assertFalse(self.row().draw_button.isHidden())

    def test_the_hold_is_on_while_the_overlay_is_up_and_off_however_it_ends(self):
        self.two()
        shown = []
        with mock.patch.object(draw_overlay.DrawOverlay, "show", lambda overlay, name, done: shown.append((name, done))):
            self.window._ledger_draw(BEE)
            self.assertTrue(self.controller.drawing_hold)
            self.assertEqual(shown[0][0], "Bee")
            shown[0][1](DRAWING)
            self.assertFalse(self.controller.drawing_hold)
            self.assertIn("drawn", self.store.current()["peers"][0])
            self.window._ledger_draw(BEE)
            shown[1][1](None)
            self.assertFalse(self.controller.drawing_hold)
        self.assertFalse(self.controller.crossing_paused, "the person's own pause is never touched")

    def test_the_hold_does_not_stick_when_the_overlay_cannot_open(self):
        self.two()
        with mock.patch.object(draw_overlay.DrawOverlay, "show", side_effect=RuntimeError("no screen")), \
                self.assertLogs(self.window.logger.name, "ERROR"):
            self.window._ledger_draw(BEE)
        self.assertFalse(self.controller.drawing_hold)

    def test_a_left_out_machine_or_another_machines_view_does_not_open_the_overlay(self):
        self.two()
        with mock.patch.object(draw_overlay.DrawOverlay, "show") as show:
            self.window._set_atlas_left_out(BEE, True)
            self.window._ledger_draw(BEE)
            self.window._set_atlas_left_out(BEE, False)
            with mock.patch.object(self.window, "_editing_other", return_value=True):
                self.window._ledger_draw(BEE)
        show.assert_not_called()
        self.assertFalse(self.controller.drawing_hold)


if __name__ == "__main__":
    unittest.main()
