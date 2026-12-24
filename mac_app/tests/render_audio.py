"""Render only synthetic audio settings; never order or activate the window."""

import json
import sys
from pathlib import Path
import Quartz
import theme

from core import audio_product
from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, rect_list, settle


def capture(view):
    def display(layer):
        layer.displayIfNeeded()
        for child in layer.sublayers() or ():
            display(child)
    display(view.layer())
    Quartz.CATransaction.flush()
    width, height = view.bounds().size
    context = Quartz.CGBitmapContextCreate(None, round(width * 2), round(height * 2), 8, 0,
        Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB), Quartz.kCGImageAlphaPremultipliedLast)
    Quartz.CGContextScaleCTM(context, 2, 2)
    Quartz.CGContextTranslateCTM(context, 0, height)
    Quartz.CGContextScaleCTM(context, 1, -1)
    Quartz.CGContextSetRGBFillColor(context, *theme.rgb(theme.T['ground']), 1)
    Quartz.CGContextFillRect(context, ((0, 0), (width, height)))
    view.layer().renderInContext_(context)
    rep = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(context))
    return bytes(rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}))


class AudioFixture:
    available = offered = True

    def __init__(self):
        self.state = dict(status='Choose an app and allow its audio to start sharing.',
                          sources=[dict(id='macos:player', name='Music Player', targets=['42'])],
                          outputs=[dict(id='phones', name='Studio headphones', available=True)])

    def snapshot(self):
        return self.state


def render(destination, state='ready', width=760, appearance='dark'):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    control = offscreen_control_window(paired=True)
    try:
        control._apply_appearance(appearance)
        page = control.audio_page
        service = AudioFixture()
        settings = control.settings_store.current()
        peer = settings['peers'][0]['id']
        settings['peers'][0]['name'] = 'Studio PC'
        settings['audio_follow'] = audio_product.normalise(dict(destination=peer, output='phones'))
        page._settings = lambda: settings
        page._service = service
        page._capture_choice = 'macos:player'
        page.refresh()
        measurements = []
        for state, width in ((state, width),):
            if state == 'empty':
                service.state = dict(status='Pair a computer to start routing audio.', sources=[], outputs=[])
                page._capture_choice = ''
                settings['peers'] = []
                settings['audio_follow'] = audio_product.normalise({})
            elif state == 'lost':
                service.state = dict(status='Audio paused. Reconnect your headphones, then resume audio.',
                                     sources=[], outputs=[])
                page._capture_choice = 'macos:player'
                settings['peers'] = []
                settings['audio_follow'] = audio_product.normalise(dict(destination=peer, output='phones'))
            page.refresh()
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            control._select_page('audio')
            settle(control.window)
            scroll = control.pages['audio']
            document = scroll.documentView()
            (destination / f'{state}-{width}-{appearance}.png').write_bytes(capture(scroll))
            (destination / f'{state}-{width}-{appearance}-full.png').write_bytes(capture(document))
            measurements.append(dict(state=state, width=width, visible=bool(control.window.isVisible()),
                page=rect_list(document.bounds()), viewport=rect_list(scroll.contentView().bounds()),
                send=page.send_summary.text, listen=page.listen_summary.text,
                modules=[rect_list(module.view.convertRect_toView_(module.view.bounds(), page.view))
                         for module in (page.status_module, page.send_module, page.listen_module)]))
            assert not control.window.isVisible()
            assert document.frame().size.width <= scroll.contentView().bounds().size.width + .5
        (destination / f'{state}-{width}-{appearance}.json').write_text(json.dumps(measurements, indent=2) + '\n')
        print(f'Rendered {state} at {width} offscreen; no visible window or settings writes.')
    finally:
        control.window.close()


if __name__ == '__main__':
    render(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4] if len(sys.argv) > 4 else 'dark')
