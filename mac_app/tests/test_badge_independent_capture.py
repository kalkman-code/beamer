"""Independent glyphless captures; never a replacement for the strict centring tests."""
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import subprocess
import unittest

import AppKit
import CoreText
import Quartz
import theme
import widgets
from grouped_settings import SectionPanel, StatusPill
from tests.render_output import output_dir
from tests.test_badge_centring import measure_badge


def rect(value):
    return [value.origin.x, value.origin.y, value.size.width, value.size.height]


def transform(value):
    return [value.a, value.b, value.c, value.d, value.tx, value.ty]


def geometry(view, field):
    window = view.window()
    text = field.attributedStringValue()
    font = text.attribute_atIndex_effectiveRange_(AppKit.NSFontAttributeName, 0, None)[0]
    return dict(bounds=rect(view.bounds()), frame=rect(view.frame()),
                field_bounds=rect(field.bounds()), field_frame=rect(field.frame()),
                field_in_badge=rect(field.convertRect_toView_(field.bounds(), view)),
                backing_bounds=rect(view.convertRectToBacking_(view.bounds())),
                field_backing_bounds=rect(field.convertRectToBacking_(field.bounds())),
                fitting=[view.fittingSize().width, view.fittingSize().height],
                intrinsic=[field.intrinsicContentSize().width, field.intrinsicContentSize().height],
                window_backing_scale=window.backingScaleFactor(),
                layer_scale=view.layer().contentsScale() if view.layer() else None,
                visible=bool(window.isVisible()), text=str(text.string()),
                font=dict(name=str(font.fontName()), size=font.pointSize()),
                flipped=bool(field.isFlipped()))


def capture(view, scale, filename):
    natural = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, round(view.bounds().size.width * scale), round(view.bounds().size.height * scale),
        8, 4, True, False, natural.colorSpaceName(), 0, 0)
    rep.setSize_(view.bounds().size)
    draws = []
    original_draw = CoreText.CTLineDraw

    def traced_draw(line, context):
        bounds = CoreText.CTLineGetBoundsWithOptions(line, CoreText.kCTLineBoundsUseGlyphPathBounds)
        position = Quartz.CGContextGetTextPosition(context)
        draws.append(dict(ctm=transform(Quartz.CGContextGetCTM(context)),
                          text_matrix=transform(Quartz.CGContextGetTextMatrix(context)),
                          text_position=[position.x, position.y], ink_bounds=rect(bounds)))
        return original_draw(line, context)

    CoreText.CTLineDraw = traced_draw
    try:
        view.setNeedsDisplay_(True)
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    finally:
        CoreText.CTLineDraw = original_draw
    data = rep.representationUsingType_properties_(AppKit.NSPNGFileType, {})
    if not data.writeToFile_atomically_(str(filename), True):
        raise AssertionError('could not retain native PNG')
    return dict(pixels=[rep.pixelsWide(), rep.pixelsHigh()],
                bitmap_scale=[rep.pixelsWide() / view.bounds().size.width,
                              rep.pixelsHigh() / view.bounds().size.height],
                colour_space=str(rep.colorSpaceName()), bits=rep.bitsPerSample(),
                samples=rep.samplesPerPixel(), bitmap_format=int(rep.bitmapFormat()),
                natural_pixels=[natural.pixelsWide(), natural.pixelsHigh()], draws=draws,
                sha256=hashlib.sha256(filename.read_bytes()).hexdigest())


