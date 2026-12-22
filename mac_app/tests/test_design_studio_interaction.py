"""Exercise the native Design studio without ordering or capturing a window."""

import unittest
from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, settle
from mac_app.tests.test_window_geometry import offscreen_control_window
from mac_app.tests import test_row_interaction
from mac_app.tests.test_row_interaction import _controls, _shown
from core import effects, design_policy
import config


class DesignStudioInteractionTests(unittest.TestCase):
    click = test_row_interaction.RowInteractionTests.click
    wait = test_row_interaction.RowInteractionTests.wait

    def setUp(self):
        self.surface_start = design_policy.SURFACES.used
        kvm_bridge_app.theme.init_fonts()
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.window = self.control.window
        self.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        self.control._select_page("design")
        settle(self.window)
        for section in self.control.design_sections:
            if str(section.row.view.identifier()) in ("design-capability-styles", "design-capability-colours"):
                self.click(section.row.view)

    def tearDown(self):
        self.control.previews.stop()
        self.control.appearance_watch.stop()
        self.window.close()
        self.window.setContentView_(None)
        self.assertLessEqual(design_policy.SURFACES.used, self.surface_start)

    def test_all_crossing_families_take_real_clicks(self):
        control = self.control
        library = control.glow_style_select
        self.assertLess(len(library.cells), len(library.entries))
        for title, entries in library.groups:
            key = entries[0][0]
            cell, words = library.cells[key]
            with self.subTest(style=key):
                self.click(cell)
                selected = library.value
                self.assertIn(selected, [entry[0] for entry in entries])
                self.assertEqual(cell.accessibilityValue(), 1)
                self.assertEqual(words.text, title)
                self.assertFalse(cell.isHiddenOrHasHiddenAncestor())
                self.wait(1)
                control._reflect()
                self.assertEqual(library.value, selected)
                self.assertFalse(cell.isHiddenOrHasHiddenAncestor())

    def test_three_moments_click_and_keep_the_mark_after_refresh(self):
        for key, cell, _words in self.control.style_for_select.cells:
            self.click(cell)
            self.assertEqual(self.control.style_for_select.value, key)
            self.assertEqual(cell.accessibilityValue(), 1)
            self.wait(1)
            self.control._reflect()
            self.assertEqual(cell.accessibilityValue(), 1)

    def test_moment_cells_take_left_and_right_arrows(self):
        import AppKit
        choice = self.control.style_for_select
        first = choice.radio_cells[choice.keys[0]]
        self.click(first)
        for code, character in ((124, "\uf703"), (123, "\uf702"), (125, "\uf701"), (126, "\uf700")):
            event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, 0, None, character, character, False, code)
            choice.radio_cells[choice.value].keyDown_(event)
        self.assertEqual(choice.value, choice.keys[0])

    def test_colours_save_leave_return_and_reload_independently(self):
        control = self.control
        self.click(control.glow_style_select.cells["glow"][0])
        self.click(control.glow_colour_select.pack.radio_cells["firelight"])
        self.click(control.glow_colour_select.grid_cells["sunset"])
        self.click(control.style_for_select.radio_cells["switch"])
        self.click(control.shortcut_colour_match.view)
        self.click(control.shortcut_colour_select.pack.radio_cells["spectrum"])
        self.click(control.shortcut_colour_select.grid_cells["ocean"])
        self.click(control.sidebar.rows["app"][1])
        self.click(control.sidebar.rows["design"][1])
        self.assertEqual(control.style_for_select.value, "switch")
        self.assertEqual(control.glow_colour_select.value, "sunset")
        self.assertEqual(control.shortcut_colour_select.value, "ocean")
        control.settings_store.save.side_effect = lambda raw: config.parse_config(raw)
        del control._apply_settings
        try:
            control._flush()
            raw = control.settings_store.save.call_args[0][0]
            self.assertEqual(raw["crossing"]["glow_colour"], "sunset")
            self.assertEqual(raw["crossing"]["shortcut_colour"], "ocean")
            control._load_shared(raw)
            self.assertEqual(control.shortcut_colour_select.value, "ocean")
        finally:
            control._apply_settings = lambda: None

    def test_colour_lock_and_portal_availability_follow_the_selected_animation(self):
        control = self.control
        self.click(control.glow_style_select.cells["two_portals"][0])
        self.assertEqual(control.colour_title.text, "Colour locked")
        self.assertIn("Built-in blue departure and orange arrival", control.colour_role_note.text)
        self.assertFalse(control.glow_colour_select.enabled)
        before = control.glow_colour_select.value
        self.click(control.glow_colour_select.grid_cells["ocean"])
        self.assertEqual(control.glow_colour_select.value, before)
        self.click(control.glow_style_select.cells["glow"][0])
        self.assertTrue(control.glow_colour_select.enabled)
        self.assertIn("Colours the departure band", control.colour_role_note.text)
        self.assertFalse(hasattr(control, 'portal_peek_switch'))

    def test_one_two_and_five_computer_lists_fit_at_640(self):
        for count in (1, 2, 5):
            surface_start = design_policy.SURFACES.used
            control = offscreen_control_window(computers=count, cleanup=self.addCleanup)
            try:
                control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
                control._select_page("design")
                settle(control.window)
                control._refresh_design_targets()
                self.assertFalse(control.pages["design"].hasHorizontalScroller())
                self.assertFalse(control.window.isVisible())
                self.assertTrue(control.design_target_select.choices)
            finally:
                control.previews.stop()
                control.appearance_watch.stop()
                control.window.close()
                control.window.setContentView_(None)
                self.assertLessEqual(design_policy.SURFACES.used, surface_start)

    def test_inventory_hidden_controls_and_scope_radio_choice_by_click(self):
        control = self.control
        inventory = _controls(control.pages["design"].documentView())
        print("Design native control occurrences including hidden:", len(inventory))
        self.assertTrue(inventory)
        choice = control.design_target_select
        selected = choice.keys[-1]
        if choice.popup is not None and not choice.popup.isHidden():
            choice.popup.selectItemAtIndex_(choice.keys.index(selected))
            choice.popup.sendAction_to_(choice.popup.action(), choice.popup.target())
        else:
            self.click(choice.radio_cells[selected])
        self.assertEqual(choice.value, selected)
        self.wait(1)
        control._refresh_design_targets()
        self.assertEqual(choice.value, selected)
        self.assertTrue((choice.popup is not None and _shown(choice.popup))
                        or all(_shown(cell) for _key, cell, _words in choice.cells))

    def test_keyboard_walk_empty_favourites_and_voiceover_labels(self):
        from types import SimpleNamespace
        control = self.control
        self.assertEqual(control.colour_source_select.view.accessibilityLabel(), "Colour source")
        self.assertEqual(control.custom_colour_editor.mode.view.accessibilityLabel(), "Custom colour mode")
        for preview in control.glow_style_select.previews.values():
            self.assertFalse(preview.isAccessibilityElement())

        # Empty favourites filter must never raise on acceptsFirstResponder or arrow keys.
        library = control.glow_style_select
        library.favourites.clear()
        library.filter.value = "favourites"
        library.refresh()
        self.assertEqual(library.keys, [])
        sample_cell = next(iter(library.cells.values()))[0]
        self.assertFalse(sample_cell.acceptsFirstResponder())
        sample_cell.keyDown_(SimpleNamespace(keyCode=lambda: 124))

        # Arrow navigation turns on keyboard focus ring after a mouse click.
        library.filter.value = "all"
        library.refresh()
        self.window.keyboard_navigation = False
        library.radio_cells[library.value].keyDown_(SimpleNamespace(keyCode=lambda: 124))
        self.assertTrue(self.window.keyboard_navigation)

        self.window.keyboard_navigation = False
        swatch = control.glow_colour_select.grid_cells[control.glow_colour_select.focus_value()]
        swatch.keyDown_(SimpleNamespace(keyCode=lambda: 124))
        self.assertTrue(self.window.keyboard_navigation)

        self.window.keyboard_navigation = False
        control.length_select.slider.keyDown_(SimpleNamespace(keyCode=lambda: 124))
        self.assertTrue(self.window.keyboard_navigation)


if __name__ == "__main__":
    unittest.main()
