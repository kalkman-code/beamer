"""Native App Beam actions and delayed state refresh in an unordered window."""
import unittest
import importlib
from unittest import mock
from Foundation import NSDate, NSRunLoop
import test_app_beam_page as fixture
import tokens
from grouped_settings import SectionPanel

Feature, AppBeamPage, AppKit, widgets = fixture.Feature, fixture.AppBeamPage, fixture.AppKit, fixture.widgets


class GroupedAppBeamEvents(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.AppBeamPageTests.setUpClass()

    def setUp(self):
        self.feature = Feature()
        self.page = AppBeamPage(lambda: {'peers': [dict(id='desktop', name='Studio PC')]}, self.feature)
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (640, 1400)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setContentView_(widgets.box('ground'))
        host = self.window.contentView()
        host.addSubview_(self.page.view)
        widgets.pin(self.page.view, host, (20, 28, 20, 28))
        self.addCleanup(self.window.close)
        self.settle()

    def settle(self, seconds=.01):
        self.window.contentView().layoutSubtreeIfNeeded()
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))
        self.page.refresh()
        self.window.contentView().layoutSubtreeIfNeeded()
        self.assertFalse(self.window.isVisible())

    def test_start_refresh_and_stop_keep_native_controls(self):
        self.assertTrue(all(isinstance(panel, SectionPanel) for panel in self.page.panels.values()))
        retained = (self.page.app, self.page.destination, self.page.quality, self.page.start, self.page.stop)
        for popup in (self.page.app, self.page.destination):
            popup.selectItemAtIndex_(1)
            AppKit.NSApplication.sharedApplication().sendAction_to_from_(popup.action(), popup.target(), popup)
        self.assertTrue(self.page.start.enabled)
        self.page.start.view.performClick_(None)
        self.assertEqual(self.feature.calls[-1][0], 'start')
        self.feature.state.update(state='offering')
        self.settle(1.1)
        self.assertEqual(self.page.state.text, 'Waiting for approval')
        self.assertFalse(self.page.start.enabled)
        self.assertFalse(self.page.stop.view.isHiddenOrHasHiddenAncestor())
        self.page.stop.view.performClick_(None)
        self.settle()
        self.assertEqual(self.feature.state['state'], 'idle')
        self.assertTrue(self.page.stop.view.isHidden())
        self.assertEqual(retained, (self.page.app, self.page.destination, self.page.quality,
                                    self.page.start, self.page.stop))

    def test_pending_buttons_stay_mounted_through_refresh_and_reopen(self):
        self.feature.state.update(state='pending', incoming=dict(peer='desktop', label='Synthetic notes', stream='a' * 32))
        self.page.refresh()
        self.settle(1.1)
        for button in (self.page.allow, self.page.decline):
            self.assertFalse(button.view.isHiddenOrHasHiddenAncestor())
            self.assertTrue(button.view.isDescendantOf_(self.page.panels['session'].panel))
            self.assertTrue(button.enabled)
            self.assertGreater(button.view.bounds().size.width, 0)
        self.page.decline.view.performClick_(None)
        self.assertEqual(self.feature.calls[-1], ('decide', False))
        self.page.view.setHidden_(True)
        self.page.view.setHidden_(False)
        self.settle()
        self.page.allow.view.performClick_(None)
        self.assertEqual(self.feature.calls[-1], ('decide', True))
        self.assertIn('Synthetic notes', self.page.feedback.text)

    def test_mounted_page_keeps_outer_scroll_and_reaches_last_row(self):
        from core import feature_flags
        with mock.patch.object(feature_flags, 'APP_BEAM_ENABLED', True):
            import pages
            importlib.reload(pages)
            from design_offscreen import offscreen_control_window, settle
            from test_click_focus import key
            owner = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(owner.window.close)
        self.addCleanup(owner.previews.stop)
        self.addCleanup(owner.appearance_watch.stop)
        owner.sidebar.rows['app-beam'][1].keyDown_(key(owner.window, ' ', 49))
        self.assertEqual(owner.page, 'app-beam')
        scroll = owner.pages['app-beam']
        page = owner.app_beam_page
        page.feature = Feature()
        image = fixture.AppBeamPageTests.jpeg()
        for appearance in ('light', 'dark'):
            owner._apply_appearance(appearance)
            for width in (640, 900, 1800):
                owner.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                for state in ('idle', 'pending', 'viewing'):
                    page.feature.state.update(state=state,
                        incoming=dict(peer='desktop', label='Synthetic notes', stream='a' * 32) if state == 'pending' else None,
                        image=image if state == 'viewing' else None)
                    page.refresh()
                    settle(owner.window)
                    column = owner.page_bodies['app-beam']
                    self.assertLessEqual(column.bounds().size.width, tokens.PAGE_CONTENT_MAX)
                    self.assertFalse(scroll.hasHorizontalScroller())
                    target = page.picture if state == 'viewing' else page.incoming.view
                    target.scrollRectToVisible_(target.bounds())
                    settle(owner.window)
                    rect = target.convertRect_toView_(target.bounds(), scroll.contentView())
                    visible = scroll.contentView().bounds()
                    self.assertGreaterEqual(AppKit.NSMinX(rect), AppKit.NSMinX(visible) - 1)
                    self.assertGreaterEqual(AppKit.NSMinY(rect), AppKit.NSMinY(visible) - 1)
                    self.assertLessEqual(AppKit.NSMaxX(rect), AppKit.NSMaxX(visible) + 1)
                    self.assertLessEqual(AppKit.NSMaxY(rect), AppKit.NSMaxY(visible) + 1)
                    for panel in page.panels.values():
                        self.assertAlmostEqual(panel.view.bounds().size.width, column.bounds().size.width, delta=1)
                    self.assertTrue(page.start.view.isDescendantOf_(column))
                    self.assertFalse(owner.window.isVisible())
        owner.sidebar.rows['readiness'][1].keyDown_(key(owner.window, ' ', 49))
        owner.sidebar.rows['app-beam'][1].keyDown_(key(owner.window, ' ', 49))
        settle(owner.window)
        self.assertFalse(page.picture.isHiddenOrHasHiddenAncestor())
