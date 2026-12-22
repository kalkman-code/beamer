"""Offscreen-only settings inspection; never activates or orders a window."""

import json
import math
import os
import objc
import statistics
import sys
import time
from pathlib import Path

from mac_app.tests.window_teardown import release_window  # before the app: its queued calls go through the guard
from mac_app.tests.test_window_geometry import offscreen_control_window as _control_window, kvm_bridge_app
import effects_overlay
import theme

AppKit = kvm_bridge_app.AppKit


def close_offscreen_control(control):
    from core import design_policy
    if not getattr(control, "__dict__", None):
        release_window(control)
        for lease in tuple(design_policy.SURFACES.reservations):
            design_policy.SURFACES.release(lease)
        return
    previews = getattr(control, "previews", None)
    if previews is not None:
        previews.stop()
    for clock_name in ("appearance_watch", "tile_hover"):
        clock = getattr(control, clock_name, None)
        if clock is not None:
            clock.stop()
    # A test may already have detached the content view in its own cleanup; the leases below
    # are released whether or not the canvases are still in the tree.
    window = getattr(control, "window", None)
    pending = [view for view in (window.contentView() if window is not None else None,) if view is not None]
    canvases = []
    while pending:
        view = pending.pop()
        if isinstance(view, effects_overlay.EffectsCanvas):
            canvases.append(view)
        pending.extend(view.subviews())
    for view in canvases:
        view.painter = None
        lease = getattr(view, "surface_lease", None)
        if lease is not None:
            design_policy.SURFACES.release(lease)
            view.surface_lease = None
        view.removeFromSuperview()
    release_window(control)
    for view in canvases:
        view.painter = None
        view.surface_lease = None
    for lease in tuple(design_policy.SURFACES.reservations):
        design_policy.SURFACES.release(lease)


def suspend_offscreen_previews(control):
    pending = [control.window.contentView()]
    while pending:
        view = pending.pop()
        if isinstance(view, effects_overlay.EffectsCanvas) and getattr(view, "painter", None) is not None:
            view._offscreen_painter = view.painter
            view.painter = None
        pending.extend(view.subviews())


class _ContentAlignmentCell(AppKit.NSTextFieldCell):
    def drawingRectForBounds_(self, bounds):
        view = self.controlView()
        if view is not None:
            original_bounds = self.geometry_original_bounds
            original_alignment = self.geometry_original_alignment
            return AppKit.NSMakeRect(
                original_alignment[0] + bounds.origin.x - original_bounds[0],
                original_alignment[1] + bounds.origin.y - original_bounds[1],
                original_alignment[2] + bounds.size.width - original_bounds[2],
                original_alignment[3] + bounds.size.height - original_bounds[3])
        return objc.super(_ContentAlignmentCell, self).drawingRectForBounds_(bounds)


