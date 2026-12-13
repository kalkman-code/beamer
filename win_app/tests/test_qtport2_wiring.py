"""Map-led Crossing wiring without desktop capture or native activation."""

import unittest
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT), str(Path(__file__).parent)]

from core import desk_zones
import test_winzone as fixture


class QtPort2Wiring(unittest.TestCase):
    setUpClass = classmethod(fixture.WinzoneTests.setUpClass.__func__)
    settle = fixture.WinzoneTests.settle
    close_window = fixture.WinzoneTests.close_window

    def setUp(self):
        if self._testMethodName == "test_arranging_after_paint_restores_spatial_dragging":
            self.enterContext(mock.patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True))
        fixture.WinzoneTests.setUp(self)

    def test_draw_stays_on_edge_canvas_and_arrangement_stays_closed_on_resize(self):
        window = self.window
        window.crossing_page.show_advanced_edges(True)
        with mock.patch.object(window, "_ledger_draw") as capture:
            window.crossing_tool_buttons["draw"].click()
        capture.assert_not_called()
        self.assertEqual(window.crossing_zone_editor.canvas.tool, "draw")
        self.assertTrue(window.crossing_page.showing_advanced_edges)
        for height in (480, 900, 480, 900):
            window.resize(640, height)
            self.settle()
            self.assertTrue(window.crossing_page.showing_advanced_edges)

    def test_clear_removes_selected_display_notch_without_removing_other_display(self):
        window = self.window
        window._select_crossing_computer(self.own)
        editor = window.crossing_zone_editor
        document = desk_zones.normalise(None)
        document["notches"] = [
            {"computer": self.own, "display": "1", "job": {"kind": "cross", "target": self.peer}},
            {"computer": self.own, "display": "2", "job": {"kind": "cross", "target": self.peer}},
        ]
        self.assertTrue(window._save_zone_document(document))
        editor.clear_display()
        remaining = editor._document(window._profile_settings())
        self.assertEqual([item["display"] for item in remaining["notches"]], ["2"])

    def test_arranging_after_paint_restores_spatial_dragging(self):
        window = self.window
        window.crossing_page.show_advanced_edges(True)
        window.crossing_tool_buttons["reset"].click()
        window.crossing_page.show_advanced_edges(False)
        self.assertFalse(window.crossing_zone_editor.isVisible())
        self.assertTrue(window.atlas_canvas.isVisible())
        window.crossing_page.show_advanced_edges(True)
        self.assertTrue(window.crossing_zone_editor.isVisible())
        self.assertFalse(window.atlas_canvas.isVisible())

    def test_occupied_wrap_rejects_save_and_sides_allow_recovery(self):
        window = self.window
        window._select_crossing_computer(self.own)
        document = desk_zones.normalise(None)
        document["zones"] = [
            {"id": side, "computer": self.own, "display": "1",
             "path": [{"side": side, "span": [0.0, 1.0]}], "job": None}
            for side in ("left", "right")
        ]
        self.assertTrue(window._save_zone_document(document))
        window._reflect_local_wrap(window._profile_settings(), {"one_computer": True, "shortcut_only": False})
        self.assertFalse(window.crossing_wrap_switch.isEnabled())
        self.assertFalse(window.crossing_wrap_note.isHidden())
        with mock.patch.object(window, "_save_zone_document") as save:
            window._write_local_wrap(True, "horizontal")
        save.assert_not_called()
        self.assertTrue(all(button.isEnabled() for button in window.crossing_wrap_sides.values()))
        window._set_local_wrap_sides("vertical")
        self.assertTrue(window.crossing_wrap_switch.isEnabled())

    def test_runtime_routes_are_masked_before_the_editor_reads_them(self):
        window = self.window
        document = desk_zones.normalise(None)
        document["zones"] = [{"id": "hold", "computer": self.own, "display": "1",
            "path": [{"side": "right", "span": [0.0, 0.5]}], "job": None}]
        self.assertTrue(window._save_zone_document(document))
        settings = dict(window._profile_settings(), zones=[
            {"peer": self.peer, "kind": "edge", "side": "right", "display": "1"}])
        with mock.patch.object(window, "_profile_settings", return_value=settings):
            context = window._zone_editor_context()
        self.assertEqual(context["runtime_zones"][0]["contact_span"], [0.5, 1.0])


if __name__ == "__main__":
    unittest.main()
