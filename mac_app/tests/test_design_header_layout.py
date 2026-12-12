"""Native geometry checks for the continuous Design studio."""

import math
import unittest
from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle, theme
import tokens


class DesignHeaderLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kvm_bridge_app.theme.init_fonts()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)

    @classmethod
    def tearDownClass(cls):
        cls.control.previews.stop()
        cls.control.appearance_watch.stop()
        cls.control.window.close()

    def test_trigger_bar_and_studio_survive_narrow_and_wide_in_both_themes(self):
        control = self.control
        for dark in (True, False):
            control._apply_appearance("dark" if dark else "light")
            for width in (640, 900, 1300, 640):
                with self.subTest(dark=dark, width=width):
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    control._select_page("design")
                    settle(control.window)
                    self.assertFalse(control.window.isVisible())
                    self.assertFalse(control.pages["design"].hasHorizontalScroller())
                    playback = control.grouped_design_anchors["playback"][1]
                    for editor in (control.length_row, control.size_row, control.effect_method_view):
                        self.assertTrue(editor.isDescendantOf_(playback))
                        self.assertFalse(editor.isHiddenOrHasHiddenAncestor())
                    self.assert_editor_geometry(control)
                    self.assertIs(control.glow_style_select.view.superview(), control.design_library)
                    for key, panel in control.grouped_design_panels.items():
                        self.assertEqual(panel.view.isHidden(), panel._owner_hidden(), key)
                        if key != "preview":
                            self.assertIs(panel.view.superview(), control.page_bodies["design"], key)
                    bar = control.style_for_select
                    sizes = [cell.bounds().size.width for _key, cell, _words in bar.cells]
                    available = bar.view.bounds().size.width - bar.view.spacing() * (len(sizes) - 1)
                    scale = control.window.backingScaleFactor()
                    ideal = available * scale / len(sizes)
                    # Equal distribution still has to put each segment on the backing pixel grid.
                    for size in sizes:
                        self.assertIn(size * scale, (math.floor(ideal), math.ceil(ideal)))
                    self.assertAlmostEqual(sum(sizes), available, delta=1 / scale)
                    self.assertGreater(min(sizes), 80)
                    self.assertIsNone(control.design_stage_host.superview())
                    self.assertLessEqual(control.design_preview_details.bounds().size.width,
                                         control.design_browse.bounds().size.width + 1)
                    for view in (control.style_for_select.view, control.design_preview_details):
                        body = control.design_browse
                        rect = view.convertRect_toView_(view.bounds(), body)
                        self.assertGreaterEqual(rect.origin.x, -1)
                        self.assertLessEqual(rect.origin.x + rect.size.width, body.bounds().size.width + 1)

    def assert_editor_geometry(self, control):
        editor = control.design_browse

        def rect(view):
            return view.convertRect_toView_(view.bounds(), editor)

        picture = rect(control.design_preview).size
        self.assertAlmostEqual(picture.width / tokens.DESIGN_EDITOR_PREVIEW_ASPECT, picture.height, delta=1)
        self.assertAlmostEqual(picture.width, rect(control.design_preview_details).size.width, delta=1)
        duration, depth = (rect(choice.view) for choice in (control.length_select, control.size_select))
        self.assertAlmostEqual(duration.origin.x, depth.origin.x, delta=1)
        self.assertAlmostEqual(duration.size.width, depth.size.width, delta=1)
        self.assertGreaterEqual(duration.size.width, 64)
        for row, choice in ((control.effect_method_view, control.effect_method_select),
                            (control.frame_rate_row, control.frame_rate_select)):
            self.assertFalse(choice.view.isHiddenOrHasHiddenAncestor())
            self.assertLessEqual(row.bounds().size.height, 36)
            self.assertGreaterEqual(choice.view.bounds().size.width, choice.widest_title() + 28)
        panel = control.grouped_design_preview
        rows = (panel.shuffle_row, panel.activation_row, panel.landing_row)
        for views in ([row.title.view for row in rows], [row.control for row in rows]):
            self.assertLessEqual(max(rect(view).origin.x for view in views) -
                                 min(rect(view).origin.x for view in views), 1)

    def test_keyboard_sidebar_label_uses_the_compact_single_line_size(self):
        control = self.control
        control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        control.windowDidResize_(None)
        settle(control.window)
        _name, row, icon, words, *_ = control.sidebar.rows["features"]
        label = words.view
        self.assertTrue(control.sidebar.collapsed)
        self.assertFalse(icon.isHidden())
        self.assertTrue(label.isHidden())
        self.assertEqual(row.accessibilityLabel(), words.text)
        control.window.setFrame_display_(((100000, 100000), (680, 900)), False)
        control.windowDidResize_(None)
        settle(control.window)
        self.assertFalse(label.isHiddenOrHasHiddenAncestor())
        caption = label.attributedStringValue()
        font, _range = caption.attribute_atIndex_effectiveRange_(AppKit.NSFontAttributeName, 0, None)
        # Same size as every other page name.
        self.assertEqual(font.pointSize(), theme.TYPE["small"])
        room = label.cell().drawingRectForBounds_(label.bounds()).size.width
        self.assertLessEqual(caption.size().width, room)

    def test_long_style_names_expand_without_covering_the_preview(self):
        library = self.control.glow_style_select
        key = library.groups[0][1][0][0]
        _cell, label = library.cells[key]
        saved = label.text
        try:
            label.set(text="A very long translated animation name that needs several lines " * 3)
            library.arrange(215)
            self.assertGreater(library.caption_heights[key].constant(), 30)
            self.assertGreater(library.cells[key][0].frame().size.height, 104)
        finally:
            label.set(text=saved)
            library.arrange(library.grid.bounds().size.width)
