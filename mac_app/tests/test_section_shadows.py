"""Grouped panels keep a clear centre and a stable shadow at any window size."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
import Quartz
import grouped_settings
import tokens
import widgets


class SectionShadows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_native_shadow_when_bitmap_unavailable(self):
        with patch.object(grouped_settings, "_section_shadow", return_value=None):
            panel = grouped_settings.SectionPanel("Example").panel
        shadow = panel.shadow()
        self.assertIsNotNone(shadow)
        self.assertEqual(tuple(shadow.shadowOffset()), (0, -1))
        self.assertEqual(shadow.shadowBlurRadius(), 3)
        self.assertAlmostEqual(shadow.shadowColor().alphaComponent(), 0.08, places=5)

    def test_shared_strips_have_ink_only_at_the_edge(self):
        tile = grouped_settings._section_shadow()
        self.assertIsNotNone(tile)
        self.assertIs(grouped_settings._section_shadow(), tile)
        pieces, centre = tile
        self.assertEqual(len(pieces), 4)
        for index, piece in enumerate(pieces):
            bitmap = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(piece)
            w, h = bitmap.pixelsWide(), bitmap.pixelsHigh()
            if index < 2:
                # Both ends of the midline are clear. The soft edge lies between them.
                self.assertEqual(w * centre[1][0], grouped_settings._SHADOW_SCALE)
                alpha = [bitmap.colorAtX_y_(w // 2, y).alphaComponent() for y in range(h)]
            else:
                alpha = [bitmap.colorAtX_y_(x, h // 2).alphaComponent() for x in range(w)]
            self.assertGreater(max(alpha), 0)
            self.assertLessEqual(max(alpha), 0.09)
            self.assertEqual(min(alpha), 0)
            if index < 2:
                self.assertEqual((alpha[0], alpha[-1]), (0, 0))

    @unittest.skipUnless(hasattr(AppKit.NSView, "setClipsToBounds_"), "Needs view clipping control")
    def test_decorations_do_not_add_controls_or_blur_the_panel(self):
        section = grouped_settings.SectionPanel("Example")
        panel = section.panel
        self.assertEqual(list(panel.subviews()), [section.body])
        self.assertFalse(panel.clipsToBounds())
        self.assertIsNone(panel.shadow())
        outline = panel.layer().sublayers()[0]
        self.assertEqual(len(outline.sublayers()), 4)
        for layer in [outline, *outline.sublayers()]:
            for key in ("position", "bounds"):
                self.assertIsNone(layer.actionForKey_(key))

    @unittest.skipUnless(hasattr(AppKit.NSView, "setClipsToBounds_"), "Needs view clipping control")
    def test_round_trip_resizing_does_not_accumulate_fractional_offsets(self):
        card = widgets.card(radius=tokens.RADIUS["section"], cls=grouped_settings._SectionCard)
        grouped_settings._shadow_panel(card)
        outline = card.layer().sublayers()[0]
        margin = grouped_settings._SHADOW_MARGIN
        for size in [(804, 180), (361.5, 73.5), (640, 1), (804, 180)] * 3:
            card.setFrameSize_(size)
            card.setNeedsLayout_(True)
            card.layoutSubtreeIfNeeded()
            expected = Quartz.CGRectInset(card.layer().bounds(), -margin, -margin)
            self.assertEqual(outline.frame(), expected)
            bottom, top, left, right = (layer.frame() for layer in outline.sublayers())
            width, height = expected.size
            self.assertEqual(bottom.size.width, width)
            self.assertEqual(top.size.width, width)
            self.assertEqual(Quartz.CGRectGetMaxY(top), height)
            self.assertEqual(Quartz.CGRectGetMaxX(right), width)
            for side in (left, right):
                self.assertEqual(side.size.width, margin)
                self.assertGreaterEqual(side.size.height, 0)
                self.assertEqual(side.origin.y, Quartz.CGRectGetMaxY(bottom))
                self.assertEqual(Quartz.CGRectGetMaxY(side), top.origin.y)
