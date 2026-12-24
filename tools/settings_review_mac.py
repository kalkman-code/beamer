"""Render every native settings page without ordering or activating a window."""

from tools import keychain_guard  # noqa: F401
import argparse
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('destination', type=Path)
    parser.add_argument('--bundle', type=Path)
    args = parser.parse_args()
    if args.bundle:
        from tools.installed_mac_harness import install
        bundle = install(args.bundle)
        bundle_identity = bundle.identity()
    from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
    from mac_app.tests.settings_layout_offscreen import render, rect_list
    import kvm_bridge_app
    import theme

    args.destination.mkdir(parents=True, exist_ok=True)
    theme.init_fonts()
    control = offscreen_control_window(paired=True)
    records = []
    try:
        for dark in (False, True):
            control._apply_appearance('dark' if dark else 'light')
            for width in (640, 900, 1440):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                for page in control.pages:
                    control._select_page(page)
                    settle(control.window)
                    scroll = control.pages[page]
                    document = scroll.documentView()
                    clip = scroll.contentView()
                    top = 0 if document.isFlipped() else max(0, document.bounds().size.height - clip.bounds().size.height)
                    clip.scrollToPoint_((0, top))
                    scroll.reflectScrolledClipView_(clip)
                    settle(control.window)
                    name = f'{page}-{width}-{"dark" if dark else "light"}'
                    render(control.window.contentView(), 1, args.destination / f'{name}.png')
                    render(document, 1, args.destination / f'{name}-document.png')
                    records.append(dict(page=page, width=width, dark=dark,
                                        body=rect_list(control.page_bodies[page].frame()),
                                        document=rect_list(document.frame()), visible=bool(control.window.isVisible())))
        identity = dict(module=kvm_bridge_app.__file__, records=records)
        if args.bundle:
            bundle.validate_modules(sys.modules)
            if bundle.identity() != bundle_identity:
                raise RuntimeError('The installed bundle changed during rendering.')
            identity['bundle'] = bundle_identity
        (args.destination / 'measurements.json').write_text(json.dumps(identity, indent=2) + '\n')
        print(f'Rendered {len(records)} page states; visible={any(row["visible"] for row in records)}; module={kvm_bridge_app.__file__}')
    finally:
        control.previews.stop()
        control.window.close()


if __name__ == '__main__':
    main()
