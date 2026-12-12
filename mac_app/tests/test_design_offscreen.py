"""AppKit Design page containment checks; run only from the authorised Mac test session."""

import unittest

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle


class DesignPageContainmentTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(self.control.previews.stop)
        settle(self.control.window)

    def test_preview_picker_and_settings_are_on_the_design_page(self):
        control = self.control
        self.assertEqual(control.page, "design")
        for view in (control.design_preview, control.glow_style_select.view, control.switch_style_select.view,
                     control.shake_animation.view, control.length_row, control.size_row,
                     control.colour_module, control.frame_rate_select.view, control.landing_box.view,
                     control.design_target_select.view, control.saved_designs_row):
            self.assertIs(view.window(), control.window)
            self.assertTrue(view.isDescendantOf_(control.design_browse))
        self.assertEqual(len(control.grouped_design_panels["sharing"].rows), 1)

    def test_design_content_is_one_unclamped_vertical_scroll(self):
        control = self.control
        self.assertEqual(control.design_browse.orientation(), AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.assertIsNone(getattr(control, "design_inspector_scroll", None))
        scroll = control.pages["design"]
        self.assertTrue(scroll.hasVerticalScroller())
        self.assertFalse(scroll.hasHorizontalScroller())
