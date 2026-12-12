"""Fold visibility must not override a module owner's availability decision."""

import unittest

from tools.onerow_mac_inventory import AppKit, settings_ledger, widgets


class OwnerVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def section(self, *, attached, single=False, always_open=False):
        content = widgets.stack()
        for title in (("One",) if single else ("One", "Two")):
            widgets.add(content, widgets.Switch(title).view)
        return settings_ledger.CapabilitySection(
            "Owner controlled", "Synthetic controls for visibility checks.", "owner",
            content, lambda: "Off", attached=attached, always_open=always_open)

    def test_attached_fold_never_unhides_owner_hidden_content(self):
        section = self.section(attached=True)
        section.content.setHidden_(True)
        section.set_open(True)
        self.assertTrue(section.content.isHidden())
        self.assertFalse(section.is_open)
        self.assertTrue(section.body.isHidden())
        section.content.setHidden_(False)
        section.set_open(True)
        self.assertTrue(section.is_open)

    def test_owner_hidden_content_retires_its_inline_control(self):
        section = self.section(attached=True, single=True)
        control = section.inline_control
        self.assertIsNotNone(control)
        section.content.setHidden_(True)
        section.refresh()
        section.set_open(True)
        self.assertIsNone(section.inline_control)
        self.assertEqual(control.superview(), section.content)
        self.assertTrue(control.isHiddenOrHasHiddenAncestor())
        self.assertTrue(section.content.isHidden())
        section.content.setHidden_(False)
        section.refresh()
        self.assertEqual(section.inline_control, control)
        self.assertFalse(control.isHiddenOrHasHiddenAncestor())

    def test_unattached_fold_can_reopen_its_own_hidden_body(self):
        section = self.section(attached=False)
        for _ in range(200):
            section.set_open(True)
            self.assertTrue(section.is_open)
            self.assertFalse(section.content.isHidden())
            section.set_open(False)
            self.assertTrue(section.content.isHidden())

    def test_always_open_card_respects_owner_hidden_content(self):
        section = self.section(attached=True, always_open=True)
        section.content.setHidden_(True)
        section.set_open(True)
        self.assertTrue(section.content.isHidden())
        self.assertFalse(section.is_open)

    def test_always_open_card_inlines_a_sole_control_and_restores_a_multiple_control_body(self):
        section = self.section(attached=True, single=True, always_open=True)
        control = section.inline_control
        self.assertIsNotNone(control)
        self.assertFalse(section.row.view.accessibilityPerformPress())
        self.assertTrue(section.row.disclosure_slot.isHidden())
        self.assertTrue(control.isDescendantOf_(section.row.reading))
        self.assertTrue(section.body.isHidden())
        self.assertFalse(control.isHiddenOrHasHiddenAncestor())
        widgets.add(section.content, widgets.Switch("Another option").view)
        section.refresh()
        self.assertIsNone(section.inline_control)
        self.assertTrue(section.is_open)
        self.assertEqual(control.superview(), section.content)
        self.assertFalse(control.isHiddenOrHasHiddenAncestor())
        self.assertFalse(section.row.view.accessibilityPerformPress())

    def test_flat_card_reconciles_owner_availability_on_refresh(self):
        section = self.section(attached=True, always_open=True)
        section.content.setHidden_(True)
        section.refresh()
        self.assertFalse(section.is_open)
        section.content.setHidden_(False)
        section.refresh()
        self.assertTrue(section.is_open)

    def test_hiding_in_flight_is_already_owner_hidden(self):
        import motion
        import objc

        section = self.section(attached=True)
        motion._set_state(section.content, object(), True)
        try:
            section.set_open(True)
            self.assertFalse(section.is_open)
        finally:
            objc.setAssociatedObject(section.content, motion._STATE, None)

    def test_unattached_flat_card_keeps_owner_visibility_separate_from_its_wrapper(self):
        section = self.section(attached=False, single=True, always_open=True)
        control = section.inline_control
        self.assertIsNotNone(control)
        self.assertFalse(section.content.isHidden())
        section.content.setHidden_(True)
        section.refresh()
        self.assertIsNone(section.inline_control)
        self.assertTrue(control.isHiddenOrHasHiddenAncestor())
        self.assertTrue(section.content.isHidden())
        section.content.setHidden_(False)
        section.refresh()
        self.assertEqual(section.inline_control, control)
        self.assertFalse(control.isHiddenOrHasHiddenAncestor())

    def test_flat_headers_are_not_accessibility_elements_but_controls_are(self):
        section = self.section(attached=True, single=True, always_open=True)
        self.assertFalse(section.row.view.isAccessibilityElement())
        control = section.inline_control
        self.assertIsNotNone(control)
        self.assertTrue(control.isAccessibilityElement())
        widgets.add(section.content, widgets.Switch("Another option").view)
        section.refresh()
        self.assertFalse(section.row.view.isAccessibilityElement())
        self.assertEqual(control.superview(), section.content)
        self.assertTrue(control.isAccessibilityElement())

    def test_header_switch_follows_module_availability(self):
        content = widgets.stack()
        feature = widgets.Switch("Feature")
        widgets.add(content, feature.view)
        widgets.add(content, widgets.Switch("Extra one").view)
        widgets.add(content, widgets.Switch("Extra two").view)
        toggle = settings_ledger._CapabilityToggle("Feature", lambda: feature)
        section = settings_ledger.CapabilitySection(
            "Feature", "A synthetic row.", "owner-toggle", content, lambda: "Off",
            attached=True, always_open=True, toggle=toggle)
        content.setHidden_(True)
        section.refresh()
        self.assertTrue(toggle.view.isHidden())
        content.setHidden_(False)
        section.refresh()
        self.assertFalse(toggle.view.isHidden())


if __name__ == "__main__":
    unittest.main()
