
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import AppKit

AppKit.NSApplication.sharedApplication()

import diagram
from core import ui_zoom
from test_crossing_easy_mac import CrossingEasyMacTests
from test_crossing_page_machines import Page
from wake import WakingController

OWN, PEER = "own", "peer"


def screens(count):
    return {str(index): dict(x=index * 1920, y=0, w=1920, h=1080) for index in range(count)}


class LockButtons(unittest.TestCase):
    def setUp(self):
        self.locked = set()
        self.canvas = diagram.AtlasCanvas.alloc().init().setup()
        self.canvas.locked_at = lambda machine, display: (
            (machine, display) in self.locked if display is not None
            else any(key[0] == machine for key in self.locked))
        self.canvas.on_screen_lock = lambda *key: self.locked.symmetric_difference_update({key})
        self.show(960, 390)

    def show(self, width, height, count=2):
        self.canvas.setFrame_(((0, 0), (width, height)))
        self.canvas.show_layout({
            OWN: dict(x=0, y=0, w=192 * count, h=108, displays=screens(count)),
            PEER: dict(x=192 * count, y=0, w=172, h=111, displays=screens(1))},
            {OWN: {"linked": True}, PEER: {"linked": True, "state": "edge", "crosses": True}},
            {OWN: "This Mac", PEER: "Studio PC"}, OWN, PEER)
        self.canvas._draw(False)

    def test_the_lock_is_centred_under_the_name_in_easy_and_advanced(self):
        for advanced in (False, True):
            with self.subTest(advanced=advanced):
                self.canvas.set_advanced_edges(advanced)
                self.canvas._draw(False)
                frames = {row[:2]: AppKit.NSMakeRect(*row[4]) for row in self.canvas._padlock_frames()}
                self.assertEqual(set(self.canvas.padlocks), set(frames))
                for key, button in self.canvas.padlocks.items():
                    self.assertFalse(button.isHidden())
                    self.assertGreaterEqual(button.frame().size.width, 28)
                    self.assertAlmostEqual(AppKit.NSMidX(button.frame()), AppKit.NSMidX(frames[key]), delta=1)
                    self.assertTrue(AppKit.NSContainsRect(frames[key], button.frame()))
                for layer in self.canvas.display_layers[OWN]:
                    name = layer.sublayers()[0]
                    names = layer.convertRect_toLayer_(name.frame(), self.canvas.layer())
                    for button in self.canvas.padlocks.values():
                        self.assertFalse(AppKit.NSIntersectsRect(names, button.frame()))

    def test_a_press_locks_and_unlocks_and_says_so(self):
        button = self.canvas.padlocks[OWN, "1"]
        self.assertEqual(button.accessibilityLabel(), "Lock Screen 2 on This Mac")
        button.performClick_(None)
        self.assertEqual(self.locked, {(OWN, "1")})
        self.assertEqual(button.accessibilityLabel(), "Unlock Screen 2 on This Mac")
        self.assertIn(button, self.canvas.accessibilityChildren())
        button.performClick_(None)
        self.assertEqual(self.locked, set())

    def test_a_small_screen_has_no_lock_but_its_menu_does(self):
        self.show(300, 130, count=3)
        self.assertTrue(self.canvas.padlocks[OWN, "0"].isHidden())
        import easy_edge_popover
        with mock.patch.object(easy_edge_popover, "show_tile_context_menu") as menu:
            tile = next(item for item in self.canvas.accessibilityChildren()
                        if getattr(item, "kind", "") == "tile" and item.key == OWN)
            self.assertTrue(tile.accessibilityPerformShowMenu())
            self.assertTrue(menu.call_args.kwargs["can_toggle_lock"])
            menu.call_args.kwargs["on_toggle_lock"]()
        self.assertEqual(self.locked, {(OWN, "0")})


