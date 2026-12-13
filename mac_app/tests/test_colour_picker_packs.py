"""Native events for COLOURS; synthetic settings, no ordered windows."""

import json
import os
from pathlib import Path
import unittest

from mac_app.tests.design_offscreen import AppKit, capture, settle
from mac_app.tests.test_window_geometry import offscreen_control_window
from mac_app.tests import test_row_interaction
from mac_app.tests.test_click_focus import key
from core import colour_catalogue, custom_colours, settings_sync
import config


class ColourPacksTests(unittest.TestCase):
    wait = test_row_interaction.RowInteractionTests.wait

    def click(self, view):
        # A lock or mode change alters the scroll document height before it can reveal a control.
        settle(self.window)
        return test_row_interaction.RowInteractionTests.click(self, view)

    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.window = self.control.window
        self.window.setFrame_display_(((100000, 100000), (1100, 980)), False)
        self.control._select_page("design")
        for section in self.control.design_sections:
            if str(section.row.view.identifier()) == "design-capability-colours":
                self.click(section.row.view)
        self.control.glow_style_select.value = "glow"
        self.control._reflect()
        settle(self.window)

    def tearDown(self):
        self.control.previews.stop()
        self.control.appearance_watch.stop()
        self.window.close()

    def type_text(self, field, text):
        field.scrollRectToVisible_(field.bounds())
        settle(self.window)
        self.assertTrue(self.window.makeFirstResponder_(field))
        editor = self.window.fieldEditor_forObject_(True, field)
        editor.selectAll_(None)
        editor.insertText_replacementRange_(text, editor.selectedRange())
        settle(self.window)

    def test_packs_click_all_hundred_choices_without_writing_on_browse(self):
        picker = self.control.glow_colour_select
        self.assertEqual(len(picker.packs), 10)
        for pack_key, _title, entries in picker.packs:
            before = picker.value
            self.click(picker.pack.radio_cells[pack_key])
            settle(self.window)
            self.assertEqual(picker.value, before)
            self.assertEqual(len(picker.visible_values()), 10)
            for value, _name in entries:
                cell = picker.grid_cells[value]
                self.click(cell)
                self.assertEqual(picker.value, value)
                self.assertEqual(cell.accessibilityValue(), 1)
                self.assertFalse(cell.isHiddenOrHasHiddenAncestor())
                self.assertTrue(AppKit.NSContainsRect(picker.grid.bounds(), cell.frame()))
        self.wait(1)
        self.control._reflect()
        self.assertEqual(picker.value, entries[-1][0])

    def test_colour_pack_choices_balance_their_last_row(self):
        picker = self.control.glow_colour_select.pack
        picker.arrange(607)
        row_sizes = [len(row) for row in picker.rows]
        self.assertGreater(len(row_sizes), 1)
        self.assertLessEqual(max(row_sizes) - min(row_sizes), 1)
        for row in picker.rows:
            for key in row:
                self.assertLessEqual(AppKit.NSMaxX(picker.radio_cells[key].frame()), 607)

    def test_custom_rgb_gradient_live_draft_then_save_share_and_reload(self):
        control = self.control
        original = control.glow_colour_select.value
        self.click(control.colour_source_select.cells[1][1])
        editor = control.custom_colour_editor
        self.assertFalse(editor.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(editor.fields[0].isEnabled())
        self.click(editor.mode.cells[0][1])
        self.type_text(editor.fields[0], "12, 34, 255")
        self.assertEqual(editor.sample.value, "custom:0:#0c22ff")
        self.assertEqual(control._preview_colour(), editor.sample.value)
        self.assertEqual(control.glow_colour_select.value, original)
        self.click(editor.mode.cells[1][1])
        while int(editor.count.value) > 2:
            self.click(editor.count.remove.view)
        self.type_text(editor.fields[1], "#ff2200")
        self.type_text(editor.angle, "135")
        gradient = "custom:135:#0c22ff,#ff2200"
        self.assertEqual(editor.sample.value, gradient)
        self.assertEqual(control._preview_colour(), gradient)
        # Nothing saves while typing; the pause after it (or Return) applies the colour.
        self.assertTrue(editor.pending)
        self.assertEqual(control.glow_colour_select.value, original)
        editor.delegate.commit_(None)
        self.assertEqual(control.glow_colour_select.value, gradient)
        self.click(control.sidebar.rows["app"][1])
        self.click(control.sidebar.rows["design"][1])
        control.settings_store.save.side_effect = lambda raw: config.parse_config(raw)
        del control._apply_settings
        try:
            control._flush()
            raw = control.settings_store.save.call_args[0][0]
            self.assertEqual(raw["crossing"]["glow_colour"], gradient)
            values = settings_sync.mac_values(raw)
            message = settings_sync.message_data(True, 100, values, groups=("design",))
            accepted = settings_sync.read(json.loads(json.dumps(message)), {"alt_r"}, now=100,
                                          current_groups=("design",))
            self.assertIsNotNone(accepted)
            self.assertEqual(accepted[2]["glow_colour"], gradient)
            control._load_shared(raw)
            self.assertEqual(control.glow_colour_select.value, gradient)
            self.assertEqual(editor.sample.value, gradient)
        finally:
            control._apply_settings = lambda: None

    def test_lock_explains_artwork_and_action_recovers(self):
        control = self.control
        control.glow_style_select.value = "two_portals"
        control._reflect()
        self.assertEqual(control.colour_title.text, "Colour locked")
        self.assertIn("blue departure and orange arrival", control.colour_role_note.text)
        self.assertFalse(control.colour_unlock_button.view.isHiddenOrHasHiddenAncestor())
        hit = self.click(control.colour_unlock_button.view)
        self.assertEqual(control.glow_style_select.value, "glow",
                         (str(type(hit)), control.style_for_select.value, control._design_target,
                          control.colour_unlock_button.enabled, control.colour_unlock_button.view.frame()))
        self.assertTrue(control.glow_colour_select.enabled)
        self.assertFalse(control.shuffle_styles_switch.value)
        self.click(control.colour_source_select.cells[1][1])
        self.assertTrue(control.custom_colour_editor.enabled)
        held_style = control.glow_style_select.value
        self.click(control.style_for_select.radio_cells["shake"])
        # Shake has its own animation selector. Colour editing returns with Crossing.
        self.assertTrue(control.colour_module.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.shake_animation.view.isHiddenOrHasHiddenAncestor())
        self.click(control.style_for_select.radio_cells["crossing"])
        self.assertFalse(control.colour_module.isHiddenOrHasHiddenAncestor())
        self.assertEqual(control.style_for_select.value, "crossing")
        self.assertEqual(control.glow_style_select.value, held_style)

    def test_shortcut_inheritance_recovers_without_changing_animation(self):
        control = self.control
        self.click(control.style_for_select.radio_cells["switch"])
        control.switch_style_select.value = "locator"
        control.shortcut_colour_match.value = True
        control._reflect()
        self.assertIn("Turn off Use Crossing colour", control.colour_role_note.text)
        self.click(control.colour_unlock_button.view)
        self.assertFalse(control.shortcut_colour_match.value)
        self.assertEqual(control.switch_style_select.value, "locator")
        self.click(control.colour_source_select.cells[1][1])
        editor = control.shortcut_custom_colour_editor
        self.click(editor.mode.cells[0][1])
        self.type_text(editor.fields[0], "233, 44, 55")
        editor.apply()
        self.assertEqual(control.shortcut_colour_select.value, "custom:0:#e92c37")
        self.assertNotEqual(control.glow_colour_select.value, "custom:0:#e92c37")

    def test_new_pack_colour_remains_in_pack_mode_on_shortcut_and_reload(self):
        control = self.control
        self.click(control.style_for_select.radio_cells["switch"])
        self.click(control.colour_unlock_button.view)
        picker = control.shortcut_colour_select
        value = next(value for value in picker.visible_values() if custom_colours.valid(value))
        self.click(picker.grid_cells[value])
        self.assertEqual(picker.value, value)
        self.assertEqual(control.colour_source_select.value, "named")
        self.assertFalse(picker.view.isHiddenOrHasHiddenAncestor())
        self.click(control.sidebar.rows["app"][1])
        self.click(control.sidebar.rows["design"][1])
        self.assertEqual(picker.value, value)
        self.assertEqual(control.colour_source_select.value, "named")

    def test_two_hundred_mode_changes_preserve_saved_choice_and_editability(self):
        control = self.control
        held = control.glow_colour_select.value
        for index in range(200):
            self.click(control.colour_source_select.cells[index % 2][1])
        self.assertEqual(control.glow_colour_select.value, held)
        self.assertFalse(control.custom_colour_editor.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(control.custom_colour_editor.enabled)
        self.wait(1)
        control._reflect()
        self.assertTrue(control.custom_colour_editor.fields[0].isEnabled())

    def test_colour_source_stays_one_row_as_the_inspector_changes_width(self):
        choice = self.control.colour_source_select
        for width in (960, 840, 760, 640, 840, 1100):
            self.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            self.control.windowDidResize_(None)
            for value in ("named", "custom", "named"):
                choice._choose(value)
                settle(self.window)
                with self.subTest(width=width, source=value):
                    self.assertFalse(choice.view.isHiddenOrHasHiddenAncestor())
                    self.assertEqual(choice.value, value)
                    self.assertAlmostEqual(choice.view.bounds().size.height, 32, delta=1)
                    for _, cell, words in choice.cells:
                        self.assertGreaterEqual(cell.bounds().size.height, words.view.intrinsicContentSize().height)
                    self.assertFalse(self.window.isVisible())

    def test_instrument_and_colour_choices_keep_their_height_in_a_tall_window(self):
        library = self.control.glow_style_select
        library.value = "gauge"
        self.control._reflect()
        colour = self.control.colour_source_select
        for width in (1440, 640, 1440):
            self.window.setFrame_display_(((100000, 100000), (width, 1800)), False)
            self.control.windowDidResize_(None)
            for source in ("named", "custom"):
                colour._choose(source)
                settle(self.window)
                with self.subTest(width=width, source=source):
                    self.assertEqual(library.value, "gauge")
                    self.assertEqual(colour.value, source)
                    for choice in (library.variant_picker, colour):
                        self.assertFalse(choice.view.isHiddenOrHasHiddenAncestor())
                        self.assertAlmostEqual(choice.view.bounds().size.height, 32, delta=1)
                        for _, cell, _ in choice.cells:
                            self.assertEqual(cell.accessibilityRole(), AppKit.NSAccessibilityRadioButtonRole)
                    self.assertEqual(colour.cells[0][1].accessibilityLabel(), "Colour packs")
                    self.assertFalse(self.window.isVisible())

    def test_gradient_controls_fit_beside_the_preview(self):
        control = self.control
        page = control.pages["design"]
        editor = control.custom_colour_editor
        control.colour_source_select._choose("custom")
        editor.load(custom_colours.make(["#224466", "#886644"], 135))
        for width in (1100, 840, 760, 640, 840):
            self.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            control.windowDidResize_(None)
            settle(self.window)
            with self.subTest(width=width):
                self.assertLessEqual(page.documentView().bounds().size.width,
                                     page.contentView().bounds().size.width + 1)
                self.assertAlmostEqual(editor.mode.view.bounds().size.height, 32, delta=1)
                for view in (editor.count.remove.view, editor.count.label.view, editor.count.add.view,
                             editor.dial, editor.angle, editor.fields[0]):
                    self.assertFalse(view.isHiddenOrHasHiddenAncestor())
                    frame = view.convertRect_toView_(view.bounds(), editor.view)
                    self.assertTrue(AppKit.NSContainsRect(editor.view.bounds(), frame))
                self.assertEqual(editor.count.label.view.accessibilityValue(), "2 stops")
                for label in (editor.count.label.view, editor.angle_row.arrangedSubviews()[0]):
                    self.assertGreaterEqual(label.bounds().size.width + 1, label.intrinsicContentSize().width)
                self.assertFalse(self.window.isVisible())

    def test_minimum_wide_light_dark_geometry_and_renders(self):
        destination = os.environ.get("BEAMER_COLOURS_RENDER")
        measurements = []
        for dark in (False, True):
            self.control._apply_appearance("dark" if dark else "light")
            for width in (640, 1100):
                self.window.setFrame_display_(((100000, 100000), (width, 980)), False)
                for custom in (False, True):
                    self.click(self.control.colour_source_select.cells[int(custom)][1])
                    settle(self.window)
                    picker = self.control.glow_colour_select
                    if not custom:
                        picker.arrange(picker.grid.bounds().size.width)
                        self.assertEqual(sum(not cell.isHidden() for cell in picker.grid_cells.values()), 10)
                        for value in picker.visible_values():
                            self.assertTrue(AppKit.NSContainsRect(picker.grid.bounds(), picker.grid_cells[value].frame()))
                    else:
                        editor = self.control.custom_colour_editor
                        self.click(editor.mode.cells[0][1])
                        self.assertFalse(editor.fields[0].isHiddenOrHasHiddenAncestor())
                        frame = editor.fields[0].convertRect_toView_(editor.fields[0].bounds(), editor.view)
                        self.assertTrue(AppKit.NSContainsRect(editor.view.bounds(), frame))
                    self.assertFalse(self.control.pages["design"].hasHorizontalScroller())
                    self.assertFalse(self.window.isVisible())
                    if destination:
                        root = Path(destination)
                        root.mkdir(parents=True, exist_ok=True)
                        name = f"mac-{width}-{'dark' if dark else 'light'}-{'custom' if custom else 'packs'}"
                        page = self.control.pages["design"]
                        module = self.control.colour_module
                        origin = module.convertRect_toView_(module.bounds(), page.documentView()).origin.y
                        page.contentView().scrollToPoint_((0, origin))
                        page.reflectScrolledClipView_(page.contentView())
                        settle(self.window)
                        (root / f"{name}.png").write_bytes(capture(self.window.contentView()))
                        measurements.append(dict(name=name, width=picker.grid.bounds().size.width,
                                                 grid_height=picker.height.constant(), columns=picker.columns,
                                                 visible_values=list(picker.visible_values())))
                        if custom:
                            self.click(editor.mode.cells[1][1])
                            while int(editor.count.value) > 2:
                                self.click(editor.count.remove.view)
                            self.type_text(editor.fields[0], "18, 52, 86")
                            self.type_text(editor.fields[1], "#eacb79")
                            self.type_text(editor.angle, "60")
                            origin = module.convertRect_toView_(module.bounds(), page.documentView()).origin.y
                            page.contentView().scrollToPoint_((0, origin))
                            page.reflectScrolledClipView_(page.contentView())
                            settle(self.window)
                            (root / f"{name}-gradient.png").write_bytes(capture(self.window.contentView()))
        if destination:
            (Path(destination) / "measurements.json").write_text(json.dumps(measurements, indent=2) + "\n")


if __name__ == "__main__":
    unittest.main()
