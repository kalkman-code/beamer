"""Native Design checks; offscreen, one module per process."""

import os
import unittest
from pathlib import Path

from core import design_browser, effect_gallery
from mac_app.tests.design_offscreen import AppKit, capture, offscreen_control_window, settle
from effect_library import EffectLibrary
import pages


class Beta5UITests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.control._select_page("design")
        settle(self.control.window)

    def test_styles_section_keeps_the_complete_family_sheet_open(self):
        picker = self.control.glow_style_select
        section = self.control.grouped_design_preview
        styles = self.control.grouped_design_anchors["styles"][1]
        self.assertTrue(styles.isDescendantOf_(section.content))
        self.assertTrue(picker.view.isDescendantOf_(styles))
        self.assertTrue(section.always_open)
        self.assertFalse(section.content.isHidden())
        section.collapse()
        settle(self.control.window)
        self.assertFalse(picker.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(picker.entries)
        self.assertEqual(picker.entries, [entry for _family, entries in picker.groups for entry in entries])
        self.assertEqual(set(picker.cells), {entries[0][0] for _family, entries in picker.groups})
        self.assertTrue(all(not cell.isHiddenOrHasHiddenAncestor() for cell, _words in picker.cells.values()))
        original = picker.value
        try:
            for family, entries in picker.groups:
                for index, (key, _name, _detail) in enumerate(entries):
                    with self.subTest(family=family, effect=key):
                        picker.value = key
                        cell = picker.cells[entries[0][0]][0]
                        self.assertIs(picker.radio_cells[key], cell)
                        self.assertEqual(cell.accessibilityValue(), 1)
                        adjustment = effect_gallery.adjustment(entries)
                        if adjustment == "slider":
                            self.assertFalse(picker.variant_slider.isHiddenOrHasHiddenAncestor())
                            self.assertEqual(picker.variant_slider.intValue(), index)
                        elif adjustment == "picker":
                            self.assertFalse(picker.variant_picker.view.isHiddenOrHasHiddenAncestor())
                            self.assertEqual(picker.variant_picker.choices, [(value, label) for value, label, _ in entries])
                            self.assertEqual(picker.variant_picker.value, key)
        finally:
            picker.value = original

    def test_featured_style_row_renders_in_light_and_dark(self):
        destination = os.environ.get("BEAMER_OFFSCREEN_CAPTURE")
        if not destination:
            return
        picker = self.control.glow_style_select
        path = Path(destination)
        for appearance in ("light", "dark"):
            self.control._apply_appearance(appearance)
            settle(self.control.window)
            target = path.with_name(f"{path.stem}-{appearance}{path.suffix}")
            target.write_bytes(capture(picker.view))

    def test_saved_catalogue_choices_and_empty_favourites_win_on_reopening(self):
        changes = []
        state = {"expanded": True, "category": "All", "favourites": []}
        picker = EffectLibrary(pages.style_groups(), browser_state=state, on_browser_change=changes.append)
        self.assertFalse(picker.content.isHidden())
        self.assertEqual(picker.favourites, set())
        picker.toggle_favourite("Selvedge")
        self.assertEqual(changes[-1]["favourites"], ["thread"])
        restored = EffectLibrary(pages.style_groups(), browser_state=changes[-1])
        self.assertEqual(restored.favourites, {"Selvedge"})
        self.assertEqual(restored._category, "All")

    def test_shuffle_switch_saves_while_the_styles_section_stays_open(self):
        section = self.control.grouped_design_preview
        shuffle = self.control.grouped_design_anchors["shuffle"][1]
        self.assertTrue(shuffle.isDescendantOf_(section.content))
        self.assertTrue(self.control.shuffle_styles_switch.view.isDescendantOf_(shuffle))
        section.collapse()
        settle(self.control.window)
        self.assertTrue(section.always_open)
        self.assertFalse(section.content.isHidden())
        self.assertFalse(self.control.glow_style_select.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(self.control.shuffle_styles_switch.view.isHiddenOrHasHiddenAncestor())
        del self.control._apply_settings
        self.control.shuffle_styles_switch.value = True
        self.control._shuffle_styles_changed()
        self.control._flush()
        saved = self.control.settings_store.save.call_args.args[0]["crossing"]
        self.assertTrue(saved["surprise_style"])
        self.assertTrue(saved["glow"])
        self.assertEqual(saved["surprise_style_pool"], "all")
        self.control._apply_settings()
        saved = self.control.settings_store.save.call_args.args[0]["crossing"]
        self.assertTrue(saved["surprise_style"])
        self.assertEqual(saved["surprise_style_pool"], "all")

    def test_empty_or_followed_favourites_cannot_start_shuffle(self):
        changes = []
        picker = EffectLibrary(pages.style_groups(), browser_state=design_browser.read({}, "crossing"),
                               on_shuffle=changes.append)
        picker.set_enabled(False)
        picker._choose_shuffle("favourites")
        picker.set_enabled(True)
        picker.favourites.clear()
        picker.refresh()
        picker._choose_shuffle("favourites")
        self.assertEqual(changes, [])
