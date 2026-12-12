"""Native acceptance for the full-width, vertically scrolling Design page."""

import unittest

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle


class DesignPageLayoutTests(unittest.TestCase):
    def test_target_stage_picker_and_ledger_reflow_inside_the_page(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(control.previews.stop)
        for width in (640, 900, 1366):
            control.window.setFrame_display_(((100000, 100000), (width, 760)), False)
            settle(control.window)
            page = control.pages["design"]
            for view in (control.design_target_select.view, control.design_preview,
                         control.glow_style_select.view,
                         control.grouped_design_anchors["playback"][1], control.length_row):
                rect = view.convertRect_toView_(view.bounds(), page.documentView())
                self.assertGreater(rect.size.width, 0)
                self.assertGreater(rect.size.height, 0)
                self.assertLessEqual(rect.origin.x + rect.size.width,
                                     page.documentView().bounds().size.width + 1)
            self.assertFalse(page.hasHorizontalScroller())
            self.assertFalse(control.window.isVisible())
