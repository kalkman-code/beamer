"""The Keyboard page's "Input to send" control shows every label whole at each tested window width.

alpha.2 clipped the first segment to "Keyboard and" at every window width. This builds the real
window offscreen, opens the capability, and measures each segment's label against the text it must
hold: its frame has to be tall enough for the wrapped text and sit inside its segment.
"""
import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle
from mac_app.tests.test_settings_layout_acceptance import frame_in

widgets = kvm_bridge_app.widgets
WIDTHS = (1000, 1400)


class InputModeSegmentsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kvm_bridge_app.theme.init_fonts()
        cls.control = offscreen_control_window(cleanup=cls.addClassCleanup)

    def test_every_segment_label_is_whole_at_1000_and_1400(self):
        control = self.control
        control._select_page("features")
        control.capability_ledgers["features"].select("input-mode")
        for width in WIDTHS:
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            control._reflow_nested_pairs()
            settle(control.window)
            segmented = control.input_mode_select
            self.assertFalse(segmented.view.isHiddenOrHasHiddenAncestor())
            for value, cell, words in segmented.cells:
                with self.subTest(width=width, value=value):
                    self.assertFalse(cell.isHiddenOrHasHiddenAncestor())
                    label = words.view
                    text = label.stringValue()
                    box = frame_in(label, cell)
                    self.assertGreater(box.size.width, 20, "%r has no room at %d pt" % (text, width))
                    needed = label.cell().cellSizeForBounds_(((0, 0), (box.size.width, 10000))).height
                    self.assertGreaterEqual(box.size.height + 1, needed, "%r is clipped at %d pt: %s" % (text, width, box.size.height))
                    cell_box = cell.bounds()
                    self.assertGreaterEqual(box.origin.x, -0.5)
                    self.assertLessEqual(box.origin.x + box.size.width, cell_box.size.width + 0.5)
                    longest = max(label.attributedStringValue().string().split(), key=len)
                    word = widgets.attributed(longest, kvm_bridge_app.theme.TYPE["small"]).size().width
                    self.assertGreaterEqual(box.size.width + 1, word, "%r breaks mid-word at %d pt" % (text, width))


if __name__ == "__main__":
    unittest.main()
