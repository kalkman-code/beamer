"""The editor tool tiers retain their clear surround across appearance changes."""

import unittest

import AppKit
import Quartz

from crossing_page import _MapToolChoice
import theme


class ArrangeToolbarTests(unittest.TestCase):
    def test_tool_surround_stays_clear_after_palette_refresh(self):
        AppKit.NSApplication.sharedApplication()
        self.addCleanup(theme.set_dark, theme.is_dark())
        tools = _MapToolChoice([(key, key.title()) for key in
                               ('select', 'clear', 'reset', 'draw', 'redraw')],
                              on_change=lambda _value: None)
        tools.value = 'select'
        for dark in (False, True, False):
            with self.subTest(dark=dark):
                theme.set_dark(dark)
                theme.retint(tools.view.layer())
                colour = tools.view.layer().backgroundColor()
                self.assertTrue(colour is None or Quartz.CGColorGetAlpha(colour) == 0,
                                'palette refresh restored the solid toolbar surround')
                self.assertEqual(tools.view.layer().borderWidth(), 0)
