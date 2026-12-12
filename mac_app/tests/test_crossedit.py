"""Map-led Crossing acceptance, native events on invisible synthetic windows."""

import copy
import json
import os
from pathlib import Path

import AppKit

import test_paint_tools
from test_crossing_page_machines import BEE
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from mac_app.tests.design_offscreen import settle, rect_list
from mac_app.tests.render_gate5 import opaque_capture
import theme


class CrossEdit(test_paint_tools.PaintTools):
    def click(self, view, point=None):
        if isinstance(view, AppKit.NSButton):
            view.performClick_(None)
            settle(self.window.window)
        else:
            super().click(view, point)

    def choose(self, value):
        choice = self.window.zone_job_choice
        choice.popup.selectItemAtIndex_(next(i for i, row in enumerate(choice.choices) if row[0] == value))
        AppKit.NSApplication.sharedApplication().sendAction_to_from_(
            choice.popup.action(), choice.popup.target(), choice.popup)
        settle(self.window.window)

    def test_first_drag_needs_no_tool_choice_then_selection_edits_and_removes(self):
        control = self.build_tools()
        surface = control.edge_canvas
        self.assertFalse(control.crossing_tool.view.isHidden())
        self.assertTrue(control.crossing_ledger.isHidden())
        self.assertIn("Choose an action", control.edge_tool_note.text)
        self.assertEqual(surface.tool, "select")
        x, y, width, height = surface.screen_rect()
        self.stroke([(x, y + height * .2), (x, y + height * .6)])
        self.assertEqual(self.step(0, 400, -20, 0).peer, BEE)
        before = copy.deepcopy(control._local_zone_document())
        self.click(surface, (x, y + height * .4))
        self.assertEqual(before, control._local_zone_document())
        self.assertFalse(control.edge_remove_button.view.isHidden())
        self.choose("hold")
        self.assertFalse(self.step(0, 400, -20, 0).crossed)
        self.click(control.edge_remove_button.view)
        self.assertFalse(control._local_zone_document()["zones"])
        self.assertFalse(control.window.isVisible())

    def test_tools_are_available_in_the_mapping_area(self):
        control = self.build_tools()
        control.crossing_page.show_advanced_edges(True)
        self.assertFalse(control.crossing_tool.view.isHidden())
        self.tool("draw")
        self.tool("select")
        self.assertEqual(control.crossing_tool.view.superview(), control.crossing_toolbar)
        self.assertEqual(control.crossing_toolbar.superview(), control.crossing_page.map_body)
        self.assertEqual(control.edge_canvas.tool, "select")
        control.crossing_page.show_advanced_edges(False)
        self.assertTrue(control.atlas_canvas.isDescendantOf_(control.crossing_map_frame))
        self.assertFalse(control.atlas_canvas.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.window.isVisible())

    def test_matching_adjacent_actions_merge_visually_without_rewriting_geometry(self):
        control = self.build_tools()
        surface = control.edge_canvas
        x, y, width, height = surface.screen_rect()
        self.stroke([(x, y + height * .2), (x, y + height * .4)])
        self.stroke([(x, y + height * .4), (x, y + height * .6)])
        before = copy.deepcopy(control._local_zone_document())
        groups = surface.visual_groups()
        crossing = next(group for group in groups if group["job"] == {"kind": "cross", "target": BEE})
        self.assertEqual(len(crossing["ids"]), 2)
        self.assertEqual(len([piece for piece in crossing["path"] if piece["side"] == "left"]), 1)
        control._show_arrangement()
        self.assertEqual(before, control._local_zone_document())

    def test_removing_a_merged_stretch_keeps_a_disconnected_stretch_with_the_same_action(self):
        control = self.build_tools()
        surface = control.edge_canvas
        x, y, width, height = surface.screen_rect()
        for low, high in ((.1, .3), (.3, .5), (.75, .9)):
            self.stroke([(x, y + height * low), (x, y + height * high)])
        self.click(surface, (x, y + height * .2))
        self.assertEqual(len(surface.selected_ids()), 2)
        self.click(control.edge_remove_button.view)
        zones = control._local_zone_document()["zones"]
        self.assertEqual(len(zones), 1)
        self.assertAlmostEqual(zones[0]["path"][0]["span"][0], .75, places=2)
        self.assertTrue(self.step(0, 800, -20, 0).crossed)

    def test_default_notch_selection_is_read_only_until_the_action_changes(self):
        control = self.build_tools()
        control.has_notch = True
        control._show_arrangement()
        surface = control.edge_canvas
        x, y, width, height = surface.screen_rect()
        before = copy.deepcopy(control._local_zone_document())
        self.click(surface, (x + width / 2, y))
        self.assertEqual(before, control._local_zone_document())
        self.assertEqual(control.edge_selection_label.text, "Notch")
        self.assertIsNone(control.zone_notch_choice.view.window())
        self.choose("hold")
        self.assertEqual(control._local_zone_document()["notches"][0]["job"], {"kind": "blocked"})
        self.click(control.edge_remove_button.view)
        self.assertFalse(control._local_zone_document()["notches"])
        self.click(surface, (x, y + height * .5))
        self.assertIn("wrap", {key for key, _label in control.zone_job_choice.choices})
        self.assertIn("desktop:1", {key for key, _label in control.zone_job_choice.choices})

    def test_automatic_corner_selection_shows_its_actual_action(self):
        control = self.build_tools()
        control._write_ways(BEE, corners=["top_right"])
        self.choose("hold")
        self.tool("select")
        surface = control.edge_canvas
        x, y, width, height = surface.screen_rect()
        before = copy.deepcopy(self.store.current())
        self.click(surface, (x + width, y))
        self.assertEqual(control.zone_job_choice.value, f"cross:{BEE}")
        self.assertEqual(before, self.store.current())

    def test_new_zone_leaves_selected_geometry_unchanged(self):
        control = self.build_tools()
        surface = control.edge_canvas
        x, y, width, height = surface.screen_rect()
        self.stroke([(x, y + height * .2), (x, y + height * .6)])
        self.click(surface, (x, y + height * .4))
        before = copy.deepcopy(control._local_zone_document())
        self.click(control.edge_new_button.view)
        self.choose("wrap")
        self.assertEqual(before, control._local_zone_document())
        self.assertIsNone(surface.selected_zone)

    def test_corner_selection_uses_the_same_action_control_without_discarding_an_edge(self):
        control = self.build_tools()
        surface = control.edge_canvas
        x, y, width, height = surface.screen_rect()
        self.stroke([(x, y), (x, y + height * .7)])
        before = copy.deepcopy(control._local_zone_document())
        self.click(surface, (x, y))
        self.assertEqual(before, control._local_zone_document())
        self.assertTrue(surface.selected_zone)
        self.choose("wrap")
        after = control._local_zone_document()
        self.assertEqual(len(after["zones"]), len(before["zones"]))
        self.assertEqual(after["zones"][0]["path"], before["zones"][0]["path"])
        self.assertEqual(after["zones"][0]["job"], {"kind": "wrap"})

    def test_reading_and_geometry_in_both_widths_and_appearances(self):
        control = self.build_tools()
        control.crossing_page.show_advanced_edges(True)
        records = []
        theme.init_fonts()
        zones_host = control.crossing_page.sections["advanced-zones"].view
        for appearance in ("light", "dark"):
            control._apply_appearance(appearance)
            for width in (640, 1300):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                zones_host.scrollRectToVisible_(zones_host.bounds())
                settle(control.window)
                surface = control.edge_canvas
                # The Grouped Map section titles the action row itself, so the selection label
                # only holds the reading text and is no longer mounted in the editor.
                self.assertFalse(control.edge_selection_label.view.isDescendantOf_(zones_host))
                for view in (control.zone_job_choice.view, surface):
                    self.assertTrue(view.isDescendantOf_(zones_host))
                    rect = view.superview().convertRect_toView_(
                        view.alignmentRectForFrame_(view.frame()), zones_host)
                    self.assertGreater(rect.size.width, 20, (type(view).__name__, width, appearance))
                    self.assertGreaterEqual(rect.origin.x, -.5, (type(view).__name__, rect))
                    self.assertLessEqual(rect.origin.x + rect.size.width,
                                         zones_host.bounds().size.width + .5)
                self.assertFalse(control.zone_notch_choice.view.superview() == zones_host)
                self.assertEqual(len(control.zone_list.arrangedSubviews()), 0)
                self.assertFalse(control.window.isVisible())
                path = os.environ.get("BEAMER_CROSSEDIT_RENDER_DIR")
                records.append(dict(width=width, appearance=appearance,
                                    editor=rect_list(zones_host.bounds()),
                                    canvas=rect_list(surface.frame()), visible=False))
                if path:
                    destination = Path(path)
                    destination.mkdir(parents=True, exist_ok=True)
                    (destination / f"{appearance}-{width}-page.png").write_bytes(opaque_capture(control.pages["crossing"].documentView()))
                    (destination / f"{appearance}-{width}-editor.png").write_bytes(opaque_capture(zones_host))
                    (destination / f"{appearance}-{width}-viewport.png").write_bytes(opaque_capture(control.window.contentView()))
        if os.environ.get("BEAMER_CROSSEDIT_RENDER_DIR"):
            (Path(os.environ["BEAMER_CROSSEDIT_RENDER_DIR"]) / "geometry.json").write_text(json.dumps(records, indent=2) + "\n")
