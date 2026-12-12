"""Synthetic offscreen acceptance for visible effect types and preview targeting."""

import os
import unittest
from pathlib import Path
from types import SimpleNamespace

from mac_app.tests.design_offscreen import AppKit, capture, settle
from mac_app.tests import test_design_studio_interaction
from mac_app.tests.test_window_geometry import offscreen_control_window
from core import effect_gallery
from grouped_design_pages import EDITOR_VIEWPORT_MIN


class DesignGroupingTests(unittest.TestCase):
    click = test_design_studio_interaction.DesignStudioInteractionTests.click
    wait = test_design_studio_interaction.DesignStudioInteractionTests.wait

    def setUp(self):
        self.control = offscreen_control_window(computers=5, cleanup=self.addCleanup)
        self.window = self.control.window
        self.control._select_page("design")

    def tearDown(self):
        self.control.previews.stop()
        self.control.appearance_watch.stop()
        self.window.close()

    def test_selected_animation_stays_in_the_scrolling_document(self):
        control = self.control
        for width, height in ((1227, 1333), (640, 540)):
            self.window.setFrame_display_(((100000, 100000), (width, height)), False)
            settle(self.window)
            preview = control.grouped_design_preview.view
            # Since b03212a64 the preview pins above the scroll view when the editors keep
            # EDITOR_VIEWPORT_MIN; otherwise it belongs to the scrolling document.
            if preview.superview() == control.design_stage_host:
                self.assertIs(control.design_stage_host.superview(), control.page_host)
                clip = control.pages['design'].contentView()
                self.assertGreaterEqual(clip.bounds().size.height, EDITOR_VIEWPORT_MIN - 1, width)
            else:
                self.assertIs(preview.superview(), control.page_bodies['design'], width)
            if height <= 540:
                self.assertIs(preview.superview(), control.page_bodies['design'], width)

    def test_type_headings_order_families_and_tiles_remain_keyboard_accessible(self):
        control = self.control
        for section in control.design_sections:
            self.assertTrue(section.always_open, section.key)
            if not section._owner_hidden():
                view = section.inline_control if section.inline_control is not None else section.body
                self.assertFalse(view.isHiddenOrHasHiddenAncestor(), section.key)
                self.assertTrue(section.is_open or section.inline_control is not None, section.key)
        for width in (640, 1100, 1227):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(self.window)
            for moment, library in (("crossing", control.glow_style_select),
                                    ("switch", control.switch_style_select)):
                self.click(control.style_for_select.radio_cells[moment])
                settle(self.window)
                library.arrange(library.grid.bounds().size.width)
                expected_titles = list(effect_gallery.TYPE_TITLES)
                self.assertEqual([title for title, _families in library.sections], expected_titles)
                self.assertEqual(len(library.group_headings), len(expected_titles))
                prior_bottom = None
                for section_title, families in library.sections:
                    heading = library.section_headings[section_title]
                    self.assertEqual(heading.accessibilityRole(), AppKit.NSAccessibilityStaticTextRole)
                    self.assertEqual(heading.accessibilityLabel(), section_title)
                    keys = [entries[0][0] for _family, entries in families]
                    row_counts = {}
                    for key in keys:
                        y = library.cells[key][0].frame().origin.y
                        row_counts[y] = row_counts.get(y, 0) + 1
                    row_sizes = list(row_counts.values())
                    self.assertLessEqual(max(row_sizes) - min(row_sizes), 1)
                    if prior_bottom is not None:
                        self.assertGreaterEqual(heading.frame().origin.y - prior_bottom, 12)
                    prior_bottom = max(
                        library.cells[entries[0][0]][0].frame().origin.y
                        + library.cells[entries[0][0]][0].frame().size.height
                        for _family, entries in families)
                    for family, entries in families:
                        frame = heading.frame()
                        tile = library.cells[entries[0][0]][0].frame()
                        self.assertLessEqual(frame.origin.y + frame.size.height, tile.origin.y)
                for family, entries in library.groups:
                    with self.subTest(width=width, moment=moment, family=family):
                        first = library.cells[entries[0][0]][0]
                        expected = effect_gallery.representative(entries, library.value)
                        self.click(first)
                        self.assertEqual(library.value, expected)
                        self.assertEqual(first.accessibilityValue(), 1)
                        self.assertTrue(AppKit.NSContainsRect(library.grid.bounds(), first.frame()))
                library.filter.value = "all"
                library.refresh()
                pending = [library.keys[0]]
                visited_styles = set()
                visited_families = set()
                while pending:
                    key = pending.pop()
                    if key in visited_styles:
                        continue
                    visited_styles.add(key)
                    visited_families.add(library._family_for(key))
                    for code in (123, 124, 125, 126):
                        library.value = key
                        cell = library.radio_cells[key]
                        cell.keyDown_(SimpleNamespace(keyCode=lambda code=code: code))
                        if library.value not in visited_styles:
                            pending.append(library.value)
                self.assertEqual(visited_families, set(library.visible_keys))
        destination = os.environ.get("BEAMER_DESIGN_RENDER")
        if destination:
            self.click(control.style_for_select.radio_cells["crossing"])
            control.glow_style_select.view.scrollRectToVisible_(control.glow_style_select.view.bounds())
            settle(self.window)
            Path(destination.replace(".png", "-effects.png")).write_bytes(capture(self.window.contentView()))

    def test_style_headings_keep_sixteen_point_insets_at_640_and_900(self):
        styles = next(section for section in self.control.design_sections if section.key == "styles")
        for width in (640, 900):
            with self.subTest(width=width):
                self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(self.window)
                for moment, library in (("crossing", self.control.glow_style_select),
                                        ("switch", self.control.switch_style_select)):
                    self.click(self.control.style_for_select.radio_cells[moment])
                    settle(self.window)
                    self.assertFalse(library.view.isHiddenOrHasHiddenAncestor())
                    library.arrange(library.grid.bounds().size.width)
                    for heading in library.section_headings.values():
                        content_rect = heading.superview().convertRect_toView_(
                            heading.alignmentRectForFrame_(heading.frame()), styles.view)
                        section_width = styles.view.bounds().size.width
                        self.assertGreaterEqual(content_rect.origin.x, 16)
                        self.assertGreaterEqual(
                            section_width - content_rect.origin.x - content_rect.size.width, 16)

    def test_target_wraps_above_preview_and_choice_survives_refresh(self):
        control = self.control
        for width in (640, 1100, 1227):
            height = 1333 if width == 1227 else 900
            self.window.setFrame_display_(((100000, 100000), (width, height)), False)
            settle(self.window)
            header = control.design_target_header
            preview = control.design_preview
            self.assertIs(header.superview(), control.design_preview_details)
            frame = header.frame()
            if control.design_preview_details.isFlipped():
                self.assertLessEqual(frame.origin.y + frame.size.height, preview.frame().origin.y)
            else:
                self.assertGreaterEqual(frame.origin.y, preview.frame().origin.y + preview.frame().size.height)
            choice = control.design_target_select
            self.assertAlmostEqual(frame.size.height,
                                   max(choice.view.frame().size.height,
                                       control.design_reset_button.view.frame().size.height), delta=1)
            for _key, cell, _words in choice.cells:
                self.assertTrue(AppKit.NSContainsRect(choice.view.bounds(), cell.frame()))
            self.assertGreater(control.design_target_select.view.frame().size.width, 80)
            styles = control.grouped_design_panels["styles"].view
            self.assertAlmostEqual(styles.frame().size.width, styles.superview().bounds().size.width, delta=1)
            self.assertGreaterEqual(control.design_preview.frame().size.width,
                                    control.design_preview_details.frame().size.width - 1)
            self.assertAlmostEqual(control.design_preview.frame().size.height,
                                   control.design_preview.frame().size.width / 2, delta=1)
            self.assertGreater(len(choice.keys), 1)
            if choice.popup.isHidden():
                self.click(choice.radio_cells[choice.keys[1]])
            else:
                choice.popup.selectItemAtIndex_(1)
                choice.popup.sendAction_to_(choice.popup.action(), choice.popup.target())
            selected = control.design_target_select.value
            self.assertNotEqual(selected, "default")
            control._refresh_design_targets()
            self.assertEqual(control.design_target_select.value, selected)
            self.click(control.style_for_select.radio_cells["switch"])
            self.assertTrue(header.isHidden())
            self.click(control.style_for_select.radio_cells["crossing"])
            self.assertFalse(header.isHidden())
            print("TARGET", width, frame.size.width, frame.size.height, selected)
        self.click(control.design_sections[0].row.view)
        destination = os.environ.get("BEAMER_DESIGN_RENDER")
        if destination:
            control.design_target_header.scrollRectToVisible_(control.design_target_header.bounds())
            settle(self.window)
            Path(destination).write_bytes(capture(self.window.contentView()))

    def test_sidebar_footer_and_frame_rate_stay_single_line_at_minimum(self):
        self.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        settle(self.window)
        _name, row, *_rest = self.control.sidebar.rows["features"]
        self.assertLessEqual(row.frame().size.height, 33)
        self.assertLessEqual(self.control.message_label.view.frame().size.height, 24)
        self.assertEqual(self.control.frame_rate_row.list_row_owner.title.weight, 400)


if __name__ == "__main__":
    unittest.main()
