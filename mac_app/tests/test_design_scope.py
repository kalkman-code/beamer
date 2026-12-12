"""The scope has one selectable cell per crossing, including after peers change."""

import unittest
from unittest import mock

import AppKit
import theme
from design_studio import TargetChoice, TriggerBar


class DesignScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()

    def test_scope_has_one_cell_and_one_menu_item_per_target(self):
        changed = mock.Mock()
        choice = TargetChoice([("default", "For all crossings"), ("edge", "right edge → Windows PC"),
                               ("notch", "Top notch → Windows PC")], changed, single_row=True)
        self.assertEqual(len(choice.view.subviews()), 4)
        self.assertEqual(choice.popup.numberOfItems(), 3)
        self.assertEqual([str(words.view.stringValue()) for _, _, words in choice.cells],
                         [title for _, title in choice.choices])
        choice.choose("edge")
        choice.choose("edge")
        self.assertEqual(choice.value, "edge")
        self.assertEqual(sum(cell.accessibilityValue() == 1 for _, cell, _ in choice.cells), 1)
        changed.assert_called_once_with("edge")

    def test_trigger_notes_use_compact_type_at_minimum_width(self):
        trigger = TriggerBar(None)
        for view, _height in trigger.captions[1::2]:
            font = view.attributedStringValue().attribute_atIndex_effectiveRange_(
                AppKit.NSFontAttributeName, 0, None)[0]
            self.assertEqual(font.pointSize(), theme.TYPE["small"])

    def test_rebuilding_preserves_selection_or_falls_back_without_saving(self):
        changed = mock.Mock()
        choice = TargetChoice([("default", "For all crossings"), ("edge", "right edge → Desk")], changed, single_row=True)
        choice.value = "edge"
        choice.set_choices([("default", "For all crossings"), ("edge", "right edge → Renamed")])
        self.assertEqual(choice.value, "edge")
        choice.set_choices([("default", "For all crossings")])
        self.assertEqual(choice.value, "default")
        self.assertEqual(len(choice.view.subviews()), 2)
        changed.assert_not_called()

    def test_overflow_uses_one_picker_inside_the_available_width(self):
        choice = TargetChoice([("default", "For all crossings")] +
                              [(str(i), f"right edge → Synthetic computer {i}") for i in range(6)], None, single_row=True)
        for width in (220, 390, 810):
            choice.arrange(width)
            frames = [cell.frame() for _, cell, _ in choice.cells if not cell.isHidden()]
            if not frames:
                self.assertFalse(choice.popup.isHidden())
                frames = [choice.popup.frame()]
            for frame in frames:
                self.assertGreaterEqual(frame.origin.x, 0)
                self.assertLessEqual(frame.origin.x + frame.size.width, width + .5)
                self.assertGreaterEqual(frame.size.height, 30)
            for i, frame in enumerate(frames):
                for other in frames[i + 1:]:
                    self.assertFalse(AppKit.NSIntersectsRect(frame, other))

    def test_vertical_navigation_advances_within_the_single_scope_row(self):
        choice = TargetChoice([("default", "For all crossings"), ("edge", "right edge → Desk"),
                               ("notch", "Top notch → Desk")], None, single_row=True)
        choice.arrange(300)
        self.assertEqual(len(choice.rows), 1)
        self.assertEqual(choice.vertical_choice("default", 1), "edge")
        self.assertEqual(choice.vertical_choice("edge", 1), "notch")
        self.assertEqual(choice.vertical_choice("notch", -1), "edge")

    def test_balancing_never_moves_two_wide_scopes_into_an_overflowing_row(self):
        choice = TargetChoice([(str(i), title) for i, title in enumerate(
            ("For all crossings", "Short scope", "right edge → A fairly long computer name",
             "Top notch → A computer with an even longer descriptive name"))], None, single_row=True)
        for width in range(220, 831, 13):
            choice.arrange(width)
            self.assertTrue(all(AppKit.NSMaxX(cell.frame()) <= width + .5 for _, cell, _ in choice.cells), width)

    def test_long_labels_stay_in_the_native_menu_without_stacking_the_row(self):
        choice = TargetChoice([("default", "For all crossings"),
                              ("edge", "right edge → A computer with a very long descriptive name")], None, single_row=True)
        choice.arrange(220)
        self.assertFalse(choice.popup.isHidden())
        self.assertEqual(choice.height.constant(), 30)
        self.assertEqual(str(choice.popup.itemAtIndex_(1).title()), choice.choices[1][1])

    def test_colour_pack_callers_keep_the_original_wrapping(self):
        choice = TargetChoice([(str(i), f"Synthetic colour pack {i}") for i in range(5)], None)
        choice.arrange(220)
        self.assertIsNone(choice.popup)
        self.assertGreater(len(choice.rows), 1)
        self.assertTrue(all(not cell.isHidden() for _key, cell, _words in choice.cells))

    def test_space_and_arrow_events_select_once_without_an_os_window(self):
        changed = mock.Mock()
        choice = TargetChoice([("default", "For all crossings"), ("edge", "right edge → Desk"),
                               ("notch", "Top notch → Desk")], changed, single_row=True)
        choice.arrange(300)

        def key(characters, code):
            return AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, 0, None, characters, characters, False, code)

        cell = choice.radio_cells["edge"]
        self.assertIsNone(cell.window())
        cell.keyDown_(key(" ", 49))
        self.assertEqual(choice.value, "edge")
        cell.keyDown_(key(" ", 49))
        changed.assert_called_once_with("edge")
        cell.keyDown_(key("\uf701", 125))
        self.assertEqual(choice.value, "notch")
        self.assertEqual(sum(cell.accessibilityValue() == 1 for _, cell, _ in choice.cells), 1)


if __name__ == "__main__":
    unittest.main()