def offscreen_control_window(*, paired=False, cleanup=None):
    with objc.autorelease_pool():
        control = _control_window(paired=paired, cleanup=cleanup)
        if cleanup is not None:
            cleanup(close_offscreen_control, control)
        suspend_offscreen_previews(control)
        if "UI_GEOMETRY_PAGES" in os.environ:
            from settings_ledger import CapabilitySection

            control._geometry_retained_sections = (
                control.page_sections,
                getattr(control, "design_sections", ()),
                getattr(control, "grouped_design_panels", {}),
            )

            control.page_sections = {page: list(sections)
                                     for page, sections in control.page_sections.items()}
            control.design_sections = [section for section in getattr(control, "design_sections", ())
                                       if isinstance(section, CapabilitySection)]
            control.grouped_design_panels = {}
            control._geometry_cell_adapters = []
            control._geometry_original_alignment_rects = {}
            adapted_views = set()

            def adapt_text_cells(view):
                # AppKit installs and lays out its own text cells inside native buttons.
                if isinstance(view, AppKit.NSButton):
                    return
                if (isinstance(view, AppKit.NSTextField) and not view.isEditable()
                        and id(view) not in adapted_views):
                    adapted_views.add(id(view))
                    original = view.cell()
                    bounds = view.bounds()
                    alignment = view.alignmentRectForFrame_(bounds)
                    control._geometry_original_alignment_rects[id(view)] = (
                        float(alignment.origin.x), float(alignment.origin.y),
                        float(alignment.size.width), float(alignment.size.height))
                    adapter = _ContentAlignmentCell.alloc().initTextCell_(original.stringValue())
                    adapter.geometry_original_bounds = (
                        float(bounds.origin.x), float(bounds.origin.y),
                        float(bounds.size.width), float(bounds.size.height))
                    adapter.geometry_original_alignment = (
                        float(alignment.origin.x), float(alignment.origin.y),
                        float(alignment.size.width), float(alignment.size.height))
                    adapter.setFont_(original.font())
                    adapter.setTextColor_(original.textColor())
                    adapter.setAlignment_(original.alignment())
                    adapter.setLineBreakMode_(original.lineBreakMode())
                    adapter.setWraps_(original.wraps())
                    adapter.setUsesSingleLineMode_(original.usesSingleLineMode())
                    adapter.setControlSize_(original.controlSize())
                    adapter.setEnabled_(original.isEnabled())
                    adapter.setEditable_(original.isEditable())
                    adapter.setSelectable_(original.isSelectable())
                    adapter.setDrawsBackground_(original.drawsBackground())
                    adapter.setBackgroundColor_(original.backgroundColor())
                    adapter.setBezeled_(original.isBezeled())
                    adapter.setBordered_(original.isBordered())
                    view.setCell_(adapter)
                    control._geometry_cell_adapters.append((view, original, adapter))
                for child in view.subviews():
                    adapt_text_cells(child)

            # Collection visits every page after fixture construction, so adapt each page after selection.
            for page in control.pages:
                control._select_page(page)
                suspend_offscreen_previews(control)
                settle(control.window)
                adapt_text_cells(control.pages[page].documentView())
        control._select_page("design")
        suspend_offscreen_previews(control)
        control.window.contentView().layoutSubtreeIfNeeded()
    return control


def settle(window):
    window.contentView().layoutSubtreeIfNeeded()
    window.contentView().layoutSubtreeIfNeeded()
    assert not window.isVisible()


def raster(view, size=None):
    import effects_overlay
    from Quartz import (
        CGBitmapContextCreate, CGBitmapContextCreateImage, CGContextFillRect,
        CGContextScaleCTM, CGContextSetFillColorWithColor, CGContextTranslateCTM,
        CGColorSpaceCreateWithName, kCGColorSpaceSRGB, kCGImageAlphaPremultipliedLast,
    )
    preview = view.current() if isinstance(view, __import__("previews").TileStack) else view
    if isinstance(preview, effects_overlay.EffectsCanvas):
        width, height = preview.bounds().size if size is None else size
        scale = 2
        context = CGBitmapContextCreate(
            None, round(width * scale), round(height * scale), 8, 0,
            CGColorSpaceCreateWithName(kCGColorSpaceSRGB), kCGImageAlphaPremultipliedLast)
        CGContextTranslateCTM(context, 0, height * scale)
        CGContextScaleCTM(context, scale, -scale)
        CGContextSetFillColorWithColor(context, theme.cg("ground"))
        CGContextFillRect(context, ((0, 0), (width, height)))
        painter = getattr(preview, "_offscreen_painter", None) or preview.painter
        painter(context, width, height)
        return theme.AppKit.NSBitmapImageRep.alloc().initWithCGImage_(CGBitmapContextCreateImage(context))

    rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    return rep


def rect_list(rect):
    return [rect.origin.x, rect.origin.y, rect.size.width, rect.size.height]


def capture(view):
    bounds = view.bounds()
    rep = view.bitmapImageRepForCachingDisplayInRect_(bounds)
    view.cacheDisplayInRect_toBitmapImageRep_(bounds, rep)
    return bytes(rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}))


def lit_pixels(view):
    rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    data = bytes(rep.bitmapData())
    channels = rep.samplesPerPixel()
    # Screens and pointer are neutral. Coloured pixels are the effect itself.
    count = 0
    for y in range(rep.pixelsHigh()):
        for x in range(rep.pixelsWide()):
            offset = y * rep.bytesPerRow() + x * channels
            pixel = data[offset:offset + 3]
            count += max(pixel) - min(pixel) > 35 and max(pixel) > 70
    return count


