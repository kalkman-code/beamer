"""Measure the shared Design preview and standalone tile widgets without ordering a window."""

import math
import unittest
from types import SimpleNamespace
from unittest import mock

from core import effects
from mac_app.tests.design_offscreen import (
    close_offscreen_control, kvm_bridge_app, offscreen_control_window, raster, settle, tiles,
)
import theme
import AppKit
widgets = kvm_bridge_app.widgets
import Quartz


def relative_luminance(rgb):
    linear = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in (c / 255 for c in rgb)]
    return sum(x * weight for x, weight in zip(linear, (.2126, .7152, .0722)))


def picture_metrics(preview, scale, size=None):
    """Contrast and coverage in the real minimum-width preview, excluding screens and pointer."""
    import previews
    import effects_overlay

    if isinstance(preview, previews.TileStack):
        preview = preview.current()
    width, height = preview.bounds().size if size is None else size
    ground = tuple(round(channel * 255) for channel in theme.rgb(theme.T["ground"]))

    def paint():
        context = Quartz.CGBitmapContextCreate(
            None, round(width * scale), round(height * scale), 8, 0,
            Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB), Quartz.kCGImageAlphaPremultipliedLast)
        Quartz.CGContextTranslateCTM(context, 0, height * scale)
        Quartz.CGContextScaleCTM(context, scale, -scale)
        Quartz.CGContextSetFillColorWithColor(context, theme.cg("ground"))
        Quartz.CGContextFillRect(context, ((0, 0), (width, height)))
        painter = getattr(preview, "_offscreen_painter", None) or preview.painter
        painter(context, width, height)
        return theme.AppKit.NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(context))

    rep = paint()
    original = effects_overlay.draw_scene

    def without_marks(cg, ctx, scene, *args, **kwargs):
        return original(cg, ctx, dict(scene, pens=[]), *args, **kwargs)

    with mock.patch.object(effects_overlay, "draw_scene", without_marks):
        baseline = paint()
    data, before = bytes(rep.bitmapData()), bytes(baseline.bitmapData())
    row, channels = rep.bytesPerRow(), rep.samplesPerPixel()
    ground_lum = relative_luminance(ground)
    ratios = []
    for y in range(rep.pixelsHigh()):
        for x in range(rep.pixelsWide()):
            offset = y * row + x * channels
            rgb = tuple(data[offset:offset + 3])
            if max(abs(a - b) for a, b in zip(rgb, before[offset:offset + 3])) > 3:
                lum = relative_luminance(rgb)
                ratios.append((max(lum, ground_lum) + .05) / (min(lum, ground_lum) + .05))
    ratios.sort()
    contrast = ratios[min(len(ratios) - 1, math.ceil(.9 * len(ratios)) - 1)] if ratios else 1.0
    return contrast, len(ratios) / max(1, rep.pixelsWide() * rep.pixelsHigh())


def luminance(colour):
    colour = colour.colorUsingColorSpace_(theme.AppKit.NSColorSpace.deviceRGBColorSpace())
    rgb = [colour.redComponent(), colour.greenComponent(), colour.blueComponent()]
    linear = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in rgb]
    return sum(x * weight for x, weight in zip(linear, (.2126, .7152, .0722)))


