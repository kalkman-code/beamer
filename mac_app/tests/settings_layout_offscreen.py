"""Synthetic, unordered AppKit layout measurements and density-controlled renders."""
import json
from pathlib import Path
from unittest import mock

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, rect_list, settle
from mac_app.tests.test_settings_layout_acceptance import frame_in, walk
import theme


def render(view, density, path=None):
    width, height = view.bounds().size
    bitmap = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, round(width * density), round(height * density), 8, 4, True, False,
        AppKit.NSDeviceRGBColorSpace, 0, 0)
    bitmap.setSize_((width, height))
    context = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
    AppKit.NSGraphicsContext.saveGraphicsState()
    try:
        AppKit.NSGraphicsContext.setCurrentContext_(context)
        theme.colour("ground").setFill()
        AppKit.NSRectFill(((0, 0), (bitmap.pixelsWide(), bitmap.pixelsHigh())))
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()
    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), bitmap)
    if path is not None:
        bitmap.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(str(path), True)
    return bitmap


def measure(control, key):
    scroll = control.pages[key]
    page = scroll.documentView()
    body = page.subviews()[0]
    children = []
    fields = []
    for child in walk(body):
        owner = getattr(child, "field_owner", None)
        if owner is not None and owner.caption is not None:
            selector = getattr(owner.control, "segmented_owner", None)
            fields.append(dict(caption=owner.caption, frame=rect_list(frame_in(child, body)),
                               control=rect_list(frame_in(owner.control, body)),
                               selector=dict(cap=selector.cap, available=selector.available_width,
                                             columns=selector.layout_columns)
                               if selector is not None else None))
        rect = frame_in(child, body)
        if rect.origin.x < -1 or rect.origin.x + rect.size.width > body.bounds().size.width + 1:
            children.append(dict(kind=type(child).__name__, text=str(child.stringValue()) if isinstance(child, AppKit.NSTextField) else str(child.accessibilityLabel()),
                                 rect=rect_list(rect), parent=type(child.superview()).__name__))
    return dict(page=key, frame=rect_list(control.window.frame()), sidebar=rect_list(control.sidebar.view.frame()),
                viewport=rect_list(scroll.contentView().bounds()), document=rect_list(page.frame()),
                scrollbar=dict(vertical=bool(scroll.hasVerticalScroller()),
                               horizontal=bool(scroll.hasHorizontalScroller()),
                               style=int(scroll.scrollerStyle()),
                               overlay=scroll.scrollerStyle() == AppKit.NSScrollerStyleOverlay,
                               legacy=scroll.scrollerStyle() == AppKit.NSScrollerStyleLegacy,
                               autohides=bool(scroll.autohidesScrollers()),
                               visible=not bool(scroll.verticalScroller().isHidden()),
                               alpha=scroll.verticalScroller().alphaValue(),
                               knob_proportion=scroll.verticalScroller().knobProportion()),
                column=rect_list(body.frame()), sections=[rect_list(frame_in(child, body)) for child in body.arrangedSubviews() if not child.isHidden()],
                overflows=children, font=str(theme.font(theme.TYPE['body']).fontName()),
                fields=fields,
                controls={name: rect_list(frame_in(getattr(control, name).view, body)) for name in
                          ('length_select', 'size_select', 'appearance_select', 'tick_steps_select', 'style_for_select', 'effect_method_select', 'follow_select') if key == 'design'})


def render_all(destination, dark=True):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    theme.init_fonts()
    with mock.patch.object(theme, 'system_dark', return_value=dark):
        control = offscreen_control_window()
    control.glow_style_select.value = 'flint'
    control._reflect()
    records = []
    for width in (320, 640, 900, 1440, 1920):
        for key in control.pages:
            control._select_page(key)
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for _ in range(3):
                settle(control.window)
            scroll = control.pages[key]
            clip = scroll.contentView()
            page = scroll.documentView()
            record = measure(control, key)
            maximum = max(0, page.bounds().size.height - clip.bounds().size.height)
            for position, fraction in (('top', 0), ('middle', .5), ('bottom', 1)):
                clip.scrollToPoint_((0, maximum * fraction))
                scroll.reflectScrolledClipView_(clip)
                settle(control.window)
                for density in (1, 2):
                    render(control.window.contentView(), density, destination / f'{key}-{width}-{density}x-{position}.png')
            for density in (1, 2):
                render(page, density, destination / f'{key}-{width}-{density}x-document.png')
            records.append(record)
            print(key, width, 'actual', record['frame'][2], 'column', record['column'], 'overflows', record['overflows'], flush=True)
    (destination / 'measurements.json').write_text(json.dumps(records, indent=2) + '\n')


def render_sidebar(destination, width, height):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    theme.init_fonts()
    control = offscreen_control_window()
    window = control.window
    window.setFrame_display_(((100000, 100000), (width, height)), False)
    settle(window)
    sidebar = control.sidebar
    path = destination / 'sidebar-window.png'
    render(window.contentView(), 2, path)
    rows = {key: rect_list(frame_in(values[1], sidebar.view))
            for key, values in sidebar.rows.items()}
    record = dict(requested=[width, height], actual=rect_list(window.frame()),
                  sidebar=rect_list(sidebar.view.frame()), rows=rows,
                  footer=rect_list(frame_in(sidebar.footer_words.view, sidebar.view)),
                  render=str(path))
    (destination / 'sidebar-measurements.json').write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps(record))


def render_settings_pages(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    theme.init_fonts()
    with mock.patch.object(theme, 'system_dark', return_value=True):
        control = offscreen_control_window()
    control.glow_style_select.value = 'flint'
    control._reflect()
    records = []
    for width, height in ((640, 540), (900, 640)):
        for key in control.pages:
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            control._select_page(key)
            if key == "design":
                next(section for section in control.design_sections
                     if section.key == "appearance").set_open(True)
            settle(control.window)
            scroll = control.pages[key]
            page = scroll.documentView()
            record = measure(control, key)
            for position, fraction in (('top', 0), ('bottom', 1)):
                maximum = max(0, page.bounds().size.height - scroll.contentView().bounds().size.height)
                scroll.contentView().scrollToPoint_((0, maximum * fraction))
                scroll.reflectScrolledClipView_(scroll.contentView())
                settle(control.window)
                render(control.window.contentView(), 2,
                       destination / f'{key}-{width}x{height}-{position}.png')
            render(page, 2, destination / f'{key}-{width}x{height}-document.png')
            records.append(dict(**record, requested=[width, height],
                                document_height=page.bounds().size.height,
                                viewport_height=scroll.contentView().bounds().size.height))
            print(key, width, height, 'document', page.bounds().size.height, flush=True)
    (destination / 'measurements.json').write_text(json.dumps(records, indent=2) + '\n')


if __name__ == '__main__':
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == '--settings-pages':
        render_settings_pages(sys.argv[2])
    elif len(sys.argv) == 5 and sys.argv[1] == '--sidebar':
        render_sidebar(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    else:
        for dark, name in ((True, 'dark'), (False, 'light')):
            render_all(Path(sys.argv[1]) / name, dark)
