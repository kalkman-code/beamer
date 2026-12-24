"""A disabled popup's value must read at 4.5:1 or better as drawn, not only as styled.

A disabled NSPopUpButtonCell dims its title. The Transfers placeholder drew at 1.7:1 in Light
even with the ink_2 title colour.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit

AppKit.NSApplication.sharedApplication()

import inline_choice
import theme
import widgets


def _luminance(rgb):
    def channel(value):
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = rgb
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)


def _ratio(first, second):
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _srgb(colour):
    colour = colour.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
    return colour.redComponent(), colour.greenComponent(), colour.blueComponent()


def _drawn_contrast(dark, name=None, surface="panel"):
    name = name or (AppKit.NSAppearanceNameDarkAqua if dark else AppKit.NSAppearanceNameAqua)
    appearance = AppKit.NSAppearance.appearanceNamed_(name)
    theme.set_dark(dark)
    content = AppKit.NSView.alloc().initWithFrame_(((0, 0), (420, 80)))
    content.setAppearance_(appearance)
    content.setWantsLayer_(True)
    content.layer().setBackgroundColor_(theme.colour(surface).CGColor())
    popup = widgets.choice_state()
    view = widgets.themed_popup(popup)
    content.addSubview_(view)
    view.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 20).setActive_(True)
    view.centerYAnchor().constraintEqualToAnchor_(content.centerYAnchor()).setActive_(True)
    popup.removeAllItems()
    popup.addItemWithTitle_("No supported device connected")
    popup.setEnabled_(False)
    content.layoutSubtreeIfNeeded()
    view.refresh()
    rect = content.convertRect_fromView_(popup.bounds(), popup)
    rep = content.bitmapImageRepForCachingDisplayInRect_(rect)
    content.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
    counts, pixels = {}, []
    srgb = AppKit.NSColorSpace.sRGBColorSpace()
    for y in range(rep.pixelsHigh()):
        for x in range(int(rep.pixelsWide() * 0.75)):  # the title, not the chevron
            colour = rep.colorAtX_y_(x, y).colorUsingColorSpace_(srgb)
            rgb = (round(colour.redComponent() * 255), round(colour.greenComponent() * 255),
                   round(colour.blueComponent() * 255))
            pixels.append(rgb)
            counts[rgb] = counts.get(rgb, 0) + 1
    background = max(counts, key=counts.get)
    return max(_ratio(pixel, background) for pixel in pixels)


class DisabledPopupInkTests(unittest.TestCase):
    def tearDown(self):
        theme.set_dark(False)

    def test_disabled_popup_value_is_drawn_readable_in_light_and_dark(self):
        for dark in (False, True):
            with self.subTest(dark=dark):
                self.assertGreaterEqual(_drawn_contrast(dark), 4.5)

    def test_increase_contrast_and_wells_keep_the_disabled_value_readable(self):
        for dark, name in ((False, AppKit.NSAppearanceNameAqua),
                           (False, AppKit.NSAppearanceNameAccessibilityHighContrastAqua),
                           (True, AppKit.NSAppearanceNameDarkAqua),
                           (True, AppKit.NSAppearanceNameAccessibilityHighContrastDarkAqua)):
            for surface in ("panel", "well"):
                with self.subTest(appearance=str(name), surface=surface):
                    self.assertGreaterEqual(_drawn_contrast(dark, name, surface), 4.5)

    def test_a_theme_switch_redraws_a_disabled_value_in_the_right_ink(self):
        popup = widgets.choice_state()
        view = widgets.themed_popup(popup)
        popup.addItemWithTitle_("No supported device connected")
        popup.setEnabled_(False)
        for dark in (False, True, False):
            theme.set_dark(dark)
            name = AppKit.NSAppearanceNameDarkAqua if dark else AppKit.NSAppearanceNameAqua
            appearance = AppKit.NSAppearance.appearanceNamed_(name)
            view.setAppearance_(appearance)
            styled = popup.selectedItem().attributedTitle().attribute_atIndex_effectiveRange_(
                AppKit.NSForegroundColorAttributeName, 0, None)[0]
            resolved = []
            appearance.performAsCurrentDrawingAppearance_(lambda: resolved.append(_srgb(styled)))
            expected = _srgb(theme.colour(inline_choice.DISABLED_INK))
            with self.subTest(dark=dark):
                for got, wanted in zip(resolved[0], expected):
                    self.assertAlmostEqual(got, wanted, places=3)

    def test_enabled_popup_keeps_the_native_title(self):
        popup = widgets.choice_state()
        widgets.themed_popup(popup)
        popup.addItemWithTitle_("This Mac")
        popup.setEnabled_(True)
        self.assertIsNone(popup.selectedItem().attributedTitle())


if __name__ == "__main__":
    unittest.main()
