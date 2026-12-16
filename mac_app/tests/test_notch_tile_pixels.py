"""Keep notch effect tiles legible without broad fills or clipped cards."""

import unittest

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, raster, settle


def _effect_coverage(rep):
    pixels = bytes(rep.bitmapData())
    channels, stride = rep.samplesPerPixel(), rep.bytesPerRow()
    effect_pixels = 0
    for y in range(rep.pixelsHigh()):
        for offset in range(y * stride, y * stride + rep.pixelsWide() * channels, channels):
            red, green, blue = pixels[offset:offset + 3]
            effect_pixels += max(red, green, blue) - min(red, green, blue) > 35 and max(red, green, blue) > 70
    return effect_pixels / max(1, rep.pixelsWide() * rep.pixelsHigh())


class NotchTilePixels(unittest.TestCase):
    def test_style_tile_geometry_at_minimum_and_large_window(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        minimum = control.window.minSize()
        for width, height in ((minimum.width, minimum.height), (1227, 1333)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            settle(control.window)
            library = control.glow_style_select
            library.arrange(library.grid.bounds().size.width)
            for style, (cell, caption) in library.cells.items():
                preview = library.previews[style]
                star = library.favourite_cells[style]
                text = caption.view.alignmentRectForFrame_(caption.view.frame())
                with self.subTest(window=(width, height), style=style):
                    # Compact horizontal gallery rows (5a6023312c, 01e8257d41): 42 pt floor,
                    # 32x32 thumbnail beside a >=16 pt caption and 30x30 favourite star.
                    self.assertGreaterEqual(cell.frame().size.height, 42)
                    self.assertGreaterEqual(caption.view.frame().size.height, 16)
                    self.assertGreaterEqual(preview.frame().size.width, 32)
                    self.assertGreaterEqual(preview.frame().size.height, 32)
                    self.assertLessEqual(AppKit.NSMaxX(preview.frame()), text.origin.x)
                    self.assertLessEqual(AppKit.NSMaxX(text), star.frame().origin.x + .5)

    def test_sparse_notch_tiles_show_effect_pixels_without_a_large_slab(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._place_picked("notch")
        settle(control.window)
        previews = control.glow_style_select.previews

        for style in ("lightning_hop", "circuit_run", "dissolve"):
            preview = previews[style]
            if hasattr(preview, "current"):
                preview = preview.current()
            # Compact 32x32 thumbnails letterbox the 2:1 resting notch scene into 32x16,
            # so sparse bolts stay visible above 0.03% there and above 0.1% at full 2:1 specimen size.
            compact_coverage = _effect_coverage(raster(preview))
            specimen_coverage = _effect_coverage(raster(preview, (160, 80)))
            with self.subTest(style=style):
                self.assertGreater(compact_coverage, .0003)
                self.assertLess(compact_coverage, .08)
                self.assertGreater(specimen_coverage, .001)
                self.assertLess(specimen_coverage, .08)

    def test_classic_notch_beam_has_a_rendered_effect_and_keeps_its_tile_floor(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control._place_picked("notch")
        settle(control.window)
        library = control.glow_style_select
        card, caption = library.cells["beam"]
        preview = library.previews["beam"]
        coverage = _effect_coverage(raster(preview))
        self.assertGreaterEqual(card.frame().size.height, 42)
        self.assertGreaterEqual(preview.frame().size.height, 32)
        self.assertGreaterEqual(caption.view.frame().size.height, 16)
        self.assertGreater(coverage, .03)


if __name__ == "__main__":
    unittest.main()
