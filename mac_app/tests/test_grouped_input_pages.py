"""Grouped input journeys use retained controls in an unordered synthetic window."""
import unittest
import tokens
from design_offscreen import offscreen_control_window, settle, AppKit
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from test_click_focus import key
from Foundation import NSDate, NSRunLoop


class GroupedInputPages(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)

    def navigate(self, page):
        self.control.sidebar.rows[page][1].keyDown_(key(self.control.window, ' ', 49))
        settle(self.control.window)
        self.assertEqual(self.control.page, page)

    def reveal(self, view):
        view.scrollRectToVisible_(view.bounds())
        settle(self.control.window)
        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        self.assertGreater(view.bounds().size.width, 0)
        self.assertGreater(view.bounds().size.height, 0)

    def wait(self):
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(1.1))
        self.control.refresh()
        settle(self.control.window)

    def test_disclosure_controls_survive_page_return_and_refresh(self):
        control = self.control
        self.navigate('features')
        self.assertIn('features', control.grouped_disclosures)
        retained = control.route_key.view
        disclosure = control.input_disclosures['key-routes']
        self.assertFalse(disclosure.is_open)
        self.assertTrue(control.route_source.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.media_receive.view.isHiddenOrHasHiddenAncestor())
        disclosure.button.view.performClick_(None)
        settle(control.window)
        self.assertTrue(disclosure.is_open)
        self.assertFalse(retained.isHiddenOrHasHiddenAncestor())
        self.wait()
        self.assertTrue(retained.isDescendantOf_(control.page_bodies['features']))
        self.assertFalse(retained.isHiddenOrHasHiddenAncestor())
        self.navigate('readiness')
        self.navigate('features')
        self.assertFalse(disclosure.is_open)
        self.assertIs(control.route_key.view, retained)

    def test_every_disclosure_opens_help_and_closes_without_saving(self):
        control = self.control
        self.navigate('features')
        saves = control.settings_store.save.call_count
        for disclosure in control.input_disclosures.values():
            self.reveal(disclosure.button.view)
            disclosure.button.view.performClick_(None)
            settle(control.window)
            self.assertTrue(disclosure.is_open)
            self.wait()
            labels = []
            pending = [disclosure.well.view]
            while pending:
                view = pending.pop()
                if isinstance(view, AppKit.NSTextField) and view.stringValue():
                    if not view.isHiddenOrHasHiddenAncestor():
                        labels.append(view)
                pending.extend(view.subviews())
            self.assertTrue(labels, disclosure.button.title)
            for view in labels:
                self.assertGreater(view.bounds().size.width, 0)
                self.assertGreater(view.bounds().size.height, 0)
            disclosure.button.view.performClick_(None)
            settle(control.window)
            self.assertFalse(disclosure.is_open)
        self.assertEqual(control.settings_store.save.call_count, saves)

    def test_two_hundred_open_close_events_keep_recorder_and_rows(self):
        self.navigate('features')
        row = self.control.input_disclosures['local-keys']
        self.reveal(row.button.view)
        retained = self.control.ignored_recorder.view
        for _ in range(200):
            row.button.view.performClick_(None)
        settle(self.control.window)
        self.assertFalse(row.is_open)
        row.button.view.performClick_(None)
        settle(self.control.window)
        self.assertTrue(retained.isDescendantOf_(row.well.view))
        self.reveal(retained)
        self.wait()
        self.assertIs(self.control.ignored_recorder.view, retained)

    def test_parent_switch_updates_child_well_through_native_key_event(self):
        self.navigate('features')
        switch = self.control.independent_sources_switch
        self.assertTrue(switch.view.isHiddenOrHasHiddenAncestor())
        self.control.feature_ledger.select('input-sources')
        self.reveal(switch.view)
        self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())
        before = switch.value
        switch.view.keyDown_(key(self.control.window, ' ', 49))
        settle(self.control.window)
        self.assertEqual(switch.value, not before)
        self.assertEqual(self.control.input_wells[0].view.alphaValue(), 1 if not before else 0.42)
        self.assertTrue(all(menu.popup.isEnabled() == (not before)
                            for menu in self.control.source_choices.values()))
        self.wait()
        self.assertTrue(all(menu.view.isDescendantOf_(self.control.input_wells[0].view)
                            for menu in self.control.source_choices.values()))

    def test_closing_local_keys_cancels_armed_recorder(self):
        self.navigate('features')
        row = self.control.input_disclosures['local-keys']
        row.button.view.performClick_(None)
        recorder = self.control.ignored_recorder
        self.reveal(recorder.view)
        recorder.view.keyDown_(key(self.control.window, ' ', 49))
        self.assertIsNotNone(recorder.monitor)
        row.button.view.performClick_(None)
        settle(self.control.window)
        self.assertFalse(row.is_open)
        self.assertIsNone(recorder.monitor)

    def test_search_includes_collapsed_help_and_reveals_current_root(self):
        self.navigate('features')
        search = self.control.settings_filter
        for query, key_name in (('When you change this, your keyboard and mouse work here again', 'input-mode'),
                                ('Automatic accepts an available source', 'input-sources'),
                                ('Only keys allowed here can arrive', 'key-source'),
                                ('until you move this Mac', 'idle-pointer')):
            search.set_query(query)
            entry = next(entry for entry in search.matches if entry.page == 'features' and entry.key == key_name)
            search.open_result(entry)
            settle(self.control.window)
            if key_name in self.control.input_disclosures:
                self.assertTrue(self.control.input_disclosures[key_name].is_open)
            else:
                # Short help is fine print in place, so search shows it without a row to open.
                self.assertIn(key_name, ('input-mode', 'input-sources', 'key-source', 'idle-pointer'))
                labels = []
                pending = [self.control.feature_modules[key_name]]
                while pending:
                    view = pending.pop()
                    if isinstance(view, AppKit.NSTextField) and query in str(view.stringValue()):
                        labels.append(view)
                    pending.extend(view.subviews())
                self.assertEqual(len(labels), 1)
                self.assertFalse(labels[0].isHiddenOrHasHiddenAncestor())

    def test_beam_activation_switch_remains_mounted_after_refresh(self):
        self.navigate('features')
        control = self.control.beam_workbench.enabled.view
        self.reveal(control)
        self.assertTrue(control.isDescendantOf_(self.control.page_bodies['features']))
        self.wait()
        self.assertFalse(control.isHiddenOrHasHiddenAncestor())
        self.assertTrue(control.isDescendantOf_(self.control.page_bodies['features']))

    def test_open_components_keep_child_edges_at_1800_in_both_appearances(self):
        self.navigate('features')
        control = self.control
        control.window.setFrame_display_(((100000, 100000), (1800, 860)), False)
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            for disclosure in control.input_disclosures.values():
                if not disclosure.is_open:
                    disclosure.button.view.performClick_(None)
            settle(control.window)
            self.assertLessEqual(control.page_bodies['features'].bounds().size.width, tokens.PAGE_CONTENT_MAX)
            for well in (*control.input_wells, control.input_disclosures['key-routes'].well):
                for row in well.rows:
                    if row.title.text:
                        title = row.title.view
                        rect = title.superview().convertRect_toView_(title.alignmentRectForFrame_(title.frame()), well.view)
                        self.assertAlmostEqual(rect.origin.x, 12, delta=1)
                        self.assertEqual(row.title.size, 12.5)
                        self.assertGreater(rect.size.width, 0)
                        self.assertGreater(rect.size.height, 0)
    def test_input_sections_and_retained_controls_fit_component_widths(self):
        control = self.control
        control._select_page('features')
        self.assertEqual(tuple(control.input_panels)[:5], ('sending', 'media', 'keyboard', 'pointer', 'protection'))
        rows = set(control.input_disclosures.values())
        self.assertEqual([row.button.title for row in rows], ['More'] * 3)
        self.assertEqual(len({row.button.view.accessibilityLabel() for row in rows}), 3)
        for row in rows:
            self.assertFalse(row.is_open)
        for view in (control.independent_sources_switch.view, control.route_key.view, control.ignored_recorder.view):
            self.assertTrue(view.isHiddenOrHasHiddenAncestor())
        for view in (control.modifier_select.view, control.keyboard_sync_box.view, control.shared_pointer_box.view):
            self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        control.feature_ledger.select('input-sources')
        for width in (640, 900, 1800):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            settle(control.window)
            self.assertLessEqual(control.page_bodies['features'].bounds().size.width, tokens.PAGE_CONTENT_MAX)
            for view in (control.input_mode_select.view, control.source_choices['keyboard'].view,
                         control.route_media_target.view, control.media_receive.view, control.pointer_ruler.view,
                         control.scroll_ruler.view, control.pointer_box.view):
                self.assertTrue(view.isDescendantOf_(control.page_bodies['features']))
                self.assertGreater(view.bounds().size.width, 0)
                self.assertGreater(view.bounds().size.height, 0)
        self.assertFalse(control.window.isVisible())
