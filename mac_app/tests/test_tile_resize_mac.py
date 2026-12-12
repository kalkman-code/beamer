"""Mac resize interaction coverage; deliberately not run by the edits-only worker."""

import copy
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import AppKit
import Quartz

AppKit.NSApplication.sharedApplication()

import diagram
from core import crossing_state, ways
from test_crossing_page_machines import BEE, Page, token
from wake import WakingController


class TileResizeMac(Page):
    def setUp(self):
        super().setUp()
        capture = mock.patch.object(WakingController, "start_input_capture")
        capture.start()
        self.addCleanup(capture.stop)

    def canvas(self, *, selected=BEE, read_only=False):
        window = self.build([(BEE, token(100), "Bee", {"side": "right"})])
        canvas = window.atlas_canvas
        own = canvas.own_id
        tiles = {own: {"x": 0, "y": 0, "w": 160, "h": 100},
                 BEE: {"x": 160, "y": 0, "w": 160, "h": 100}}
        window._atlas_layout_changed(tiles, BEE, snap=False)
        canvas.setFrame_(((0, 0), (188, canvas.HEIGHT)))
        canvas.show_layout(tiles, canvas.states, {own: "This Mac", BEE: "Bee"}, own,
                           selected, read_only=read_only)
        return window, canvas

    def event(self, canvas, point, *, key=124, flags=0):
        canvas.window = mock.Mock()
        canvas.convertPoint_fromView_ = mock.Mock(return_value=AppKit.NSMakePoint(*point))
        event = mock.Mock()
        event.locationInWindow.return_value = AppKit.NSMakePoint(*point)
        event.clickCount.return_value = 1
        event.keyCode.return_value = key
        event.modifierFlags.return_value = flags
        return event

    def start_resize(self, canvas, key=BEE):
        frame = canvas._map()[0][key]
        # The middle of the drawn grip: its outer 5 px on a shared seam belong to that edge's third.
        point = (frame[0] + frame[2] - 7, frame[1] + frame[3] - 7)
        event = self.event(canvas, point)
        canvas.mouseDown_(event)
        return event, point

    def resize_in_settings(self, window, key, direction):
        window._refresh_display_size()
        window.display_size_select.selectItemAtIndex_(window._display_size_ids.index(key))
        window._resize_display(direction)

    def test_settings_resize_keeps_aspect_and_commits_one_layout_drop(self):
        window, canvas = self.canvas()
        with mock.patch.object(window.controller, 'crossing_event', wraps=window.controller.crossing_event) as drop:
            self.resize_in_settings(window, BEE, 1)
        drop.assert_called_once()
        self.assertIs(drop.call_args.args[0], crossing_state.drop)
        saved = self.store.current()['layout'][BEE]
        self.assertEqual((saved['w'], saved['h']), (180, 112))
        self.assertEqual((saved['x'], saved['y']), (160, 0))

    def test_settings_bounds_disable_unchanged_resize_transactions(self):
        for target, direction in ((ways.RESIZE_MAX, 1), (ways.RESIZE_MIN, -1)):
            with self.subTest(target=target):
                window, canvas = self.canvas()
                tiles = copy.deepcopy(canvas.tiles)
                tiles[BEE] = ways.resize_tile(tiles[BEE], target)
                window._atlas_layout_changed(tiles, BEE, snap=False)
                with mock.patch.object(window.controller, 'crossing_event') as drop:
                    self.resize_in_settings(window, BEE, direction)
                drop.assert_not_called()
                self.assertEqual(max(self.store.current()['layout'][BEE][key] for key in ('w', 'h')), target)

    def test_writable_selection_has_resize_grip_and_read_only_hides_it(self):
        _window, canvas = self.canvas(selected=None)
        frame = canvas._map()[0][BEE]
        point = AppKit.NSMakePoint(frame[0] + frame[2] - 3, frame[1] + frame[3] - 3)
        canvas.show_layout(canvas.tiles, canvas.states, canvas.labels, canvas.own_id, None)
        self.assertTrue(canvas.resize_layers[BEE].isHidden())
        self.assertIsNone(canvas._resize_hit(point))
        canvas.show_layout(canvas.tiles, canvas.states, canvas.labels, canvas.own_id, BEE)
        self.assertFalse(canvas.resize_layers[BEE].isHidden())
        self.assertEqual(canvas._resize_hit(point), BEE)
        canvas.show_layout(canvas.tiles, canvas.states, canvas.labels, canvas.own_id, BEE, read_only=True)
        self.assertTrue(canvas.resize_layers[BEE].isHidden())
        self.assertIsNone(canvas._resize_hit(point))

    def test_thin_tile_keeps_the_end_third_without_a_resize_grip(self):
        window, canvas = self.canvas()
        tiles = {canvas.own_id: {'x': 0, 'y': 0, 'w': 160, 'h': 100},
                 BEE: {'x': 160, 'y': 0, 'w': 4, 'h': 100}}
        window._atlas_layout_changed(tiles, BEE, snap=False)
        canvas.show_layout(tiles, canvas.states, canvas.labels, canvas.own_id, BEE)
        frames, _scale = canvas._map()
        _peer, _third, _side, _start, end = next(segment for segment in canvas._third_segments(frames) if segment[1] == 'end')
        point = AppKit.NSMakePoint(end[0], end[1] - 1)
        # A corner click toggles the corner way, and on a 4 px tile the corner
        # covers the end third. Either way the edge band wins over the grip.
        self.assertEqual(canvas._third_hit(point), (BEE, 'bottom_right'))
        self.assertIsNone(canvas._resize_hit(point))

    def test_no_grip_for_shelved_or_other_machines_split_displays(self):
        window, canvas = self.canvas()
        canvas.tiles[BEE]["displays"] = {"main": {"x": 0, "y": 0, "w": 160, "h": 100}}
        canvas.tiles[BEE]["display_offsets"] = {"main": {"x": 30, "y": 20}}
        canvas._draw(False)
        self.assertTrue(canvas.resize_layers[BEE].isHidden())
        canvas.on_layout_change = mock.Mock()
        canvas.keyDown_(self.event(canvas, (0, 0), flags=AppKit.NSEventModifierFlagOption))
        canvas.on_layout_change.assert_not_called()
        window._set_atlas_left_out(BEE, True)
        self.assertNotIn(BEE, canvas.tiles)
        self.assertNotIn(BEE, canvas.resize_layers)

    def test_option_arrows_resize_without_moving_the_peer(self):
        _window, canvas = self.canvas()
        before = copy.deepcopy(canvas.tiles[BEE])
        canvas.on_layout_change = mock.Mock()
        canvas.keyDown_(self.event(canvas, (0, 0), key=124, flags=AppKit.NSEventModifierFlagOption))
        self.assertGreater(canvas.tiles[BEE]["w"], before["w"])
        self.assertEqual((canvas.tiles[BEE]["x"], canvas.tiles[BEE]["y"]), (before["x"], before["y"]))
        canvas.on_layout_change.assert_called_once()

    def test_settings_resize_this_mac_without_moving_its_origin(self):
        window, canvas = self.canvas()
        self.resize_in_settings(window, canvas.own_id, -1)
        self.assertEqual(self.store.current()['layout'][canvas.own_id], {'x': 0, 'y': 0, 'w': 140, 'h': 88})

    def test_read_only_keyboard_and_unchanged_drag_do_not_commit(self):
        _window, canvas = self.canvas(read_only=True)
        canvas.on_layout_change = mock.Mock()
        canvas.keyDown_(self.event(canvas, (0, 0), flags=AppKit.NSEventModifierFlagOption))
        canvas.on_layout_change.assert_not_called()
        _window, canvas = self.canvas()
        canvas.on_layout_change = mock.Mock()
        with mock.patch.object(diagram.AppKit, "NSCursor"):
            event, _point = self.start_resize(canvas)
            canvas.mouseUp_(event)
        canvas.on_layout_change.assert_not_called()

    def test_writable_map_restores_corner_drag_and_option_arrow_resize(self):
        _window, canvas = self.canvas()
        self.assertTrue(canvas._can_resize(BEE))
        before = canvas.tiles[BEE]["w"]
        canvas.on_layout_change = mock.Mock()
        canvas.keyDown_(self.event(canvas, (0, 0), flags=AppKit.NSEventModifierFlagOption))
        self.assertGreater(canvas.tiles[BEE]["w"], before)
        canvas.on_layout_change.assert_called_once()

        _window, canvas = self.canvas()
        before = canvas.tiles[BEE]["w"]
        with mock.patch.object(diagram.AppKit, "NSCursor"):
            _event, point = self.start_resize(canvas)
            event = self.event(canvas, (point[0] + 18, point[1] + 18))
            canvas.mouseDragged_(event)
            canvas.mouseUp_(event)
        self.assertGreater(canvas.tiles[BEE]["w"], before)

    def test_settings_transaction_scales_validated_split_display_offsets(self):
        window, canvas = self.canvas()
        own = canvas.own_id
        tiles = copy.deepcopy(canvas.tiles)
        tiles[own]['displays'] = {'main': {'x': 0, 'y': 0, 'w': 160, 'h': 100}}
        tiles[own]['display_offsets'] = {'main': {'x': 16, 'y': 8}}
        with mock.patch.object(window, '_atlas_layout_for', side_effect=lambda _settings: copy.deepcopy(tiles)), \
                mock.patch.object(window, '_atlas_layout_changed') as changed:
            self.resize_in_settings(window, own, 1)
        saved = changed.call_args.args[0][own]
        self.assertEqual(saved['display_offsets'], {'main': {'x': 18, 'y': 9}})
        self.assertEqual((saved['x'], saved['y']), (0, 0))

    def test_option_arrows_at_limits_do_not_commit_unchanged_size(self):
        for target, key in ((ways.RESIZE_MIN, 123), (ways.RESIZE_MAX, 124)):
            with self.subTest(target=target):
                _window, canvas = self.canvas()
                canvas.tiles[BEE] = ways.resize_tile(canvas.tiles[BEE], target)
                canvas.on_layout_change = mock.Mock()
                canvas.keyDown_(self.event(canvas, (0, 0), key=key, flags=AppKit.NSEventModifierFlagOption))
                self.assertEqual(canvas.tiles[BEE]["w"], target)
                canvas.on_layout_change.assert_not_called()

    def test_small_tile_elides_name_and_keeps_full_tooltip_and_accessibility(self):
        _window, canvas = self.canvas()
        name = "A very long machine name that cannot fit"
        canvas.labels[BEE] = name
        canvas.tiles[BEE] = ways.resize_tile(canvas.tiles[BEE], ways.RESIZE_MIN)
        canvas._draw(False)
        title = canvas.label_for_tile[BEE]
        self.assertEqual(title.string(), name)
        self.assertEqual(title.truncationMode(), Quartz.kCATruncationEnd)
        frame = canvas._title_rect(BEE, canvas._map()[0][BEE])
        point = AppKit.NSMakePoint(frame[0] + 1, frame[1] + 1)
        self.assertEqual(canvas.view_stringForToolTip_point_userData_(canvas, 0, point, 2), name)
        element = next(child for child in canvas.accessibilityChildren() if child.key == BEE)
        self.assertEqual(element.accessibilityLabel(), name)
        # The help names the keyboard path because tile resizing is available again.
        self.assertIn('option and the arrow keys', element.accessibilityHelp().lower())
        self.assertIn("drag a corner to resize", canvas._description())

    def test_off_hint_omits_resize_and_profiles_on_hint_is_preserved(self):
        window, _canvas = self.canvas()
        easy_hint = "Drag screens so edges touch to link them. Click any edge or corner to change what it does."
        self.assertNotIn('resize', window.atlas_canvas_hint.text)
        self.assertEqual(window.atlas_canvas_hint.text, easy_hint)
        window.ways_switch._toggle()
        self.assertEqual(window.atlas_canvas_hint.text, easy_hint)
