"""Native Design menu faces should sit level with their captions after layout."""
import unittest

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle


class DesignMenuAlignmentTests(unittest.TestCase):
    def test_popup_faces_stay_level_with_design_captions(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._select_page("design")
        for width in (1024, 840, 640, 1100):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            control.windowDidResize_(None)
            settle(control.window)
            self.assertFalse(control.window.isVisible())
            for row, choice in ((control.effect_method_view, control.effect_method_select),
                                (control.frame_rate_row, control.frame_rate_select)):
                with self.subTest(width=width, menu=choice.popup.accessibilityLabel()):
                    caption = row.arrangedSubviews()[0]
                    popup = choice.popup
                    self.assertFalse(popup.isHiddenOrHasHiddenAncestor())
                    self.assertFalse(caption.isHiddenOrHasHiddenAncestor())
                    face = popup.alignmentRectForFrame_(popup.frame())
                    face = popup.superview().convertRect_toView_(face, row)
                    text = caption.alignmentRectForFrame_(caption.frame())
                    self.assertAlmostEqual(AppKit.NSMidY(face), AppKit.NSMidY(text), delta=1)
