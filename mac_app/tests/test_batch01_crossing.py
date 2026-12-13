"""Batch 01 Crossing profile, offline map, lock, Reset and corner acceptance."""

import copy
import unittest
from unittest.mock import patch

import AppKit
import test_crossmap as fixture
from core import desk_zones, feature_flags, ways


class Batch01Crossing(fixture.Crossmap):

    def desk(self):
        from test_profiles_page import ProfilePage
        control = ProfilePage.desk(self, enabled=True)
        control.window.setFrame_display_(((100000, 100000), (1000, 900)), False)
        fixture.settle(control.window)
        return control

    def test_profile_row_precedes_crossing_on_overview_and_starts_with_desk(self):
        control = self.desk()
        control._select_page("overview")
        fixture.settle(control.window)
        page = control.overview_page
        document = control.pages["overview"].documentView()
        frame = lambda view: view.convertRect_toView_(view.bounds(), document)
        self.assertLess(frame(page.groups["profile"]).origin.y, frame(page.groups["crossing"]).origin.y)
        self.assertFalse(page.profile_chips.isHiddenOrHasHiddenAncestor())
        self.assertEqual(dict(page.profile_choices)[page.active_profile], "Desk")
        self.assertTrue(page.profile_chips.isDescendantOf_(page.rows["profile"]))
        self.assertEqual(page.profile_manage.title, "Manage profiles")

    @patch.object(feature_flags, "LEGACY_ZONE_EDITOR_ENABLED", True)
    def test_offline_paired_peer_has_a_tile_and_remains_selectable(self):
        control = self.desk()
        peer = fixture.BEE
        control.atlas_canvas.states.setdefault(peer, {})["linked"] = False
        surface = control.edge_canvas
        self.assertIs(surface.window(), control.window)
        frame = next(rect for computer, _display, _label, rect in surface.map_frames() if computer == peer)
        self.click(surface, (frame[0] + frame[2] / 2, frame[1] + frame[3] / 2))
        self.assertEqual(surface.computer, peer)

    @patch.object(feature_flags, "LEGACY_ZONE_EDITOR_ENABLED", True)
    def test_a_screen_padlock_locks_only_that_screen_and_a_paint_stroke_does_not_change_it(self):
        from core import profiles
        control = self.build_map(2, displays=2)
        canvas = control.edge_canvas
        self.assertIs(canvas.window(), control.window)
        self.assertFalse(hasattr(control, "crossing_lock_button"), "the map-wide Lock button is gone")
        own = (canvas.computer, canvas.display)
        peer_screen = next((computer, display) for computer, display, _label, _rect in canvas.map_frames()
                           if computer == canvas.computer and display != canvas.display)
        self.assertEqual(set(canvas.padlocks), {row[:2] for row in canvas.map_frames()})
        padlock = canvas.padlocks[own]
        self.assertEqual(padlock.accessibilityLabel(), "Lock Screen 1 on This Mac")
        self.assertIn("cannot change", padlock.toolTip())
        before = copy.deepcopy(control._local_zone_document())
        padlock.performClick_(None)
        fixture.settle(control.window)
        settings = control.settings_store.current()
        self.assertTrue(profiles.screen_locked(settings, *own))
        self.assertFalse(profiles.screen_locked(settings, *peer_screen))
        self.assertNotIn("crossing_map_locked", settings)
        self.assertEqual(padlock.accessibilityLabel(), "Unlock Screen 1 on This Mac")
        for tool in ("clear", "reset", "draw"):
            value, cell, _words = next(row for row in control.crossing_tool.cells if row[0] == tool)
            self.assertFalse(cell.enabled, value)
        self.assertEqual(canvas.tool, "select")
        rect = canvas.screen_rect()
        self.click(canvas, (rect[0], rect[1] + rect[3] / 2))
        self.stroke([(rect[0], rect[1] + rect[3] * .2), (rect[0], rect[1] + rect[3] * .8)])
        self.assertEqual(control._local_zone_document(), before)
        peer = control.settings_store.current()["peers"][0]["id"]
        control._ledger_draw(peer)
        self.assertIsNone(getattr(control, "draw_overlay", None))
        self.assertTrue(control.crossing_ledger.rows[peer].draw_button.isHidden())
        # The Mac's other screen stays editable while this one is locked.
        frame = next(row[3] for row in canvas.map_frames() if row[:2] == peer_screen)
        self.click(canvas, (frame[0] + frame[2] / 2, frame[1] + frame[3] / 2))
        self.assertEqual((canvas.computer, canvas.display), peer_screen)
        self.assertFalse(canvas.locked)
        self.assertTrue(next(row[1] for row in control.crossing_tool.cells if row[0] == "reset").enabled)
        self.assertEqual(canvas.padlocks[own].accessibilityLabel(), "Unlock Screen 1 on This Mac")
        canvas.padlocks[own].performClick_(None)
        self.assertFalse(profiles.screen_locked(control.settings_store.current(), *own))

    def test_reset_keeps_clear_id_and_corner_click_updates_the_saved_ledger_both_ways(self):
        control = self.build_map(2)
        control.atlas_canvas.set_easy_mode(False)
        reset = next(row[1] for row in control.crossing_tool.cells if row[0] == "reset")
        self.assertEqual(reset.accessibilityLabel(), "Reset")
        self.assertIn("default automatic crossings", reset.accessibilityHelp())
        peer = control.settings_store.current()["peers"][0]["id"]
        control._atlas_selected(peer)
        frames, _scale = control.atlas_canvas._map()
        x, y, width, _height = frames[control.own_id()]
        point = (x + width, y)
        self.assertEqual(control.atlas_canvas._corner_hit(AppKit.NSMakePoint(*point)), (peer, "top_right"))
        for enabled in (True, False):
            self.click(control.atlas_canvas, point)
            settings = control.settings_store.current()
            ways_state = ways.ways(settings, peer)
            self.assertEqual("top_right" in ways_state["corners"], enabled)
            row = control.crossing_ledger.rows[peer]
            self.assertEqual(row.corner_buttons["top_right"].kind == "on", enabled)


def load_tests(loader, _tests, _pattern):
    names = [name for name in vars(Batch01Crossing) if name.startswith("test_")]
    return unittest.TestSuite(Batch01Crossing(name) for name in names)


if __name__ == "__main__":
    unittest.main()
