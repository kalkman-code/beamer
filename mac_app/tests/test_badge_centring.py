"""Measure the painted ink, not the NSTextField's line box."""
import json
import os
from pathlib import Path
import unittest

import AppKit
import theme
import widgets
from grouped_settings import SectionPanel, StatusPill


def measure_badge_against_blank(view, label):
    """Keep anti-aliased glyph edges that a near-foreground matcher can omit at 1x."""
    original = label.view.attributedStringValue().copy()
    blank = original.mutableCopy()
    blank.addAttribute_value_range_(AppKit.NSForegroundColorAttributeName,
                                   AppKit.NSColor.clearColor(), (0, blank.length()))
    geometry = (view.frame(), view.bounds(), label.view.frame(), label.view.bounds())

    def capture(text):
        label.view.setAttributedStringValue_(text)
        theme.repaint(view)
        rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
        assert geometry == (view.frame(), view.bounds(), label.view.frame(), label.view.bounds())
        assert rep.bitsPerSample() == 8 and not rep.isPlanar()
        return rep, bytes(rep.bitmapData())

    try:
        visible, pixels = capture(original)
        empty, background = capture(blank)
    finally:
        label.view.setAttributedStringValue_(original)
    restored, restored_pixels = capture(original)
    shape = lambda rep: (rep.pixelsWide(), rep.pixelsHigh(), rep.samplesPerPixel(), rep.bytesPerRow())
    assert shape(visible) == shape(empty) == shape(restored)
    width, height, channels, stride = shape(visible)
    changed = set()
    for y in range(height):
        for x in range(width):
            offset = y * stride + x * channels
            value = pixels[offset:offset + channels]
            assert value == restored_pixels[offset:offset + channels]
            if value != background[offset:offset + channels]:
                changed.add((x, y))
    if not changed:
        raise AssertionError('badge has no painted glyph ink against its independent blank')
    columns, rows = {x for x, y in changed}, {y for x, y in changed}
    if min(columns) == 0 or max(columns) == width - 1 or min(rows) == 0 or max(rows) == height - 1:
        raise AssertionError('badge glyph ink touches its boundary')
    scale_x, scale_y = width / view.bounds().size.width, height / view.bounds().size.height
    ordered = sorted(rows)
    return dict(top=min(rows) / scale_y, bottom=(height - max(rows) - 1) / scale_y,
                left=min(columns) / scale_x, right=(width - max(columns) - 1) / scale_x,
                bands=1 + sum(b - a > 1 for a, b in zip(ordered, ordered[1:])),
                scale=scale_y, scale_x=scale_x, height=view.bounds().size.height,
                method='independent-blank', restored_identical=True)


