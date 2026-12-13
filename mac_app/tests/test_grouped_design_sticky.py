"""The selected preview stays inside the scrolling Design document."""
import unittest
import AppKit
import test_bridge
from mac_app.tests.design_offscreen import settle


class GroupedDesignSticky(unittest.TestCase):
    setUpClass = classmethod(test_bridge.DesignStickyTests.setUpClass.__func__)
    setUp = test_bridge.DesignStickyTests.setUp
    tearDown = test_bridge.DesignStickyTests.tearDown
    tearDownClass = classmethod(test_bridge.DesignStickyTests.tearDownClass.__func__)

    def test_preview_scrolls_with_the_editor_at_every_height(self):
        control = self.control
        for width in (640, 900, 1100):
            for height in (1400, 1100, 1000, 868, 860, 420):
                for moment in ('crossing', 'switch'):
                    with self.subTest(width=width, height=height, moment=moment):
                        control.style_for_select.value = moment
                        control._design_moment_changed(moment)
                        control.window.setFrame_display_(((100000, 100000), (width, height)), False)
                        control.windowDidResize_(None)
                        settle(control.window)
                        stage = control.design_preview_stage
                        scroll = control.pages['design']
                        self.assertIs(stage.enclosingScrollView(), scroll)
                        self.assertIsNone(control.design_stage_host.superview())
                        clip = scroll.contentView()
                        root = control.window.contentView()
                        clip.scrollToPoint_((0, 0))
                        settle(control.window)
                        before = stage.convertRect_toView_(stage.bounds(), root)
                        maximum = max(0, scroll.documentView().bounds().size.height - clip.bounds().size.height)
                        clip.scrollToPoint_((0, maximum))
                        scroll.reflectScrolledClipView_(clip)
                        settle(control.window)
                        after = stage.convertRect_toView_(stage.bounds(), root)
                        self.assertAlmostEqual(abs(after.origin.y - before.origin.y), maximum, delta=1)
                        if height == 420:
                            self.assertGreater(maximum, 0)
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

    def test_preview_and_playback_share_one_document_without_overlap_after_return(self):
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
                stage = control.design_preview_stage
                editor = control.grouped_design_anchors['playback'][1]
                document = control.pages['design'].documentView()
                for view in (stage, editor):
                    self.assertTrue(view.isDescendantOf_(document), moment)
                stage_rect = stage.convertRect_toView_(stage.bounds(), document)
                editor_rect = editor.convertRect_toView_(editor.bounds(), document)
                self.assertFalse(AppKit.NSIntersectsRect(stage_rect, editor_rect), moment)
