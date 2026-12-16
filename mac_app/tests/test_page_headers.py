"""Page headers retain their title and subtitle without first-visit actions."""

import unittest

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
from mac_app.tests.test_uibuild import walk
import pages


class PageHeaderTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.window.setContentView_, None)
        self.addCleanup(self.control.appearance_watch.stop)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.tile_hover.stop)

    def test_all_headers_have_only_title_and_subtitle_at_two_widths(self):
        control = self.control
        for width in (640, 994):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for key, title, _symbol, purpose in pages.PAGES:
                with self.subTest(width=width, page=key):
                    control._select_page(key)
                    settle(control.window)
                    if key == 'overview':
                        self._check_overview_header(purpose, title)
                        continue
                    if key == 'crossing':
                        header = control.page_heading_rows[key].superview()
                    elif key == 'design':
                        header = control.page_titles[key].view
                        while header.superview() not in (control.page_bodies[key], control.design_stage_host):
                            header = header.superview()
                            self.assertIsNotNone(header)
                    else:
                        header = control.page_bodies[key].arrangedSubviews()[0]
                    self.assertIs(header.window(), control.window)
                    self.assertTrue(control.page_titles[key].view.isDescendantOf_(header))
                    visible_header = [v for v in header.arrangedSubviews() if not v.isHidden()]
                    profile = control.profile_indicators.get(key)
                    expected_count = 1 + (1 if purpose else 0) + (1 if profile is not None else 0)
                    self.assertEqual(len(visible_header), expected_count)
                    if profile is not None:
                        # These pages say which global profile their settings follow, after the subtitle.
                        self.assertIs(visible_header[-1], profile.view)
                        self.assertTrue(str(profile.view.stringValue()).strip())
                        self.assertFalse(profile.view.isHiddenOrHasHiddenAncestor())
                        self.assertGreater(profile.view.frame().size.height, 0)
                    self.assertEqual(str(control.page_titles[key].view.stringValue()), title)
                    if purpose:
                        subtitle = visible_header[1]
                        self.assertIsInstance(subtitle, AppKit.NSTextField)
                        self.assertEqual(str(subtitle.stringValue()), purpose)
                        self.assertGreater(subtitle.frame().size.width, 250)
                        self.assertGreater(subtitle.frame().size.height, 0)
                        self.assertFalse(subtitle.isHiddenOrHasHiddenAncestor())
                    buttons = [str(view.title()) for view in walk(header) if isinstance(view, AppKit.NSButton)]
                    self.assertNotIn('About this page', buttons)
                    self.assertNotIn('Got it', buttons)
                    self.assertFalse(control.window.isVisible())

    def _check_overview_header(self, purpose, title):
        # The Overview heading row keeps the generic subtitle hidden beside its title; beside it sits
        # the attention block. Since f0ea88a0b the Profile choice and its scope caption live in the
        # "Every page" card instead of the heading row.
        control = self.control
        header = control.page_heading_rows['overview']
        self.assertIs(header.window(), control.window)
        self.assertTrue(control.page_titles['overview'].view.isDescendantOf_(header))
        self.assertEqual(str(control.page_titles['overview'].view.stringValue()), title)
        views = header.arrangedSubviews()
        self.assertEqual(len(views), 3)
        hidden = views[1]
        self.assertIsInstance(hidden, AppKit.NSTextField)
        self.assertEqual(str(hidden.stringValue()), purpose)
        self.assertTrue(hidden.isHidden())
        self.assertEqual(list(views[2].subviews()), [])
        every_page = control.overview_page.sections['every-page'].view
        profile = control.overview_page.groups['profile']
        self.assertFalse(profile.isDescendantOf_(header))
        self.assertTrue(profile.isDescendantOf_(every_page))
        scope = control.overview_page.profile_scope.view
        self.assertIsInstance(scope, AppKit.NSTextField)
        self.assertTrue(scope.isDescendantOf_(every_page))
        self.assertTrue(str(scope.stringValue()).strip())
        self.assertFalse(scope.isHiddenOrHasHiddenAncestor())
        self.assertGreater(scope.frame().size.width, scope.attributedStringValue().size().width - 1)
        self.assertGreater(scope.frame().size.height, 0)
        buttons = [str(view.title()) for view in walk(header) if isinstance(view, AppKit.NSButton)]
        self.assertNotIn('About this page', buttons)
        self.assertNotIn('Got it', buttons)

    def test_old_destinations_still_select_their_current_page(self):
        for old, current in (("overview", "overview"), ("computers", "computers"), ("keyboard", "features"),
                             ("files", "transfers"), ("permissions", "readiness"),
                             ("settings", "app"), ("beam", "features"),
                             ("connection", "computers"), ("advanced", "computers"), ("frame-rate", "design")):
            self.control._select_page(old)
            self.assertEqual(self.control.page, current)