class IndependentBadgeCaptures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
        theme.init_fonts()
        destination = os.environ.get('BADGE_SAFE_OUTPUT')
        if destination:
            cls.output = Path(destination)
        else:
            # Without the BUILD2 harness's folder the captures go to a temporary one; the
            # oracle in tearDownClass still checks them.
            cls.output = output_dir('BEAMER_PAIRUI_RENDERS', cls.addClassCleanup) / 'badge-independent'
        cls.output.mkdir(parents=True, exist_ok=False)
        print(json.dumps(dict(python=sys.version, executable=sys.executable,
                              widgets=widgets.__file__, theme=theme.__file__)), flush=True)

    @classmethod
    def tearDownClass(cls):
        oracle = Path(__file__).resolve().parents[2] / 'docs/BUILD2-BADGE-SAFE/verify.mjs'
        subprocess.run(['node', str(oracle), str(cls.output), str(cls.output / 'oracle-results'),
                        'require-centred'], check=True)

    def window(self, view, size):
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), size), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        window.setContentView_(view)
        return window

    def fit_whole_points(self, window, view):
        previous = getattr(self, 'whole_width', None)
        if previous is not None:
            previous.setActive_(False)
        natural = view.fittingSize()
        size = math.ceil(natural.width), math.ceil(natural.height)
        self.whole_width = view.widthAnchor().constraintEqualToConstant_(size[0])
        self.whole_width.setActive_(True)
        window.setContentSize_(size)

    def pair(self, kind, dark, view, label, border=0):
        view.layoutSubtreeIfNeeded()
        theme.repaint(view)
        original = label.view.attributedStringValue().copy()
        blank = original.mutableCopy()
        blank.addAttribute_value_range_(AppKit.NSForegroundColorAttributeName,
                                        AppKit.NSColor.clearColor(), (0, blank.length()))
        stripped = []
        for text in (original, blank):
            other = text.mutableCopy()
            other.removeAttribute_range_(AppKit.NSForegroundColorAttributeName, (0, other.length()))
            stripped.append(other)
        self.assertTrue(stripped[0].isEqualToAttributedString_(stripped[1]))
        for scale in (1, 2):
            name = f'{kind}-{"dark" if dark else "light"}-{scale}x'
            folder = self.output / name
            folder.mkdir()
            records = []
            for phase, text in (('visible', original), ('blank', blank), ('restored', original)):
                label.view.setAttributedStringValue_(text)
                view.layoutSubtreeIfNeeded()
                # repaint does not call Label._render; prove the exact foreground survives it.
                theme.repaint(view)
                self.assertTrue(label.view.attributedStringValue().isEqualToAttributedString_(text))
                before = geometry(view, label.view)
                bitmap = capture(view, scale, folder / f'{phase}.png')
                self.assertEqual(before, geometry(view, label.view))
                self.assertEqual(bitmap['bitmap_scale'], [scale, scale])
                records.append(dict(phase=phase, geometry=before, **bitmap))
            metadata = dict(kind=kind, dark=dark, scale=scale, border=border,
                            colour_only=True, records=records,
                            physical_1x=records[0]['geometry']['window_backing_scale'] == 1)
            (folder / 'capture.json').write_text(json.dumps(metadata, indent=2) + '\n')
            self.assertEqual(records[0]['geometry'], records[1]['geometry'])
            self.assertEqual(records[0]['geometry'], records[2]['geometry'])
            self.assertEqual(records[0]['draws'], records[1]['draws'])
            self.assertEqual(records[0]['draws'], records[2]['draws'])
            self.assertTrue(records[0]['draws'])
            self.assertEqual(records[0]['sha256'], records[2]['sha256'])
            self.assertFalse(view.window().isVisible())
            print(json.dumps(dict(capture=name, equivalent=True, physical_1x=metadata['physical_1x'])), flush=True)
        label.view.setAttributedStringValue_(original)
        try:
            strict = measure_badge(view, theme.colour('amber' if kind == 'alpha' else 'ink_3' if kind == 'scope' else 'ink'), border)
        except AssertionError as error:
            strict = dict(error=str(error))
        (self.output / f'{kind}-{"dark" if dark else "light"}-strict.json').write_text(json.dumps(strict, indent=2) + '\n')

    def test_mutable_status(self):
        label = widgets.Label('Required', theme.TYPE['small'], mono=True,
                              tracking=theme.STATE_TRACKING, upper=True)
        pill = StatusPill(label)
        window = self.window(pill.view, (150, 32))
        for dark in (False, True):
            theme.set_dark(dark)
            window.setAppearance_(theme.appearance_named(dark))
            for text in ('Required', 'Granted', 'Pending', 'gyjp'):
                label.upper = text != 'gyjp'
                label.set(text)
                label._render()
                self.fit_whole_points(window, pill.view)
                self.pair(text, dark, pill.view, label)

    def test_stretched_status(self):
        label = widgets.Label('Required', theme.TYPE['small'], mono=True,
                              tracking=theme.STATE_TRACKING, upper=True)
        pill = StatusPill(label)
        constraint = pill.view.heightAnchor().constraintEqualToConstant_(32)
        constraint.setActive_(True)
        window = self.window(pill.view, (150, 32))
        for dark in (False, True):
            theme.set_dark(dark)
            window.setAppearance_(theme.appearance_named(dark))
            label._render()
            for height in (32, 48):
                constraint.setConstant_(height)
                window.setContentSize_((150, height))
                self.pair(f'stretch{height}', dark, pill.view, label)

    def test_scope(self):
        section = SectionPanel('Permissions', 'This Mac')
        window = self.window(section.view, (400, 150))
        for dark in (False, True):
            theme.set_dark(dark)
            window.setAppearance_(theme.appearance_named(dark))
            section.scope._render()
            section.view.layoutSubtreeIfNeeded()
            self.pair('scope', dark, section.scope_chip, section.scope)

    def test_alpha(self):
        badge = widgets.AlphaBadge('beam')
        window = self.window(badge.view, badge.view.fittingSize())
        for dark in (False, True):
            theme.set_dark(dark)
            window.setAppearance_(theme.appearance_named(dark))
            badge.words._render()
            self.fit_whole_points(window, badge.view)
            self.pair('alpha', dark, badge.view, badge.words, border=2)

    def test_wrapped(self):
        label = widgets.Label('Ready to share one app with another computer', 13, wrap=True)
        pill = StatusPill(label)
        window = self.window(pill.view, (140, 100))
        for dark in (False, True):
            theme.set_dark(dark)
            window.setAppearance_(theme.appearance_named(dark))
            label._render()
            self.pair('wrapped', dark, pill.view, label)
