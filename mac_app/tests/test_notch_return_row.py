import os
from pathlib import Path

from test_crossing_page_machines import BEE, Page, press
import test_part_edge_thirds as thirds
from mac_app.tests.design_offscreen import settle
from mac_app.tests.settings_layout_offscreen import render


class NotchReturnRow(Page):
    layout = thirds.PartEdgeThirds.layout
    row = thirds.PartEdgeThirds.row

    def test_default_label_toggle_and_offscreen_row_at_both_widths(self):
        self.layout()
        self.window.has_notch = True
        self.window._show_arrangement()
        self.row().notch.setState_(1)
        press(self.row().notch)
        self.window._show_arrangement()
        check = self.row().notch_return
        self.assertEqual(check.title(), "Come back through the notch")
        self.assertEqual(check.state(), 1)
        for width in (640, 1000):
            self.window.window.setFrame_display_(((100000, 100000), (width, 800)), False)
            for _ in range(3):
                settle(self.window.window)
            self.window.crossing_ledger.setFrameSize_((width - 40, 700))
            self.window.crossing_ledger.reflow()
            self.assertFalse(self.window.window.isVisible())
            self.assertFalse(check.isHidden())
            self.assertGreaterEqual(check.frame().size.width, check.attributedTitle().size().width + 20)
            destination = os.environ.get("NOTCHRETURN_SHOTS")
            if destination:
                render(self.row(), 2, Path(destination) / f"mac-notch-return-{width}.png")
        check.setState_(0)
        press(check)
        self.assertFalse(next(peer for peer in self.store.current()["peers"] if peer["id"] == BEE)["notch_return"])
        self.window._show_arrangement()
        self.assertEqual(self.row().notch_return.state(), 0)
