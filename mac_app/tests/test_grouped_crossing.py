import sys
import copy
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tokens
from design_offscreen import offscreen_control_window, settle, AppKit
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class GroupedCrossing(unittest.TestCase):
    def key(self, view, characters=' ', code=49):
        view.keyDown_(AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, self.control.window.windowNumber(), None,
            characters, characters, False, code))

    def navigate(self, page):
        self.key(self.control.sidebar.rows[page][1])
        settle(self.control.window)
        self.assertEqual(self.control.page, page)

    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        def save_settings(settings):
            self.control.settings_store._cache = copy.deepcopy(settings)
            return settings
        self.control.settings_store.save_settings = save_settings
        self.control.controller.book._load = self.control.settings_store.current
        self.control.controller.book._save = save_settings
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)
        self.control._select_page('crossing')
        settle(self.control.window)

    def test_grouped_structure_and_centred_column(self):
        control = self.control
        page = control.crossing_page
        self.assertEqual(tuple(page.grouped_panels), ('map', 'mode', 'back', 'shortcut', 'guard'))
        for key in ('advanced-mode', 'vm-display', 'display-size', 'ways'):
            self.assertIn(key, page.sections)
        self.assertNotIn('advanced-zones', page.sections)
        self.assertNotIn(control.map_display_size_row, page.grouped_panels['map'].rows)
        self.assertIn(control.map_display_size_row, page.sections['display-size'].rows)
        for width in (640, 900, 1800):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            settle(control.window)
            body = control.page_bodies['crossing']
            free = control.pages['crossing'].documentView().bounds().size.width
            self.assertAlmostEqual(body.bounds().size.width, min(tokens.CROSSING_CONTENT_MAX, free - 56), delta=1)
            self.assertFalse(control.window.isVisible())
            for panel in page.grouped_panels.values():
                self.assertEqual(panel.title.size, 15)
                for row in panel.rows:
                    title = getattr(row, 'title', None)
                    if title is not None and title.text and not row.view.isHiddenOrHasHiddenAncestor():
                        view = title.view
                        rect = view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), panel.panel)
                        self.assertAlmostEqual(rect.origin.x, 16, delta=1)
        self.assertEqual(page.shake_well.rows[0].title.size, 12.5)

    def test_vm_labels_remain_readable_and_map_tools_fit(self):
        from test_complayout import ComplayoutTests
        control = ComplayoutTests.make_window(self, cleanup=self.addCleanup)
        control._select_page('crossing')
        control.crossing_page.show_advanced_edges(True)
        vm = control.crossing_page.grouped_vm
        for width in (640, 900, 2560):
            control._apply_appearance('light' if width == 640 else 'dark')
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            vm.button.view.performClick_(None)
            settle(control.window)
            self.assertTrue(vm.is_open)
            self.assertFalse(vm.well.view.isHiddenOrHasHiddenAncestor())
            for row in vm.well.rows[:3]:
                self.assertGreaterEqual(row.title.view.bounds().size.width, 80, row.title.text)
                rect = row.control.convertRect_toView_(row.control.bounds(), row.view)
                self.assertGreaterEqual(rect.origin.x, 0)
                self.assertLessEqual(AppKit.NSMaxX(rect), row.view.bounds().size.width + 1)
            vm.button.view.performClick_(None)

    def test_disclosure_events_survive_refresh_and_page_return(self):
        control = self.control
        page = control.crossing_page
        retained = (control.key_recorder.view, control.home_chord.view, control.shake_switch.view,
                    control.crossing_mode_choice.view, control.crossing_ledger)
        self.assertGreaterEqual(len(page.grouped_disclosures), 5)
        for row in page.grouped_disclosures:
            extra = row.view.isDescendantOf_(page.extras)
            advanced = row.view.isDescendantOf_(page.advanced_edges)
            if extra != page.showing_extras:
                if page.showing_advanced_edges:
                    page.advanced_back_button.view.performClick_(None)
                    settle(control.window)
                (control.crossing_extra_button.view if extra else page.back_button.view).performClick_(None)
                settle(control.window)
            if advanced != page.showing_advanced_edges:
                (page.advanced_edges_button.view if advanced else page.advanced_back_button.view).performClick_(None)
                settle(control.window)
            self.assertFalse(row.button.view.isHiddenOrHasHiddenAncestor(), row.button.view.accessibilityLabel())
            row.button.view.scrollRectToVisible_(row.button.view.bounds())
            row.button.view.performClick_(None)
            settle(control.window)
            self.assertTrue(row.is_open)
            control.refresh()
            settle(control.window)
            self.assertTrue(row.is_open)
            self.assertGreater(row.well.view.bounds().size.height, 0)
            row.button.view.performClick_(None)
            self.assertFalse(row.is_open)
        if page.showing_extras:
            page.back_button.view.performClick_(None)
        if not page.showing_advanced_edges:
            page.advanced_edges_button.view.performClick_(None)
            settle(control.window)
        row = page.grouped_other
        for _ in range(200):
            row.button.view.performClick_(None)
        self.assertFalse(row.is_open)
        row = page.grouped_disclosures[0]
        row.button.view.performClick_(None)
        self.navigate('readiness')
        self.navigate('crossing')
        settle(control.window)
        self.assertFalse(row.is_open)
        for view in retained:
            self.assertIs(view.window(), control.window)

    def test_shake_click_keeps_child_values_after_poll(self):
        from Foundation import NSDate, NSRunLoop
        control = self.control
        page = control.crossing_page
        before = control.shake_switch.value
        control.shake_switch.view.keyDown_(AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, control.window.windowNumber(), None, ' ', ' ', False, 49))
        self.assertNotEqual(control.shake_switch.value, before)
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(1.05))
        control.refresh()
        settle(control.window)
        self.assertEqual(page.shake_well.view.alphaValue(), 1 if control.shake_switch.value else .65)
        self.assertIs(control.shake_sensitivity.view.window(), control.window)
        self.assertEqual(control.shake_sensitivity.popup.isEnabled(), control.shake_switch.value)

    def test_arrangement_and_extra_deck_return_keep_live_controls(self):
        control = self.control
        page = control.crossing_page
        self.assertTrue(page.arranging)
        self.assertFalse(control.atlas_canvas.isHiddenOrHasHiddenAncestor())
        page.advanced_edges_button.view.performClick_(None)
        settle(control.window)
        self.assertTrue(page.showing_advanced_edges)
        self.assertFalse(control.edge_canvas.isHiddenOrHasHiddenAncestor())
        page.advanced_back_button.view.performClick_(None)
        settle(control.window)
        self.assertFalse(page.showing_advanced_edges)
        self.assertFalse(control.atlas_canvas.isHiddenOrHasHiddenAncestor())
        self.assertIs(control.shortcut_module.view, page.shortcut_well.view)
        self.assertIs(control.pointer_module.view, control.crossing_modules['crossing-guard'])
        control.crossing_extra_button.view.performClick_(None)
        settle(control.window)
        self.assertTrue(page.showing_extras)
        self.assertTrue(page.sections['desktop-actions'].view.isDescendantOf_(page.extras))
        page.back_button.view.performClick_(None)
        settle(control.window)
        self.assertFalse(page.showing_extras)
        page.show_advanced_edges(True)
        settle(control.window)
        page.grouped_other.button.view.performClick_(None)
        settle(control.window)
        ledger_row = next(iter(control.crossing_ledger.rows.values()))
        self.assertFalse(ledger_row.jump.view.isHiddenOrHasHiddenAncestor())
        self.key(ledger_row.jump.view)
        settle(control.window)
        recorder = control.shortcut_customiser.rows['peer:' + ledger_row.peer]['recorder']
        self.assertFalse(recorder.view.isHiddenOrHasHiddenAncestor())
        self.key(recorder.view)
        self.assertIsNotNone(recorder.monitor)
        self.navigate('readiness')
        self.assertIsNone(recorder.monitor)
        self.navigate('crossing')
        self.key(control.home_chord.view)
        self.assertIsNotNone(control.home_chord.monitor)
        self.navigate('readiness')
        self.assertIsNone(control.home_chord.monitor)
        self.navigate('crossing')
        self.assertFalse(control.home_chord.view.isHiddenOrHasHiddenAncestor())

    def test_shared_shortcut_only_mode_survives_sidebar_return(self):
        control = self.control
        page = control.crossing_page
        settle(control.window)
        self.assertFalse(control.ways_switch.view.isHiddenOrHasHiddenAncestor())
        if not control.ways_switch.value:
            self.key(control.ways_switch.view)
        settle(control.window)
        self.assertFalse(control.crossing_mode_choice.view.isHiddenOrHasHiddenAncestor())
        cell = next(cell for value, cell, _words in control.crossing_mode_choice.cells if value == 'shortcut')
        self.key(cell)
        settle(control.window)
        self.assertTrue(control._shortcut_only)
        self.assertTrue(control.edge_editor.isHiddenOrHasHiddenAncestor())
        self.navigate('readiness')
        self.navigate('crossing')
        self.assertEqual(control.crossing_mode_choice.value, 'shortcut')
        self.assertTrue(control.edge_editor.isHiddenOrHasHiddenAncestor())

    def test_one_and_five_computers_keep_a_single_narrow_document(self):
        from test_window_geometry import offscreen_control_window as build
        for count in (1, 5):
            control = build(computers=count, cleanup=self.addCleanup)
            self.addCleanup(control.window.close)
            self.addCleanup(control.previews.stop)
            self.addCleanup(control.appearance_watch.stop)
            control.window.setFrame_display_(((100000, 100000), (640, 860)), False)
            control._select_page('crossing')
            settle(control.window)
            page = control.pages['crossing']
            self.assertLessEqual(page.documentView().frame().size.width, page.contentView().bounds().size.width + 1)
            self.assertFalse(control.window.isVisible())

    def test_search_uses_retained_grouped_section_roots(self):
        control = self.control
        search = control.settings_filter
        entries = search.entries()
        entry = next(entry for entry in entries if entry.page == 'crossing' and entry.key == 'crossing:back')
        search.open_result(entry)
        settle(control.window)
        self.assertFalse(control.home_chord.view.isHiddenOrHasHiddenAncestor())
        self.assertIs(search.targets[('crossing', 'crossing:back')][0], control.crossing_page.sections['back'].view)

    def test_map_header_has_fit_and_match_buttons_and_fit_resets_zoom(self):
        from unittest import mock

        control = self.control
        heading = control.crossing_page.sections['map'].heading_row
        arranged = list(heading.arrangedSubviews())
        buttons = (control.identify_screens_button, control.fit_map_button, control.match_real_sizes_button)
        for button in buttons:
            self.assertIs(button.view.superview(), heading)
            self.assertFalse(button.view.isHiddenOrHasHiddenAncestor())
            self.assertTrue(button.view.isEnabled())
        indices = [arranged.index(button.view) for button in buttons]
        self.assertEqual(indices, sorted(indices))
        self.assertEqual(control.fit_map_button.title, 'Fit')
        self.assertEqual(control.match_real_sizes_button.title, 'Match reported screen sizes')
        self.assertEqual(control.match_real_sizes_button.view.toolTip(),
                         'Sets each screen to its real size. This replaces sizes you typed in.')

        for width in (640, 900, 1800):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            settle(control.window)
            for button in buttons:
                rect = button.view.convertRect_toView_(button.view.bounds(), heading)
                self.assertGreaterEqual(AppKit.NSMinX(rect), -1)
                self.assertLessEqual(AppKit.NSMaxX(rect), heading.bounds().size.width + 1)

        canvas = control.atlas_canvas
        frames, fit_scale = canvas._map()
        self.assertEqual(canvas.viewport.zoom, 1.0)
        canvas.viewport.zoom_at(200, 120, canvas.bounds().size.width, canvas.bounds().size.height, -0.5)
        canvas._draw(False)
        self.assertNotEqual(canvas.viewport.zoom, 1.0)
        self.assertTrue(canvas._show_recentre())
        self.assertEqual(canvas.recentre_label.string(), 'Recentre' if canvas._can_recentre_tile() else 'Fit')

        control.fit_map_button.view.performClick_(None)
        settle(control.window)
        self.assertEqual(canvas.viewport.zoom, 1.0)
        self.assertEqual(canvas.viewport.pan, (0.0, 0.0))
        self.assertEqual(canvas._map(), (frames, fit_scale))

        canvas.viewport.zoom_at(200, 120, canvas.bounds().size.width, canvas.bounds().size.height, 0.6)
        canvas._draw(False)
        self.assertNotEqual(canvas.viewport.zoom, 1.0)
        self.assertTrue(canvas.recentre_selected())
        self.assertEqual(canvas.viewport.zoom, 1.0)
        self.assertEqual(canvas.viewport.pan, (0.0, 0.0))

        with mock.patch.object(control.controller, 'crossing_event',
                               return_value={'accepted': True, 'reason': 'ok'}) as event:
            control.match_real_sizes_button.view.performClick_(None)
        event.assert_called_once()
