import unittest
from unittest import mock

import AppKit

import screen_ink_overlay as overlay_module
from screen_ink_overlay import BeamerScreenInkPanel, BeamerScreenInkView, ScreenInkOverlay


class ScreenInkOverlayTests(unittest.TestCase):
    def test_overlay_panel_is_nonactivating_and_click_through_without_ordering(self):
        screen = mock.Mock()
        screen.frame.return_value = AppKit.NSMakeRect(0, 0, 800, 600)
        drawing = dict(display="1", width=800, height=600, peer="Pocket", strokes=(((5000, 5000),),))
        presented = []
        with mock.patch.object(overlay_module, "screen_for_display", return_value=screen), \
                mock.patch.object(overlay_module, "pixel_size", return_value=(1600, 1200)):
            overlay = ScreenInkOverlay(schedule=lambda _delay, _callback: None, present=presented.append)
            self.assertTrue(overlay.show(drawing))
        panel = overlay.panel
        self.assertEqual(presented, [panel])
        self.assertIsInstance(panel, BeamerScreenInkPanel)
        self.assertTrue(panel.styleMask() & AppKit.NSWindowStyleMaskNonactivatingPanel)
        self.assertTrue(panel.ignoresMouseEvents())
        self.assertFalse(panel.canBecomeKeyWindow())
        self.assertFalse(panel.canBecomeMainWindow())
        self.assertGreaterEqual(panel.level(), AppKit.NSStatusWindowLevel)
        self.assertFalse(panel.isOpaque())
        self.assertFalse(panel.isVisible())
        overlay.hide()
        self.assertIsNone(overlay.panel)

    def test_view_draws_scaled_ink_into_an_offscreen_bitmap(self):
        bitmap = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, 800, 600, 8, 4, True, False, AppKit.NSCalibratedRGBColorSpace, 0, 0)
        context = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
        view = BeamerScreenInkView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 800, 600))
        view.configure((((5000, 5000),),), (800, 600))
        AppKit.NSGraphicsContext.saveGraphicsState()
        AppKit.NSGraphicsContext.setCurrentContext_(context)
        view.drawRect_(view.bounds())
        AppKit.NSGraphicsContext.restoreGraphicsState()
        pixel = bitmap.colorAtX_y_(400, 300).colorUsingColorSpace_(AppKit.NSColorSpace.deviceRGBColorSpace())
        self.assertGreater(pixel.alphaComponent(), 0.99)
        self.assertAlmostEqual(pixel.redComponent(), 1.0, places=2)
        self.assertAlmostEqual(pixel.greenComponent(), 214 / 255, places=2)
        self.assertAlmostEqual(pixel.blueComponent(), 10 / 255, places=2)

    def test_fade_and_close_timer_without_ordering_a_panel(self):
        now = [0.0]
        scheduled = []
        screen = mock.Mock()
        screen.frame.return_value = AppKit.NSMakeRect(0, 0, 800, 600)
        drawing = dict(display="1", width=800, height=600, peer="Pocket",
                       strokes=(((5000, 5000),),))
        with mock.patch.object(overlay_module, "screen_for_display", return_value=screen), \
                mock.patch.object(overlay_module, "pixel_size", return_value=(800, 600)):
            overlay = ScreenInkOverlay(schedule=lambda _delay, callback: scheduled.append(callback),
                                       clock=lambda: now[0], present=lambda _panel: None,
                                       reduce_motion=lambda: False)
            self.assertTrue(overlay.show(drawing))
            panel = overlay.panel
            self.assertFalse(panel.isVisible())
            now[0] = 7.75
            scheduled.pop(0)()
            self.assertAlmostEqual(panel.alphaValue(), 0.5, delta=0.08)
            now[0] = 8.0
            scheduled.pop(0)()
            self.assertIsNone(overlay.panel)
            self.assertFalse(panel.isVisible())


    def test_replacing_an_overlay_ends_the_old_timer_chain(self):
        now = [0.0]
        scheduled = []
        screen = mock.Mock()
        screen.frame.return_value = AppKit.NSMakeRect(0, 0, 800, 600)
        drawing = dict(display="1", width=800, height=600, peer="Pocket", strokes=(((5000, 5000),),))
        with mock.patch.object(overlay_module, "screen_for_display", return_value=screen), \
                mock.patch.object(overlay_module, "pixel_size", return_value=(800, 600)):
            overlay = ScreenInkOverlay(schedule=lambda _delay, callback: scheduled.append(callback),
                                       clock=lambda: now[0], present=lambda _panel: None,
                                       reduce_motion=lambda: False)
            overlay.show(drawing)
            old_tick = scheduled.pop()
            overlay.show(drawing)
            new_tick = scheduled.pop()
            old_tick()
            self.assertEqual(scheduled, [])
            new_tick()
            self.assertEqual(len(scheduled), 1)
            overlay.hide()

    def test_reduced_motion_keeps_the_ink_solid_until_it_goes(self):
        now = [0.0]
        scheduled = []
        screen = mock.Mock()
        screen.frame.return_value = AppKit.NSMakeRect(0, 0, 800, 600)
        drawing = dict(display="1", width=800, height=600, peer="Pocket", strokes=(((5000, 5000),),))
        with mock.patch.object(overlay_module, "screen_for_display", return_value=screen), \
                mock.patch.object(overlay_module, "pixel_size", return_value=(800, 600)):
            overlay = ScreenInkOverlay(schedule=lambda _delay, callback: scheduled.append(callback),
                                       clock=lambda: now[0], present=lambda _panel: None,
                                       reduce_motion=lambda: True)
            overlay.show(drawing)
            panel = overlay.panel
            now[0] = 7.9
            scheduled.pop(0)()
            self.assertEqual(panel.alphaValue(), 1.0)
            now[0] = 8.0
            scheduled.pop(0)()
            self.assertIsNone(overlay.panel)

    def test_ink_carries_a_dark_edge_for_light_desktops(self):
        bitmap = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, 800, 600, 8, 4, True, False, AppKit.NSCalibratedRGBColorSpace, 0, 0)
        context = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
        view = BeamerScreenInkView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 800, 600))
        view.configure((((5000, 5000),),), (800, 600))
        AppKit.NSGraphicsContext.saveGraphicsState()
        AppKit.NSGraphicsContext.setCurrentContext_(context)
        AppKit.NSColor.whiteColor().setFill()
        AppKit.NSRectFill(view.bounds())
        view.drawRect_(view.bounds())
        AppKit.NSGraphicsContext.restoreGraphicsState()
        radius = overlay_module.stroke_width(800, 600) / 2
        edge = bitmap.colorAtX_y_(400 + int(radius + overlay_module.HALO_POINTS / 2), 300).colorUsingColorSpace_(
            AppKit.NSColorSpace.deviceRGBColorSpace())
        self.assertLess(edge.redComponent(), 0.8)
        outside = bitmap.colorAtX_y_(400 + int(radius) + 6, 300).colorUsingColorSpace_(
            AppKit.NSColorSpace.deviceRGBColorSpace())
        self.assertGreater(outside.redComponent(), 0.99)

if __name__ == "__main__":
    unittest.main()
