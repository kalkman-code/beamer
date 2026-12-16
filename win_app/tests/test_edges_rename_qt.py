"""Qt (Windows & Linux) tests for granular Advanced edges and per-screen monitor renaming."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

import app_config
import diagram
import easy_edge_popover
import test_crossing_page_parity as parity
from core import crossing_state, edge_segments, feature_flags, profiles
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class EdgesAndRenameQtTests(unittest.TestCase):
    setUp = parity.CrossingPageParityTests.setUp
    tearDown = parity.CrossingPageParityTests.tearDown
    _open_window = parity.CrossingPageParityTests._open_window
    _close_window = parity.CrossingPageParityTests._close_window
    _stop_patches = parity.CrossingPageParityTests._stop_patches

    def _reset_to_easy_defaults(self):
        for peer, side in ((self.peers[0]["id"], "right"), (self.peers[1]["id"], "left")):
            app_config.set_ways(self.path, peer, side=side, methods=["edge"],
                                parts=["start", "middle", "end"], corner="top_left")
        self.window._read_crossing()
        self.window._reflect_ways()
        self.window.crossing_page.refresh_states()
        parity.settle(self.window)

    def test_advanced_edges_switch_on_map_splits_resizes_merges_and_flags_actions(self):
        self._reset_to_easy_defaults()
        window = self.window
        page = window.crossing_page
        canvas = window.atlas_canvas
        peer_right = self.peers[0]["id"]

        self.assertFalse(page.advanced_edges_switch.isChecked())
        self.assertTrue(page.sections["map"][0].isAncestorOf(page.advanced_edges_switch))
        self.assertFalse(canvas.advanced_edges)
        self.assertTrue(page.segment_bar.isHidden())

        # Toggle Advanced edges ON -> granular segments & controls appear directly on the map.
        window._toggle_advanced_edges(True)
        parity.settle(window)
        self.assertTrue(page.advanced_edges_switch.isChecked())
        self.assertTrue(canvas.advanced_edges)
        self.assertTrue(page.segment_bar.isVisibleTo(page))

        # Split right edge into 3 segments: Crosses, Action (flag on), Blocked.
        self.assertTrue(window._split_edge_segment("0", "right", 0.35))
        self.assertTrue(window._split_edge_segment("0", "right", 0.70))
        parity.settle(window)
        segs = canvas._segments_for("0", "right")
        self.assertEqual([s["span"] for s in segs], [[0.0, 0.35], [0.35, 0.7], [0.7, 1.0]])

        # Segment popover with EDGE_ACTIONS_ENABLED=True shows Action choices and no Paint item.
        with mock.patch.object(feature_flags, "EDGE_ACTIONS_ENABLED", True):
            window._open_segment_popover("0", "right", 1, QPoint(240, 180))
            pop = window._easy_edge_popover
            self.assertNotIn("paint", pop.item_buttons)
            self.assertIn("next", pop.item_buttons)
            self.assertIn("wrap", pop.item_buttons)
            self.assertIn("hold", pop.item_buttons)
            pop.item_buttons["next"].click()
            parity.settle(window)

        # Set bottom segment to Blocked.
        window._open_segment_popover("0", "right", 2, QPoint(240, 200))
        window._easy_edge_popover.item_buttons["hold"].click()
        parity.settle(window)

        segs = canvas._segments_for("0", "right")
        self.assertEqual([s["kind"] for s in segs], ["cross", "action", "blocked"])

        # With EDGE_ACTIONS_ENABLED=False, Action items are hidden from segment popover & legend.
        with mock.patch.object(feature_flags, "EDGE_ACTIONS_ENABLED", False):
            page.refresh_states()
            self.assertTrue(page.action_legend_item.isHidden())
            window._open_segment_popover("0", "right", 1, QPoint(240, 180))
            pop = window._easy_edge_popover
            self.assertNotIn("next", pop.item_buttons)
            self.assertNotIn("wrap", pop.item_buttons)
            self.assertIn("hold", pop.item_buttons)
            self.assertIn(f"peer:{peer_right}", pop.item_buttons)
            pop.close()

        # Paint canvas and verify drag handles are cached & interactive.
        image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        canvas.render(image)
        handles = [h for h in canvas._segment_hit_cache["handles"] if h["side"] == "right"]
        self.assertEqual(len(handles), 2)

        # Keyboard mode: press E to focus segment, Tab/Right to handle, Down to nudge +5%.
        canvas.setFocus()
        canvas.set_segment_focus(("handle", "0", "right", 0))
        QTest.keyClick(canvas, Qt.Key.Key_Down)
        parity.settle(window)
        segs = canvas._segments_for("0", "right")
        self.assertEqual(segs[0]["span"], [0.0, 0.4])

        # Keyboard Shift+Down nudges by fine 1% step -> 41%.
        QTest.keyClick(canvas, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
        parity.settle(window)
        segs = canvas._segments_for("0", "right")
        self.assertEqual(segs[0]["span"], [0.0, 0.41])

        # SegmentControlsBar nudge +5% / merge / reset also work.
        self.assertTrue(window._merge_edge_boundary("0", "right", 1))
        parity.settle(window)
        self.assertEqual(len(canvas._segments_for("0", "right")), 2)

        # Escape exits segment focus cleanly.
        QTest.keyClick(canvas, Qt.Key.Key_Escape)
        self.assertIsNone(canvas._segment_focus)

    def test_profile_change_cancels_an_open_rename(self):
        self._reset_to_easy_defaults()
        page = self.window.crossing_page
        own = self.window._config.machine_id
        page.begin_rename(own, "0")
        page.rename_field.setText("Name from previous desk")
        self.assertTrue(page.rename_row.isVisibleTo(page))
        before = app_config.load_settings(self.path)
        created = crossing_state.new_profile(before, "Other desk", platform="windows")["settings"]
        other = next(pid for pid in created["crossing_desk"]["profiles"]
                     if pid not in before["crossing_desk"]["profiles"])
        switched = crossing_state.switch_profile(created, other, platform="windows")["settings"]
        self.assertEqual(profiles.active_id(switched), other)
        app_config.write_settings(self.path, switched)
        page.rename_save.click()
        parity.settle(self.window)
        self.assertTrue(page.rename_row.isHidden())
        self.assertTrue(page.resolution_feedback.isHidden())
        self.assertEqual(profiles.screen_name(app_config.load_settings(self.path), own, "0"), "")

    def test_open_rename_follows_the_display_when_the_os_reuses_its_index(self):
        self._reset_to_easy_defaults()
        window = self.window
        page = window.crossing_page
        own = window._config.machine_id
        saved = app_config.load_settings(self.path)
        saved["layout"][own]["displays"] = {
            "0": {"x": 0, "y": 0, "w": 2560, "h": 1440, "stable_id": "win:studio"},
        }
        app_config.write_settings(self.path, saved)
        with mock.patch.object(window, "_own_displays", return_value={}):
            window._read_crossing()
            window._reflect_ways()
            parity.settle(window)
            page.begin_rename(own, "0")
            page.rename_field.setText("Studio Display")

            # The settings store can receive a display change before the map.
            saved = app_config.load_settings(self.path)
            displays = saved["layout"][own]["displays"]
            displays["1"] = displays.pop("0")
            displays["0"] = {"x": 2560, "y": 0, "w": 1920, "h": 1080, "stable_id": "win:other"}
            app_config.write_settings(self.path, saved)
            page.rename_save.click()
            parity.settle(window)
        saved = app_config.load_settings(self.path)
        self.assertEqual(profiles.screen_name(saved, own, "1"), "Studio Display")
        self.assertEqual(profiles.screen_name(saved, own, "0"), "")

    def test_rename_monitor_from_resolution_row_and_context_menu_updates_map_and_menus(self):
        self._reset_to_easy_defaults()
        window = self.window
        page = window.crossing_page
        canvas = window.atlas_canvas
        own = window._config.machine_id

        settings = app_config.load_settings(self.path)
        settings["layout"][own]["displays"] = {
            "0": {"x": 0, "y": 0, "w": 2560, "h": 1440, "stable_id": "win:dell-u2723qe"},
        }
        app_config.write_settings(self.path, settings)
        with mock.patch.object(window, "_own_displays", return_value={}):
            window._read_crossing()
            window._reflect_ways()
            parity.settle(window)

            # Right-click context menu includes Rename… and Lock position.
            menu = easy_edge_popover.build_tile_context_menu(
                canvas,
                machine_label="This PC",
                screen_label="",
                locked=False,
                multi_screen=False,
                has_custom_name=False,
                can_toggle_lock=True,
                on_toggle_lock=lambda: None,
                can_rename=True,
                on_rename=lambda: window._begin_screen_rename(own, "0"),
            )
            texts = [a.text() for a in menu.actions()]
            self.assertIn("Rename…", texts)

            # Rename from Resolution row.
            page.select_screen(own, "0")
            parity.settle(window)
            self.assertTrue(page.screen_panel.isVisibleTo(page))
            self.assertTrue(page.rename_button.isVisibleTo(page))
            page.rename_button.click()
            parity.settle(window)
            self.assertTrue(page.rename_row.isVisibleTo(page))
            page.rename_field.setText("Ultrawide")
            page.rename_save.click()
            parity.settle(window)

        saved = app_config.load_settings(self.path)
        pid = profiles.active_id(saved)
        self.assertEqual(
            saved["crossing_desk"]["profiles"][pid]["screen_name_registers"][own]["win:dell-u2723qe"]["value"],
            "Ultrawide",
        )
        # Shown on canvas, Resolution caption, Edge popover, and "Lock position of <name>".
        self.assertEqual(canvas.screen_names.get((own, "0")), "Ultrawide")
        self.assertEqual(canvas._screen_label(own, "0"), "Ultrawide")
        self.assertIn("Ultrawide", page.screen_caption.text())

        window._open_easy_edge_popover("0", "edge", "right", "whole", QPoint(240, 180))
        pop = window._easy_edge_popover
        self.assertIn("Ultrawide", pop.title_label.text())
        lock_texts = [lbl.text() for lbl in pop.item_buttons["lock"].findChildren(QLabel)]
        self.assertIn("Lock position of Ultrawide", lock_texts)
        pop.close()

        named_menu = easy_edge_popover.build_tile_context_menu(
            canvas,
            machine_label="This PC",
            screen_label="Ultrawide",
            locked=False,
            multi_screen=False,
            has_custom_name=True,
            can_toggle_lock=True,
            on_toggle_lock=lambda: None,
            can_rename=True,
            on_rename=lambda: None,
        )
        self.assertEqual(named_menu.actions()[0].text(), "Lock position of Ultrawide")

        # Clearing the name reverts to "Screen 1".
        page.begin_rename(own, "0")
        page.rename_field.setText("   ")
        page.rename_save.click()
        parity.settle(window)
        self.assertEqual(profiles.screen_name(app_config.load_settings(self.path), own, "0"), "")
        self.assertEqual(canvas._screen_label(own, "0"), "Screen 1")
        self.assertIn("Screen 1", page.screen_caption.text())


if __name__ == "__main__":
    unittest.main()
