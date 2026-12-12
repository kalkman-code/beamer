import json
import os
from dataclasses import replace
from pathlib import Path
import subprocess
import unittest
from unittest.mock import PropertyMock, patch

from core import audio_product, crossing_state, overview as overview_model
import kvm_bridge_app as app
import link_state
import overview_page
import theme
from mac_app.tests import test_overview_default as overview
from mac_app.tests.design_offscreen import AppKit, capture, settle
from mac_app.tests.test_ova1_overview_layout import chart_draw_calls, geometry_scene
from mac_app.tests.test_click_focus import mouse
from mac_app.tests.test_window_geometry import offscreen_control_window


class OverviewFaultTests(unittest.TestCase):
    def test_clipboard_fault_fits_with_latency_graph(self):
        theme.init_fonts()
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        for name in ('accessibility_granted', 'input_monitoring_granted'):
            self.enterContext(patch.object(app, name, return_value=True))
        self.enterContext(patch.object(control, 'granted_at_launch', True))
        self.enterContext(patch.object(type(control.controller), 'input_ready', new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(type(control.controller.crossing), 'armed', new_callable=PropertyMock, return_value=True))
        store = control.settings_store
        shared = crossing_state.set_same_ways(store.current(), True)['settings']
        store._cache = crossing_state.new_profile(shared, 'Sofa')['settings']
        store._cache['audio_follow'] = audio_product.normalise(dict(enabled=True, output='studio'))
        store._cache['input_mode'] = 'keyboard'
        window, page = control.window, control.overview_page
        control._response_peer_id = store.current()['peers'][0]['id']
        response = self.enterContext(patch.object(control, '_header_response_time'))
        state = replace(link_state.describe(control.controller), word='Connected')
        self.enterContext(patch.object(link_state, 'describe', return_value=state))
        service = control.audio_page._service
        audio = self.enterContext(patch.object(service, 'snapshot'))
        automatic = self.enterContext(patch.object(service, 'automatic_status'))
        fault_message = 'Audio forwarding is unavailable: the Opus audio codec is missing.'
        self.enterContext(patch.object(service, 'local_automatic_fix',
                                      return_value={'message': fault_message, 'label': 'Try again'}))
        self.enterContext(patch.object(type(service), 'available', new_callable=PropertyMock, return_value=True))
        output = os.environ.get('BEAMER_OVERVIEW_EVIDENCE') or os.environ.get('BEAMER_PAIRUI_RENDERS')
        scenes = []

        def resize(width, height):
            window.setFrame_display_(((100000, 100000), (width, height)), False)
            control.windowDidResize_(None)
            settle(window)

        def press_send():
            view = page.controls['send'].view
            if (view.isHiddenOrHasHiddenAncestor()
                    or not AppKit.NSContainsRect(view.visibleRect(), view.bounds())):
                # Smaller Overviews hide or scroll Transfers, so raise the fault where the whole body shows.
                resize(1840, 2000)
            visible = view.visibleRect()
            bounds = view.bounds()
            self.assertTrue(AppKit.NSContainsRect(visible, bounds),
                            f'send visibleRect={visible}, bounds={bounds}, frame={view.frame()}')
            print(f'send usable: window={window.frame()}, frame={view.frame()}, '
                  f'bounds={bounds}, visibleRect={visible}')
            view.mouseDown_(mouse(window, view, AppKit.NSEventTypeLeftMouseDown))
            view.mouseUp_(mouse(window, view, AppKit.NSEventTypeLeftMouseUp))
            settle(window)

        def inspect(scheme, count, samples, width, height):
            ident = f'{scheme}-{count}-faults-{samples}-{width}'
            with self.subTest(element='window size'):
                self.assertEqual(tuple(window.frame().size), (width, height))
            scroll = control.pages['overview']
            document = scroll.documentView().frame().size.height
            viewport = scroll.contentView().bounds().size.height
            overflow = max(0, document - viewport) * scroll.magnification()
            send = page.controls['send'].view
            print(f'{ident}: overflow={overflow:.3f} pt (document={document:.3f}, viewport={viewport:.3f}); '
                  f'send frame={send.frame()}, bounds={send.bounds()}, visibleRect={send.visibleRect()}')
            if output:
                scenes.append(geometry_scene(page, ident))
                (Path(output) / f'{ident}.png').write_bytes(capture(window.contentView()))
            if width == 640:
                overview.overview_viewport(control, profile=True)
            views = {'graph': page.spark, 'save fault': page.message.view}
            if count == 2:
                views['audio fault'] = page.reasons['audio'].view
            for element, view in views.items():
                with self.subTest(element=element):
                    if element == 'audio fault':
                        self.assertEqual(page.reasons['audio'].text, fault_message)
                    self.assertFalse(view.isHiddenOrHasHiddenAncestor(), ident)
                    self.assertGreater(view.bounds().size.height, 0)
                    self.assertTrue(AppKit.NSContainsRect(view.visibleRect(), view.bounds()),
                                    (ident, view.visibleRect(), view.bounds()))
                    if isinstance(view, AppKit.NSTextField):
                        self.assertLessEqual(view.intrinsicContentSize().height, view.bounds().size.height + 1)

        for scheme in ('light', 'dark'):
            control._apply_appearance(scheme)
            resize(640, 540)
            for count in (1, 2):
                audio.return_value = dict(outputs=[dict(id='studio', name='Studio headphones', available=True)])
                automatic.return_value = (dict(rows={'sound': dict(state='blocked', reason='unsupported', owner='local')})
                                          if count == 2 else {})
                control.audio_page.refresh()
                control.latency.clear()
                for samples in ((), (9, 14, 11, 22, 16, 13)):
                    control.overview_latency.clear()
                    for value in samples or (None,):
                        response.return_value = ('Synthetic computer 1', value, True)
                        control._refresh_response_time(state)
                    page.refresh()
                    settle(window)
                    self.assertEqual(list(page.spark.samples), list(samples))
                    if samples:
                        resize(900, 640)
                    with patch.object(control.controller, 'set_clipboard_settings', return_value=False) as save:
                        press_send()
                    save.assert_called_once()
                    self.assertIn('could not be saved', page.message.text)
                    sample_state = 'populated' if samples else 'empty'
                    sizes = [(640, 540)]
                    if samples and count == 2:
                        sizes.extend(((900, 640), (1440, 900), (640, 540)))
                    for width, height in sizes:
                        resize(width, height)
                        with self.subTest(scheme=scheme, faults=count, samples=sample_state, width=width):
                            inspect(scheme, count, sample_state, width, height)
                    with patch.object(control.controller, 'set_clipboard_settings', return_value=True):
                        press_send()
                    self.assertFalse(page.message.text)
                    self.assertTrue(page.message.view.isHidden())

        if output:
            unique = {scene['id']: scene for scene in scenes}
            sha = os.environ.get('MAP160_SOURCE_SHA') or subprocess.check_output(
                ['git', '-C', os.environ['BEAMER_SUITE_REPO'], 'rev-parse', 'HEAD'], text=True).strip()
            manifest = dict(version=1, source=dict(sha=sha, platform='macOS-AppKit', units='pt'),
                            expectedScenes=list(unique), scenes=list(unique.values()))
            (Path(output) / 'fault-geometry.json').write_text(json.dumps(manifest, indent=2))


class OverviewOptionsTests(unittest.TestCase):
    def test_quick_control_caption_and_settings_link_are_separate(self):
        theme.init_fonts()
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        page = control.overview_page
        for key, caption, link in (
            ('crossing', 'Allow crossing', 'Open Crossing'),
            ('input', 'Send keyboard and mouse', 'Open Keys & mouse'),
            ('files', 'Allow incoming file offers', 'Open Transfers'),
            ('audio', 'Hear the computer you control', 'Open Audio'),
        ):
            with self.subTest(key=key):
                self.assertEqual(page.captions[key].text, caption)
                self.assertEqual(page.links[key].words.text, link)
                if key != 'audio':
                    # The full phrase stays as the link's tooltip.
                    self.assertEqual(page.links[key].view.toolTip(), link + ' settings')
                self.assertFalse(page.captions[key].view.isHidden())


class ResponseChartScalingTests(unittest.TestCase):
    def test_chart_height_for_width_clamps_to_aspect_bounds(self):
        self.assertEqual(overview_page.chart_height_for_width(0), 90)
        self.assertEqual(overview_page.chart_height_for_width(240), 90)
        self.assertEqual(overview_page.chart_height_for_width(360), 90)
        self.assertEqual(overview_page.chart_height_for_width(456), 114)
        self.assertEqual(overview_page.chart_height_for_width(640), 160)
        self.assertEqual(overview_page.chart_height_for_width(1200), 160)
        self.assertEqual(overview_page.chart_height_for_width(2300), 160)

    def test_response_chart_scales_with_width_and_keeps_controls_working(self):
        theme.init_fonts()
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        page = control.overview_page
        window = control.window
        state = replace(link_state.describe(control.controller), word='Connected')
        self.enterContext(patch.object(link_state, 'describe', return_value=state))
        self.enterContext(patch.object(control, '_header_response_time', return_value=('Synthetic computer 1', 4, True)))
        control._response_peer_id = control.settings_store.current()['peers'][0]['id']
        control._refresh_response_time(state, measurement=False)
        control.overview_latency.clear()
        for offset, value in ((120, 4), (90, 5), (60, 4), (30, 6), (0, 4)):
            control.overview_latency.append(value, at=overview_model.monotonic() - offset)

        for width, height in ((720, 760), (1200, 820), (2000, 1200)):
            window.setFrame_display_(((100000, 100000), (width, height)), False)
            control.windowDidResize_(None)
            page.refresh()
            settle(window)
            bounds = page.spark.bounds()
            expected = overview_page.chart_height_for_width(bounds.size.width)
            with self.subTest(width=width):
                self.assertGreaterEqual(bounds.size.height, overview_page.CHART_MIN_HEIGHT)
                self.assertLessEqual(bounds.size.height, overview_page.CHART_MAX_HEIGHT)
                self.assertAlmostEqual(bounds.size.height, expected, delta=1)
                text_rects, _strokes, curves = chart_draw_calls(page.spark)
                labels = [text for text, _rect in text_rects]
                self.assertIn('Now', labels)
                self.assertTrue(any(label.endswith(' ms') for label in labels), labels)
                self.assertEqual(len(curves), 1)
                self.assertGreaterEqual(len(curves[0]), 2)

        for seconds, _label in overview_model.HISTORY_RANGES:
            page._select_range(seconds)
            settle(window)
            self.assertEqual(page.spark.seconds, seconds)
            text_rects, _strokes, _curves = chart_draw_calls(page.spark)
            labels = [text for text, _rect in text_rects]
            self.assertIn('Now', labels)
            self.assertIn(overview_model.history_axis_labels(seconds)[0], labels)
