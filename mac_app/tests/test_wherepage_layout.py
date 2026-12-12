"""Offscreen comparison layout; never order or activate Beamer's window."""

import unittest

import AppKit
import Quartz
from Foundation import NSDate, NSRunLoop
from unittest import mock

from core import support_matrix
import kvm_bridge_app
import theme
import pages

from mac_app.tests.design_offscreen import settle
from mac_app.tests.test_window_geometry import offscreen_control_window
from mac_app.tests.test_mobile_access_page import visible, walk


class WherePageLayoutTests(unittest.TestCase):
    def build(self, dark=True):
        with mock.patch.object(theme, 'system_dark', return_value=dark):
            control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.assertTrue(control.sidebar.rows['app'][1].accessibilityPerformPress())
        settle(control.window)
        control.parity_button.view.performClick_(None)
        settle(control.window)
        self.assertEqual(control.page, 'parity')
        self.assertEqual(control.parity_button.view.title(), 'What works where')
        return control

    def test_comparison_uses_available_width_without_clipping_its_answers(self):
        control = self.build()
        scroll = control.pages['parity']
        body = control.page_bodies['parity']
        for width in (640, 760, 900, 1440, 480, 320):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            with self.subTest(width=width):
                # The grouped column keeps its token inset and stops at the page maximum.
                self.assertAlmostEqual(
                    body.frame().size.width,
                    kvm_bridge_app.page_column_width(scroll.contentView().bounds().size.width,
                                                     'parity' in control.grouped_pages),
                    delta=1)
                self.assertEqual(control.window.frame().size.width, width)
                # The grouped table has no reading cap of its own: it fills the grouped column.
                self.assertAlmostEqual(control.systems_comparison.view.frame().size.width,
                                       body.frame().size.width, delta=1)
                header_width = control.parity_columns.view.frame().size.width
                self.assertAlmostEqual(header_width, control.systems_comparison.view.frame().size.width, delta=1)
                self.assertFalse(scroll.hasHorizontalScroller())
                self.assertLessEqual(scroll.documentView().frame().size.width,
                                     scroll.contentView().bounds().size.width + 1)
                for feature, answers in control.systems_comparison.rows:
                    for answer in answers:
                        # An answer wraps between words in a narrow grouped column: every
                        # word still fits the width and the wrapped text fits the height.
                        wrapped = answer.attributedStringValue().boundingRectWithSize_options_(
                            (max(1, answer.frame().size.width - 4), 10000),
                            AppKit.NSStringDrawingUsesLineFragmentOrigin)
                        self.assertGreaterEqual(answer.frame().size.height, wrapped.size.height)
                        longest = max(AppKit.NSAttributedString.alloc().initWithString_attributes_(
                            word, {AppKit.NSFontAttributeName: answer.font()}).size().width
                            for word in str(answer.stringValue()).split())
                        self.assertGreaterEqual(answer.frame().size.width + .5, longest + 4)
                        self.assertLessEqual(AppKit.NSMaxX(answer.frame()), body.frame().size.width + 1)
                    text = feature.attributedStringValue().boundingRectWithSize_options_(
                        (max(1, feature.frame().size.width - 4), 10000),
                        AppKit.NSStringDrawingUsesLineFragmentOrigin)
                    self.assertGreaterEqual(feature.frame().size.height, text.size.height)
                    self.assertLessEqual(AppKit.NSMaxX(feature.frame()), body.frame().size.width + 1)
                table = control.systems_comparison.view
                for heading, rule, rows in control.systems_comparison.sections:
                    self.assertGreater(heading.frame().size.height, 0)
                    self.assertLess(AppKit.NSMaxY(rows[-1][0].frame()), table.frame().size.height)

    def test_header_stays_visible_while_scrolling_and_back_returns_to_app(self):
        control = self.build(dark=False)
        control.window.setFrame_display_(((100000, 100000), (900, 640)), False)
        settle(control.window)
        header = control.parity_columns.view
        before = header.convertRect_toView_(header.bounds(), control.window.contentView())
        scroll = control.pages['parity']
        # A never-shown window's scroll view ignores wheel events until a run-loop turn has passed
        # (macOS 27); settle() no longer turns the run loop since 230ba2891, so let one pass here.
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.01))
        event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 1, -600)
        scroll.scrollWheel_(AppKit.NSEvent.eventWithCGEvent_(event))
        settle(control.window)
        self.assertGreater(scroll.contentView().bounds().origin.y, 0)
        after = header.convertRect_toView_(header.bounds(), control.window.contentView())
        self.assertEqual(before, after)
        self.assertFalse(header.isHiddenOrHasHiddenAncestor())
        for system, answer in zip(control.parity_columns.systems, control.systems_comparison.rows[0][1]):
            header_rect = system.convertRect_toView_(system.bounds(), control.window.contentView())
            answer_rect = answer.convertRect_toView_(answer.bounds(), control.window.contentView())
            self.assertAlmostEqual(AppKit.NSMidX(header_rect), AppKit.NSMidX(answer_rect), delta=1)
        control.parity_back.view.performClick_(None)
        settle(control.window)
        self.assertEqual(control.page, 'app')
        self.assertIsNone(control.parity_header.superview())
        self.assertFalse(control.window.isVisible())

    def test_all_support_claims_are_displayed_once_with_their_original_answers(self):
        control = self.build()
        actual = {str(feature.stringValue()): tuple(str(answer.stringValue()) for answer in answers)
                  for feature, answers in control.systems_comparison.rows}
        expected = {title: tuple(support_matrix.LABELS[state] for state in states)
                    for title, states in support_matrix.MATRIX if support_matrix.is_shown(title)}
        self.assertEqual(actual, expected)
        self.assertEqual(len(control.systems_comparison.rows), len(expected))
        def section_texts(section):
            # Grouped sections hold each note in a row view, so the labels sit below the section.
            return [str(view.stringValue()) for view in walk(section)
                    if isinstance(view, AppKit.NSTextField) and str(view.stringValue())]

        platform = section_texts(control.page_bodies['parity'].arrangedSubviews()[-2])
        self.assertEqual(platform[0], 'Platform-specific features')
        self.assertEqual(tuple(platform[1:]), support_matrix.PLATFORM_FEATURES)
        requirements = section_texts(control.page_bodies['parity'].arrangedSubviews()[-1])
        self.assertEqual(requirements[0], 'Requirements and limits')
        self.assertEqual(tuple(requirements[1:]), support_matrix.DEVICE_ONLY)

    def test_only_subpages_have_a_back_button(self):
        control = self.build(dark=False)

        def back_buttons():
            return [view for view in walk(control.window.contentView()) if visible(view)
                    and isinstance(view, AppKit.NSButton) and
                    (str(view.title()) == 'Back' or str(view.title()).startswith('Back to '))]

        self.assertEqual(back_buttons(), [control.parity_back.view])
        control.parity_back.view.performClick_(None)
        settle(control.window)
        self.assertEqual(control.page, 'app')
        for key in pages.KEYS:
            self.assertTrue(control.sidebar.rows[key][1].accessibilityPerformPress())
            settle(control.window)
            self.assertEqual(control.page, key)
            self.assertEqual(back_buttons(), [], key)

        self.assertTrue(control.sidebar.rows['computers'][1].accessibilityPerformPress())
        control.panel.pair_button.view.performClick_(None)
        settle(control.window)
        self.assertEqual(back_buttons(), [])
        for key in ('code', 'address'):
            control.panel.method_buttons[key].view.performClick_(None)
            settle(control.window)
            self.assertEqual(back_buttons(), [control.panel.back_button.view])
            control.panel.back_button.view.performClick_(None)
            settle(control.window)
            self.assertTrue(visible(control.panel.choose_view))
            self.assertEqual(back_buttons(), [])


if __name__ == '__main__':
    unittest.main()
