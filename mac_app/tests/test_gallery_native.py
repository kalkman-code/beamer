"""V5 through native clicks, tracking and keyboard events, without ordering a window."""

import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, settle
from mac_app.tests.test_window_geometry import offscreen_control_window
from mac_app.tests import test_row_interaction as row_interaction
from mac_app.tests.test_click_focus import key


class GalleryInteractionTests(unittest.TestCase):
    click = row_interaction.RowInteractionTests.click

    def setUp(self):
        kvm_bridge_app.theme.init_fonts()
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.window = self.control.window
        self.window.setFrame_display_(((100000, 100000), (1100, 900)), False)
        self.control._select_page("design")
        settle(self.window)
        # The gallery now lives inside the selected animation card.
        styles = self.control.grouped_design_anchors["styles"][1]
        self.library = self.control.glow_style_select
        self.assertTrue(styles.isDescendantOf_(self.control.grouped_design_preview.panel))
        self.assertTrue(self.library.view.isDescendantOf_(styles))
        self.assertFalse(self.library.view.isHiddenOrHasHiddenAncestor())

    def tearDown(self):
        self.control.tile_hover.stop()
        self.control.previews.stop()
        self.control.appearance_watch.stop()
        self.window.close()

    def test_middle_tile_click_and_slider_keep_the_exact_variant_after_refresh_and_save(self):
        library = self.library
        self.control.shuffle_styles_switch.value = True
        self.click(library.cells["skin"][0])
        self.assertEqual(library.value, "film")
        self.assertFalse(self.control.shuffle_styles_switch.value)
        self.assertFalse(library.adjust_view.isHiddenOrHasHiddenAncestor())
        slider = library.variant_slider
        slider.keyDown_(key(self.window, AppKit.NSRightArrowFunctionKey, 124))
        self.assertEqual(library.value, "rupture")
        self.control._reflect()
        self.assertEqual(library.value, "rupture")
        self.control.settings_store.save.side_effect = kvm_bridge_app.config_module.parse_config
        del self.control._apply_settings
        self.control._flush()
        raw = self.control.settings_store.save.call_args.args[0]
        self.assertEqual(raw["crossing"]["glow_style"], "rupture")
        self.control._load_shared(raw)
        self.assertEqual(library.value, "rupture")
        self.assertEqual(slider.intValue(), 2)
        self.assertFalse(self.control.shuffle_styles_switch.value)

    def test_favourite_click_is_independent_and_filter_empty_state_is_recoverable(self):
        library = self.library
        before = library.value
        self.click(library.favourite_cells["skin"])
        self.assertEqual(library.value, before)
        self.assertEqual(library.favourites, {"skin"})
        self.click(library.filter.cells[1][1])
        self.assertEqual(library.visible_keys, ["skin"])
        self.click(library.favourite_cells["skin"])
        self.assertEqual(library.visible_keys, [])
        self.assertFalse(library.empty.view.isHiddenOrHasHiddenAncestor())
        self.click(library.filter.cells[0][1])
        self.assertGreater(len(library.visible_keys), 10)

    def test_categorical_picker_and_shared_favourites_survive_leaving_and_reloading(self):
        library = self.library
        self.click(library.cells["rule"][0])
        self.assertEqual(library.value, "gauge")
        self.assertTrue(library.variant_slider.isHidden())
        self.click(library.variant_picker.cells[2][1])
        self.assertEqual(library.value, "rangefinder")
        self.control.controller.cfg.same_on_both = True
        self.control.controller.cfg.same_groups = ["design"]
        self.click(library.favourite_cells["rule"])
        self.control.settings_store.save.side_effect = kvm_bridge_app.config_module.parse_config
        del self.control._apply_settings
        self.control._flush()
        raw = self.control.settings_store.save.call_args.args[0]
        self.assertEqual(raw["crossing"]["style_favourites"]["crossing"], ["rule"])
        outgoing = self.control.same_state()
        self.assertEqual(outgoing["design"]["style_favourites"]["crossing"], ["rule"])
        self.assertGreater(outgoing["stamps"]["style_favourites"][0], 0)
        self.control._select_page("app")
        self.control._select_page("design")
        self.control._load_shared(raw)
        self.assertEqual(library.favourites, {"rule"})
        incoming = dict(raw, crossing=dict(raw["crossing"], style_favourites={"crossing": ["skin"], "switch": []}))
        self.control._load_shared(incoming)
        self.assertEqual(library.favourites, {"skin"})

    def test_flat_grid_and_inline_adjustment_fit_both_appearances_and_widths(self):
        library = self.library
        for appearance in ("light", "dark"):
            self.control._apply_appearance(appearance)
            for width in (640, 900, 1440):
                self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(self.window)
                self.click(library.cells["skin"][0])
                settle(self.window)
                grid_width = library.grid.bounds().size.width
                boxes = [library.cells[key][0].frame() for key in library.visible_keys]
                self.assertGreater(len({box.origin.x for box in boxes}), 1)
                for index, box in enumerate(boxes):
                    self.assertLessEqual(AppKit.NSMaxX(box), grid_width + .5)
                    for other in boxes[:index]:
                        self.assertFalse(AppKit.NSIntersectsRect(box, other))
                    self.assertFalse(AppKit.NSIntersectsRect(box, library.adjust_view.frame()))
                # Ask 64: one type heading per section, above its tiles and clear of them.
                self.assertEqual(len(library.group_headings), len(library.sections))
                for heading in library.group_headings:
                    if heading.isHidden():
                        continue
                    self.assertLessEqual(AppKit.NSMaxX(heading.frame()), grid_width + .5)
                    for box in boxes:
                        self.assertFalse(AppKit.NSIntersectsRect(heading.frame(), box))
                pitch = (grid_width + 8) / library.columns
                for section, families in library.sections:
                    heading = library.section_headings[section]
                    for index, (_family, entries) in enumerate(families):
                        box = library.cells[entries[0][0]][0].frame()
                        self.assertAlmostEqual(box.origin.x,
                                               heading.frame().origin.x + index % library.columns * pitch)
                        self.assertAlmostEqual(box.size.width, pitch - 8)
                self.assertFalse(self.window.isVisible())

    def test_selected_caption_star_and_intensity_at_normal_and_large_text(self):
        library = self.library
        cell, caption = library.cells["skin"]
        star = library.favourite_cells["skin"]
        value = library.adjust_title
        caption_size, value_size = caption.size, value.size
        for appearance in ("light", "dark"):
            self.control._apply_appearance(appearance)
            for scale in (1, 2):
                caption.set(size=scale * caption_size)
                value.set(size=scale * value_size)
                for width in (640, 1440):
                    with self.subTest(appearance=appearance, scale=scale, width=width):
                        self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                        library.value = "film"
                        settle(self.window)
                        caption_frame = caption.view.frame()
                        interior = AppKit.NSInsetRect(cell.bounds(), 2, 2)
                        self.assertTrue(AppKit.NSContainsRect(interior, caption_frame))
                        self.assertTrue(AppKit.NSContainsRect(interior, star.frame()))
                        self.assertFalse(AppKit.NSIntersectsRect(caption_frame, star.frame()))
                        self.assertEqual(star.toolTip(), star.accessibilityLabel())
                        self.assertFalse(value.view.isHiddenOrHasHiddenAncestor())
                        self.assertIn("Membrane", value.text)
                        self.assertIn("Film", value.text)
                        slider = library.variant_slider
                        self.assertFalse(slider.isHiddenOrHasHiddenAncestor())
                        self.assertEqual(slider.accessibilityLabel(), "Membrane intensity")
                        for view in (slider, value.view):
                            # Labels and sliders draw 2px outside their alignment rect.
                            self.assertTrue(AppKit.NSContainsRect(library.adjust_view.bounds(),
                                                                  view.alignmentRectForFrame_(view.frame())))

    def test_rapid_native_adjustments_keep_controls_mounted_and_filter_keyboard_focus_usable(self):
        library = self.library
        self.click(library.cells["skin"][0])
        slider = library.variant_slider
        for index in range(200):
            code = 124 if index % 2 == 0 else 123
            slider.keyDown_(key(self.window, AppKit.NSRightArrowFunctionKey if code == 124 else
                                AppKit.NSLeftArrowFunctionKey, code))
        settle(self.window)
        self.assertEqual(library.value, "film")
        self.assertIs(library.variant_slider, slider)
        self.assertTrue(slider.isEnabled())
        self.assertFalse(slider.isHiddenOrHasHiddenAncestor())
        self.click(library.favourite_cells["rule"])
        self.click(library.filter.cells[1][1])
        self.assertEqual(library.visible_keys, ["rule"])
        self.assertTrue(library.cells["rule"][0].acceptsFirstResponder())

    def test_hover_event_plays_one_tile_and_leaving_the_page_stops_the_clock(self):
        library = self.library
        cell = library.cells["skin"][0]
        point = cell.convertPoint_toView_((10, 10), None)
        event = AppKit.NSEvent.enterExitEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_trackingNumber_userData_(
            AppKit.NSEventTypeMouseEntered, point, 0, 0, self.window.windowNumber(), None, 0, 0, None)
        cell._tile_hover_owner.mouseEntered_(event)
        self.assertIs(self.control.tile_hover.target, library.previews["skin"])
        self.assertIsNotNone(library.previews["skin"].playing_since)
        self.assertTrue(all(preview.playing_since is None for key, preview in library.previews.items()
                            if key != "skin"))
        self.control._select_page("app")
        self.assertIsNone(self.control.tile_hover.clock)
        self.assertIsNone(library.previews["skin"].playing_since)


if __name__ == "__main__":
    unittest.main()