class DesignTileMeasurements(unittest.TestCase):
    def test_offscreen_teardown_disables_deferred_preview_draws(self):
        from core import design_policy
        import effects_overlay

        control = offscreen_control_window(cleanup=self.addCleanup)
        pending = [control.window.contentView()]
        canvases = []
        while pending:
            view = pending.pop()
            if isinstance(view, effects_overlay.EffectsCanvas):
                canvases.append(view)
            pending.extend(view.subviews())
        self.assertTrue(canvases)
        self.assertTrue(all(view.painter is None for view in canvases))
        control.appearance_watch.stop()

        close_offscreen_control(control)

        self.assertTrue(all(view.painter is None and view.surface_lease is None for view in canvases))
        self.assertEqual(design_policy.SURFACES.used, 0)

    def test_keyboard_mouse_sidebar_label_fits_at_minimum_width(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        settle(control.window)
        _name, _row, _icon, words, _bar, _dot = control.sidebar.rows["features"]
        measured = words.view.attributedStringValue().size().width
        self.assertLessEqual(measured, words.view.frame().size.width + 1)

    def test_playback_sliders_and_follow_choice_use_the_design_column(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        playback = control.grouped_design_anchors["playback"][1]
        for width, height, slider_min, follow_min in ((640, 540, 260, 400), (1227, 1333, 140, 340)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            settle(control.window)
            with self.subTest(window=(width, height)):
                column_width = playback.bounds().size.width
                self.assertGreater(control.length_select.view.frame().size.width, slider_min)
                self.assertGreater(control.size_select.view.frame().size.width, slider_min)
                self.assertAlmostEqual(control.length_select.view.frame().size.width,
                                       control.size_select.view.frame().size.width, delta=1)
                control._refresh_design_follow()
                settle(control.window)
                self.assertGreaterEqual(control.follow_select.view.frame().size.width, follow_min)
                self.assertAlmostEqual(control.follow_select.view.frame().size.width, column_width, delta=1)

    def test_edge_placement_hides_the_notch_control_well(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        playback = control.grouped_design_anchors["playback"][1]
        self.assertTrue(control.notch_row.isDescendantOf_(playback))
        control._place_picked("notch")
        settle(control.window)
        self.assertFalse(control.notch_row.isHidden())
        control._place_picked("edge")
        settle(control.window)
        self.assertTrue(control.notch_row.isHidden())

    def test_notch_disabled_hint_uses_warning_ink(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control._place_picked("notch")
        self.assertFalse(control.place_note.view.isHidden())
        self.assertEqual(control.place_note.ink, "amber")
        control._place_picked("edge")
        self.assertTrue(control.place_note.view.isHidden())

    def test_style_tiles_keep_design_height_at_minimum_and_large_sizes(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        for width, height in ((640, 540), (1227, 1333)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            settle(control.window)
            library = control.glow_style_select
            library.arrange(library.grid.bounds().size.width)
            for key, (cell, caption) in library.cells.items():
                preview = library.previews[key]
                star = library.favourite_cells[key]
                text = caption.view.alignmentRectForFrame_(caption.view.frame())
                with self.subTest(window=(width, height), style=key):
                    self.assertGreaterEqual(cell.frame().size.height, 42)
                    self.assertGreaterEqual(caption.view.frame().size.height, 16)
                    self.assertGreaterEqual(preview.frame().size.width, 32)
                    self.assertGreaterEqual(preview.frame().size.height, 32)
                    self.assertLessEqual(AppKit.NSMaxX(preview.frame()), text.origin.x)
                    self.assertLessEqual(AppKit.NSMaxX(text), star.frame().origin.x + .5)

    def test_style_titles_keep_an_inset_under_their_previews(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        for width, height in ((640, 540), (1227, 1333)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            settle(control.window)
            library = control.glow_style_select
            library.arrange(library.grid.bounds().size.width)
            for key, (cell, caption) in library.cells.items():
                # The caption is pinned 12px in by its alignment rect; the label frame bleeds 2px past it.
                text = caption.view.alignmentRectForFrame_(caption.view.frame())
                with self.subTest(window=(width, height), style=key):
                    self.assertGreaterEqual(text.origin.x, 12)
                    # Tile widths are fractional, so the right gap can round a third of a point short.
                    self.assertGreaterEqual(cell.bounds().size.width - AppKit.NSMaxX(text), 12 - .5)

    def test_family_rows_balance_at_minimum_and_large_widths(self):
        import effect_library

        groups = [(f"Family {index}", [(f"effect_{index}", f"Family {index}", "Quiet")])
                  for index in range(7)]
        library = effect_library.EffectLibrary(groups)
        names = list(library.family_cards)
        for width in (480, 1227):
            for count in (5, 7):
                with self.subTest(width=width, count=count):
                    library.visible_families = names[:count]
                    library.arrange(width)
                    row_sizes = {}
                    for name in library.visible_families:
                        y = round(library.family_cards[name]["view"].frame().origin.y, 1)
                        row_sizes[y] = row_sizes.get(y, 0) + 1
                    self.assertGreaterEqual(min(row_sizes.values()), 2)

    def test_style_sections_share_a_four_column_ceiling(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        library = control.glow_style_select
        # Stacked at 640 (full single column -> 3 cols), side-by-side at 1227 (left column -> 2 cols).
        for width, expected in ((640, 3), (1227, 2)):
            control.window.setFrame_display_(((100000, 100000), (width, 1333)), False)
            settle(control.window)
            library.arrange(library.grid.bounds().size.width)
            self.assertEqual(library.columns, expected)
        for grid_width in (700, 1200):
            library.arrange(grid_width)
            self.assertEqual(library.columns, 4)

    def test_selected_notch_preview_uses_the_effect_fitted_camera(self):
        import previews

        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._place_picked("notch")
        control.style_for_select.value = "crossing"
        preview = previews.library_still(control)
        preview.setFrame_(((0, 0), (320, 360)))
        with mock.patch.object(previews.effects_overlay, "draw_scene") as draw, \
                mock.patch.object(previews, "_paint_classic_notch"):
            preview.painter(None, 320, 360)
        crop = draw.call_args.kwargs["crop"]
        effect = control._displayed_effect()
        base = effects.still_view(effect, "notch", control.size_select.value,
                                  control.length_select.numeric_value(),
                                  control.size_select.numeric_value(), resting=True)
        # library_still expands the fitted still_view symmetrically to fill the canvas aspect ratio.
        x, y, crop_width, crop_height = base
        extra_width = max(0, crop_height * 320 / 360 - crop_width)
        extra_height = max(0, crop_width * 360 / 320 - crop_height)
        expected = (x - extra_width / 2, y - extra_height / 2,
                    crop_width + extra_width, crop_height + extra_height)
        self.assertEqual(crop, expected)
        self.assertLess(crop[2], effects.preview_size("notch")[0] * 1.5)

    def test_classic_notch_still_shows_the_after_crossing_effect(self):
        import previews

        self.assertGreaterEqual(previews.CLASSIC_NOTCH_STILL, effects._P_CROSS + 0.2)

    def test_classic_notch_glow_and_beam_have_distinct_visible_frames(self):
        import previews

        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._place_picked("notch")
        control.style_for_select.value = "crossing"
        preview = previews.library_still(control)
        preview.setFrame_(((0, 0), (320, 360)))
        frames = {}
        for effect in ("glow", "beam"):
            control.glow_style_select.cells[effect][0].press()
            rep = raster(preview)
            data = bytes(rep.bitmapData())
            frames[effect] = data
            channels = rep.samplesPerPixel()
            stride = rep.bytesPerRow()
            coloured = sum(
                max(data[offset:offset + 3]) - min(data[offset:offset + 3]) > 35
                for y in range(rep.pixelsHigh())
                for offset in range(y * stride, y * stride + rep.pixelsWide() * channels, channels))
            self.assertGreater(coloured, 24, effect)
        self.assertNotEqual(frames["glow"], frames["beam"])

    def test_notch_effects_paint_over_the_hardware_cutout(self):
        import effects_overlay

        events = []

        class Quartz:
            kCGPathFillStroke = 0

            def __getattr__(self, name):
                if name.startswith("CGContext"):
                    return lambda *_args: None
                if name == "CGPathCreateWithRoundedRect":
                    return lambda *_args: events.append("notch") or object()
                if name.startswith("kCG"):
                    return 0
                raise AttributeError(name)

        for style in ("lightning_hop", "circuit_run", "dissolve"):
            with self.subTest(style=style):
                scene = effects.preview_scene(effects.preview_effect(style), effects.still_time(style, "notch"),
                                              "notch", ("#50c8f0", "#ee72bf"), dark=False)
                self.assertTrue(scene["pens"])
                scene["pointer"] = None
                events.clear()
                with mock.patch.object(effects_overlay, "_monitor_path", return_value=object()), \
                        mock.patch.object(effects_overlay, "replay",
                                          side_effect=lambda *_args: events.append("effect")):
                    effects_overlay.draw_scene(Quartz(), object(), scene, 320, 360, "notch", False)
                self.assertLess(events.index("notch"), events.index("effect"))

    def test_family_favourite_control_has_a_visible_label(self):
        import effect_library

        library = effect_library.EffectLibrary([("Family", [("quiet", "Quiet effect", "Quiet")])])
        item = next(iter(library.family_cards.values()))
        self.assertEqual(item["favourite_label"].text, "Favourite")

    def test_tile_favourite_mark_is_a_clear_outline_star(self):
        import design_studio

        path = mock.Mock()
        colour = mock.Mock()
        with mock.patch.object(design_studio.AppKit, "NSBezierPath",
                               SimpleNamespace(bezierPath=mock.Mock(return_value=path))), \
                mock.patch.object(design_studio.theme, "colour", return_value=colour):
            tick = design_studio._FavouriteTick.alloc().init()
            tick.checked = False
            tick.drawRect_(None)
        path.setLineWidth_.assert_called_once_with(2.5)

    def test_family_cards_show_their_effect_on_edge_and_notch(self):
        self.addCleanup(theme.set_dark, theme.is_dark())
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._apply_appearance("light")
        cards = control.glow_style_select.previews
        self.assertGreater(len(cards), 10)
        settle(control.window)

        for place in ("edge", "notch"):
            control._place_picked(place)
            frames = {}
            for name, preview in cards.items():
                with self.subTest(place=place, style=name):
                    preview.setNeedsDisplay_(True)
                    # Compare full-size 2:1 specimen rasters; separate geometry tests cover the 32x32 mounts.
                    rep = raster(preview, (160, 80))
                    data = bytes(rep.bitmapData())
                    channels = rep.samplesPerPixel()
                    stride = rep.bytesPerRow()
                    pixels = [data[offset:offset + 3]
                              for y in range(rep.pixelsHigh())
                              for offset in range(y * stride, y * stride + rep.pixelsWide() * channels, channels)]
                    green = sum(g > max(r, b) + 55 for r, g, b in pixels)
                    self.assertLess(green, len(pixels) * .25)
                    effect_pixels = sum(max(pixel) - min(pixel) > 35 and max(pixel) > 70 for pixel in pixels)
                    self.assertGreater(effect_pixels, 5)
                    if place == "notch" and name in (
                            "beam", "lightning_hop", "circuit_run", "dissolve"):
                        coverage = effect_pixels / len(pixels)
                        self.assertGreater(coverage, .03 if name == "beam" else .001, name)
                        if name in ("lightning_hop", "circuit_run", "dissolve"):
                            self.assertLess(coverage, .08, name)
                    frames[name] = b"".join(pixels)
            if place == "edge":
                self.assertEqual(len(set(frames.values())), len(cards))

    def test_sparse_notch_effects_do_not_expand_the_hardware_slab(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._place_picked("notch")
        cards = control.glow_style_select.previews
        previous = theme.is_dark()
        theme.set_dark(False)
        try:
            for name in ("lightning_hop", "circuit_run", "dissolve"):
                preview = cards[name]
                if hasattr(preview, "current"):
                    preview = preview.current()
                rep = raster(preview)
                data = bytes(rep.bitmapData())
                channels, stride = rep.samplesPerPixel(), rep.bytesPerRow()
                longest_dark_run = effect_pixels = 0
                for y in range(rep.pixelsHigh()):
                    run = 0
                    for x in range(rep.pixelsWide()):
                        offset = y * stride + x * channels
                        pixel = data[offset:offset + 3]
                        run = run + 1 if max(pixel) < 24 else 0
                        longest_dark_run = max(longest_dark_run, run)
                        effect_pixels += max(pixel) - min(pixel) > 35 and max(pixel) > 70
                with self.subTest(style=name):
                    self.assertLess(longest_dark_run / rep.pixelsWide(), 0.45)
                    coverage = effect_pixels / (rep.pixelsWide() * rep.pixelsHigh())
                    self.assertGreater(coverage, .0003)
                    self.assertLess(coverage, .08)
        finally:
            theme.set_dark(previous)

    def test_shuffle_styles_removes_a_legacy_style_pool_limit(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control.controller.cfg.crossing["surprise_style_pool"] = "selected"
        control.shuffle_styles_switch.value = True
        control._changed()
        del control._apply_settings
        control._flush()
        saved = control.settings_store.save.call_args.args[0]
        self.assertEqual(saved["crossing"]["surprise_style_pool"], "all")

    def test_still_time_is_inside_the_loop_and_deterministic(self):
        first = effects.still_time("beam", "edge")
        self.assertGreaterEqual(first, 0)
        self.assertLess(first, effects.PREVIEW_LOOP_S)
        self.assertEqual(first, effects.still_time("beam", "edge"))
        switch = effects.still_time("aperture", "switch")
        self.assertGreaterEqual(switch, 0)
        self.assertLess(switch, effects.SWITCH_LOOP_S)
        self.assertEqual(switch, effects.still_time("aperture", "switch"))

    def test_library_previews_reach_contrast_and_coverage_in_both_appearances_and_scales(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control._select_page("design")
        control.window.setFrame_display_(((100000, 100000), (640, 640)), False)
        settle(control.window)
        previous = theme.is_dark()
        try:
            for appearance in ("dark", "light"):
                control._apply_appearance(appearance)
                for family, choices in (("crossing", control.glow_style_select),
                                        ("switch", control.switch_style_select)):
                    control.style_for_select.value = family if family == "switch" else "crossing"
                    control.landing_box.value = True
                    control._reflect()
                    settle(control.window)
                    self.assertTrue(choices.entries)
                    for style, _title, _detail in choices.entries:
                        choices.value = style
                        from core import effect_gallery
                        preview = choices.previews[effect_gallery.family_id(style)]
                        preview.playing_since = None
                        for scale in (1, 2):
                            # Measure at the 2:1 specimen floor (124x62); compact 32x32 thumbnails
                            # letterbox the 2:1 scene into 32x16 for row-icon scannability.
                            contrast, coverage = picture_metrics(preview, scale, size=(124, 62))
                            with self.subTest(family=family, style=style, appearance=appearance, scale=scale,
                                              canvas=(124, 62)):
                                with self.subTest(metric="contrast", measured=contrast):
                                    self.assertGreaterEqual(contrast, 3.0)
                                floor = {("switch", "rule"): .005, ("crossing", "flint"): .004}.get((family, style), .01)
                                with self.subTest(metric="coverage", measured=coverage):
                                    self.assertGreaterEqual(coverage, floor)
        finally:
            theme.set_dark(previous)

    def test_hover_background_brightens_in_both_appearances(self):
        kvm_bridge_app.AppKit.NSApplication.sharedApplication()
        tile = widgets.pressable(lambda: None, "ground", "rule", theme.RADIUS["segment"])
        tile.tile_selected = False
        tile.tile_hovered = False
        previous = theme.is_dark()
        try:
            for dark in (True, False):
                theme.set_dark(dark)
                tile.set_tile_state(selected=False, hovered=False)
                rest = theme.AppKit.NSColor.colorWithCGColor_(tile.layer().backgroundColor())
                tile.set_tile_state(hovered=True)
                hovered = theme.AppKit.NSColor.colorWithCGColor_(tile.layer().backgroundColor())
                with self.subTest(dark=dark):
                    self.assertGreater(luminance(hovered), luminance(rest))
                theme.set_dark(not dark)
                theme.repaint(tile)
                switched = theme.AppKit.NSColor.colorWithCGColor_(tile.layer().backgroundColor())
                border = theme.AppKit.NSColor.colorWithCGColor_(tile.layer().borderColor())
                with self.subTest(switched_to_dark=not dark):
                    self.assertGreater(luminance(switched), luminance(theme.colour("ground")))
                    self.assertAlmostEqual(border.alphaComponent(), .18)
        finally:
            theme.set_dark(previous)

    def test_widget_hover_has_no_accent_and_selection_has_thicker_ring(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        choices = control.glow_style_select
        tile = choices.cells["glow"][0]
        swatch = widgets.box(fill="signal")
        swatch.setFrame_(((-2048, -2048), (8, 8)))
        control.window.contentView().addSubview_(swatch)
        self.addCleanup(swatch.removeFromSuperview)

        def rim_pixels(signal):
            rep = raster(tile)
            width = rep.pixelsWide()
            scale = control.window.backingScaleFactor()
            stride, samples = rep.bytesPerRow(), rep.samplesPerPixel()
            data = bytes(rep.bitmapData())
            pixels = set()
            for y in range(round(16 * scale)):
                for x in range(width // 4, 3 * width // 4):
                    offset = y * stride + x * samples
                    if max(abs(a - b) for a, b in zip(data[offset:offset + 3], signal)) <= 10:
                        pixels.add((x, y))
            return pixels, width // 2, scale

        for appearance in ("light", "dark"):
            with self.subTest(appearance=appearance):
                control._apply_appearance(appearance)
                choices.value = "beam"
                tile.set_tile_state(selected=False, hovered=True)
                settle(control.window)
                # AppKit rasterises both views into the same display colour space.
                reference = raster(swatch)
                offset = (reference.pixelsHigh() // 2 * reference.bytesPerRow()
                          + reference.pixelsWide() // 2 * reference.samplesPerPixel())
                signal = bytes(reference.bitmapData())[offset:offset + 3]
                self.assertTrue(Quartz.CGColorEqualToColor(
                    tile.layer().borderColor(), theme.cg("ink", .18)))
                self.assertFalse(rim_pixels(signal)[0])
                tile.press()
                settle(control.window)
                self.assertEqual(choices.value, "glow")
                pixels, middle, scale = rim_pixels(signal)
                thickness = sum(x == middle for x, _y in pixels)
                self.assertGreaterEqual(thickness / scale, 2, f"selected ring: {thickness} pixels")

    def test_selected_badge_is_a_signal_circle_with_ground_check_on_the_name_line(self):
        kvm_bridge_app.AppKit.NSApplication.sharedApplication()
        Quartz = kvm_bridge_app.Quartz
        previous = theme.is_dark()
        try:
            for dark in (True, False):
                theme.set_dark(dark)
                tile = widgets.pressable(lambda: None, "ground", "rule", theme.RADIUS["segment"])
                tile.setFrame_(((0, 0), (80, 48)))
                tile.add_selection_mark()
                tile.show_selection_mark(True)
                tile.layout()
                rep = raster(tile)
                self.assertFalse(tile.selection_mark.isHidden())
                self.assertFalse(tile.selection_check.isHidden())
                self.assertTrue(Quartz.CGColorEqualToColor(tile.selection_mark.fillColor(), theme.cg("signal")))
                self.assertTrue(Quartz.CGColorEqualToColor(tile.selection_check.strokeColor(), theme.cg("ground")))
                self.assertEqual(tile.selection_check.lineWidth(), 2)
                self.assertEqual(tile.selection_mark.bounds().size.width, 16)
                data = bytes(rep.bitmapData())
                channels = rep.samplesPerPixel()
                near_signal = sum(max(data[offset:offset + 3]) - min(data[offset:offset + 3]) > 70
                                  and data[offset + 2] > data[offset] + 50
                                  for offset in range(0, len(data), channels))
                with self.subTest(dark=dark):
                    self.assertGreater(near_signal, 80)
        finally:
            theme.set_dark(previous)

    def test_design_badge_sits_before_the_indented_name_below_the_preview(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        host = control.window.contentView()
        preview = widgets.box()
        choices = widgets.ChoiceTiles([("sample", "Sample", "Detail", preview)],
                                      vertical=True, responsive=True)
        host.addSubview_(choices.view)
        kvm_bridge_app.AppKit.NSLayoutConstraint.activateConstraints_([
            choices.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            choices.view.bottomAnchor().constraintEqualToAnchor_(host.bottomAnchor()),
            choices.view.widthAnchor().constraintEqualToConstant_(152),
        ])
        choices.value = "sample"
        settle(control.window)
        tile = choices.tiles[0][1]
        mark = tile.selection_mark.frame()
        name = tile.tile_content.name.view.frame()
        preview = tile.tile_content.preview.frame()
        self.assertAlmostEqual(mark.origin.x + mark.size.width + 6, name.origin.x, delta=1)
        self.assertAlmostEqual(mark.origin.y + mark.size.height / 2,
                               name.origin.y + name.size.height / 2, delta=1)
        # The tile is unflipped: below the preview is a lower y.
        self.assertLess(mark.origin.y + mark.size.height, preview.origin.y)

    def test_gallery_filter_is_mounted_and_secondary_ink_has_readable_contrast(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        for choices in (control.glow_style_select, control.switch_style_select):
            self.assertTrue(choices.filter.view.isDescendantOf_(control.pages["design"].documentView()))
            self.assertEqual(choices.filter.value, "all")
        self.addCleanup(theme.set_dark, theme.is_dark())
        for dark in (True, False):
            theme.set_dark(dark)
            a, b = sorted((luminance(theme.colour("ink_2")), luminance(theme.colour("panel"))))
            self.assertGreaterEqual((b + .05) / (a + .05), 4.5)

    def test_geometry_is_unchanged_by_replay_or_selection_at_every_width(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control._select_page("design")
        for width in (900, 1200, 1500, 1900):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            baseline = tiles(control)
            with mock.patch("previews.on_screen", return_value=True), \
                    mock.patch("previews.FrameClock"):
                control._preview_hover.entered()
                settle(control.window)
                self.assertEqual(tiles(control), baseline)
                control._preview_hover.exited()
            control.glow_style_select.cells["beam"][0].press()
            settle(control.window)
            self.assertEqual(tiles(control), baseline)


if __name__ == "__main__":
    unittest.main()
