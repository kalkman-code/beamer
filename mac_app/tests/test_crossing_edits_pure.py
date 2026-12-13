"""Mac crossing defaults and edit feedback without a window server."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from config import Config, DEFAULT_CROSSING
from core import crossing_resistance, crossing_state, drawn, edge_segments, screen_options, ways
from core.tests.app_methods import load_methods
from settings_store import editable_default_config


Window = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow",
                      ["_split_edge_segment", "_resize_edge_boundary",
                       "_merge_edge_boundary", "_reset_edge_segments"],
                      dict(crossing_state=crossing_state))
Canvas = load_methods("mac_app/diagram.py", "AtlasCanvas", ["keyDown_", "_nudge_handle"],
                      dict(edge_segments=edge_segments, drawn=drawn, core_ways=ways,
                           AppKit=SimpleNamespace(NSEventModifierFlagOption=1, NSEventModifierFlagShift=2)))
Bar = load_methods("mac_app/grouped_crossing_pages.py", "SegmentControlsBar",
                   ["_merge_clicked", "_reset_clicked"], {})


class CrossingEditTests(TestCase):
    def test_configs_own_their_local_screen_defaults(self):
        first = Config("", 1, "").crossing
        second = editable_default_config().crossing
        first[crossing_resistance.KEY]["distances"]["pair"] = 60
        first[screen_options.LANDING]["0"] = "always"
        for untouched in (second, DEFAULT_CROSSING):
            self.assertEqual(untouched[crossing_resistance.KEY], crossing_resistance.normalise(None))
            self.assertEqual(untouched[screen_options.LANDING], {})

    def setUp(self):
        window = self.window = Window()
        canvas = self.canvas = window.atlas_canvas = Canvas()
        window._editing_other = lambda: False
        window._segment_edge_context = lambda *_: ("here", [], None, None)
        window._profile_event = Mock(return_value={"accepted": False, "reason": "invalid_zones"})
        canvas.advanced_edges = canvas.easy_mode = True
        canvas.read_only = canvas.clear_mode = False
        canvas.own_id = "here"
        canvas._locked = lambda *_: False
        canvas._segments_for_edge = lambda *_: [{"span": [0, .5]}, {"span": [.5, 1]}]
        canvas.on_segment_merge = window._merge_edge_boundary
        canvas.on_segment_resize = window._resize_edge_boundary
        canvas.on_segment_split = window._split_edge_segment
        canvas.set_segment_focus = Mock()
        canvas.announce = Mock()

    def test_rejected_keyboard_edits_keep_focus_and_do_not_announce_success(self):
        for kind, code in (("segment", 1), ("segment", 51), ("handle", 51), ("handle", 125)):
            with self.subTest(kind=kind, code=code):
                self.canvas.segment_focus = (kind, "0", "right", 0)
                self.canvas.keyDown_(SimpleNamespace(keyCode=lambda: code, modifierFlags=lambda: 0))
                self.canvas.announce.assert_not_called()
                self.canvas.set_segment_focus.assert_not_called()
        self.assertEqual(self.window._profile_event.call_count, 4)

    def test_accepted_keyboard_merge_moves_focus_and_announces_once(self):
        self.window._profile_event.return_value = {"accepted": True}
        self.canvas.segment_focus = ("handle", "0", "right", 0)
        self.canvas.keyDown_(SimpleNamespace(keyCode=lambda: 51, modifierFlags=lambda: 0))
        self.canvas.set_segment_focus.assert_called_once_with(("segment", "0", "right", 0))
        self.canvas.announce.assert_called_once()

    def test_failed_merge_and_reset_keep_selected_segment(self):
        bar = Bar()
        bar.owner = self.window
        bar.selected_edge = ("0", "right")
        bar._seg_count, bar.selected_index = 2, 1
        for outcome in ({"accepted": False}, None):
            self.window._profile_event.return_value = outcome
            bar._merge_clicked()
            self.assertEqual(bar.selected_index, 1)
            bar._reset_clicked()
            self.assertEqual(bar.selected_index, 1)
            self.assertFalse(self.window._reset_edge_segments("0", "right"))
