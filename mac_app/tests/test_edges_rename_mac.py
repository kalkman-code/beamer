"""Mac (AppKit) tests for granular Advanced edges and per-screen monitor renaming."""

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
import easy_edge_popover
from core import crossing_state, desk_zones, edge_segments, feature_flags, profiles
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from test_crossing_page_machines import BEE, SEA, Page, token
from wake import WakingController


class EdgesAndRenameMacTests(Page):
    def setUp(self):
        super().setUp()
        capture = mock.patch.object(WakingController, "start_input_capture")
        capture.start()
        self.addCleanup(capture.stop)

    def _window(self):
        window = self.build([
            (BEE, token(100), "Studio PC", {"side": "right"}),
            (SEA, token(150), "Mac Mini", {"side": "left"}),
        ])
        window._select_page("crossing")
        window.window.contentView().layoutSubtreeIfNeeded()
        return window

    def test_advanced_edges_switch_is_on_map_off_by_default_and_toggles_segments(self):
        window = self._window()
        page = window.crossing_page
        canvas = window.atlas_canvas

        self.assertFalse(page.advanced_edges_switch.value)
        self.assertFalse(page.advanced_edges_row.view.isHidden())
        self.assertFalse(canvas.advanced_edges)
        self.assertTrue(page.segment_bar.view.isHidden())

        # Toggle Advanced edges ON -> granular segments & controls appear directly on the map.
        window._toggle_advanced_edges(True)
        window.window.contentView().layoutSubtreeIfNeeded()
        self.assertTrue(page.advanced_edges_switch.value)
        self.assertTrue(canvas.advanced_edges)
        self.assertFalse(page.segment_bar.view.isHidden())

        # Split right edge into 3 segments: Crosses, Action (with flag on), Blocked.
        self.assertTrue(window._split_edge_segment("0", "right", 0.35))
        self.assertTrue(window._split_edge_segment("0", "right", 0.70))
        segs = canvas._segments_for_edge("0", "right")
        self.assertEqual([s["span"] for s in segs], [[0.0, 0.35], [0.35, 0.7], [0.7, 1.0]])

        # Open segment popover on middle segment: no Paint item, has Action items when flag on.
        anchor = AppKit.NSMakeRect(200, 120, 8, 8)
        with mock.patch.object(feature_flags, "EDGE_ACTIONS_ENABLED", True):
            window._open_segment_popover("0", "right", 1, segs[1], anchor)
            pop = window._easy_edge_popover
            self.assertNotIn("paint", pop.item_buttons)
            self.assertIn("next", pop.item_buttons)
            self.assertIn("wrap", pop.item_buttons)
            self.assertIn("hold", pop.item_buttons)
            pop.item_buttons["next"].view.performClick_(None)

        # Set bottom segment to Blocked.
        segs = canvas._segments_for_edge("0", "right")
        window._open_segment_popover("0", "right", 2, segs[2], anchor)
        window._easy_edge_popover.item_buttons["hold"].view.performClick_(None)

        segs = canvas._segments_for_edge("0", "right")
        self.assertEqual([s["kind"] for s in segs], ["cross", "action", "blocked"])

        # With EDGE_ACTIONS_ENABLED=False, Action items are hidden from the segment popover.
        with mock.patch.object(feature_flags, "EDGE_ACTIONS_ENABLED", False):
            window._open_segment_popover("0", "right", 1, segs[1], anchor)
            pop = window._easy_edge_popover
            self.assertNotIn("next", pop.item_buttons)
            self.assertNotIn("wrap", pop.item_buttons)
            self.assertIn("hold", pop.item_buttons)
            self.assertIn(f"peer:{BEE}", pop.item_buttons)
            pop.close()

        # Resize boundary 0 to 0.45 and check drag handle cache + accessibility children.
        self.assertTrue(window._resize_edge_boundary("0", "right", 0, 0.45))
        canvas._draw(False)
        segs = canvas._segments_for_edge("0", "right")
        self.assertEqual(segs[0]["span"], [0.0, 0.45])
        self.assertEqual(len(canvas._segment_hit_cache["handles"]), 2)
        a11y_kinds = {el.kind for el in canvas.accessibilityChildren() if hasattr(el, "kind")}
        self.assertIn("segment", a11y_kinds)
        self.assertIn("segment_handle", a11y_kinds)

        # Keyboard nudge on handle 0 moves boundary forward by 5% -> 50%.
        canvas._nudge_handle(("0", "right", 0), edge_segments.SNAP_STEP)
        segs = canvas._segments_for_edge("0", "right")
        self.assertEqual(segs[0]["span"], [0.0, 0.5])
        self.assertIn("50%", canvas.last_announcement)

        # Merge boundary 1 reduces segments from 3 to 2.
        self.assertTrue(window._merge_edge_boundary("0", "right", 1))
        segs = canvas._segments_for_edge("0", "right")
        self.assertEqual(len(segs), 2)

    def test_profile_change_cancels_an_open_rename(self):
        window = self._window()
        editor = window.crossing_page.screen_editor
        own = window.own_id()
        editor.begin_rename(own, "0")
        editor.rename_field.setStringValue_("Name from previous desk")
        self.assertFalse(editor.rename_row.isHidden())
        before = self.store.current()
        created = crossing_state.new_profile(before, "Other desk", platform="mac")["settings"]
        other = next(pid for pid in created["crossing_desk"]["profiles"]
                     if pid not in before["crossing_desk"]["profiles"])
        switched = crossing_state.switch_profile(created, other, platform="mac")["settings"]
        self.assertEqual(profiles.active_id(switched), other)
        self.store.save_settings(switched)
        editor.rename_save.view.performClick_(None)
        self.assertTrue(editor.rename_row.isHidden())
        self.assertEqual(profiles.screen_name(self.store.current(), own, "0"), "")

    def test_open_rename_follows_the_display_when_the_os_reuses_its_index(self):
        window = self._window()
        editor = window.crossing_page.screen_editor
        own = window.own_id()
        saved = self.store.current()
        saved["layout"][own]["displays"] = {
            "0": {"x": 0, "y": 0, "w": 2560, "h": 1440, "stable_id": "mac:studio"},
        }
        self.store.save_settings(saved)
        window._show_arrangement()
        window.refresh()
        editor.begin_rename(own, "0")
        editor.rename_field.setStringValue_("Studio Display")

        # A second screen connects before Save. The new layout has reached
        # the store but its notification has not yet refreshed the map.
        saved = self.store.current()
        displays = saved["layout"][own]["displays"]
        displays["1"] = displays.pop("0")
        displays["0"] = {"x": 2560, "y": 0, "w": 1920, "h": 1080, "stable_id": "mac:other"}
        self.store.save_settings(saved)
        editor.rename_save.view.performClick_(None)
        self.assertEqual(profiles.screen_name(self.store.current(), own, "1"), "Studio Display")
        self.assertEqual(profiles.screen_name(self.store.current(), own, "0"), "")

    def test_rename_monitor_from_resolution_row_and_context_menu_updates_map_and_menus(self):
        window = self._window()
        page = window.crossing_page
        canvas = window.atlas_canvas
        own = window.own_id()

        # Give own screen a stable display ID.
        settings = self.store.current()
        settings["layout"][own]["displays"] = {
            "0": {"x": 0, "y": 0, "w": 2560, "h": 1440, "stable_id": "mac:studio-27"},
        }
        self.store.save_settings(settings)
        window._show_arrangement()
        window.refresh()

        # Right-click menu exposes Rename… and Lock position.
        menu = easy_edge_popover.build_tile_context_menu(
            canvas,
            machine_label="This Mac",
            screen_label="",
            locked=False,
            multi_screen=False,
            has_custom_name=False,
            can_toggle_lock=True,
            on_toggle_lock=lambda: None,
            can_rename=True,
            on_rename=lambda: window._begin_screen_rename(own, "0"),
        )
        titles = [str(menu.itemAtIndex_(i).title()) for i in range(menu.numberOfItems())]
        self.assertIn("Rename…", titles)

        # Trigger rename via Resolution row (ScreenEditor).
        editor = page.screen_editor
        editor.select(own, "0")
        self.assertFalse(editor.rename_button.view.isHidden())
        editor.rename_button.view.performClick_(None)
        self.assertFalse(editor.rename_row.isHidden())
        editor.rename_field.setStringValue_("Studio Display")
        editor.rename_save.view.performClick_(None)

        # Saved in profile keyed by stable display ID.
        saved = self.store.current()
        pid = profiles.active_id(saved)
        self.assertEqual(
            saved["crossing_desk"]["profiles"][pid]["screen_name_registers"][own]["mac:studio-27"]["value"],
            "Studio Display",
        )
        # Shown on the map, in Resolution caption, in Edge menu, and in "Lock position of <name>".
        self.assertEqual(canvas.screen_names.get((own, "0")), "Studio Display")
        self.assertEqual(str(canvas.state_for_tile[own].string()), "Studio Display")
        self.assertIn("Studio Display", editor.caption.text)

        anchor = AppKit.NSMakeRect(200, 120, 8, 8)
        window._open_easy_edge_popover("0", "edge", "right", "whole", anchor)
        pop = window._easy_edge_popover
        self.assertIn("Studio Display", pop.title_label.text)
        self.assertEqual(pop.item_buttons["lock"].label.text, "Lock position of Studio Display")
        pop.close()

        menu_named = easy_edge_popover.build_tile_context_menu(
            canvas,
            machine_label="This Mac",
            screen_label="Studio Display",
            locked=False,
            multi_screen=False,
            has_custom_name=True,
            can_toggle_lock=True,
            on_toggle_lock=lambda: None,
            can_rename=True,
            on_rename=lambda: None,
        )
        self.assertEqual(str(menu_named.itemAtIndex_(0).title()), "Lock position of Studio Display")

        # Empty name clears back to "Screen 1".
        editor.begin_rename(own, "0")
        editor.rename_field.setStringValue_("   ")
        editor.rename_save.view.performClick_(None)
        self.assertEqual(profiles.screen_name(self.store.current(), own, "0"), "")
        self.assertEqual(str(canvas.state_for_tile[own].string()), "Screen 1")
        self.assertIn("Screen 1", editor.caption.text)


if __name__ == "__main__":
    unittest.main()
