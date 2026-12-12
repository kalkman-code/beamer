"""Disclosure events use synthetic views and never order a window."""

import unittest
import json
import os
from unittest.mock import patch
from pathlib import Path

import AppKit
import feature_details
import grouped_settings
import widgets


class DetailsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_programmatic_reveal_is_idempotent_without_native_click_simulation(self):
        calls = []
        first, second = widgets.Switch("First"), widgets.Switch("Second")
        view = feature_details.disclosure("Options", first.view, second.view,
                                          on_close=lambda: calls.append("closed"))
        with patch.object(view.feature_button.target, 'callback', side_effect=AssertionError('native click simulation')):
            view.open_disclosure()
            view.open_disclosure()
            self.assertTrue(view.grouped_row.is_open)
            self.assertFalse(view.feature_body.isHidden())
            view.close_disclosure()
            self.assertEqual(calls, ["closed"])
            second.view.setHidden_(True)
            view.open_disclosure()
            self.assertFalse(view.feature_body.isHidden())
            self.assertTrue(view.grouped_row.view.isHidden())

    def test_grouped_disclosure_retains_controls_and_cancels_on_close(self):
        calls = []
        first, second = widgets.Switch("First"), widgets.Switch("Second")
        view = feature_details.disclosure("Options", first.view, second.view,
                                          on_close=lambda: calls.append("closed"))
        self.assertIsInstance(view.grouped_row, grouped_settings.DisclosureRow)
        for _ in range(200):
            view.feature_button.view.accessibilityPerformPress()
        self.assertTrue(view.feature_body.isHidden())
        self.assertEqual(len(calls), 100)
        view.feature_button.view.accessibilityPerformPress()
        view.refresh_disclosure()
        self.assertFalse(view.feature_body.isHidden())
        view.close_disclosure()
        self.assertTrue(view.feature_body.isHidden())

    def test_single_control_stays_inline_and_restores_grouped_disclosure(self):
        first, second = widgets.Switch("First"), widgets.Switch("Second")
        second.view.setHidden_(True)
        view = feature_details.disclosure("Options", first.view, second.view)
        self.assertTrue(view.refresh_disclosure())
        self.assertFalse(view.feature_body.isHidden())
        second.view.setHidden_(False)
        self.assertFalse(view.refresh_disclosure())
        self.assertTrue(view.feature_body.isHidden())
        view.feature_button.view.accessibilityPerformPress()
        self.assertFalse(view.feature_body.isHidden())


class PageDetailsTests(unittest.TestCase):
    def test_full_screen_description_survives_search_switch_refresh_and_page_return(self):
        from mac_app.tests.test_window_geometry import offscreen_control_window
        from mac_app.tests.design_offscreen import settle
        from settings_filter import walk

        from core import feature_flags
        with patch.object(feature_flags, 'MODIFIER_CROSSING_ENABLED', True):
            control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.previews.stop)
        records = []
        for appearance in ("light", "dark"):
            control._apply_appearance(appearance)
            for width in (640, 900):
                control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
                control.sidebar.rows['features'][1].accessibilityPerformPress()
                settle(control.window)
                self.assertEqual(control.page, 'features')
                reference = control.input_fullscreen_row.view
                self.assertTrue(reference.isDescendantOf_(control.input_panels['protection'].view))
                self.assertFalse(control.hold_box.view.isDescendantOf_(reference))
                link = next(view for view in walk(reference)
                            if widgets.view_metadata(view).get('settings_destination', ())[:2]
                            == ('crossing', 'protection'))
                self.assertFalse(link.isHiddenOrHasHiddenAncestor())
                link.accessibilityPerformPress()
                settle(control.window)
                self.assertEqual(control.page, 'crossing')
                self.assertFalse(control.hold_box.view.isHiddenOrHasHiddenAncestor())
                control.sidebar.rows["overview"][1].accessibilityPerformPress()
                self.assertEqual(control.page, "overview")
                search = control.settings_filter
                self.assertEqual(search.scope, "overview")
                search.set_query("pointer crossings")
                index = next(index for index, entry in enumerate(search.matches)
                             if entry.page == "crossing" and entry.key == "crossing:guard")
                search.buttons[index].accessibilityPerformPress()
                settle(control.window)
                self.assertEqual(control.page, "crossing")
                note = control.hold_note.view
                self.assertFalse(note.isHiddenOrHasHiddenAncestor())
                self.assertEqual(control.hold_note.size, 11.5)
                common = control.crossing_modules['fullscreen-hold']
                self.assertTrue(common.isDescendantOf_(control.crossing_page.sections['guard'].view))
                self.assertTrue(note.isDescendantOf_(common))
                self.assertTrue(note.isDescendantOf_(control.page_bodies['crossing']))
                self.assertTrue(control.crossing_modifier_choice.view.isDescendantOf_(control.page_bodies['crossing']))
                note_rect = note.convertRect_toView_(note.bounds(), common)
                switch = control.hold_box.view
                switch_rect = switch.convertRect_toView_(switch.bounds(), common)
                if common.isFlipped():
                    self.assertGreaterEqual(AppKit.NSMinY(note_rect), AppKit.NSMaxY(switch_rect))
                else:
                    self.assertLessEqual(AppKit.NSMaxY(note_rect), AppKit.NSMinY(switch_rect))
                ancestor = note.superview()
                while ancestor is not None:
                    self.assertNotIsInstance(ancestor, feature_details._DisclosureStack)
                    ancestor = ancestor.superview()
                before = control.hold_box.value
                control.hold_box.view.accessibilityPerformPress()
                self.assertNotEqual(control.hold_box.value, before)
                control.hold_box.view.accessibilityPerformPress()
                control.refresh()
                control._select_page("app")
                control.sidebar.rows['features'][1].accessibilityPerformPress()
                settle(control.window)
                self.assertEqual(control.page, 'features')
                self.assertFalse(link.isHiddenOrHasHiddenAncestor())
                link.accessibilityPerformPress()
                settle(control.window)
                self.assertEqual(control.page, 'crossing')
                self.assertEqual(control.hold_box.value, before)
                self.assertFalse(note.isHiddenOrHasHiddenAncestor())
                self.assertFalse(control.window.isVisible())
                records.append(dict(appearance=appearance, width=width, text=control.hold_note.text,
                                    frame=list(note.frame().size), font=note.font().pointSize()))
        if output := os.environ.get("COMPLAYOUT2_OUT"):
            Path(output, "description.json").write_text(json.dumps(records, indent=2))


if __name__ == "__main__":
    unittest.main()
