"""Colour swatches apply and replay while preserving custom drafts and saved values."""

import unittest
from types import SimpleNamespace
from unittest import mock

from mac_app.tests.design_offscreen import offscreen_control_window, settle
from core import custom_colours


class ColourChoiceTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.appearance_watch.stop)
        next(section for section in self.control.design_sections if section.key == "preview").set_open(True)
        self.choice = self.control.glow_colour_select
        settle(self.control.window)

    def test_click_applies_and_replays_and_custom_only_opens_editor(self):
        with mock.patch.object(self.control, "_changed") as changed, mock.patch.object(
                self.control, "replayDesign_") as replay:
            self.choice.choose("sunset")
            self.assertEqual(self.choice.value, "sunset")
            changed.assert_called_once()
            replay.assert_called_once_with(None)
            self.control._colour_source_changed("custom")
            self.assertFalse(self.control.custom_colour_editor.view.isHidden())
            self.assertEqual(self.choice.value, "sunset")
            self.assertEqual(changed.call_count, 1)
            self.choice.choose("ocean")
            self.assertTrue(self.control.custom_colour_editor.view.isHidden())

    def test_arrows_wrap_and_keep_focus_on_selected_swatch(self):
        values = list(self.choice.visible_values())
        self.choice.value = values[0]
        self.choice.grid_cells[values[0]].keyDown_(SimpleNamespace(keyCode=lambda: 123))
        self.assertEqual(self.choice.value, values[-1])
        self.assertEqual(self.control.window.firstResponder(), self.choice.grid_cells[values[-1]])
        self.choice.grid_cells[values[-1]].keyDown_(SimpleNamespace(keyCode=lambda: 124))
        self.assertEqual(self.choice.value, values[0])

    def test_custom_round_trip_and_accessibility(self):
        self.choice.value = "mono"
        self.assertEqual(self.choice.grid_cells["mono"].accessibilityValue(), 1)
        self.assertEqual(self.choice.value, "mono")
        value = custom_colours.make(["#123456", "#abcdef"], 135)
        self.control._custom_colour_chosen(value)
        self.assertEqual(self.choice.value, value)
        self.assertIn("Custom colour", self.choice.current.text)
        self.assertEqual(self.control.colour_source_select.value, "custom")
        for key, title in self.choice.choices:
            self.assertEqual(self.choice.grid_cells[key].toolTip(), title)
            self.assertEqual(self.choice.grid_cells[key].accessibilityLabel(), title)

    def test_ten_pack_colours_wrap_inside_the_inspector(self):
        self.control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        settle(self.control.window)
        grid = self.choice.grid
        self.choice.arrange(grid.bounds().size.width)
        self.assertIs(grid.superview(), self.choice.view)
        self.assertEqual(sum(not cell.isHidden() for cell in self.choice.grid_cells.values()), 10)
        for value in self.choice.visible_values():
            cell = self.choice.grid_cells[value]
            self.assertFalse(cell.isHidden())
            self.assertGreaterEqual(cell.frame().origin.x, 0)
            self.assertLessEqual(cell.frame().origin.x + cell.frame().size.width, grid.bounds().size.width + 1)

    def test_disabled_colour_cannot_apply_or_move(self):
        self.choice.value = "sunset"
        self.choice.set_enabled(False)
        self.choice.move(1)
        self.choice.choose("ocean")
        self.assertEqual(self.choice.value, "sunset")
