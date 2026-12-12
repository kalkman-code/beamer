"""Design acceptance with synthetic native events; no window is ordered onscreen."""

import json
import os
from pathlib import Path
import unittest

from mac_app.tests.design_offscreen import AppKit, capture, settle
from mac_app.tests.test_window_geometry import offscreen_control_window
from mac_app.tests import test_row_interaction
from mac_app.tests.test_click_focus import key
from core import effects, settings_sync, effect_gallery


class DesignPageTests(unittest.TestCase):
    click = test_row_interaction.RowInteractionTests.click
    wait = test_row_interaction.RowInteractionTests.wait

    def setUp(self):
        self.control = offscreen_control_window(computers=5, cleanup=self.addCleanup)
        self.window = self.control.window
        self.window.setFrame_display_(((100000, 100000), (640, 980)), False)
        self.control._select_page("design")
        settle(self.window)

    def tearDown(self):
        self.control.previews.stop()
        self.control.appearance_watch.stop()
        self.window.close()
        self.window.setContentView_(None)

    def test_every_design_card_stays_open_after_navigation_and_refresh(self):
        control = self.control
        def assert_controls():
            for section in control.design_sections:
                self.assertTrue(section.always_open, section.key)
                if not section._owner_hidden():
                    view = section.inline_control if section.inline_control is not None else section.body
                    self.assertTrue(section.is_open or section.inline_control is not None, section.key)
                    self.assertFalse(view.isHiddenOrHasHiddenAncestor(), section.key)
                    self.assertGreater(view.bounds().size.width, 0, section.key)
                    self.assertGreater(view.bounds().size.height, 0, section.key)
                # The preview card is the one section that carries no scope.
                self.assertEqual(section.scope_chip.isHidden(), section.key == "preview", section.key)
                state_well = getattr(section.row, "state_well", None)
                self.assertTrue(state_well is None or state_well.isHidden(), section.key)
        assert_controls()
        self.click(control.sidebar.rows["app"][1])
        self.click(control.sidebar.rows["design"][1])
        self.wait(1)
        control._reflect()
        assert_controls()

    def test_scope_is_one_choice_per_crossing_and_survives_real_click(self):
        choice = self.control.design_target_select
        self.assertEqual(sum(title == "All crossings without a custom design" for _, title in choice.choices), 1)
        self.assertEqual(len(choice.cells), len(choice.choices))
        for width in (640, 1100):
            self.window.setFrame_display_(((100000, 100000), (width, 980)), False)
            settle(self.window)
            for value, cell, _ in choice.cells:
                if choice.popup.isHidden():
                    self.click(cell)
                else:
                    choice.popup.selectItemAtIndex_(choice.keys.index(value))
                    choice.popup.sendAction_to_(choice.popup.action(), choice.popup.target())
                self.assertEqual(choice.value, value)
                self.assertTrue(AppKit.NSContainsRect(choice.view.bounds(), cell.frame()))
        self.assertEqual(sum(cell.accessibilityValue() == 1 for _, cell, _ in choice.cells), 1)

    def test_fixed_pick_clears_shuffle_for_default_and_crossing_override(self):
        control = self.control
        for target in ("default", control.design_target_select.keys[-1]):
            choice = control.design_target_select
            if choice.popup.isHidden():
                self.click(choice.radio_cells[target])
            else:
                choice.popup.selectItemAtIndex_(choice.keys.index(target))
                choice.popup.sendAction_to_(choice.popup.action(), choice.popup.target())
            if target != "default":
                self.click(control.design_custom_switch.view)
            self.click(control.shuffle_styles_switch.view)
            self.assertTrue(control.shuffle_styles_switch.value)
            self.click(control.glow_style_select.cells["glow"][0])
            self.assertFalse(control.shuffle_styles_switch.value)
            self.wait(1)
            control._reflect()
            self.assertEqual(control.glow_style_select.value, "glow")
            self.assertFalse(control.shuffle_styles_switch.value)

    def test_favourite_filter_and_adjust_slider_take_native_events(self):
        library = self.control.glow_style_select
        family, entries = next((name, entries) for name, entries in library.groups
                               if effect_gallery.adjustment(entries) == "slider")
        first = entries[0][0]
        self.click(library.cells[first][0])
        self.click(library.favourite_cells[first])
        self.assertIn(first, library.favourites)
        self.click(library.filter.cells[1][1])
        self.assertIn(first, library.visible_keys)
        self.assertFalse(library.adjust_view.isHiddenOrHasHiddenAncestor())
        selected_index = next(index for index, entry in enumerate(entries) if entry[0] == library.value)
        library.variant_slider.keyDown_(key(self.window, "\uf703", 124))
        adjusted = entries[min(2, selected_index + 1)][0]
        self.assertEqual(library.value, adjusted, family)
        self.control._reflect()
        self.assertEqual(library.value, adjusted)

    def test_appearance_and_trackpad_read_at_minimum_and_wide_sizes(self):
        control = self.control
        records = []
        destination = os.environ.get("BEAMER_DESIGNP_RENDER")
        for appearance in ("light", "dark"):
            control._apply_appearance(appearance)
            for width in (640, 1100):
                self.window.setFrame_display_(((100000, 100000), (width, 980)), False)
                settle(self.window)
                self.click(control.design_appearance_link.view)
                self.assertEqual(control.page, 'app')
                selector = control.appearance_select
                for value, cell, words in selector.cells:
                    self.assertGreater(cell.bounds().size.width, 60)
                    self.assertGreater(words.view.bounds().size.width, 40)
                value, cell, _ = next(entry for entry in selector.cells if entry[0] == appearance)
                self.click(cell)
                self.assertEqual(control.appearance_select.value, value)
                self.click(control.sidebar.rows['design'][1])
                self.assertEqual(control.page, 'design')
                for section in control.design_sections:
                    self.assertGreater(section.view.bounds().size.width, 250, section.key)
                trackpad = next(section for section in control.design_sections if section.key == "trackpad")
                before = control.haptics_box.value
                self.assertTrue(control.haptics_box.view.isDescendantOf_(trackpad.view))
                self.click(control.haptics_box.view)
                self.assertEqual(control.haptics_box.value, not before)
                # The grouped Design page mounts the trackpad controls directly; the old module box
                # is never shown, and if it is, it must not draw a border of its own.
                module = control.trackpad_module.view
                if module.window() is not None:
                    self.assertEqual(module.layer().borderWidth(), 0)
                self.assertFalse(control.pages["design"].hasHorizontalScroller())
                self.assertFalse(self.window.isVisible())
                if destination:
                    root = Path(destination)
                    root.mkdir(parents=True, exist_ok=True)
                    for name, view in (("top", control.design_preview_details),
                                       ("gallery", control.design_library),
                                       ("colour", control.colour_module),
                                       ("window", selector.view)):
                        page = control.pages["design"]
                        origin = (0 if name == "top" else
                                  view.convertRect_toView_(view.bounds(), page.documentView()).origin.y)
                        maximum = max(0, page.documentView().bounds().size.height - page.contentView().bounds().size.height)
                        page.contentView().scrollToPoint_((0, min(maximum, max(0, origin))))
                        page.reflectScrolledClipView_(page.contentView())
                        settle(self.window)
                        (root / f"{width}-{appearance}-{name}.png").write_bytes(capture(self.window.contentView()))
                    records.append(dict(width=width, appearance=appearance,
                                        appearance_cells=[cell.bounds().size.width for _, cell, _ in selector.cells],
                                        card_width=trackpad.view.bounds().size.width))
        if destination:
            (Path(destination) / "geometry.json").write_text(json.dumps(records, indent=2) + "\n")

    def test_pace_summary_and_shared_values_keep_precision_separate(self):
        control = self.control
        control.length_select.set_numeric(1.7861673810840708)
        playback = next(section for section in control.design_sections if section.key == "playback")
        playback.refresh()
        self.assertEqual(effects.format_pace(control.length_select.numeric_value()), "1.79")
        from settings_store import config_to_raw
        raw = config_to_raw(control.controller.cfg)
        raw["crossing"]["effect_pace"] = 1.7861673810840708
        raw["crossing"]["effect_length"] = effects.length_preset(raw["crossing"]["effect_pace"])
        values = settings_sync.mac_values(raw)
        self.assertEqual(values["effect_pace"], 1.7861673810840708)
        self.assertEqual(effects.format_pace(values["effect_pace"]), "1.79")

    def test_obsolete_percentage_strip_is_absent_from_the_native_design_page(self):
        def labels(view):
            if isinstance(view, AppKit.NSTextField):
                yield str(view.stringValue())
            for child in view.subviews():
                yield from labels(child)

        for width in (640, 1100):
            self.window.setFrame_display_(((100000, 100000), (width, 980)), False)
            self.click(self.control.sidebar.rows["design"][1])
            settle(self.window)
            words = "\n".join(labels(self.control.pages["design"].documentView()))
            self.assertIn("Animation depth", words)
            self.assertNotIn("of the shorter edge", words)
            self.assertNotIn("in this preview", words)


if __name__ == "__main__":
    unittest.main()
