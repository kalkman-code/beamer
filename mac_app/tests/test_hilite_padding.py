"""The link-jump highlight band has horizontal padding and the heading text stays put."""
import unittest

import AppKit

from design_offscreen import offscreen_control_window, settle
from test_complayout import click, walk
import widgets


class JumpHighlightPadding(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        for cleanup in (self.control.window.close, self.control.previews.stop,
                        self.control.appearance_watch.stop, self.control.shortcut_customiser.cancel):
            self.addCleanup(cleanup)

    def jump(self, width):
        control = self.control
        control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
        control.windowDidResize_(None)
        click(control.sidebar.rows['readiness'][1])
        settle(control.window)
        link = next(view for view in walk(control.window.contentView())
                    if tuple(widgets.view_metadata(view).get('settings_destination', ())[:2]) == ('app', 'startup'))
        link.scrollRectToVisible_(link.bounds())
        settle(control.window)
        click(link)
        settle(control.window)
        self.assertEqual(control.page, 'app')
        target, ring, _ = control.settings_filter.highlighted
        return target, ring

    def text_rect(self, target):
        field = next(view for view in walk(target)
                     if isinstance(view, AppKit.NSTextField) and str(view.stringValue()) == 'Startup and window')
        inner = field.cell().titleRectForBounds_(field.bounds())
        return field.convertRect_toView_(inner, target)

    def test_band_encloses_the_heading_text_with_inset(self):
        for width in (640, 1100):
            with self.subTest(width=width):
                target, ring = self.jump(width)
                text = self.text_rect(target)
                on_screen = target.convertRect_toView_(text, None)
                band = ring.frame()
                left = text.origin.x - band.origin.x
                right = band.origin.x + band.size.width - text.origin.x - text.size.width
                self.assertGreaterEqual(left, 8)
                self.assertGreaterEqual(right, 8)
                self.control.settings_filter.clear_highlight()
                settle(self.control.window)
                self.assertEqual(target.convertRect_toView_(self.text_rect(target), None), on_screen)


if __name__ == '__main__':
    unittest.main()
