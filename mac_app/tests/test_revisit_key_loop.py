"""Keyboard navigation on previously opened pages, including the live Design sliders."""
import unittest

from mac_app.tests import test_click_focus as focus
from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle


class RevisitFocusTests(unittest.TestCase):
    click = focus.ClickFocusTests.click
    press_key = focus.ClickFocusTests.press_key

    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.window = self.control.window
        self.window.setFrame_display_(((100000, 100000), (1100, 900)), False)
        self.control._select_page("features")
        self.control._select_page("design")
        settle(self.window)

    def switch(self, page):
        self.window.keyboard_navigation = False
        self.control._select_page(page)
        settle(self.window)
        self.assertFalse(self.window.isVisible())
        self.assertEqual(self.control.page, page)

    def test_tab_from_design_slider_after_repeat_pointer_navigation(self):
        slider = self.control.length_select.slider
        self.switch("features")
        self.switch("design")
        self.assertFalse(slider.isHiddenOrHasHiddenAncestor())
        self.assertIs(self.click(slider), slider)
        self.assertIs(self.window.firstResponder(), slider)
        self.assertFalse(focus.ring_shown(slider))
        self.press_key("a", 0)
        self.assertFalse(self.window.keyboard_navigation)
        self.assertFalse(focus.ring_shown(slider))
        self.assertTrue(self.window.key_loop_pending)
        self.press_key("\t", 48)
        self.assertFalse(self.window.key_loop_pending)
        target = self.window.firstResponder()
        self.assertIs(target, slider.nextValidKeyView())
        self.assertTrue(target.isDescendantOf_(self.control.pages["design"].documentView()))
        self.assertFalse(target.isHiddenOrHasHiddenAncestor())
        self.assertTrue(focus.ring_shown(target))
        previous = target.previousValidKeyView()
        # A slider can accept clicks while macOS skips it for keyboard navigation.
        self.window.selectPreviousKeyView_(None)
        actual = self.window.firstResponder()
        self.assertIs(actual, previous)
        self.assertFalse(actual.isHiddenOrHasHiddenAncestor())
        self.assertTrue(self.window.keyboard_navigation)
        self.assertTrue(focus.ring_shown(actual))
        self.assertIs(self.click(slider), slider)
        self.assertFalse(focus.ring_shown(slider))

    def test_arrow_and_back_tab_each_prepare_a_revisited_page(self):
        for backwards in (True, False):
            with self.subTest(backwards=backwards):
                self.switch("features")
                self.switch("design")
                self.assertTrue(self.window.key_loop_pending)
                self.window.makeFirstResponder_(self.window)
                if backwards:
                    self.window.selectPreviousKeyView_(None)
                    self.assertIs(self.window.firstResponder(), self.control.sidebar.rows["design"][1])
                else:
                    self.press_key(AppKit.NSRightArrowFunctionKey, 124)
                self.assertTrue(self.window.keyboard_navigation)
                self.assertFalse(self.window.key_loop_pending)
                self.control._select_page("features")
                self.assertFalse(self.window.key_loop_pending)

    def test_revisiting_pages_releases_hidden_focus_and_keeps_tab_order(self):
        for width in (1100, 640, 900):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            self.control.windowDidResize_(None)
            self.switch("design")
            slider = self.control.length_select.slider
            self.assertTrue(self.window.makeFirstResponder_(slider))
            self.switch("features")
            self.assertTrue(slider.isHiddenOrHasHiddenAncestor())
            self.assertIsNot(self.window.firstResponder(), slider)
            self.switch("design")
            self.switch("features")
            self.window.makeFirstResponder_(self.window)
            self.window.selectNextKeyView_(None)
            row = self.control.sidebar.rows["features"][1]
            self.assertIs(self.window.firstResponder(), row)
            self.window.selectNextKeyView_(None)
            target = self.window.firstResponder()
            if hasattr(target, "isFieldEditor") and target.isFieldEditor():
                target = target.delegate()
            self.assertIsInstance(target, AppKit.NSView)
            self.assertIs(target.window(), self.window)
            self.assertFalse(target.isHiddenOrHasHiddenAncestor())
            self.window.selectPreviousKeyView_(None)
            self.assertIs(self.window.firstResponder(), row)
