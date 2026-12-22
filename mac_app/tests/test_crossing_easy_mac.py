"""Easy Crossing mode, six Arrange-view visual fixes, click popover/notch, and Advanced edges deck (macOS)."""

import copy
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
from core import crossing_state, desk_zones, profiles
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from core.tests.crossing_harness import per_screen_layout
from test_crossing_page_machines import BEE, SEA, Page, token
from wake import WakingController


class CrossingEasyMacTests(Page):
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

    def test_easy_mode_is_default_crossing_page_with_identify_and_contextual_fixes(self):
        window = self._window()
        page = window.crossing_page

        self.assertTrue(page.arranging)
        self.assertFalse(page.showing_advanced_edges)
        self.assertTrue(page.advanced_edges.isHidden())
        self.assertFalse(window.atlas_canvas.isHiddenOrHasHiddenAncestor())
        self.assertTrue(window.atlas_canvas.easy_mode)
        self.assertTrue(page.arrange_button.view.isHidden())
        self.assertFalse(window.identify_screens_button.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(window.fit_map_button.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(window.match_real_sizes_button.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(page.screen_editor.view.isHidden())
        self.assertFalse(page.screen_editor.hint.view.isHidden())
        self.assertTrue(page.screen_editor.resolution_row.isHidden())
        self.assertTrue(page.overlap_fix.isHidden())
        self.assertEqual(
            window.atlas_canvas_hint.text,
            "Drag to arrange. Click an edge to change it. More tips",
        )
        self.assertFalse(page.easy_legend.isHiddenOrHasHiddenAncestor())
        self.assertIs(page.crossing_sharing.control, window.ways_switch.view)
        self.assertTrue(page.advanced_active_banner_view.isHidden())
        self.assertTrue(page.upgrade_notice_banner_view.isHidden())
        self.assertTrue(page.shared_custom_banner_view.isHidden())

    def test_easy_hint_keeps_one_line_above_the_legend_at_1000_pt(self):
        import diagram
        import theme
        window = self._window()
        page = window.crossing_page
        window.window.setFrame_display_(((100000, 100000), (1000, 900)), False)
        window.window.contentView().layoutSubtreeIfNeeded()
        caption = window.atlas_canvas_hint.view
        width = diagram._text_width(window.atlas_canvas_hint.text, theme.font(theme.TYPE["note"]))
        self.assertGreaterEqual(caption.frame().size.width + 1.0, width)
        self.assertLess(caption.frame().size.height, 2 * theme.TYPE["note"] + 2)
        # The legend sits below the hint, not beside it.
        self.assertTrue(page.easy_footer.orientation() == 1)
        self.assertFalse(page.easy_legend.isHiddenOrHasHiddenAncestor())

    def test_six_visual_fixes_individual_screen_titles_and_no_stray_grip(self):
        canvas = diagram.AtlasCanvas.alloc().init().setup()
        canvas.setFrame_(((0, 0), (720, 260)))
        canvas.set_easy_mode(True)

        own = "own-mac"
        multi_peer = "studio-pc"
        single_peer = "laptop"
        layout = per_screen_layout(own, multi_peer, a_sizes=((160, 90), (160, 90)), b_sizes=((160, 90), (160, 90)))
        tiles = {
            own: {"x": 0, "y": 0, "w": 160, "h": 90,
                  "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}},
            multi_peer: layout[multi_peer],
            single_peer: {"x": -220, "y": 0, "w": 160, "h": 90,
                          "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}},
        }
        states = {
            own: {"state": "this", "linked": True},
            multi_peer: {"state": "edge", "linked": True, "crosses": True},
            single_peer: {"state": "gap", "linked": True, "crosses": False},
        }
        labels = {own: "This Mac", multi_peer: "Studio Workstation", single_peer: "MacBook Pro"}
        canvas.locked_at = lambda machine, display: False
        canvas.show_layout(tiles, states, labels, own, multi_peer)
        canvas._draw(False)

        # Fix 1: no always-on padlocks inside unlocked tiles; lock glyphs appear only when locked.
        self.assertTrue(all(btn.isHidden() for btn in canvas.padlocks.values()))
        self.assertTrue(all(layer.isHidden() for layer in canvas.lock_glyph_layers.values()))

        screens = [layer for layer in canvas.display_layers[multi_peer] if not layer.isHidden()]
        self.assertEqual(
            sorted(str(layer.sublayers()[0].string()) for layer in screens),
            ["Studio Workstation\nScreen 1", "Studio Workstation\nScreen 2"],
        )
        grip = canvas.resize_layers[multi_peer]
        self.assertFalse(grip.isHidden())
        grip_bounds = diagram.Quartz.CGPathGetBoundingBox(grip.path())
        self.assertTrue(any(AppKit.NSContainsRect(layer.frame(), grip_bounds) for layer in screens))

        # Fix 3: status pills sit cleanly below screen boxes (zero overlap with screen frames)
        # and behind their text layer so pill backgrounds never occlude the status label.
        frames, _ = canvas._map()
        sublayers = list(canvas.layer().sublayers())
        for peer in (multi_peer, single_peer):
            pill = canvas.outcome_pill_layers[peer]
            outcome = canvas.outcome_for_tile[peer]
            self.assertFalse(pill.isHidden())
            self.assertFalse(outcome.isHidden())
            self.assertLess(sublayers.index(pill), sublayers.index(outcome))
            tile_rect = diagram._rect(frames[peer])
            self.assertGreaterEqual(AppKit.NSMinY(pill.frame()), AppKit.NSMaxY(tile_rect))
            self.assertFalse(AppKit.NSIntersectsRect(pill.frame(), tile_rect))

        # Fix 4: permanent interior 3x3 grid lines are hidden.
        self.assertEqual(sum(not layer.isHidden() for layer in canvas.grid_layers), 0)

        # Fix 5: no stray "1" badges on 1-screen computers; 2+ screen computers keep 1 & 2.
        self.assertEqual(canvas.display_number_layers[own], [])
        self.assertEqual(canvas.display_number_layers[single_peer], [])
        self.assertEqual(sorted(str(l.string()) for l in canvas.display_number_layers[multi_peer]), ["1", "2"])

        # Identify screens reveals 1-screen badges temporarily.
        canvas.set_identifying(True)
        canvas._draw(False)
        self.assertEqual([str(l.string()) for l in canvas.display_number_layers[own]], ["1"])
        self.assertEqual([str(l.string()) for l in canvas.display_number_layers[single_peer]], ["1"])

        # Locking a screen shows only the tiny lock glyph and reserves right gutter.
        canvas.locked_at = lambda machine, display: machine == own and str(display) == "0"
        canvas._draw(False)
        self.assertFalse(canvas.lock_glyph_layers[(own, "0")].isHidden())

    def test_easy_edge_popover_edits_edge_thirds_corners_notch_and_screen_lock(self):
        window = self._window()
        own = window.own_id()

        # Edge third -> switch scope to middle third and set Hold (job=None).
        anchor = AppKit.NSMakeRect(196, 116, 8, 8)
        window._open_easy_edge_popover("0", "edge", "right", "middle", anchor)
        pop = window._easy_edge_popover
        self.assertIsInstance(pop, easy_edge_popover.EasyEdgePopover)
        self.assertEqual(pop.scope, "whole")
        pop.set_scope("middle")
        self.assertEqual(pop.scope, "middle")
        self.assertIn("hold", pop.item_buttons)
        self.assertIn("wrap", pop.item_buttons)
        self.assertIn(f"peer:{SEA}", pop.item_buttons)
        pop.item_buttons["hold"].view.performClick_(None)

        doc = desk_zones.normalise(profiles.effective_zone_document(self.store.current()))
        part_state = desk_zones.easy_part_job(doc, own, "0", "right", "middle")
        self.assertEqual(part_state["status"], "override")
        self.assertIsNone(part_state["job"])
        # Re-opening a mixed edge opens directly on the clicked third.
        window._open_easy_edge_popover("0", "edge", "right", "middle", anchor)
        self.assertEqual(window._easy_edge_popover.scope, "middle")
        window._easy_edge_popover.close()

        # Whole left edge -> Swap target to BEE (non-touching; SEA touches left), then back to touching SEA.
        window._open_easy_edge_popover("0", "edge", "left", "whole", anchor)
        pop = window._easy_edge_popover
        pop.item_buttons[f"peer:{BEE}"].view.performClick_(None)
        doc = desk_zones.normalise(profiles.effective_zone_document(self.store.current()))
        left_state = desk_zones.easy_part_job(doc, own, "0", "left", "whole")
        self.assertEqual(left_state["status"], "override")
        self.assertEqual(left_state["job"], {"kind": "cross", "target": BEE})
        window._open_easy_edge_popover("0", "edge", "left", "whole", anchor)
        window._easy_edge_popover.item_buttons[f"peer:{SEA}"].view.performClick_(None)
        doc = desk_zones.normalise(profiles.effective_zone_document(self.store.current()))
        self.assertEqual(desk_zones.easy_part_job(doc, own, "0", "left", "whole")["status"], "automatic")

        # Corner -> Next desktop.
        window._open_easy_edge_popover("0", "corner", "top_right", None, anchor)
        pop = window._easy_edge_popover
        pop.item_buttons["next"].view.performClick_(None)
        doc = desk_zones.normalise(profiles.effective_zone_document(self.store.current()))
        corner_state = desk_zones.easy_corner_job(doc, own, "0", "top_right")
        self.assertEqual(corner_state["status"], "override")
        self.assertEqual(corner_state["job"], {"kind": "next"})

        # MacBook notch -> Block.
        window._open_easy_edge_popover("0", "notch", "notch", None, anchor)
        pop = window._easy_edge_popover
        pop.item_buttons["hold"].view.performClick_(None)
        doc = desk_zones.normalise(profiles.effective_zone_document(self.store.current()))
        notch_state = desk_zones.easy_notch_job(doc, own, "0")
        self.assertEqual(notch_state["status"], "override")
        self.assertEqual(notch_state["job"], {"kind": "blocked"})

        # Toggle screen lock from popover.
        window._open_easy_edge_popover("0", "edge", "bottom", "whole", anchor)
        pop = window._easy_edge_popover
        pop.item_buttons["lock"].view.performClick_(None)
        self.assertTrue(profiles.screen_locked(self.store.current(), own, "0"))

    def test_easy_edge_popover_rows_speak_state_and_follow_window_size(self):
        pop = easy_edge_popover.EasyEdgePopover(
            kind="corner", target_id="top_left", display="0", display_label="", computer_label="This Mac",
            current_for_scope=lambda _s: {"status": "override", "job": None}, zoom=3.0)
        hold = pop.item_buttons["hold"]
        # The tick replaces the word "Active" on screen; VoiceOver still reads it.
        self.assertEqual(str(hold.view.accessibilityLabel()), "Keep pointer here (Active)")
        self.assertEqual((hold.mark.text, hold.value.text), ("✓", ""))
        self.assertTrue(hold.view.isAccessibilitySelected())
        self.assertEqual(str(pop.item_buttons["desktop"].view.accessibilityLabel()), "Go to desktop… (1–16 ›)")
        full = pop.content_size()
        # Down arrow moves to the next row, in a plain window like the popover's own.
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), full), 0, AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        window.setContentView_(pop.controller.view())
        window.makeFirstResponder_(hold.view)
        down = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, window.windowNumber(), None,
            AppKit.NSDownArrowFunctionKey, AppKit.NSDownArrowFunctionKey, False, 125)
        hold.view.keyDown_(down)
        self.assertEqual(window.firstResponder(), pop.item_buttons["next"].view)
        self.assertEqual(full.width, 336 * 3)
        self.assertFalse(pop.scroll.hasVerticalScroller())
        pop._max_height = 400
        self.assertEqual(pop.content_size().height, 400)
        self.assertTrue(pop.scroll.hasVerticalScroller())

    def test_advanced_edges_search_reveals_the_map_switch_and_skips_an_empty_reset_section(self):
        window = self._window()
        page = window.crossing_page
        page.show_advanced_edges(True)
        self.assertTrue(page.sections['advanced-mode'].view.isHidden())
        window.settings_filter.set_query("Advanced edges")
        match = window.settings_filter.matches[0]
        self.assertIs(window.settings_filter.targets[(match.page, match.key)][0], page.advanced_edges_row.view)
        window.settings_filter.open_result(match)
        self.assertFalse(page.showing_advanced_edges)
        self.assertFalse(page.advanced_edges_switch.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(page.advanced_edges_switch.value)

    def test_advanced_edges_master_switch_pauses_and_restores_custom_zones(self):
        window = self._window()
        page = window.crossing_page
        own = window.own_id()
        custom_doc = desk_zones.paint(
            desk_zones.empty(), own, "0",
            [{"side": "right", "span": [0.12, 0.58]}],
            {"kind": "cross", "target": BEE},
            zone_id="custom-span-mac-1",
        )
        self.assertTrue(window._profile_event(crossing_state.set_zone_document, custom_doc))
        window.refresh()

        settings = self.store.current()
        self.assertTrue(profiles.advanced_edges_on(settings))
        self.assertTrue(page.advanced_active_banner_view.isHidden())
        self.assertTrue(page.advanced_edges_switch.value)
        self.assertFalse(page.sections['advanced-mode'].view.isHidden())

        # Turning Advanced off pauses custom zones without deleting them.
        window._toggle_advanced_edges(False, confirm=False)
        settings = self.store.current()
        self.assertFalse(profiles.advanced_edges_on(settings))
        self.assertTrue(profiles.custom_zones_paused(settings))
        self.assertEqual(profiles.effective_zone_document(settings)["zones"], [])
        self.assertEqual(len(settings["crossing_own"]["paused_zones"]), 1)

        # Turning Advanced back on restores the exact custom zone untouched.
        window._toggle_advanced_edges(True)
        settings = self.store.current()
        self.assertTrue(profiles.advanced_edges_on(settings))
        self.assertFalse(profiles.custom_zones_paused(settings))
        restored = profiles.effective_zone_document(settings)["zones"]
        self.assertEqual([z["id"] for z in restored], ["custom-span-mac-1"])
        self.assertEqual(restored[0]["path"], [{"side": "right", "span": [0.12, 0.58]}])

        # Reset custom zones permanently clears custom spans.
        window._reset_custom_zones(confirm=False)
        settings = self.store.current()
        self.assertFalse(profiles.has_own_custom_zones(settings))
        self.assertTrue(page.sections['advanced-mode'].view.isHidden())
        self.assertEqual(profiles.effective_zone_document(settings)["zones"], [])

    def test_painted_zones_open_crossing_on_map_with_advanced_edges_active(self):
        window = self._window()
        page = window.crossing_page
        custom_doc = desk_zones.paint(
            desk_zones.empty(), window.own_id(), "0",
            [{"side": "right", "span": [0.12, 0.58]}],
            {"kind": "cross", "target": BEE},
            zone_id="custom-span-mac-open",
        )
        self.assertTrue(window._profile_event(crossing_state.set_zone_document, custom_doc))
        window.refresh()

        window._select_page("overview")
        self.assertFalse(page.showing_advanced_edges)
        window._select_page("crossing")
        # Granular edge segments stay directly on the Crossing map rather than jumping to a Paint deck.
        self.assertFalse(page.showing_advanced_edges)
        self.assertFalse(page.main.isHidden())
        self.assertTrue(window.atlas_canvas.advanced_edges)
        self.assertTrue(page.advanced_edges_switch.value)

        # A link into the secondary deck (VM screen) still opens it cleanly.
        window._select_page("overview")
        window.settings_filter.open_destination("crossing", "vm-screen", remember=False)
        self.assertTrue(page.showing_advanced_edges)

        # Back to Crossing returns to the map.
        page.show_advanced_edges(False)
        self.assertFalse(page.main.isHidden())

        # Switching Advanced edges off pauses custom segments and returns to Easy mode on the map.
        window._toggle_advanced_edges(False, confirm=False)
        self.assertFalse(window.atlas_canvas.advanced_edges)
        self.assertFalse(page.advanced_edges_switch.value)

    def test_narrow_screen_tiles_fit_their_label_whole(self):
        import diagram
        import theme
        self.assertEqual(diagram.fitted_screen_label("Screen 1", 1, 400), ("Screen 1", theme.TYPE["note"]))
        full = diagram._text_width("Screen 2", theme.font(theme.TYPE["note"], 600))
        text, size = diagram.fitted_screen_label("Screen 2", 2, full - 2)
        self.assertEqual(text, "Screen 2")
        self.assertLess(size, theme.TYPE["note"])
        self.assertLessEqual(diagram._text_width(text, theme.font(size, 600)), full - 2)
        # Too narrow for any size: the number alone, never "Scre…".
        self.assertEqual(diagram.fitted_screen_label("Screen 2", 2, 20)[0], "2")

    def test_settings_search_deep_links_into_advanced_edges_deck(self):
        window = self._window()
        page = window.crossing_page
        for query in ("Cross into a virtual machine", "Screen size on the map", "Crossing routes by computer"):
            with self.subTest(query=query):
                page.show_advanced_edges(False)
                window.settings_filter.set_query(query)
                self.assertTrue(window.settings_filter.matches, f"no Settings Search result for {query!r}")
                window.settings_filter.open_result(window.settings_filter.matches[0])
                self.assertEqual(window.page, "crossing")
                self.assertTrue(page.showing_advanced_edges)


if __name__ == "__main__":
    unittest.main()
