"""Design controls remain responsive after moving into the page scroll."""

import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle


widgets = kvm_bridge_app.widgets
motion = kvm_bridge_app.motion


def active_fills(parent, view):
    return [constraint for constraint in parent.constraints()
            if constraint.firstItem() == view and constraint.secondItem() == parent
            and constraint.firstAttribute() == AppKit.NSLayoutAttributeWidth
            and constraint.secondAttribute() == AppKit.NSLayoutAttributeWidth]


class DesignPageControlsTests(unittest.TestCase):
    def test_plain_cocoa_roots_release_and_restore_stack_fill(self):
        parent = widgets.stack()
        for view in (widgets.Label("Caption", 13).view, widgets.stack(), widgets.box("panel")):
            widgets.add(parent, view)
            fills = active_fills(parent, view)
            self.assertEqual(len(fills), 1)
            motion.set_hidden_now(view, True)
            self.assertTrue(view.isHidden())
            self.assertEqual(active_fills(parent, view), [])
            motion.set_hidden_now(view, False)
            self.assertEqual(active_fills(parent, view), fills)

    def test_existing_colour_and_custom_colour_controls_stay_on_design_page(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(control.previews.stop)
        for view in (control.glow_colour_select.view, control.custom_colour_editor.view,
                     control.length_select.view, control.size_select.view):
            self.assertIs(view.window(), control.window)
        control.window.setFrame_display_(((100000, 100000), (760, 900)), False)
        settle(control.window)
        self.assertFalse(control.pages["design"].hasHorizontalScroller())
