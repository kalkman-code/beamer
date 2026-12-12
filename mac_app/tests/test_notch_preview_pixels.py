"""Render the Design notch previews into a bitmap without ordering an AppKit window."""

from types import SimpleNamespace
import unittest
from unittest import mock

import AppKit
import Quartz

import theme
from core import effects


class NotchPreviewPixels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()

    def render(self, style):
        import previews

        effect = effects.preview_effect(style)
        owner = SimpleNamespace(
            logger=None,
            place="notch",
            style_for_select=SimpleNamespace(value="crossing"),
            length_select=SimpleNamespace(numeric_value=lambda: 1.0),
            size_select=SimpleNamespace(value="medium", numeric_value=lambda: .5),
            notch_style_select=SimpleNamespace(value="outline"),
            notch_after_select=SimpleNamespace(value=1200),
            glow_colour_select=SimpleNamespace(value="signal"),
            _preview_colour=lambda: "signal",
            _displayed_effect=lambda: effect,
        )
        preview = previews.effect_still(
            style, lambda: "signal", None, place=lambda: "notch",
            pace=lambda: 1.0, effect_size=lambda: "medium",
            effect_size_fraction=lambda: .5, notch_owner=owner)
        width, height = 248, 62
        preview.setFrame_(((0, 0), (width, height)))
        scale = 2
        context = Quartz.CGBitmapContextCreate(
            None, width * scale, height * scale, 8, 0,
            Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
            Quartz.kCGImageAlphaPremultipliedLast)
        Quartz.CGContextTranslateCTM(context, 0, height * scale)
        Quartz.CGContextScaleCTM(context, scale, -scale)
        Quartz.CGContextSetFillColorWithColor(context, theme.cg("ground"))
        Quartz.CGContextFillRect(context, ((0, 0), (width, height)))
        with mock.patch.object(previews, "notch_size", return_value=(185, 32)):
            preview.painter(context, width, height)
        return AppKit.NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(context))

    def metrics(self, rep):
        data = bytes(rep.bitmapData())
        channels, stride = rep.samplesPerPixel(), rep.bytesPerRow()
        longest_dark_run = effect_pixels = coloured = 0
        for y in range(rep.pixelsHigh()):
            run = 0
            for x in range(rep.pixelsWide()):
                offset = y * stride + x * channels
                pixel = data[offset:offset + 3]
                run = run + 1 if max(pixel) < 24 else 0
                longest_dark_run = max(longest_dark_run, run)
                effect_pixels += max(pixel) - min(pixel) > 35 and max(pixel) > 70
                coloured += max(pixel) - min(pixel) > 35
        return longest_dark_run / rep.pixelsWide(), effect_pixels / (rep.pixelsWide() * rep.pixelsHigh()), coloured

    def test_classic_notch_beam_renders_light_pixels(self):
        _dark_run, coverage, coloured = self.metrics(self.render("beam"))
        self.assertGreater(coloured, 24)
        self.assertGreater(coverage, .03)

    def test_sparse_notch_effects_render_without_a_wide_slab(self):
        for style in ("lightning_hop", "circuit_run", "dissolve"):
            with self.subTest(style=style):
                dark_run, coverage, _coloured = self.metrics(self.render(style))
                self.assertLess(dark_run, .45)
                self.assertGreater(coverage, .0003)
                self.assertLess(coverage, .08)