def tiles(control):
    """The stable catalogue/editor geometry, independent of the browsed effect."""
    # Measure in the flipped Design document view: design_browse is unflipped, so
    # right-column text wrapping grows it downward without moving top-aligned views.
    page = control.pages["design"].documentView()
    return {name: rect_list(view.convertRect_toView_(view.bounds(), page))
            for name, view in (("library", control.glow_style_select.view),
                               ("preview", control.design_preview))}


def view_frames(view, path="content"):
    result = {path: rect_list(view.frame())}
    for index, child in enumerate(view.subviews()):
        name = type(child).__name__.removeprefix("NSKVONotifying_")
        result.update(view_frames(child, f"{path}/{index}:{name}"))
    return result


def tile_measurements(control):
    return dict(frames=tiles(control), entries=len(control.glow_style_select.entries))


def panel_overflows(body):
    outside = []

    def inspect(view, panel, path):
        if view.isHidden():
            return
        if isinstance(view, AppKit.NSClipView):
            # A scroller clips its document's length by design; only a wider document overflows.
            document = view.documentView()
            if document is not None and document.frame().size.width > view.bounds().size.width + .5:
                outside.append(dict(path=path, frame=rect_list(document.frame()),
                                    panel=rect_list(view.bounds())))
            return
        is_label = isinstance(view, AppKit.NSTextField) and not view.isEditable()
        if is_label:
            # AppKit text frames can extend two points beyond their layout alignment rect.
            rect = view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), panel)
        else:
            rect = view.convertRect_toView_(view.bounds(), panel)
        if not AppKit.NSContainsRect(AppKit.NSInsetRect(panel.bounds(), -.5, -.5), rect):
            outside.append(dict(path=path, frame=rect_list(rect), panel=rect_list(panel.bounds())))
        if is_label:
            return
        for index, child in enumerate(view.subviews()):
            inspect(child, panel, f"{path}/{index}:{type(child).__name__}")

    for index, panel in enumerate(body.arrangedSubviews()[1:]):
        for child_index, child in enumerate(panel.subviews()):
            inspect(child, panel, f"panel-{index}/{child_index}:{type(child).__name__}")
    return outside


def interaction_measurements(control):
    def walk(view):
        yield view
        for child in view.subviews():
            yield from walk(child)

    control._select_page("design")
    scroll = control.pages["design"]
    controls = [view for view in walk(scroll) if isinstance(view, kvm_bridge_app.widgets.Pressable)]
    started = time.perf_counter()
    for _ in range(5):
        for view in controls:
            view.resetCursorRects()
    cursor_ms = (time.perf_counter() - started) * 1000
    clip = scroll.contentView()
    maximum = max(0, scroll.documentView().frame().size.height - clip.bounds().size.height)
    times = []
    for index in range(61):
        started = time.perf_counter()
        clip.scrollToPoint_((0, maximum * index / 60))
        scroll.reflectScrolledClipView_(clip)
        control.window.contentView().layoutSubtreeIfNeeded()
        times.append((time.perf_counter() - started) * 1000)
    return dict(controls=len(controls), cursor_reset_passes=5, cursor_reset_ms=cursor_ms,
                scroll_offsets=61, scroll_median_ms=statistics.median(times), scroll_max_ms=max(times),
                scroll_class=type(scroll).__name__, elasticity=scroll.verticalScrollElasticity(),
                predominant_axis=scroll.usesPredominantAxisScrolling(), scroller_style=scroll.scrollerStyle())


