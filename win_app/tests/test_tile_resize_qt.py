"""Manual tile resize gestures; written for Qt, never run by the edits-only task."""

import copy
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class TileResizeQtTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication
        from diagram import AtlasCanvas

        self.app = QApplication.instance() or QApplication([])
        self.drops = mock.Mock(return_value=True)
        self.canvas = AtlasCanvas(on_drop=self.drops)
        self.addCleanup(self.canvas.deleteLater)
        self.canvas.resize(240, 268)
        self.canvas.on_announce = mock.Mock()
        self.canvas.on_leave_out = mock.Mock()
        self.canvas.set_tiles(
            {"home": {"x": 0, "y": 0, "w": 160, "h": 100},
             "peer": {"x": 160, "y": 0, "w": 160, "h": 100}},
            {"home": "This PC", "peer": "Studio PC with a very long name"},
            {}, "peer", own_id="home")

    def mouse_event(self, kind, point):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QMouseEvent

        return QMouseEvent(getattr(QEvent.Type, kind), point, point,
                           Qt.MouseButton.NoButton if kind == "MouseMove" else Qt.MouseButton.LeftButton,
                           Qt.MouseButton.LeftButton if kind != "MouseButtonRelease" else Qt.MouseButton.NoButton,
                           Qt.KeyboardModifier.NoModifier)

    def drag(self, dx, dy, peer="peer"):
        from PySide6.QtCore import QPointF

        canvas = self.canvas
        start = canvas._resize_grip_rect(peer).center()
        end = start + QPointF(dx, dy)
        canvas.mousePressEvent(self.mouse_event("MouseButtonPress", start))
        canvas.mouseMoveEvent(self.mouse_event("MouseMove", end))
        self.drops.assert_not_called()
        canvas.mouseReleaseEvent(self.mouse_event("MouseButtonRelease", end))

    def test_writable_map_resizes_by_corner_drag_and_alt_arrow(self):
        canvas = self.canvas
        before = canvas.tiles['peer']['w']
        self.assertIsNotNone(canvas._resize_grip_rect('peer'))
        self.drag(18, 18)
        self.assertGreater(canvas.tiles['peer']['w'], before)
        self.drops.assert_called_once()

        self.drops.reset_mock()
        before = canvas.tiles['peer']['w']
        self.key('Right')
        self.assertGreater(canvas.tiles['peer']['w'], before)
        self.drops.assert_called_once()

    def test_alt_arrows_do_not_change_tiles_at_either_size_bound(self):
        from core import ways
        for target, direction in ((ways.RESIZE_MIN, 'Left'), (ways.RESIZE_MAX, 'Right')):
            self.canvas.tiles['peer'] = ways.resize_tile(self.canvas.tiles['peer'], target)
            before = copy.deepcopy(self.canvas.tiles)
            self.key(direction)
            self.assertEqual(self.canvas.tiles, before)
        self.drops.assert_not_called()

    def test_corner_drag_at_minimum_size_does_not_save_unchanged_tile(self):
        from core import ways

        self.canvas.resize(480, 268)
        self.canvas.tiles['peer'] = ways.resize_tile(self.canvas.tiles['peer'], ways.RESIZE_MIN)
        self.canvas._geometry()
        before = copy.deepcopy(self.canvas.tiles)
        self.drag(-20, -20)
        self.assertEqual(self.canvas.tiles, before)
        self.drops.assert_not_called()

    def test_alt_arrows_do_not_mutate_split_display_offsets(self):
        self.canvas.tiles['peer'].update(displays={'main': {'x': 0, 'y': 0, 'w': 160, 'h': 100}},
                                          display_offsets={'main': {'x': -16, 'y': -8}})
        before = copy.deepcopy(self.canvas.tiles)
        self.key('Right')
        self.assertEqual(self.canvas.tiles, before)
        self.drops.assert_not_called()

    def test_resize_cursor_hit_exists_inside_the_corner_grip(self):
        from PySide6.QtCore import QPointF
        rect = self.canvas.tile_rect('peer')
        for inset in (2, 7, 12):
            self.assertEqual(self.canvas._resize_at(rect.bottomRight() - QPointF(inset, inset)), 'peer')
        self.assertFalse(self.canvas._resizing)
        self.assertIsNone(self.canvas.snap_preview())

    def test_only_selected_or_hovered_tile_enables_a_resize_grip(self):
        from PySide6.QtCore import QEvent
        canvas = self.canvas
        for selected in ('peer', 'home', None):
            canvas.selected = selected
            canvas.mouseMoveEvent(self.mouse_event('MouseMove', canvas.tile_rect('peer').center()))
            self.assertIsNotNone(canvas._resize_grip_rect('peer'))
        canvas.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertIsNone(canvas._resize_grip_rect('peer'))

    def test_no_grip_or_keyboard_resize_when_read_only_or_shelved(self):
        canvas = self.canvas
        for restriction in ("read_only", "left_out", "not_in_use", "dormant"):
            with self.subTest(restriction=restriction):
                canvas.read_only = restriction == "read_only"
                canvas.set_left_out({"peer"} if restriction == "left_out" else set(),
                                    {"peer": False} if restriction == "not_in_use" else {},
                                    {"peer"} if restriction == "dormant" else set())
                before = copy.deepcopy(canvas.tiles)
                self.assertIsNone(canvas._resize_grip_rect("peer"))
                self.key("Right")
                self.assertEqual(canvas.tiles, before)
        self.drops.assert_not_called()

    def test_machine_grip_does_not_cover_another_machines_split_display(self):
        canvas = self.canvas
        # Only one of several displays can be split away; a lone display stays in its frame.
        canvas.tiles["home"].update(
            displays={"side": {"x": 0, "y": 0, "w": 160, "h": 100},
                      "main": {"x": 160, "y": 0, "w": 160, "h": 100}},
            display_offsets={"main": {"x": 160, "y": 0}})
        canvas._geometry()
        self.assertIsNone(canvas._resize_grip_rect("peer"))
        split = canvas.display_rect("home", "main")
        self.assertIsNone(canvas._resize_at(split.bottomRight()))

    def test_thin_tiles_never_take_space_from_an_adjacent_display_for_a_grip(self):
        from PySide6.QtCore import QRectF
        import diagram
        canvas = self.canvas
        canvas.tiles['home']['displays'] = {'main': {'x': 0, 'y': 0, 'w': 160, 'h': 120}}
        with mock.patch.object(canvas, 'tile_rect', return_value=QRectF(216.2, 12, 1.96, 58.8)):
            with mock.patch.object(canvas, 'display_rect', return_value=QRectF(137.8, 12, 78.4, 58.8)):
                self.assertIsNone(canvas._resize_grip_rect('peer'))
        min_side = 2 * diagram.RESIZE_GRIP
        with mock.patch.object(canvas, 'tile_rect', return_value=QRectF(216.2, 12, min_side, 58.8)):
            for overlap in (0.0, 0.001):
                with mock.patch.object(canvas, 'display_rect',
                                       return_value=QRectF(137.8, 12, 78.4 + diagram.RESIZE_GRIP + overlap, 58.8)):
                    if overlap:
                        self.assertIsNone(canvas._resize_grip_rect('peer'))
                    else:
                        self.assertIsNotNone(canvas._resize_grip_rect('peer'))

    def key(self, direction, alt=True):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        self.canvas.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, getattr(Qt.Key, "Key_" + direction),
            Qt.KeyboardModifier.AltModifier if alt else Qt.KeyboardModifier.NoModifier))

    def test_alt_arrows_resize_without_moving_the_peer(self):
        before = copy.deepcopy(self.canvas.tiles)
        self.key('Right')
        self.assertGreater(self.canvas.tiles['peer']['w'], before['peer']['w'])
        self.assertEqual((self.canvas.tiles['peer']['x'], self.canvas.tiles['peer']['y']),
                         (before['peer']['x'], before['peer']['y']))
        self.drops.assert_called_once()
        self.canvas.on_announce.assert_called_once_with('Studio PC with a very long name resized.')

    def test_this_pc_alt_resize_does_not_move_its_origin(self):
        self.canvas.selected = 'home'
        before = self.canvas.tiles['home'].copy()
        self.key('Left')
        self.key('Right', alt=False)
        self.assertLess(self.canvas.tiles['home']['w'], before['w'])
        self.assertEqual((self.canvas.tiles['home']['x'], self.canvas.tiles['home']['y']),
                         (before['x'], before['y']))
        self.assertIsNotNone(self.canvas._resize_grip_rect('home'))
        self.drops.assert_called_once()

    def test_alt_resize_does_not_select_or_change_a_profile(self):
        self.canvas.profile_mode = True
        self.canvas.on_edit_machine = mock.Mock()
        before = copy.deepcopy(self.canvas.tiles)
        self.key('Right')
        self.assertEqual(self.canvas.tiles, before)
        self.drops.assert_not_called()
        self.canvas.on_edit_machine.assert_not_called()

    def test_small_tile_resize_grip_does_not_steal_the_cycle_tick(self):
        canvas = self.canvas
        canvas.cycle_mode = "ticked"
        canvas.on_cycle = mock.Mock()
        canvas.resize(480, 268)
        for height in (44, 50, 40):
            with self.subTest(height=height):
                canvas.tiles["peer"].update(w=100, h=height)
                canvas._geometry()
                rect = canvas.tile_rect("peer")
                grip = canvas._resize_grip_rect("peer")
                box = canvas._cycle_box(rect)
                self.assertIsNotNone(grip)
                point = box.center()
                canvas.mousePressEvent(self.mouse_event("MouseButtonPress", point))
                self.assertIsNone(canvas._drag)
                self.assertFalse(canvas._resizing)
        self.assertEqual(canvas.on_cycle.call_count, 3)
        self.drops.assert_not_called()

    def test_alt_resize_never_reaches_or_announces_a_rejecting_layout_writer(self):
        self.drops.return_value = False
        self.key('Right')
        self.drops.assert_called_once()
        self.canvas.on_announce.assert_not_called()

    def test_small_tile_keeps_full_name_in_tooltip_and_accessible_description(self):
        from PySide6.QtGui import QFontMetrics
        import theme
        import tokens

        from core import ways
        self.canvas.tiles['peer'] = ways.resize_tile(self.canvas.tiles['peer'], ways.RESIZE_MIN)
        self.canvas._geometry()
        canvas = self.canvas
        name = canvas.labels["peer"]
        title = canvas._title_rect("peer", canvas.tile_rect("peer"))
        self.assertLess(title.width(), QFontMetrics(theme.font(tokens.TYPE["body"], 650)).horizontalAdvance(name))
        canvas.mouseMoveEvent(self.mouse_event("MouseMove", canvas.tile_rect("peer").center()))
        self.assertEqual(canvas.toolTip(), name)
        self.assertIn(name, canvas.accessibleDescription())
        self.assertIn('Settings', canvas.accessibleDescription())


