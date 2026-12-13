"""V16: native events on the edge surface, saved intent and the real crossing engine."""

import copy
import json
import unittest
from unittest import mock

import AppKit

from core import profiles, protocol
from mac_app.tests.legacy_zone_fixture import setUpModule  # noqa: F401
from crossing import CrossingEngine
from test_crossing_page_machines import BEE, Page, token


class PaintTools(Page):
    def test_lock_resets_draw_guidance_with_the_selected_tool(self):
        from core.i18n import tr
        control = self.build_tools()
        self.tool('draw')
        self.assertIn(tr('Draw it'), control.edge_tool_note.text)
        control._toggle_screen_lock(control.edge_canvas.computer, control.edge_canvas.display)
        self.assertEqual(control.crossing_tool.value, 'select')
        self.assertEqual(control.edge_tool_note.text, tr('Choose an action, then drag along an edge.'))
        control._toggle_screen_lock(control.edge_canvas.computer, control.edge_canvas.display)
        self.assertEqual(control.edge_tool_note.text, tr('Choose an action, then drag along an edge.'))

    def test_zerozone_screenshot_load_holds_right_edge_at_ends_third_and_between(self):
        import settings_store
        from core import crossing_state
        from core.tests.test_zerozone import collapsed_routes, screenshot_document

        control = self.build_tools()
        settings = self.store.current()
        document = screenshot_document(control.own_id(), control.edge_canvas.display)
        settings = crossing_state.set_zone_document(settings, document, now=100)["settings"]
        settings["zones"] = [dict(zone, peer=BEE) for zone in collapsed_routes()]
        self.store.path.write_text(json.dumps(settings))
        loaded = settings_store.SettingsStore(self.store.path).load_settings()
        machine = CrossingEngine.from_zones(loaded["crossing"], loaded["zones"], loaded["peers"])
        machine.resistance_px = 0
        for y in (0, 170, 330, 333, 500, 830, 999):
            with self.subTest(y=y):
                machine.reset()
                self.assertFalse(machine.feed(999, y, 20, 0, (0, 0, 1000, 1000), 10,
                    displays=[(0, 0, 1000, 1000)]).crossed)
        self.assertEqual(loaded["zones"], [])

    def test_new_zone_action_excludes_private_window_targets(self):
        control = self.build_tools()
        private = "PRIVATE terminal command /Users/synthetic/private"
        with mock.patch.object(control.local_actions_editor.action, "choices",
                               [("shell:private", private)]):
            control._refresh_zone_editor()
            popup = control.zone_job_choice.popup
            self.assertFalse(any(key.startswith("shell:") for key, _ in control.zone_job_choice.choices))
            self.assertNotIn(private, str(control.zone_job_choice.choices))
            index = next(i for i, (key, _) in enumerate(control.zone_job_choice.choices) if key == "wrap")
            popup.menu().performActionForItemAtIndex_(index)
            self.assertEqual(control._selected_zone_job(), {"kind": "wrap"})
            self.assertLessEqual(control.zone_job_choice.view.bounds().size.height, 34)
            self.assertFalse(control.window.isVisible())

    def test_saved_shell_zone_keeps_identity_without_showing_its_title(self):
        from core import desk_zones
        control = self.build_tools()
        target = {"platform": "mac", "app": "Terminal", "pid": 123,
                  "started": "1", "window": "1", "session": "synthetic",
                  "title": "PRIVATE command and path"}
        document = desk_zones.paint(control._local_zone_document(), control.own_id(),
                                    control.edge_canvas.display,
                                    [{"side": "left", "span": [.25, .65]}],
                                    {"kind": "shell", "shell": target}, zone_id="saved-shell")
        from core import crossing_state
        control._profile_event(crossing_state.set_zone_document, document)
        self.tool("select")
        x, y, width, height = control.edge_canvas.screen_rect()
        self.click(control.edge_canvas, (x, y + height * .4))
        self.assertEqual(control._selected_zone_job(), {"kind": "shell", "shell": target})
        self.assertNotIn(target["title"], str(control.zone_job_choice.choices))
        self.assertEqual(control.zone_job_choice.popup.titleOfSelectedItem(), "Existing terminal window")
        control.edge_new_button.view.performClick_(None)
        self.assertFalse(any(key.startswith("shell:") for key, _ in control.zone_job_choice.choices))


    def build_tools(self):
        control = self.build([(BEE, token(100), "Studio PC", {"side": "right"})],
                             [{"peer": BEE, "kind": "edge"}])
        control.window.setFrame_display_(((100000, 100000), (900, 900)), False)
        control.window.contentView().layoutSubtreeIfNeeded()
        return control

    def event(self, view, kind, point):
        location = view.convertPoint_toView_(point, None)
        return AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
            kind, location, 0, 0, self.window.window.windowNumber(), None, 0, 1, 1)

    def click(self, view, point=None):
        point = point or (view.bounds().size.width / 2, view.bounds().size.height / 2)
        view.mouseDown_(self.event(view, AppKit.NSEventTypeLeftMouseDown, point))
        view.mouseUp_(self.event(view, AppKit.NSEventTypeLeftMouseUp, point))
        self.window.window.contentView().layoutSubtreeIfNeeded()

    def tool(self, name):
        cell = next(cell for value, cell, _words in self.window.crossing_tool.cells if value == name)
        self.click(cell)
        self.assertEqual(self.window.edge_canvas.tool, name)
        self.assertIn(name, self.window.edge_canvas.accessibilityValue().lower())

    def stroke(self, points):
        canvas = self.window.edge_canvas
        canvas.mouseDown_(self.event(canvas, AppKit.NSEventTypeLeftMouseDown, points[0]))
        for point in points[1:]:
            canvas.mouseDragged_(self.event(canvas, AppKit.NSEventTypeLeftMouseDragged, point))
        canvas.mouseUp_(self.event(canvas, AppKit.NSEventTypeLeftMouseUp, points[-1]))

    def step(self, x, y, dx, dy):
        engine = self.controller.crossing
        self.assertIsInstance(engine, CrossingEngine)
        engine.resistance_px = 0
        engine.reset()
        return engine.feed(x, y, dx, dy, (0, 0, 1000, 1000), 10,
                           displays=[(0, 0, 1000, 1000)])

    def test_toolbar_and_corners_share_the_edge_surface(self):
        control = self.build_tools()
        self.assertTrue(hasattr(control, "edge_canvas"), "tools need the corners/notch edge surface")
        control.crossing_page.show_advanced_edges(True)
        surface = control.edge_canvas
        self.assertEqual(control.crossing_toolbar.superview(), surface.superview())
        self.assertFalse(surface.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.window.isVisible())

    def test_redraw_segment_order_and_arrange_button_header_position(self):
        control = self.build_tools()
        self.assertEqual([value for value, _cell, _words in control.crossing_tool.cells],
                         ["select", "clear", "reset", "draw", "redraw"])
        # Advanced edges follows the cards and Pause crossing stays in the page header.
        page_header = control.page_heading_rows["crossing"]
        map_heading = control.crossing_page.sections["map"].heading_row
        self.assertIn(control.pause_button.view, list(page_header.arrangedSubviews()))
        self.assertNotIn(control.crossing_page.advanced_edges_button.view, list(page_header.arrangedSubviews()))
        self.assertNotIn(control.crossing_page.advanced_edges_button.view, list(map_heading.arrangedSubviews()))
        self.assertIs(control.crossing_page.advanced_edges_button.view.superview(), control.crossing_page.main)
        control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        control.window.contentView().layoutSubtreeIfNeeded()
        # The title is an NSTextField, whose frame sits 2 pt outside its text; the buttons must fit.
        for view, row in ((control.crossing_page.advanced_edges_button.view, control.crossing_page.main),
                          (control.pause_button.view, page_header)):
            rect = view.convertRect_toView_(view.bounds(), row)
            self.assertGreaterEqual(AppKit.NSMinX(rect), -1)
            self.assertLessEqual(AppKit.NSMaxX(rect), row.bounds().size.width + 1)

    def test_redraw_replaces_zone_shape_without_changing_its_job_or_id(self):
        from core import crossing_state, desk_zones

        control = self.build_tools()
        canvas = control.edge_canvas
        original = desk_zones.paint(control._local_zone_document(), canvas.computer, canvas.display,
            [{"side": "left", "span": [.2, .7]}], {"kind": "wrap"}, zone_id="redraw-target")
        control._profile_event(crossing_state.set_zone_document, original)
        control._refresh_zone_editor()
        self.tool("redraw")
        x, y, width, height = canvas.screen_rect()
        self.stroke([(x, y + height * .4), (x, y + height * .62)])
        zones = control._local_zone_document()["zones"]
        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0]["id"], "redraw-target")
        self.assertEqual(zones[0]["job"], {"kind": "wrap"})
        self.assertEqual(zones[0]["path"], [{"side": "left", "span": [.4, .62]}])

    def test_redraw_from_off_zone_does_not_save(self):
        from core import crossing_state, desk_zones

        control = self.build_tools()
        canvas = control.edge_canvas
        original = desk_zones.paint(control._local_zone_document(), canvas.computer, canvas.display,
            [{"side": "left", "span": [.2, .7]}], {"kind": "wrap"}, zone_id="redraw-target")
        control._profile_event(crossing_state.set_zone_document, original)
        control._refresh_zone_editor()
        before = control._local_zone_document()
        self.tool("redraw")
        x, y, width, height = canvas.screen_rect()
        self.stroke([(x, y + height * .82), (x, y + height * .94)])
        self.assertEqual(control._local_zone_document(), before)
        self.assertEqual(control.edge_tool_note.text, "Start on a zone to redraw it.")

    def test_redraw_click_does_not_change_a_zone(self):
        from core import crossing_state, desk_zones

        control = self.build_tools()
        canvas = control.edge_canvas
        original = desk_zones.paint(control._local_zone_document(), canvas.computer, canvas.display,
            [{"side": "left", "span": [.2, .7]}], {"kind": "wrap"}, zone_id="redraw-target")
        control._profile_event(crossing_state.set_zone_document, original)
        control._refresh_zone_editor()
        before = control._local_zone_document()
        self.tool("redraw")
        x, y, width, height = canvas.screen_rect()
        self.click(canvas, (x, y + height * .4))
        self.assertEqual(control._local_zone_document(), before)

    def test_redraw_keyboard_activation_does_not_create_a_zone(self):
        from core import crossing_state, desk_zones

        control = self.build_tools()
        canvas = control.edge_canvas
        original = desk_zones.paint(control._local_zone_document(), canvas.computer, canvas.display,
            [{"side": "left", "span": [.2, .7]}], {"kind": "wrap"}, zone_id="redraw-target")
        control._profile_event(crossing_state.set_zone_document, original)
        control._refresh_zone_editor()
        self.tool("redraw")
        canvas.keyboard_path = [{"side": "left", "span": [.3, .6]}]
        with mock.patch.object(control, "_edge_path_edited") as save:
            canvas.activate_keyboard_target()
        save.assert_not_called()

    def test_locked_map_disables_redraw(self):
        from core import crossing_state, desk_zones

        control = self.build_tools()
        redraw = next(cell for value, cell, _words in control.crossing_tool.cells if value == "redraw")
        control._refresh_crossing_tool_visibility()
        self.assertFalse(redraw.enabled)
        document = desk_zones.paint(control._local_zone_document(), control.edge_canvas.computer,
            control.edge_canvas.display, [{"side": "left", "span": [.2, .7]}],
            {"kind": "wrap"}, zone_id="redraw-target")
        control._profile_event(crossing_state.set_zone_document, document)
        control._refresh_zone_editor()
        control._refresh_crossing_tool_visibility()
        self.assertTrue(redraw.enabled)
        control._toggle_screen_lock(control.edge_canvas.computer, control.edge_canvas.display)
        control._refresh_crossing_tool_visibility()
        self.assertFalse(redraw.enabled)

    def test_corners_and_notch_take_native_clicks_on_the_same_surface(self):
        control = self.build_tools()
        control.has_notch = True
        control._show_arrangement()
        surface = control.edge_canvas
        x, y, width, height = surface.screen_rect()
        self.tool("select")
        before = copy.deepcopy(control._local_zone_document())
        self.click(surface, (x + width, y))
        self.assertEqual(control._edge_selected_feature, ("corner", "top_right"))
        self.assertEqual(before, control._local_zone_document())
        self.click(surface, (x + width / 2, y))
        self.assertEqual(control._edge_selected_feature, ("notch", "notch"))
        self.assertEqual(before, control._local_zone_document())
        choice = control.zone_job_choice
        choice.popup.selectItemAtIndex_(next(i for i, row in enumerate(choice.choices) if row[0] == "hold"))
        AppKit.NSApplication.sharedApplication().sendAction_to_from_(
            choice.popup.action(), choice.popup.target(), choice.popup)
        self.assertEqual(control._local_zone_document()["notches"][0]["job"], {"kind": "blocked"})

    def test_tools_remain_usable_at_640_and_1300_in_both_appearances(self):
        control = self.build_tools()
        control.crossing_page.show_advanced_edges(True)
        for appearance in ("dark", "light"):
            control._apply_appearance(appearance)
            for width in (640, 1300):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                control.crossing_page.advanced_edges.scrollRectToVisible_(control.crossing_page.advanced_edges.bounds())
                control.window.contentView().layoutSubtreeIfNeeded()
                surface = control.edge_canvas
                self.assertGreater(surface.bounds().size.width, 200)
                self.assertFalse(surface.isHiddenOrHasHiddenAncestor())
                for _value, cell, words in control.crossing_tool.cells:
                    self.assertGreater(cell.bounds().size.width, 35)
                    self.assertLessEqual(words.view.frame().size.width, cell.bounds().size.width)
                self.assertFalse(control.pages["crossing"].hasHorizontalScroller())
                self.assertFalse(control.window.isVisible())

    def test_200_tool_changes_do_not_save_or_open_a_draw_overlay(self):
        control = self.build_tools()
        before = copy.deepcopy(control._local_zone_document())
        for _ in range(50):
            for tool in ("clear", "draw", "select"):
                self.tool(tool)
        self.assertEqual(before, control._local_zone_document())
        self.assertFalse(getattr(control, "draw_overlay", None))

    def test_one_computer_keeps_edge_tools_and_shortcut_mode_hides_them(self):
        control = self.build([])
        self.assertFalse(control.edge_editor.isHiddenOrHasHiddenAncestor())
        control = self.build_tools()
        control._reflect_crossing_visibility(True)
        self.assertTrue(control.edge_editor.isHiddenOrHasHiddenAncestor())


if __name__ == "__main__":
    unittest.main()
