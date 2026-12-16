"""Compact Design rows, native actions and one visible crossing scope selector."""

import unittest
from types import SimpleNamespace
from unittest import mock

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
from mac_app.tests import test_row_interaction
import config
import theme


class _GroupedInputFixture:
    inline_control = None

    def __init__(self, root, disclosure):
        self.body = self.content = root
        self.disclosure = disclosure
        self.always_open = disclosure is None
        self.row = SimpleNamespace(view=root if disclosure is None else disclosure.button.view, toggle=None)

    @property
    def is_open(self):
        return self.always_open or self.disclosure.is_open


class RowInteractionTests(test_row_interaction.RowInteractionTests):
    def open_row(self, ledger, key):
        if ledger is not self.control.feature_ledger:
            return super().open_row(ledger, key)
        section = _GroupedInputFixture(self.control.feature_modules[key], self.control.input_disclosures.get(key))
        if section.always_open:
            self.assertFalse(section.row.view.accessibilityPerformPress())
        else:
            if section.is_open:
                self.click(section.row.view)
                self.assertFalse(section.is_open)
            self.click(section.row.view)
        self.assertTrue(section.is_open)
        settle(self.window)
        return section


class DesignRowsTests(unittest.TestCase):
    click = RowInteractionTests.click
    wait = RowInteractionTests.wait

    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.window = self.control.window
        self.control._select_page("design")

    def tearDown(self):
        self.control.previews.stop()
        self.control.appearance_watch.stop()
        self.window.close()
        self.window.setContentView_(None)

    def test_compact_appearance_and_flat_trackpad_at_all_widths(self):
        control = self.control
        appearance = next(section for section in control.design_sections if section.key == "appearance")
        trackpad = next(section for section in control.design_sections if section.key == "trackpad")
        trackpad_row = trackpad.rows[0]
        self.assertIs(trackpad_row.control, control.haptics_box.view)
        for mode in ("light", "dark"):
            control._apply_appearance(mode)
            for width in (640, 720, 900, 1440):
                self.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                settle(self.window)
                with self.subTest(mode=mode, width=width):
                    link = control.design_appearance_link.view
                    self.assertTrue(link.isDescendantOf_(appearance.body))
                    self.assertFalse(link.isHiddenOrHasHiddenAncestor())
                    self.assertLessEqual(link.bounds().size.height, 34)
                    parent = trackpad_row.line
                    title = trackpad_row.title.view.convertRect_toView_(trackpad_row.title.view.bounds(), parent)
                    choice = trackpad_row.control.convertRect_toView_(trackpad_row.control.bounds(), parent)
                    block = trackpad_row.reading.convertRect_toView_(trackpad_row.reading.bounds(), parent)
                    self.assertAlmostEqual(AppKit.NSMidY(block), AppKit.NSMidY(choice), delta=1)
                    self.assertLessEqual(AppKit.NSMaxX(title), choice.origin.x)
                    self.assertLessEqual(AppKit.NSMaxX(choice), parent.bounds().size.width + 1)

                    self.click(link)
                    self.assertEqual(control.page, "app")
                    selector = control.appearance_select
                    self.assertFalse(selector.view.isHiddenOrHasHiddenAncestor())
                    self.assertLessEqual(selector.view.bounds().size.height, 34)
                    for _value, cell, words in selector.cells:
                        self.assertLessEqual(words.view.attributedStringValue().size().width,
                                             words.view.bounds().size.width + 1)
                        self.assertEqual(cell.frame().origin.y, selector.cells[0][1].frame().origin.y)
                    control._select_page("design")
                    settle(self.window)
                    self.assertIs(trackpad.view.superview(), control.page_bodies["design"])
                    for view in (trackpad.view, trackpad_row.view, trackpad_row.control):
                        self.assertNotIsInstance(view, AppKit.NSBox)
                        if view.layer() is not None:
                            self.assertEqual(view.layer().borderWidth(), 0)
                    self.assertFalse(self.window.isVisible())

    def test_each_appearance_action_applies_and_saves(self):
        control = self.control
        self.click(control.design_appearance_link.view)
        self.assertEqual(control.page, "app")
        control.settings_store.save.side_effect = lambda raw: config.parse_config(raw)
        del control._apply_settings
        try:
            for value in ("light", "dark", "system"):
                with self.subTest(value=value), mock.patch.object(theme, "system_dark", return_value=False):
                    self.click(next(cell for key, cell, _words in control.appearance_select.cells if key == value))
                    control._flush()
                    self.assertEqual(control.settings_store.save.call_args[0][0]["appearance"], value)
                    self.assertEqual(control.appearance_select.value, value)
                    self.assertEqual(theme.is_dark(), value == "dark")
        finally:
            control._apply_settings = lambda: None

    def test_one_scope_row_and_real_picker_action(self):
        from design_studio import TargetChoice
        choices = [("default", "For all crossings")] + [
            (f"scope-{index}", f"Right edge → Synthetic computer {index}") for index in range(6)]
        choice = self.control.design_target_select
        choice.set_choices(choices)
        for width in (640, 720, 900, 1440):
            self.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            settle(self.window)
            self.assertEqual(sum(title == "For all crossings" for _key, title in choice.choices), 1)
            visible = [cell for _key, cell, _words in choice.cells if not cell.isHidden()]
            self.assertEqual(len(visible), len(choices))
        changed = mock.Mock()
        single = TargetChoice(choices, on_change=changed, single_row=True)
        for width in (640, 720, 900, 1440):
            single.arrange(width)
            visible = [cell for _key, cell, _words in single.cells if not cell.isHidden()]
            self.assertEqual(len({cell.frame().origin.y for cell in visible}), min(1, len(visible)))
            self.assertTrue(visible or not single.popup.isHidden())
        single.popup.selectItemAtIndex_(1)
        single.popup.sendAction_to_(single.popup.action(), single.popup.target())
        self.assertEqual(single.value, "scope-0")
        changed.assert_called_once_with("scope-0")


if __name__ == "__main__":
    unittest.main()
