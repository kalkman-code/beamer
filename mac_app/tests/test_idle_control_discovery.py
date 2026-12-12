"""Native row discovery reuses type decisions but observes the current control tree."""
import unittest
from unittest import mock

import AppKit
import row_controls
import settings_ledger
import widgets


class _MouseControl(AppKit.NSView):
    def mouseDown_(self, _event):
        pass


class IdleControlDiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_unchanged_section_does_not_repeat_native_type_checks(self):
        content = widgets.stack()
        switch = widgets.Switch("Switch")
        widgets.add(content, widgets.label("A description"))
        widgets.add(content, switch.view)
        state = ["Off"]
        section = settings_ledger.CapabilitySection(
            "Switch", "A synthetic row.", "switch", content, lambda: state[0])
        section.refresh()
        checks = []
        native_isinstance = isinstance

        def tracked(value, kind):
            checks.append((type(value), kind))
            return native_isinstance(value, kind)

        with mock.patch.object(row_controls, "isinstance", side_effect=tracked, create=True):
            for _ in range(10):
                section.refresh()
            state[0] = "On"
            section.refresh()
        self.assertEqual(checks, [], "Native view types do not change between status refreshes")
        self.assertEqual(section.row.state.text, "On")
        self.assertIs(section.inline_control, switch.view)

    def test_cached_types_still_read_visibility_editability_and_new_children(self):
        root = widgets.stack()
        text = AppKit.NSTextField.alloc().init()
        text.setEditable_(False)
        widgets.add(root, text)
        self.assertEqual(row_controls.logical_controls(root), [])
        text.setEditable_(True)
        self.assertEqual(row_controls.logical_controls(root), [text])
        text.setHidden_(True)
        self.assertEqual(row_controls.logical_controls(root), [])
        self.assertEqual(row_controls.logical_controls(root, include_hidden=(text,)), [text])
        text.setEditable_(False)
        self.assertEqual(row_controls.logical_controls(root, include_hidden=(text,)), [])
        switch = widgets.Switch("Added later")
        widgets.add(root, switch.view)
        self.assertEqual(row_controls.logical_controls(root), [switch.view])
        root.removeArrangedSubview_(switch.view)
        switch.view.removeFromSuperview()
        self.assertEqual(row_controls.logical_controls(root), [])

    def test_cached_custom_mouse_control_does_not_expose_its_children(self):
        root = widgets.stack()
        control = _MouseControl.alloc().init()
        child = AppKit.NSButton.alloc().init()
        control.addSubview_(child)
        widgets.add(root, control)
        for _ in range(3):
            self.assertEqual(row_controls.logical_controls(root), [control])

    def test_responsive_field_remains_one_logical_control(self):
        editor, _control = widgets.field()
        field, _label = widgets.field_row("Name", editor)
        root = widgets.stack()
        widgets.add(root, field)
        for _ in range(3):
            self.assertEqual(row_controls.logical_controls(root), [field])