class SmallWindow(Page):
    def setUp(self):
        super().setUp()
        capture = mock.patch.object(WakingController, "start_input_capture")
        capture.start()
        self.addCleanup(capture.stop)

    _window = CrossingEasyMacTests._window

    def show(self, window, count, size=(1280, 720)):
        canvas = window.atlas_canvas
        window.window.setFrame_display_(((100000, 100000), size), False)
        for _pass in range(2):
            window._fit_crossing_stage()
            window.window.contentView().layoutSubtreeIfNeeded()
        layout = {OWN: dict(x=0, y=0, w=384, h=108, displays=screens(2)),
                  PEER: dict(x=384, y=0, w=139, h=90, displays=screens(1))}
        if count == 4:
            layout["other"] = dict(x=-150, y=0, w=150, h=84, displays=screens(1))
        canvas.show_layout(layout, {key: {"linked": True} for key in layout},
                           {key: key.title() for key in layout}, OWN, PEER)
        canvas._draw(False)
        return canvas

    def test_the_map_has_room_to_move_screens_at_1280_by_720(self):
        window = self._window()
        for count in (3, 4):
            with self.subTest(count=count):
                canvas = self.show(window, count)
                boxes = [row[4] for row in canvas._padlock_frames()]
                bounds = canvas.bounds().size
                self.assertEqual(len(boxes), count)
                self.assertGreaterEqual(bounds.height, 330)
                self.assertGreaterEqual(min(box[0] for box in boxes), 80)
                self.assertGreaterEqual(bounds.width - max(box[0] + box[2] for box in boxes), 80)
                self.assertGreaterEqual(min(box[1] for box in boxes), 40)
                self.assertGreaterEqual(bounds.height - max(box[1] + box[3] for box in boxes), 40)
                self.assertTrue(all(not button.isHidden() for button in canvas.padlocks.values()))

    def test_every_screen_and_shown_lock_stays_inside_the_map_at_every_text_size(self):
        window = self._window()
        self.addCleanup(window._set_zoom, 1.0)
        for zoom in (1.5, ui_zoom.LEVELS[-1]):
            window._set_zoom(zoom)
            for size in ((1280, 720), (1728, 1080)):
                with self.subTest(zoom=zoom, size=size):
                    canvas = self.show(window, 4, size)
                    for *_words, box in canvas._padlock_frames():
                        self.assertTrue(AppKit.NSContainsRect(canvas.bounds(), AppKit.NSMakeRect(*box)))
                    for key, button in canvas.padlocks.items():
                        if not button.isHidden():
                            box = next(row[4] for row in canvas._padlock_frames() if row[:2] == key)
                            self.assertTrue(AppKit.NSContainsRect(AppKit.NSMakeRect(*box), button.frame()))

    def test_tab_reaches_each_lock_and_space_turns_it_on_and_off(self):
        window = self._window()
        canvas = self.show(window, 4)
        locked = set()
        canvas.locked_at = lambda machine, display: (machine, display) in locked

        def toggle(*key):
            locked.symmetric_difference_update({key})
            canvas._draw(False)

        canvas.on_screen_lock = toggle
        host = window.window
        host.makeFirstResponder_(canvas)
        reached = []
        for _step in range(len(canvas.padlocks) + 1):
            host.selectNextKeyView_(None)
            key = next((key for key, button in canvas.padlocks.items() if button == host.firstResponder()), None)
            if key is not None:
                reached.append(key)
                button = canvas.padlocks[key]
                self.assertFalse(button.ring.isHidden())
                self.assertTrue(str(button.accessibilityLabel()).startswith("Lock "))
                button.performClick_(None)
                self.assertIn(key, locked)
                self.assertTrue(str(button.accessibilityLabel()).startswith("Unlock "))
                self.assertEqual(host.firstResponder(), button)
                button.performClick_(None)
                self.assertNotIn(key, locked)
        self.assertEqual(set(reached), set(canvas.padlocks))

    def test_a_focused_lock_that_disappears_hands_the_keyboard_to_the_map(self):
        window = self._window()
        canvas = self.show(window, 4)
        for change in (lambda: setattr(canvas, "on_screen_lock", None), lambda: canvas.show_layout(
                {OWN: canvas.tiles[OWN]}, {}, {OWN: "This Mac"}, OWN, OWN)):
            window.window.makeFirstResponder_(canvas.padlocks[(PEER, "0")])
            change()
            canvas._draw(False)
            self.assertEqual(window.window.firstResponder(), canvas)
            canvas = self.show(window, 4)
            canvas.on_screen_lock = lambda *_key: None
            canvas._draw(False)

    def test_matching_sizes_says_what_happened_under_the_button(self):
        window = self._window()
        note = window.crossing_page.match_sizes_note
        self.assertTrue(note.view.isHidden())
        window.match_real_sizes_button.view.performClick_(None)
        window.window.contentView().layoutSubtreeIfNeeded()
        self.assertFalse(note.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(str(note.view.stringValue()).strip())


if __name__ == "__main__":
    unittest.main()
