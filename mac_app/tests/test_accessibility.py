"""Native accessibility contracts, with no ordered or activated windows."""

import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle

widgets = kvm_bridge_app.widgets


def walk(view):
    yield view
    for child in view.subviews():
        yield from walk(child)


class AccessibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_field_row_labels_the_editable_control_and_retains_focus_ring(self):
        container, field = widgets.field()
        widgets.FieldRow("Maximum received file size", container)
        self.assertEqual(field.accessibilityLabel(), "Maximum received file size")
        self.assertEqual(field.focusRingType(), AppKit.NSFocusRingTypeExterior)

    def test_disabled_ruler_refuses_accessibility_actions_and_exposes_bounds(self):
        calls = []
        ruler = widgets.Ruler(0, 100, [(0, "None"), (100, "Full")], on_change=calls.append)
        ruler.value = 50
        self.assertEqual(ruler.view.accessibilityMinValue(), 0)
        self.assertEqual(ruler.view.accessibilityMaxValue(), 100)
        ruler.set_enabled(False)
        self.assertFalse(ruler.view.accessibilityPerformIncrement())
        self.assertFalse(ruler.view.accessibilityPerformDecrement())
        self.assertEqual(ruler.value, 50)
        self.assertEqual(calls, [])
        ruler.set_enabled(True)
        self.assertTrue(ruler.view.accessibilityPerformIncrement())
        self.assertGreater(ruler.value, 50)

    def test_every_page_uses_native_visible_scrollbars_and_named_editable_fields(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.settings_store._test_directory.cleanup)
        for key, page in control.pages.items():
            control._select_page(key)
            settle(control.window)
            with self.subTest(page=key):
                self.assertFalse(control.window.isVisible())
                self.assertTrue(page.hasVerticalScroller())
                self.assertNotIn("drawKnob", widgets.QuietScroller.__dict__)
            for view in walk(page):
                if (isinstance(view, AppKit.NSTextField) and view.isEditable()
                        and not view.isHiddenOrHasHiddenAncestor()):
                    with self.subTest(page=key, field=str(view.identifier())):
                        self.assertTrue(view.accessibilityLabel() or view.placeholderString())


if __name__ == "__main__":
    unittest.main()