def measure_badge(view, ink, border=0, *, label=None):
    if label is not None:
        return measure_badge_against_blank(view, label)
    theme.repaint(view)
    rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    rgb = ink.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
    if border:
        # The outline uses the same ink as the glyphs. Sample its opaque straight edge
        # through the same display profile, then exclude the outline below.
        edge = round(border * rep.pixelsHigh() / view.bounds().size.height)
        reference = max((rep.colorAtX_y_(rep.pixelsWide() // 2, y) for y in range(edge)),
                        key=lambda colour: colour.alphaComponent())
        if reference.alphaComponent() <= .9:
            raise AssertionError('badge outline has no opaque reference ink')
        rgb = reference.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
    target = (rgb.redComponent(), rgb.greenComponent(), rgb.blueComponent())
    pixels = set()
    scale = rep.pixelsHigh() / view.bounds().size.height
    for y in range(rep.pixelsHigh()):
        for x in range(rep.pixelsWide()):
            colour = rep.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
            if colour.alphaComponent() > .9 and max(abs(a - b) for a, b in zip(target,
                    (colour.redComponent(), colour.greenComponent(), colour.blueComponent()))) < .08:
                pixels.add((x, y))
    if border:
        edge = round(border * scale)
        outline = {p for p in pixels if p[0] < edge or p[0] >= rep.pixelsWide() - edge
                   or p[1] < edge or p[1] >= rep.pixelsHigh() - edge}
        pending = list(outline)
        while pending:
            x, y = pending.pop()
            neighbours = {(x + dx, y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
            added = (neighbours & pixels) - outline
            outline.update(added)
            pending.extend(added)
        pixels -= outline
    rows = {y for x, y in pixels}
    columns = {x for x, y in pixels}
    if not rows:
        raise AssertionError('badge has no painted glyph ink')
    ordered = sorted(rows)
    return dict(top=min(rows) / scale, bottom=(rep.pixelsHigh() - max(rows) - 1) / scale,
                left=min(columns) / scale, right=(rep.pixelsWide() - max(columns) - 1) / scale,
                bands=1 + sum(b - a > 1 for a, b in zip(ordered, ordered[1:])),
                scale=scale, height=view.bounds().size.height)


class BadgeCentring(unittest.TestCase):
    def window(self, view, size):
        AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
        theme.init_fonts()
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), size), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        window.setContentView_(view)
        return window

    def test_required_ink_stays_centred_when_the_row_stretches_the_pill(self):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()
        label = widgets.Label('Required', theme.TYPE['small'], mono=True,
                              tracking=theme.STATE_TRACKING, upper=True)
        pill = StatusPill(label)
        height_constraint = pill.view.heightAnchor().constraintEqualToConstant_(32)
        height_constraint.setActive_(True)
        window = self.window(pill.view, (150, 32))
        for dark in (False, True):
            theme.set_dark(dark)
            label._render()
            for height in (32, 48):
                height_constraint.setConstant_(height)
                window.setContentSize_((150, height))
                pill.view.layoutSubtreeIfNeeded()
                measured = measure_badge_against_blank(pill.view, label)
                print(json.dumps(dict(kind='stretched-required', dark=dark, **measured)), flush=True)
                with self.subTest(dark=dark, height=height):
                    self.assertEqual(measured['height'], height)
                    self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
                    self.assertLessEqual(abs(measured['left'] - measured['right']), 1)
                    self.assertGreaterEqual(min(measured['top'], measured['bottom']), 2)
        self.assertFalse(window.isVisible())

    def test_scope_chip_ink_is_centred(self):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()
        section = SectionPanel('Permissions', 'This Mac')
        window = self.window(section.view, (400, 150))
        for dark in (False, True):
            theme.set_dark(dark)
            section.scope._render()
            section.view.layoutSubtreeIfNeeded()
            measured = measure_badge(section.scope_chip, theme.colour('ink_3'))
            print(json.dumps(dict(kind='scope', dark=dark, **measured)), flush=True)
            self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
        self.assertFalse(window.isVisible())

    def test_wrapped_status_preserves_all_lines_and_centres_the_glyph_block(self):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()
        label = widgets.Label('Ready to share one app with another computer', 13, wrap=True)
        pill = StatusPill(label)
        window = self.window(pill.view, (140, 100))
        for dark in (False, True):
            theme.set_dark(dark)
            label._render()
            pill.view.layoutSubtreeIfNeeded()
            measured = measure_badge_against_blank(pill.view, label)
            print(json.dumps(dict(kind='wrapped-status', dark=dark, **measured)), flush=True)
            self.assertGreaterEqual(measured['bands'], 2)
            self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
            self.assertGreaterEqual(min(measured['left'], measured['right']), 7)
        self.assertFalse(window.isVisible())

    def test_alpha_badge_ink_is_centred_inside_its_outline(self):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()
        badge = widgets.AlphaBadge('beam')
        window = self.window(badge.view, badge.view.fittingSize())
        for dark in (False, True):
            theme.set_dark(dark)
            badge.words._render()
            window.setContentSize_(badge.view.fittingSize())
            badge.view.layoutSubtreeIfNeeded()
            measured = measure_badge(badge.view, theme.colour('amber'), border=2)
            print(json.dumps(dict(kind='alpha', dark=dark, **measured)), flush=True)
            self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
        self.assertFalse(window.isVisible())

    def test_status_badges_keep_equal_ink_insets_after_text_and_theme_changes(self):
        AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
        theme.init_fonts()
        label = widgets.Label('Required', theme.TYPE['small'], mono=True,
                              tracking=theme.STATE_TRACKING, upper=True)
        pill = StatusPill(label)
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (150, 32)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        window.setContentView_(pill.view)
        evidence = []
        for dark in (False, True):
            theme.set_dark(dark)
            window.setAppearance_(AppKit.NSAppearance.appearanceNamed_(
                AppKit.NSAppearanceNameDarkAqua if dark else AppKit.NSAppearanceNameAqua))
            for text in ('Required', 'Granted', 'Pending', 'gyjp'):
                label.upper = text != 'gyjp'
                label.set(text)
                window.setContentSize_(pill.view.fittingSize())
                pill.view.layoutSubtreeIfNeeded()
                measured = dict(theme='dark' if dark else 'light', text=text,
                                **measure_badge_against_blank(pill.view, label))
                evidence.append(measured)
                print(json.dumps(measured), flush=True)
        if os.environ.get('UI8773_EVIDENCE'):
            Path(os.environ['UI8773_EVIDENCE']).write_text(json.dumps(evidence, indent=2) + '\n')
        for measured in evidence:
            with self.subTest(**measured):
                self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)
                self.assertLessEqual(abs(measured['left'] - measured['right']), 1)
                self.assertGreaterEqual(min(measured['top'], measured['bottom']), 2)
        self.assertFalse(window.isVisible())

