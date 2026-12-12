"""Keep notch effect tiles legible without broad fills or clipped cards."""

import unittest

from mac_app.tests.design_offscreen import offscreen_control_window, raster, settle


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
                with self.subTest(window=(width, height), style=style):
                    self.assertGreaterEqual(cell.frame().size.height, 104)
                    self.assertGreaterEqual(caption.view.frame().size.height, 30)
                    self.assertGreaterEqual(library.previews[style].frame().size.height, 62)

    def test_sparse_notch_tiles_show_effect_pixels_without_a_large_slab(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._place_picked("notch")
        settle(control.window)
        previews = control.glow_style_select.previews

        for style in ("lightning_hop", "circuit_run", "dissolve"):
            preview = previews[style]
            if hasattr(preview, "current"):
                preview = preview.current()
            rep = raster(preview)
            pixels = bytes(rep.bitmapData())
            channels, stride = rep.samplesPerPixel(), rep.bytesPerRow()
            effect_pixels = 0
            for y in range(rep.pixelsHigh()):
                for offset in range(y * stride, y * stride + rep.pixelsWide() * channels, channels):
                    red, green, blue = pixels[offset:offset + 3]
                    effect_pixels += max(red, green, blue) - min(red, green, blue) > 35 and max(red, green, blue) > 70
            coverage = effect_pixels / max(1, rep.pixelsWide() * rep.pixelsHigh())
            with self.subTest(style=style):
                self.assertGreater(coverage, .001)
                self.assertLess(coverage, .08)

    def test_classic_notch_beam_has_a_rendered_effect_and_keeps_its_tile_floor(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control._place_picked("notch")
        settle(control.window)
        library = control.glow_style_select
        card, caption = library.cells["beam"]
        preview = library.previews["beam"]
        rep = raster(preview)
        data = bytes(rep.bitmapData())
        channels, stride = rep.samplesPerPixel(), rep.bytesPerRow()
        coloured = 0
        for y in range(rep.pixelsHigh()):
            for offset in range(y * stride, y * stride + rep.pixelsWide() * channels, channels):
                red, green, blue = data[offset:offset + 3]
                coloured += max(red, green, blue) - min(red, green, blue) > 35 and max(red, green, blue) > 70
        coverage = coloured / max(1, rep.pixelsWide() * rep.pixelsHigh())
        self.assertGreaterEqual(card.frame().size.height, 104)
        self.assertGreaterEqual(preview.frame().size.height, 62)
        self.assertGreaterEqual(caption.view.frame().size.height, 30)
        self.assertGreater(coverage, .03)


if __name__ == "__main__":
    unittest.main()
