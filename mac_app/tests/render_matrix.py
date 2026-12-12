"""Synthetic settings review views; no window is ordered or activated."""

import json
from pathlib import Path
import sys

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
from mac_app.tests.settings_layout_offscreen import render, rect_list
import theme


def main(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    theme.init_fonts()
    control = offscreen_control_window(paired=True)
    records = []
    try:
        for width in (640, 900, 1440):
            control.window.setFrame_display_(((100000, 100000), (width, 800)), False)
            for page in ('app', 'parity'):
                control._select_page(page)
                settle(control.window)
                scroll = control.pages[page]
                document = scroll.documentView()
                maximum = max(0, document.bounds().size.height - scroll.contentView().bounds().size.height)
                top, bottom = (0, maximum) if document.isFlipped() else (maximum, 0)
                scroll.contentView().scrollToPoint_((0, top))
                scroll.reflectScrolledClipView_(scroll.contentView())
                settle(control.window)
                render(control.window.contentView(), 2, destination / f'{page}-{width}-top.png')
                render(document, 2, destination / f'{page}-{width}-document.png')
                clip = scroll.contentView()
                clip.scrollToPoint_((0, bottom))
                scroll.reflectScrolledClipView_(clip)
                settle(control.window)
                render(control.window.contentView(), 2, destination / f'{page}-{width}-bottom.png')
                records.append(dict(page=page, requested_width=width,
                                    window=rect_list(control.window.frame()),
                                    body=rect_list(control.page_bodies[page].frame()),
                                    table=rect_list(control.systems_comparison.view.frame()),
                                    visible=bool(control.window.isVisible())))
        (destination / 'measurements.json').write_text(json.dumps(records, indent=2) + '\n')
        print(json.dumps(records))
    finally:
        control.previews.stop()
        control.window.close()


if __name__ == '__main__':
    main(sys.argv[1])