def resize_measurements(control):
    window = control.window
    frames = []
    changes_after_settling = []
    widths = list(range(760, 1901, 20)) + list(range(1900, 759, -20))
    try:
        for index, width in enumerate(widths):
            pair_before = [pair.orientation() for pair in control.side_by_side]
            started = time.perf_counter()
            window.setFrame_display_(((100000 + index, 100000 + index), (width, 800 + index % 7)), False)
            callback_ms = (time.perf_counter() - started) * 1000
            started = time.perf_counter()
            window.contentView().layoutSubtreeIfNeeded()
            layout_ms = (time.perf_counter() - started) * 1000
            first = view_frames(window.contentView())
            settle(window)
            later = view_frames(window.contentView())
            changed = [dict(path=path, before=frame, after=later.get(path))
                       for path, frame in first.items() if later.get(path) != frame]
            if changed:
                changes_after_settling.append(dict(index=index, views=changed))
            frames.append(dict(width=width, milliseconds=callback_ms + layout_ms,
                               callback_ms=callback_ms, layout_ms=layout_ms,
                               family_count=len(control.glow_style_select.groups), wide=control.wide,
                               pair_flips=[index for index, pair in enumerate(control.side_by_side)
                                           if pair.orientation() != pair_before[index]]))
    finally:
        assert not window.isVisible()
    origins = []
    for index in range(20):
        before = view_frames(window.contentView())
        started = time.perf_counter()
        window.setFrameOrigin_((100000 + index * 10, 100000))
        window.contentView().layoutSubtreeIfNeeded()
        origins.append((time.perf_counter() - started) * 1000)
        assert view_frames(window.contentView()) == before
    times = sorted(frame["milliseconds"] for frame in frames)
    return dict(frames=frames, median_ms=statistics.median(times), p95_ms=times[math.ceil(.95 * len(times)) - 1],
                max_ms=max(times), unsettled_frames=changes_after_settling,
                move_ms=origins, move_max_ms=max(origins))


def render_all(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    control = offscreen_control_window()
    control._select_page("design")
    control.glow_style_select.value = "beam"
    control._reflect()
    window = control.window
    report = []
    minimum = window.minSize()
    for width, height in [(760, 900), (900, 900), (1100, 900), (1400, 900), (1900, 900),
                          (int(minimum.width), int(minimum.height))]:
        window.setFrame_display_(((100000, 100000), (width, height)), False)
        settle(window)
        scroll = control.pages["design"]
        clip = scroll.contentView()
        page = scroll.documentView()
        body = page.subviews()[0]
        maximum = max(0, page.frame().size.height - clip.bounds().size.height)
        counts = {}
        saved = control.glow_style_select.value
        for value, _title, _detail in control.glow_style_select.entries:
            control.glow_style_select.value = value
            counts[value] = lit_pixels(control.design_preview)
        control.glow_style_select.value = saved
        for position, fraction in [("top", 0), ("middle", .5), ("bottom", 1)]:
            clip.scrollToPoint_((0, maximum * fraction))
            scroll.reflectScrolledClipView_(clip)
            settle(window)
            path = destination / f"design-{width}x{height}-{position}.png"
            path.write_bytes(capture(window.contentView()))
            content = window.contentView()
            footer = control.message_label.view.convertRect_toView_(
                control.message_label.view.bounds(), content)
            viewport = scroll.convertRect_toView_(scroll.bounds(), content)
            last = body.arrangedSubviews()[-1]
            last_rect = last.convertRect_toView_(last.bounds(), page)
            fields = {name: rect_list(view.convertRect_toView_(view.bounds(), view.superview()))
                      for name, view in (("length-row", control.length_row), ("size-row", control.size_row),
                                        ("length-options", control.length_select.view),
                                        ("size-options", control.size_select.view))}
            report.append(dict(path=str(path), window=rect_list(window.frame()),
                               position=position, scroll=rect_list(scroll.frame()),
                               document=rect_list(page.frame()), clip=rect_list(clip.bounds()),
                               grid=rect_list(control.crossing_styles_box.frame()),
                               tiles=tiles(control), geometry=tile_measurements(control), lit_pixels=counts,
                               fields=fields, footer=rect_list(footer),
                               panel_content_outside=panel_overflows(body),
                               viewport_footer_gap=viewport.origin.y - footer.origin.y - footer.size.height,
                               last_content_bottom_clearance=page.frame().size.height - last_rect.origin.y - last_rect.size.height,
                               modules=[rect_list(module.convertRect_toView_(module.bounds(), body))
                                        for module in body.arrangedSubviews()]))
    path = destination / "measurements.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    (destination / "resize-measurements.json").write_text(
        json.dumps(resize_measurements(control), indent=2) + "\n")
    (destination / "scroll-measurements.json").write_text(
        json.dumps(interaction_measurements(control), indent=2) + "\n")
    return report


if __name__ == "__main__":
    import sys
    records = render_all(sys.argv[1])
    for record in records:
        print(record["path"], "document", record["document"], "clip", record["clip"],
              "Beam lit", record["lit_pixels"]["beam"], flush=True)


sys.modules.setdefault("design_offscreen", sys.modules[__name__])
sys.modules.setdefault("mac_app.tests.design_offscreen", sys.modules[__name__])
