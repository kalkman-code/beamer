"""A content-sized value holder must respect its editor's required width limits."""

import unittest

import AppKit

import widgets


class SettingValuePillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication().setActivationPolicy_(
            AppKit.NSApplicationActivationPolicyProhibited)

    def test_a_capped_field_keeps_its_required_limit_inside_the_fixed_pill(self):
        for limit in (96, 180):
            with self.subTest(limit=limit):
                field, editor = widgets.field()
                widgets.cap_field_width(field, limit)
                editor.setStringValue_("12345")
                pill = widgets.setting_value_pill(field)
                constraints = list(field.constraints())
                required_equal_widths = [constraint.constant() for constraint in constraints
                                         if constraint.isActive()
                                         and constraint.firstAttribute() == AppKit.NSLayoutAttributeWidth
                                         and constraint.secondItem() is None
                                         and constraint.relation() == AppKit.NSLayoutRelationEqual
                                         and constraint.priority() >= AppKit.NSLayoutPriorityRequired]
                self.assertTrue(all(width <= limit for width in required_equal_widths),
                                (limit, required_equal_widths))
                window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                    ((100000, 100000), (300, 80)), AppKit.NSWindowStyleMaskBorderless,
                    AppKit.NSBackingStoreBuffered, False)
                window.setReleasedWhenClosed_(False)
                try:
                    window.contentView().addSubview_(pill)
                    AppKit.NSLayoutConstraint.activateConstraints_([
                        pill.centerXAnchor().constraintEqualToAnchor_(window.contentView().centerXAnchor()),
                        pill.centerYAnchor().constraintEqualToAnchor_(window.contentView().centerYAnchor()),
                    ])
                    window.contentView().layoutSubtreeIfNeeded()
                    self.assertAlmostEqual(pill.frame().size.width, field.frame().size.width, delta=.5)
                    self.assertAlmostEqual(pill.frame().size.height, field.frame().size.height, delta=.5)
                    self.assertGreater(field.frame().size.width, 0)
                    self.assertLessEqual(field.frame().size.width, limit + .5)
                    intrinsic = editor.intrinsicContentSize()
                    self.assertGreaterEqual(editor.bounds().size.height + .5, intrinsic.height)
                    rect = editor.convertRect_toView_(editor.bounds(), field)
                    self.assertGreaterEqual(rect.origin.x, -.5)
                    self.assertGreaterEqual(rect.origin.y, -.5)
                    self.assertLessEqual(AppKit.NSMaxX(rect), field.bounds().size.width + .5)
                    self.assertLessEqual(AppKit.NSMaxY(rect), field.bounds().size.height + .5)
                    self.assertEqual(str(editor.stringValue()), "12345")
                    self.assertFalse(window.isVisible())
                finally:
                    window.close()
