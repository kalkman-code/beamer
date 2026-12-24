"""Exercise native editor decisions without importing either GUI toolkit."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from core import ways
from core.tests.app_methods import load_methods


class Point:
    def __init__(self, x=0, y=0):
        self.x, self.y = x, y

    def __sub__(self, other):
        return Point(self.x-other.x, self.y-other.y)

    def manhattanLength(self):
        return abs(self.x) + abs(self.y)


class NativeDisplayDragTests(unittest.TestCase):
    def mac(self):
        cursor = SimpleNamespace(set=Mock())
        appkit = SimpleNamespace(NSEventModifierFlagOption=1, NSCursor=SimpleNamespace(
            closedHandCursor=lambda: cursor, arrowCursor=lambda: cursor))
        cls = load_methods("mac_app/diagram.py", "AtlasCanvas",
                           ["mouseDown_", "mouseUp_", "_corner_hit", "_focus_tile"],
                           {"AppKit": appkit, "core_ways": ways})
        canvas = cls()
        canvas.advanced_edges = False
        canvas.easy_mode = True
        canvas.segment_drag = canvas.segment_press = None
        canvas.labels = {"own": "Main"}
        canvas.setAccessibilityLabel_ = Mock()
        canvas.window = lambda: SimpleNamespace(makeFirstResponder_=Mock())
        canvas.convertPoint_fromView_ = lambda point, view: point
        canvas._resize_hit = lambda point: None
        canvas._third_hit = lambda point: None
        canvas._recentre_hit = lambda point: False
        canvas.tile_at = lambda point: "peer"
        canvas.display_at = lambda point: ("own", "one")
        canvas._cycle_hit = lambda key, point: False
        canvas.own_id = canvas.fixed_machine_id = "own"
        canvas.machine_picker = canvas.read_only = False
        canvas.paint_mode = False
        canvas.erase_mode = False
        canvas.clear_mode = False
        canvas.reset_mode = False
        canvas.selected = None
        canvas.paint_drag = None
        canvas.tiles = {"own": {"x": 0, "y": 0, "w": 100, "h": 100}}
        canvas.states = {}
        canvas._map = lambda: ({"own": (0, 0, 100, 100)}, 1)
        canvas._stop_tile_animations = Mock()
        canvas._draw = Mock()
        canvas.on_select = Mock()
        canvas.select_tile = Mock()
        canvas.on_layout_change = Mock()
        canvas.dragging = canvas.third_pressed = None
        canvas._locked = lambda machine, display: False
        return canvas

    @staticmethod
    def mac_event():
        return SimpleNamespace(locationInWindow=lambda: Point(50, 50), clickCount=lambda: 1,
                               modifierFlags=lambda: 0)

    def test_mac_plain_own_display_drag_wins_over_nominal_peer(self):
        canvas = self.mac()
        canvas.mouseDown_(self.mac_event())
        self.assertEqual(canvas.selected, "own")
        canvas.setAccessibilityLabel_.assert_called_once_with("Selected computer: Main")
        self.assertEqual(canvas.dragging["key"], "own")
        self.assertEqual(canvas.dragging["display"], "one")

    def test_mac_profile_own_display_can_drag_without_switching_picture(self):
        canvas = self.mac()
        canvas.machine_picker = True
        canvas.mouseDown_(self.mac_event())
        self.assertEqual(canvas.dragging["display"], "one")
        canvas.on_select.assert_not_called()

    def test_mac_read_only_display_does_not_drag(self):
        canvas = self.mac()
        canvas.read_only = True
        canvas.mouseDown_(self.mac_event())
        self.assertIsNone(canvas.dragging)

    def test_mac_profile_display_click_selects_on_release(self):
        canvas = self.mac()
        canvas.machine_picker = True
        canvas.mouseDown_(self.mac_event())
        canvas.mouseUp_(self.mac_event())
        canvas.select_tile.assert_called_once_with("own")
        canvas.on_layout_change.assert_not_called()

    def test_mac_shelved_display_does_not_drag(self):
        canvas = self.mac()
        canvas.states = {"own": {"shelved": True}}
        canvas.mouseDown_(self.mac_event())
        self.assertIsNone(canvas.dragging)

    def test_mac_profile_inactive_machine_remains_selectable(self):
        canvas = self.mac()
        canvas.machine_picker = True
        canvas.states = {"own": {"dormant": True}}
        canvas.mouseDown_(self.mac_event())
        self.assertIsNone(canvas.dragging)
        canvas.on_select.assert_called_once_with("own")

    def test_mac_plain_peer_display_drag(self):
        canvas = self.mac()
        canvas.own_id = canvas.fixed_machine_id = "local"
        canvas.mouseDown_(self.mac_event())
        self.assertEqual(canvas.dragging["display"], "one")

    def test_mac_display_release_snaps_and_saves_own_offset(self):
        canvas = self.mac()
        self.snap_layout(canvas)
        canvas.snap_radius_for_scale = lambda scale: 12 / scale
        canvas.dragging = {"key": "own", "display": "one", "moved": True, "scale": 2}
        canvas.mouseUp_(self.mac_event())
        # A lone display snaps by moving its computer, never apart from its labelled frame.
        self.assertNotIn("display_offsets", canvas.tiles["own"])
        self.assertEqual((canvas.tiles["own"]["x"], canvas.tiles["own"]["y"]), (4, 0))
        self.assertEqual(canvas.tiles["peer"]["x"], 104)
        canvas.on_layout_change.assert_called_once_with(canvas.tiles, "own", snap=False)

    @staticmethod
    def snap_layout(canvas):
        canvas.tiles = {"own": {"x": 0, "y": 0, "w": 100, "h": 100,
                                "displays": {"one": {"x": 0, "y": 0, "w": 100, "h": 100}}},
                        "peer": {"x": 104, "y": 0, "w": 100, "h": 100}}

    def win(self):
        qt = SimpleNamespace(MouseButton=SimpleNamespace(LeftButton=1),
                             KeyboardModifier=SimpleNamespace(AltModifier=1),
                             FocusReason=SimpleNamespace(MouseFocusReason=1),
                             CursorShape=SimpleNamespace(ArrowCursor=1))
        cls = load_methods("win_app/diagram.py", "AtlasCanvas",
                           ["mousePressEvent", "mouseReleaseEvent", "_selection_message", "_set_description"],
                           {"Qt": qt, "QPointF": lambda point: point,
                            "OTHER": "Other computer", "RESIZE_HELP": "Resize help", "trc": lambda _context, message: message,
                            "motion": SimpleNamespace(stop=Mock()), "ways": ways})
        canvas = cls()
        canvas.advanced_edges = False
        canvas.easy_mode = True
        canvas._segment_drag = canvas._segment_press = None
        canvas.labels = {"own": "Main"}
        canvas.setAccessibleDescription = Mock()
        canvas._kept_edges = lambda: []
        canvas._resize_at = canvas._third_at = lambda point: None
        canvas._shows_cycle = lambda peer: False
        canvas.profile_mode = canvas.read_only = False
        canvas.paint_mode = canvas.erase_mode = canvas.clear_mode = canvas.reset_mode = False
        canvas.shelf_ids = set()
        canvas.display_at = lambda point: ("own", "one")
        canvas._own_id = lambda: "own"
        canvas.tiles = {"own": {"x": 0, "y": 0, "w": 100, "h": 100}}
        canvas.tile_rect = lambda peer: SimpleNamespace(contains=lambda point: True)
        canvas.setFocus = canvas.setCursor = canvas.update = Mock()
        canvas.on_select = canvas.on_edit_machine = Mock()
        canvas._drag = canvas._profile_press = canvas._third_press = None
        canvas._resizing = canvas._split_on_release = canvas._group_on_release = False
        canvas._drag_display = None
        canvas._scale = 2
        canvas._locked = lambda machine, display: False
        return canvas

    @staticmethod
    def win_event():
        return SimpleNamespace(position=lambda: Point(50, 50), button=lambda: 1,
                               modifiers=lambda: 0, accept=Mock())

    def test_win_plain_own_display_drag(self):
        canvas = self.win()
        canvas.mousePressEvent(self.win_event())
        canvas.setAccessibleDescription.assert_called_once_with("Selected computer: Main; Resize help")
        self.assertEqual(canvas._drag, "own")
        self.assertEqual(canvas._drag_display, "one")

    def test_win_profile_own_display_drag_defers_selection(self):
        canvas = self.win()
        canvas.profile_mode = True
        canvas.mousePressEvent(self.win_event())
        self.assertEqual(canvas._drag_display, "one")
        canvas.on_edit_machine.assert_not_called()

    def test_win_read_only_display_does_not_drag(self):
        canvas = self.win()
        canvas.read_only = True
        canvas.mousePressEvent(self.win_event())
        self.assertIsNone(canvas._drag)

    def test_win_plain_peer_display_drag(self):
        canvas = self.win()
        canvas._own_id = lambda: "local"
        canvas.mousePressEvent(self.win_event())
        self.assertEqual(canvas._drag_display, "one")

    def test_win_profile_display_click_selects_on_release(self):
        canvas = self.win()
        canvas.profile_mode = True
        canvas._geometry = Mock()
        canvas.mousePressEvent(self.win_event())
        canvas.mouseReleaseEvent(self.win_event())
        canvas.on_edit_machine.assert_called_once_with("own")

    def test_win_profile_monitor_hit_beats_other_nominal_box(self):
        canvas = self.win()
        canvas.profile_mode = True
        canvas.tiles["peer"] = dict(canvas.tiles["own"])
        canvas.mousePressEvent(self.win_event())
        self.assertEqual(canvas._profile_press, "own")
        self.assertEqual(canvas._drag, "own")

    def test_win_shelved_profile_display_does_not_drag(self):
        canvas = self.win()
        canvas.profile_mode = True
        canvas.shelf_ids = {"own"}
        canvas.mousePressEvent(self.win_event())
        self.assertIsNone(canvas._drag)

    def test_win_display_release_snaps_before_commit(self):
        canvas = self.win()
        self.snap_layout(canvas)
        canvas._drag = "own"
        canvas._drag_display = "one"
        canvas._dragged_display = True
        canvas.snap_preview = lambda: None
        canvas._commit_tile = Mock()
        canvas.mouseReleaseEvent(self.win_event())
        # A lone display snaps by moving its computer, never apart from its labelled frame.
        self.assertNotIn("display_offsets", canvas.tiles["own"])
        self.assertEqual((canvas.tiles["own"]["x"], canvas.tiles["own"]["y"]), (4, 0))
        self.assertEqual(canvas.tiles["peer"]["x"], 104)
        canvas._commit_tile.assert_called_once_with("own")


if __name__ == "__main__":
    unittest.main()