class TileResizePageQtTests(unittest.TestCase):
    def setUp(self):
        import test_crossing_page_parity as fixture

        fixture.CrossingPageParityTests.setUp(self)

    def _open_window(self):
        import test_crossing_page_parity as fixture

        fixture.CrossingPageParityTests._open_window(self)

    def tearDown(self):
        import test_crossing_page_parity as fixture

        fixture.CrossingPageParityTests._close_window(self)

    def _stop_patches(self):
        import test_crossing_page_parity as fixture

        fixture.CrossingPageParityTests._stop_patches(self)

    def test_map_help_and_more_tips_stay_the_same_when_profiles_turn_on(self):
        from core import crossing_state, ways

        window = self.window
        hint = window.atlas_canvas_hint
        self.assertEqual(hint.text(), ways.MAP_HELP)
        self.assertEqual(hint.toolTip(), ways.MAP_MORE_TIPS)
        window._design_peer_caps = lambda: {entry["id"]: {"layout", "profiles"} for entry in self.peers}
        self.assertTrue(window._profile_event(crossing_state.set_same_ways, True))
        self.assertTrue(window.atlas_canvas.profile_mode)
        self.assertEqual(hint.text(), ways.MAP_HELP)
        self.assertEqual(hint.toolTip(), ways.MAP_MORE_TIPS)

    def test_own_resize_reaches_the_existing_crossing_drop_handler(self):
        import app_config
        from core import crossing_state, ways

        window = self.window
        own = window._config.machine_id
        tiles = copy.deepcopy(window.atlas_canvas.tiles)
        tiles[own] = ways.resize_tile(tiles[own], max(tiles[own]["w"], tiles[own]["h"]) * 7 / 8)
        with mock.patch.object(crossing_state, "drop", wraps=crossing_state.drop) as drop:
            self.assertTrue(window._layout_dropped(tiles, own))
        drop.assert_called_once()
        self.assertEqual(drop.call_args.args[1][own], tiles[own])
        self.assertEqual(app_config.load_settings(self.path)["layout"][own], tiles[own])

    def test_own_move_is_still_rejected_by_the_existing_drop_handler(self):
        import app_config
        from core import crossing_state

        before = app_config.load_settings(self.path)
        own = self.window._config.machine_id
        tiles = copy.deepcopy(self.window.atlas_canvas.tiles)
        tiles[own]["x"] += 20
        with mock.patch.object(crossing_state, "drop", wraps=crossing_state.drop) as drop:
            self.assertFalse(self.window._layout_dropped(tiles, own))
        drop.assert_not_called()
        self.assertEqual(app_config.load_settings(self.path), before)


if __name__ == "__main__":
    unittest.main()
