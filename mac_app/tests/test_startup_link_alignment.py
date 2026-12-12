import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import theme
import tokens
from design_offscreen import offscreen_control_window, settle, AppKit


class StartupLinkAlignment(unittest.TestCase):
    @staticmethod
    def rendered_ink_right(view, colour):
        image = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), image)
        colour_space = AppKit.NSColorSpace.deviceRGBColorSpace()
        target = colour.colorUsingColorSpace_(colour_space)
        target_rgb = (target.redComponent(), target.greenComponent(), target.blueComponent())
        hits = []
        for x in range(image.pixelsWide()):
            for y in range(image.pixelsHigh()):
                pixel = image.colorAtX_y_(x, y).colorUsingColorSpace_(colour_space)
                if max(abs(value - wanted) for value, wanted in zip(
                        (pixel.redComponent(), pixel.greenComponent(), pixel.blueComponent()), target_rgb)) < .08:
                    hits.append(x)
        if not hits:
            raise AssertionError("Rendered link ink was not found")
        scale = image.pixelsWide() / view.bounds().size.width
        return max(hits) / scale

    def test_rendered_startup_link_ends_at_the_permission_card_reading_edge(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._select_page("readiness")
        panel = control.readiness_panels["access"]
        startup = next(row for row in panel.rows if row.title.text == "Startup")
        for width, height in ((1227, 1333), (640, 540)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            control.sidebar.arrange(176)
            settle(control.window)
            right = self.rendered_ink_right(startup.view, theme.colour("signal"))
            expected = startup.view.bounds().size.width - tokens.GROUPED["option_inset"]
            with self.subTest(width=width):
                self.assertAlmostEqual(right, expected, delta=1.5,
                                       msg=f"rendered link edge={right:g}, expected={expected:g}")
