"""Design Grouped ownership, native events and final component geometry."""
import unittest
import tokens
import widgets
from design_offscreen import offscreen_control_window, settle, AppKit
import test_row_interaction as row_interaction
import grouped_settings as grouped
from settings_filter import labels


class GroupedDesign(unittest.TestCase):
    click = row_interaction.RowInteractionTests.click
    wait = row_interaction.RowInteractionTests.wait

    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.window = self.control.window
        self.addCleanup(self.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)

    def test_grouped_components_keep_the_column_and_three_levels(self):
        control = self.control
        self.assertTrue(hasattr(control, 'grouped_design_panels'), 'Design has no Grouped adapter')
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            for width in (640, 900, 1800):
                with self.subTest(appearance=appearance, width=width):
                    self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    settle(self.window)
                    body = control.page_bodies['design']
                    free = control.pages['design'].documentView().bounds().size.width
                    self.assertAlmostEqual(body.bounds().size.width, min(tokens.PAGE_CONTENT_MAX, free - 56), delta=1)
                    for panel in control.grouped_design_panels.values():
                        self.assertIsInstance(panel, grouped.SectionPanel)
                        title = panel.title.view
                        rect = title.superview().convertRect_toView_(title.alignmentRectForFrame_(title.frame()), panel.view)
                        self.assertAlmostEqual(rect.origin.x, tokens.CARD_PADDING, delta=1)
                        self.assertEqual(panel.title.size, 15)
                    panel = control.grouped_design_panels['on-screen']
                    child = panel.landing_well.rows[0]
                    title = child.title.view
                    rect = title.superview().convertRect_toView_(title.alignmentRectForFrame_(title.frame()), panel.panel)
                    self.assertAlmostEqual(rect.origin.x, 28, delta=1)
                    self.assertEqual(child.title.size, 12.5)
                    self.assertEqual(child.description.size, 11.5)
                    self.assertFalse(control.pages['design'].hasHorizontalScroller())
                    self.assertFalse(self.window.isVisible())
        self.assertTrue(control.design_appearance_link.view.isDescendantOf_(
            control.grouped_design_panels['appearance'].view))
        self.click(control.design_appearance_link.view)
        self.assertEqual(control.page, 'app')
        self.assertIn("System follows your Mac's light or dark setting.",
                      labels(control.pages['app'].documentView()))

    def test_disclosure_events_return_and_delayed_refresh_keep_controls(self):
        control = self.control
        self.assertTrue(hasattr(control, 'grouped_design_disclosures'), 'Design has no Grouped disclosures')
        disclosure = control.grouped_design_disclosures[0]
        retained = control.tick_steps_select.view
        before = control.settings_store.save.call_count
        self.click(disclosure.button.view)
        self.assertTrue(disclosure.is_open)
        self.assertFalse(retained.isHiddenOrHasHiddenAncestor())
        self.wait(1)
        control._reflect()
        settle(self.window)
        self.assertTrue(disclosure.is_open)
        self.assertFalse(retained.isHiddenOrHasHiddenAncestor())
        self.click(disclosure.button.view)
        self.assertFalse(disclosure.is_open)
        self.assertEqual(control.settings_store.save.call_count, before)
        for _ in range(200):
            disclosure.button.view.performClick_(None)
        self.assertFalse(disclosure.is_open)
        self.click(disclosure.button.view)
        self.click(control.sidebar.rows['app'][1])
        self.click(control.sidebar.rows['design'][1])
        self.assertFalse(disclosure.is_open)
        self.assertIs(control.tick_steps_select.view, retained)

    def test_grouped_copy_uses_one_heading_and_matches_the_device_name(self):
        appearance = self.control.grouped_design_panels['appearance']
        appearance.set_open(True)
        self.assertEqual(labels(appearance.view).count('Window appearance'), 1)
        on_screen = self.control.grouped_design_panels['on-screen']
        copy = labels(on_screen.view)
        self.assertIn('Marks the pointer after shortcuts, menu switches and jump keys.', copy)
        self.assertFalse(any('requires Animate crossings on this screen.' in item for item in copy))
        shuffle = self.control.grouped_design_panels['shuffle']
        # One visible heading: the switch keeps its words hidden and only its accessibility name.
        self.assertEqual(shuffle.title.text, 'Shuffle crossing animations')
        self.assertTrue(self.control.shuffle_styles_switch.words.view.isHidden())
        self.assertEqual(self.control.shuffle_styles_switch.view.accessibilityLabel(),
                         'Shuffle crossing animations')

    def test_saved_designs_has_the_same_card_surface_as_other_sections(self):
        saved = self.control.grouped_design_panels['saved-designs'].panel
        styles = self.control.grouped_design_panels['appearance'].panel
        self.assertIsNotNone(saved.layer().backgroundColor())
        self.assertIsNotNone(styles.layer().backgroundColor())
        self.assertGreater(saved.layer().borderWidth(), 0)

    def test_playback_rows_hide_their_legacy_dividers(self):
        control = self.control
        self.assertTrue(control.length_row.field_owner.rule.isHidden())
        self.assertTrue(control.size_row.field_owner.rule.isHidden())
        self.assertTrue(control.effect_method_view.field_owner.rule.isHidden())

    def test_match_design_choice_uses_the_available_card_width(self):
        panel = self.control.grouped_design_panels['follow-design']
        for width in (640, 1227):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(self.window)
            with self.subTest(width=width):
                self.assertGreaterEqual(self.control.follow_select.view.frame().size.width,
                                        panel.body.bounds().size.width * .8)

    def test_playback_length_slider_uses_the_available_row_width(self):
        control = self.control
        row = control.length_row.field_owner
        for width, height in ((640, 540), (1227, 1333)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            settle(control.window)
            with self.subTest(window=(width, height)):
                host = row.control
                slider_view = control.length_select.view
                readout_view = control.length_readout.view
                slider = slider_view.alignmentRectForFrame_(slider_view.frame())
                readout = readout_view.alignmentRectForFrame_(readout_view.frame())
                self.assertGreaterEqual(slider.size.width, row.view.bounds().size.width * .7)
                self.assertAlmostEqual(slider.origin.x, 0, delta=1)
                self.assertAlmostEqual(readout.origin.x - AppKit.NSMaxX(slider), host.spacing(), delta=1)
                self.assertAlmostEqual(AppKit.NSMaxX(readout), host.bounds().size.width, delta=1)
                self.assertAlmostEqual(AppKit.NSMaxX(host.frame()), row.view.bounds().size.width, delta=1)
                label = row.words.view
                caption = label.alignmentRectForFrame_(label.frame())
                leading = 0 if row.stacked else AppKit.NSMaxX(caption) + widgets.SETTINGS_CONTROL_GAP
                self.assertAlmostEqual(host.frame().origin.x, leading, delta=1)

    def test_edits_and_search_use_current_grouped_roots(self):
        control = self.control
        self.assertTrue(hasattr(control, 'grouped_design_panels'), 'Design has no Grouped adapter')
        self.click(control.style_for_select.radio_cells['switch'])
        self.wait(1)
        control._reflect()
        self.click(control.sidebar.rows['app'][1])
        self.click(control.sidebar.rows['design'][1])
        self.assertEqual(control.style_for_select.value, 'switch')
        self.assertTrue(control.switch_style_select.view.isDescendantOf_(control.pages['design'].documentView()))
        for section in control.design_sections:
            self.assertIs(section.view, control.grouped_design_panels[section.key].view)
            if not section._owner_hidden():
                self.assertTrue(section.control_views() or section.key == 'preview', section.key)


if __name__ == '__main__':
    unittest.main()
