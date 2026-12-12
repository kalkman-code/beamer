"""CROSSFIX behaviour through native events, on unshown synthetic windows."""

import unittest
from unittest import mock

from test_crossing_page_machines import Page, BEE, token
from mac_app.tests.design_offscreen import AppKit, settle
from mac_app.tests.test_uibuild import click
from core import crossing_state, desk_zones, local_actions, return_edge
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
import kvm_bridge_app
from settings_store import SettingsError


class CrossfixTests(Page):
    def build_one(self):
        self.enterContext(mock.patch.object(kvm_bridge_app.desktop_mac, "display_map",
                                           return_value={"0": return_edge.Rect(0, 0, 1000, 800)}))
        window = self.build([(BEE, token(100), "Synthetic PC", {"side": "right"})])
        window.window.setFrame_display_(((100000, 100000), (1000, 720)), False)
        self.enterContext(mock.patch.object(window.controller, "crossing_display_map",
                                           return_value={"0": return_edge.Rect(0, 0, 1000, 800)}))
        window._select_page("crossing")
        window._show_local_wrap()
        settle(window.window)
        return window

    def test_help_click_brings_explanation_into_view(self):
        window = self.build_one()
        window.crossing_page.show_advanced_edges(True)
        window.window.setFrame_display_(((100000, 100000), (640, 720)), False)
        help_row = window.crossing_page.grouped_help
        help_row.view.scrollRectToVisible_(help_row.view.bounds())
        settle(window.window)
        # Short help is fine print in place; longer help opens from its disclosure button.
        opens = hasattr(help_row, "is_open")
        if opens:
            body = help_row.well.view
            self.assertTrue(body.isHidden())
            click(window.window, help_row.button.view)
            settle(window.window)
            self.assertTrue(help_row.is_open)
        else:
            body = help_row.view
        self.assertFalse(body.isHiddenOrHasHiddenAncestor())
        visible = AppKit.NSIntersectionRect(body.visibleRect(), body.bounds())
        self.assertGreater(visible.size.height, 0, "Explanation opened outside the visible deck")
        self.assertAlmostEqual(visible.size.height, body.bounds().size.height, delta=1)
        if opens:
            self.assertEqual(help_row.button.view.accessibilityValue(), "1")
            click(window.window, help_row.button.view)
            settle(window.window)
            self.assertFalse(help_row.is_open)

    def test_help_remains_usable_after_repeated_clicks_and_resize(self):
        window = self.build_one()
        window.crossing_page.show_advanced_edges(True)
        help_row = window.crossing_page.grouped_help
        opens = hasattr(help_row, "is_open")
        body = help_row.well.view if opens else help_row.view
        for width in (640, 1300):
            window.window.setFrame_display_(((100000, 100000), (width, 720)), False)
            if opens:
                for _ in range(100):
                    help_row.button.view.performClick_(None)
                    settle(window.window)
                self.assertFalse(help_row.is_open)
                click(window.window, help_row.button.view)
                self.assertTrue(help_row.is_open)
            settle(window.window)
            body.scrollRectToVisible_(body.bounds())
            settle(window.window)
            self.assertFalse(body.isHiddenOrHasHiddenAncestor())
            visible = AppKit.NSIntersectionRect(body.visibleRect(), body.bounds())
            self.assertGreater(visible.size.height, 0)
            self.assertAlmostEqual(visible.size.height, body.bounds().size.height, delta=1)
            if opens:
                click(window.window, help_row.button.view)
                self.assertFalse(help_row.is_open)
        # Fine-print help has no button, so repeated clicks are proved on the page's own fold.
        fold = window.crossing_page.grouped_other
        for width in (640, 1300):
            window.window.setFrame_display_(((100000, 100000), (width, 720)), False)
            was_open = fold.is_open
            for _ in range(100):
                fold.button.view.performClick_(None)
                settle(window.window)
            self.assertEqual(fold.is_open, was_open)
            if not fold.is_open:
                click(window.window, fold.button.view)
            self.assertTrue(fold.is_open)
            settle(window.window)
            well = fold.well.view
            well.scrollRectToVisible_(well.bounds())
            settle(window.window)
            self.assertFalse(well.isHiddenOrHasHiddenAncestor())
            self.assertGreater(well.bounds().size.height, 0)
            visible = AppKit.NSIntersectionRect(well.visibleRect(), well.bounds())
            self.assertGreater(visible.size.height, 0)
            click(window.window, fold.button.view)
            self.assertFalse(fold.is_open)
            self.assertTrue(well.isHiddenOrHasHiddenAncestor())

    def test_missing_display_disables_wrap_with_a_reason(self):
        window = self.build_one()
        with mock.patch.object(window, "_local_wrap_displays", return_value=[]):
            window._show_local_wrap()
            self.assertFalse(window.local_wrap_switch.enabled)
            self.assertIn("no screen", window.own_screens_note.text.lower())
            click(window.window, window.local_wrap_switch.view)
            self.assertFalse(window.local_wrap_switch.value)

    def test_one_display_wrap_click_persists_and_reaches_runtime(self):
        window = self.build_one()
        click(window.window, window.local_wrap_switch.view)
        self.assertTrue(window.local_wrap_switch.value)
        saved = self.store.current()
        document = window._local_zone_document(saved)
        self.assertEqual({piece["side"] for zone in document["zones"]
                          if zone["job"] == {"kind": "wrap"} for piece in zone["path"]},
                         {"left", "right"})
        self.assertEqual(len(desk_zones.compile_runtime(document, window.own_id())["actions"]), 2)
        from core.tests.test_local_actions import Backend
        backend = Backend()
        backend.displays = lambda: {"0": return_edge.Rect(0, 0, 1000, 800)}
        runtime = local_actions.Runtime(backend, desk_zones.compile_runtime(document, window.own_id()), clock=lambda: 0)
        self.assertEqual(runtime.motion(-20, 0), (True, True))
        self.assertEqual(backend.placements, [(995, 50)])
        self.assertEqual(backend.switches, [])
        window._select_page("features")
        window._select_page("crossing")
        window._show_local_wrap()
        self.assertTrue(window.local_wrap_switch.value)

    def test_occupied_wrap_sides_cannot_accept_a_click_then_revert(self):
        window = self.build_one()
        document = desk_zones.paint(desk_zones.empty(), window.own_id(), "0",
            [{"side": side, "span": [0., 1.]} for side in ("left", "right")],
            {"kind": "cross", "target": BEE}, zone_id="occupied")
        window._profile_event(crossing_state.set_zone_document, document)
        window._show_local_wrap()
        self.assertFalse(window.local_wrap_switch.enabled,
                         "Occupied sides currently accept the click and instantly turn off")
        self.assertIn("free", window.own_screens_note.text.lower())
        click(window.window, window.local_wrap_switch.view)
        self.assertFalse(window.local_wrap_switch.value)
        self.assertEqual(window._local_zone_document(), document)
        # The unavailable row exposes its existing side choice, so a free pair remains usable.
        click(window.window, next(cell for key, cell, _label in window.local_wrap_sides.cells if key == "vertical"))
        self.assertTrue(window.local_wrap_switch.enabled)
        click(window.window, window.local_wrap_switch.view)
        self.assertTrue(window.local_wrap_switch.value)

    def test_removing_every_zone_leaves_no_phantom_notch_row(self):
        window = self.build_one()
        window.has_notch = True
        document = desk_zones.paint(desk_zones.empty(), window.own_id(), "0",
                                    [{"side": "left", "span": [0., 1.]}], None, zone_id="synthetic")
        window._profile_event(crossing_state.set_zone_document, document)
        window._refresh_zone_editor()
        while window._local_zone_document()["zones"]:
            if window.zone_list.arrangedSubviews():
                row = list(window.zone_list.arrangedSubviews())[0]
                click(window.window, list(row.arrangedSubviews())[-1])
            else:
                zone = window._local_zone_document()["zones"][0]
                window.edge_canvas.selected_zone = zone["id"]
                window._refresh_edge_selection(window.settings_store.current())
                click(window.window, window.edge_remove_button.view)
        self.assertEqual(len(window.zone_list.arrangedSubviews()), 0)
        self.assertEqual(window._local_zone_document()["notches"], [])
        self.assertFalse(any(group["notch"] for group in window.edge_canvas.visual_groups()))
        window._remove_notch_marker()
        self.assertEqual(len(window.zone_list.arrangedSubviews()), 0)
        self.assertEqual(window._local_zone_document()["notches"], [])
        self.assertFalse(any(group["notch"] for group in window.edge_canvas.visual_groups()))

    def test_changing_active_wrap_to_occupied_sides_keeps_saved_wrap_and_explains(self):
        window = self.build_one()
        click(window.window, window.local_wrap_switch.view)
        document = desk_zones.paint(window._local_zone_document(), window.own_id(), "0",
            [{"side": side, "span": [0., 1.]} for side in ("top", "bottom")],
            {"kind": "cross", "target": BEE}, zone_id="occupied")
        window._profile_event(crossing_state.set_zone_document, document)
        click(window.window, next(cell for key, cell, _label in window.local_wrap_sides.cells if key == "vertical"))
        self.assertTrue(window.local_wrap_switch.value)
        self.assertEqual(window.local_wrap_sides.value, "horizontal")
        self.assertEqual(window._local_zone_document(), document)
        self.assertIn("free", window.message_label.text.lower())

    def test_partly_occupied_sides_keep_their_jobs_and_wrap_the_free_span(self):
        window = self.build_one()
        document = desk_zones.paint(desk_zones.empty(), window.own_id(), "0",
            [{"side": "left", "span": [.2, .8]}],
            {"kind": "cross", "target": BEE}, zone_id="occupied")
        window._profile_event(crossing_state.set_zone_document, document)
        click(window.window, window.local_wrap_switch.view)
        self.assertTrue(window.local_wrap_switch.value)
        saved = window._local_zone_document()
        self.assertIn(document["zones"][0], saved["zones"])
        self.assertEqual([piece["span"] for zone in saved["zones"] if zone["job"] == {"kind": "wrap"}
                          for piece in zone["path"] if piece["side"] == "left"], [[0., .2], [.8, 1.]])

    def test_pointer_switch_save_failure_explains_its_revert(self):
        window = self.build_one()
        window._select_page("features")
        window.capability_ledgers["features"].select("idle-pointer")
        settle(window.window)
        view = window.pointer_box.view
        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        prior = window.pointer_box.value
        with mock.patch.object(self.store, "save", side_effect=SettingsError("Synthetic save failure")):
            click(window.window, view)
        self.assertEqual(window.pointer_box.value, prior)
        self.assertIn("Synthetic save failure", window.message_label.text)

    def test_other_crossing_switches_survive_save_and_reload(self):
        window = self.build_one()
        for name in ("hold_box", "dragging_box", "own_screens_resistance_box",
                     "mouse_back_home_switch", "mouse_forward_cycle_switch", "home_pill_switch",
                     "shake_switch", "pointer_box"):
            with self.subTest(switch=name):
                if name == "pointer_box":
                    window._select_page("features")
                    window.capability_ledgers["features"].select("idle-pointer")
                elif name == "own_screens_resistance_box":
                    window.crossing_page.show_advanced_edges(True)
                    with mock.patch.object(window, "_local_wrap_displays", return_value=[("0", "Display 1"), ("1", "Display 2")]):
                        window._show_local_wrap()
                else:
                    window.crossing_page.show_advanced_edges(False)
                switch = getattr(window, name)
                view = switch.view
                settle(window.window)
                self.assertFalse(view.isHiddenOrHasHiddenAncestor())
                before = switch.value
                click(window.window, view)
                window._flush()
                window._load(kvm_bridge_app.config_to_raw(self.store.load()))
                self.assertEqual(switch.value, not before)


if __name__ == "__main__":
    unittest.main()
