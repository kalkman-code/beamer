"""The selected preview stays inside the scrolling Design document."""
import unittest
import AppKit
from grouped_design_pages import EDITOR_VIEWPORT_MIN
import test_bridge
from mac_app.tests.design_offscreen import settle


class GroupedDesignSticky(unittest.TestCase):
    setUpClass = classmethod(test_bridge.DesignStickyTests.setUpClass.__func__)
    setUp = test_bridge.DesignStickyTests.setUp
    tearDown = test_bridge.DesignStickyTests.tearDown
    tearDownClass = classmethod(test_bridge.DesignStickyTests.tearDownClass.__func__)

    def test_tall_preview_stays_visible_and_short_preview_scrolls(self):
        control = self.control
        cases = [(width, height, expected, moment) for width in (640, 900, 1100)
                 # None: either mode; the measured editor room below decides.
                 for height, expected in ((1400, True), (1100, None), (1000, None), (868, None),
                                          (860, None), (420, False))
                 # The target row makes the Crossing panel taller than the Shortcut one.
                 for moment in ('crossing', 'switch')]
        decided = {}
        for width, height, expected, moment in cases:
            with self.subTest(width=width, height=height, moment=moment):
                control.style_for_select.value = moment
                control._design_moment_changed(moment)
                control.window.setFrame_display_(((100000, 100000), (width, height)), False)
                control.windowDidResize_(None)
                settle(control.window)
                control._fit_design_stage()
                settle(control.window)
                stage = control.grouped_design_preview.view
                pinned = stage.superview() == control.design_stage_host
                scroll = control.pages['design']
                clip = scroll.contentView()
                if expected is not None:
                    self.assertEqual(pinned, expected)
                self.assertEqual(decided.setdefault((width, height), pinned), pinned)
                if pinned:
                    self.assertGreaterEqual(clip.bounds().size.height, EDITOR_VIEWPORT_MIN - 1)
                    for other in ('crossing', 'switch'):
                        control.style_for_select.value = other
                        control._design_moment_changed(other)
                        settle(control.window)
                        self.assertIs(stage.superview(), control.design_stage_host, other)
                        self.assertGreaterEqual(clip.bounds().size.height, EDITOR_VIEWPORT_MIN - 1, other)
                    control.style_for_select.value = moment
                    control._design_moment_changed(moment)
                    settle(control.window)
                clip.scrollToPoint_((0, 0))
                settle(control.window)
                before = stage.convertRect_toView_(stage.bounds(), control.window.contentView())
                maximum = max(0, scroll.documentView().bounds().size.height - clip.bounds().size.height)
                self.assertGreater(maximum, 0)
                clip.scrollToPoint_((0, maximum))
                scroll.reflectScrolledClipView_(clip)
                settle(control.window)
                after = stage.convertRect_toView_(stage.bounds(), control.window.contentView())
                self.assertEqual(before == after, pinned)
                self.assertFalse(control.window.isVisible())

    def test_page_return_retains_the_original_preview_once(self):
        control = self.control
        original = control.design_preview_stage
        control.window.setFrame_display_(((100000, 100000), (900, 1400)), False)
        control.windowDidResize_(None)
        settle(control.window)
        for _ in range(2):
            control._select_page('app')
            settle(control.window)
            self.assertTrue(original.isHiddenOrHasHiddenAncestor())
            control._select_page('design')
            settle(control.window)
            self.assertIs(control.design_preview_stage, original)
            self.assertFalse(original.isHiddenOrHasHiddenAncestor())

    def test_pinned_preview_cannot_cover_the_scrolling_editors_after_return(self):
        control = self.control
        control.window.setFrame_display_(((100000, 100000), (1100, 1200)), False)
        control.windowDidResize_(None)
        for moment in ('crossing', 'switch', 'shake'):
            control.style_for_select.value = moment
            control._design_moment_changed(moment)
            for _ in range(2):
                control._select_page('app')
                control._select_page('design')
                settle(control.window)
                stage = control.grouped_design_preview.view
                host = control.design_stage_host
                self.assertEqual(stage.superview(), host)
                root = control.window.contentView()
                stage_rect = stage.convertRect_toView_(stage.bounds(), root)
                clip = control.pages['design'].contentView()
                clip_rect = clip.convertRect_toView_(clip.bounds(), root)
                overlap = AppKit.NSIntersectionRect(stage_rect, clip_rect)
                self.assertLessEqual(overlap.size.height, 1,
                    dict(moment=moment, preview=str(stage_rect), viewport=str(clip_rect),
                         host=str(host.bounds()), fit_height=host.fittingSize().height))
                inside = stage.convertRect_toView_(stage.bounds(), host)
                self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(host.bounds(), -1, -1), inside),
                                dict(moment=moment, preview=str(inside), host=str(host.bounds())))
