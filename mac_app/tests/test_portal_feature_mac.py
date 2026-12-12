"""Mac runner only: local setting and nonprompting lifecycle; no physical pixels."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import protocol, return_edge
from settings_store import SettingsStore
from portal_feature_mac import PortalFeature


class PortalFeatureMacTests(unittest.TestCase):
    def setUp(self):
        future_portals = patch('core.feature_flags.LIVE_PORTALS_ENABLED', True)
        future_portals.start()
        self.addCleanup(future_portals.stop)

    def test_quartz_debug_reports_physical_pixels_for_a_retina_oval(self):
        import json
        import math
        import os
        import Foundation
        import Quartz as q
        import effects_overlay
        from core import effects, fx_two_portals
        from portal_capture_mac import _ScreenCaptureKit

        info = q.kCGImageAlphaPremultipliedLast | q.kCGBitmapByteOrder32Big
        space = q.CGColorSpaceCreateWithName(q.kCGColorSpaceSRGB)
        source = q.CGBitmapContextCreate(None, 160, 96, 8, 0, space, info)
        q.CGContextSetRGBFillColor(source, .8, .2, .1, 1)
        q.CGContextFillRect(source, ((0, 0), (160, 96)))
        frame = _ScreenCaptureKit._encode(SimpleNamespace(q=q, foundation=Foundation),
                                         q.CGBitmapContextCreateImage(source))
        self.assertIsNotNone(frame)
        pen = effects.Pen()
        pen.translate(50, 26)
        fx_two_portals._oval(pen, 20, 10)
        pen.portal_image(frame, -20, 14, 40, 20)
        destination = q.CGBitmapContextCreate(None, 200, 200, 8, 0, space, info)
        q.CGContextTranslateCTM(destination, 0, 200)
        q.CGContextScaleCTM(destination, 2, -2)
        with patch.dict(os.environ, {'BEAMER_PORTAL_IMAGE_DEBUG': '1'}), \
                self.assertLogs('Beamer.portal_image', level='DEBUG') as logged:
            effects_overlay.replay(q, destination, [pen])
        record, = (json.loads(item.getMessage().removeprefix('portal_image ')) for item in logged.records)
        self.assertTrue(record['renderer'])
        self.assertEqual(record['screen_units'], 'logical-points')
        self.assertEqual(record['frame_px'], [160, 96])
        self.assertEqual(record['oval_px'], [80, 40])
        self.assertEqual(record['oval_bounds_px'][2:], [80, 40])
        self.assertEqual(record['screen_origin'], [30, 38])
        self.assertEqual(record['screen_right'], [70, 38])
        self.assertEqual(record['screen_bottom'], [30, 62])
        origin = record['device_origin_px']
        right, bottom = record['device_right_px'], record['device_bottom_px']
        self.assertAlmostEqual(math.dist(origin, right), 80)
        self.assertAlmostEqual(math.dist(origin, bottom), 48)
        self.assertAlmostEqual(right[1], origin[1])
        self.assertAlmostEqual(bottom[0], origin[0])

    def test_labelled_aperture_image_stays_upright_in_quartz_at_every_edge_and_corner(self):
        import AppKit
        import Foundation
        import Quartz as q
        import effects_overlay
        from portal_capture_mac import _ScreenCaptureKit, decode_frame
        from core.tests.portal_raster_fixture import (
            WIDTH, HEIGHT, LABELS, POSITIONS, portal_pen, mask_landmarks, nearest_label, glyph_rectangles)

        info = q.kCGImageAlphaPremultipliedLast | q.kCGBitmapByteOrder32Big
        space = q.CGColorSpaceCreateWithName(q.kCGColorSpaceSRGB)
        source = q.CGBitmapContextCreate(None, WIDTH, HEIGHT, 8, 0, space, info)
        q.CGContextTranslateCTM(source, 0, HEIGHT)
        q.CGContextScaleCTM(source, 1, -1)
        for _name, rgb, dx, dy in LABELS:
            q.CGContextSetRGBFillColor(source, *(component/255 for component in rgb), 1)
            q.CGContextFillRect(source, ((0 if dx < 0 else WIDTH/2, 0 if dy < 0 else HEIGHT/2),
                                        (WIDTH/2, HEIGHT/2)))
        for x, y, width, height, rgb in glyph_rectangles():
            q.CGContextSetRGBFillColor(source, *(component/255 for component in rgb), 1)
            q.CGContextFillRect(source, ((x, y), (width, height)))
        frame = _ScreenCaptureKit._encode(SimpleNamespace(q=q, foundation=Foundation),
                                         q.CGBitmapContextCreateImage(source))
        self.assertIsNotNone(frame)
        self.assertEqual((frame.width, frame.height), (WIDTH, HEIGHT))
        self.assertLessEqual(len(frame.data), 12*1024)
        decoded = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(decode_frame(frame))
        for name, _rgb, dx, dy in LABELS:
            colour = decoded.colorAtX_y_(WIDTH//4 if dx < 0 else WIDTH*3//4,
                                         HEIGHT//4 if dy < 0 else HEIGHT*3//4)
            rgb = (colour.redComponent()*255, colour.greenComponent()*255, colour.blueComponent()*255)
            self.assertEqual(nearest_label(rgb), name, 'encoded source landmark')

        for departing in (True, False):
            for position in POSITIONS:
                with self.subTest(departing=departing, position=position):
                    pen = portal_pen(frame, position, departing, 'mac')
                    destination = q.CGBitmapContextCreate(None, 1000, 600, 8, 0, space, info)
                    q.CGContextTranslateCTM(destination, 0, 600)
                    q.CGContextScaleCTM(destination, 1, -1)
                    effects_overlay.replay(q, destination, [pen])
                    image = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(q.CGBitmapContextCreateImage(destination))
                    for name, expected, x, y in mask_landmarks(pen):
                        colour = image.colorAtX_y_(x, y)
                        rgb = (colour.redComponent()*255, colour.greenComponent()*255, colour.blueComponent()*255)
                        self.assertGreater(colour.alphaComponent(), .8, name)
                        self.assertEqual(nearest_label(rgb), name, (name, x, y, rgb))
                        self.assertLess(max(abs(a-b) for a,b in zip(rgb, expected)), 80, name)

    def test_arrival_snapshot_is_bound_to_the_peer_edge_and_landing_point(self):
        feature = PortalFeature.__new__(PortalFeature)
        feature.monitors = (return_edge.Rect(0, 0, 1920, 1080),)
        feature.display_map = {}
        peer = protocol.id_text(b'p'*16)
        feature.controller = SimpleNamespace(redirecting=False, owner=SimpleNamespace(away=False),
            receiving=True, driver=peer, _last_peer=peer)
        arrival = dict(edge='left', offset=.5, display=None, side=None)
        view = (object(), 10.6)
        feature.runtime = SimpleNamespace(arrival_view=Mock(side_effect=lambda actual, matches:
            view if actual == peer and matches(arrival) else None))
        self.assertEqual(feature.arrival_view(peer, 'left', 0, 540), view)
        for actual, edge, x, y in ((peer, 'right', 1919, 540), (peer, 'left', 0, 900),
                                   ('another-peer', 'left', 0, 540), (None, 'left', 0, 540)):
            self.assertIsNone(feature.arrival_view(actual, edge, x, y))
            self.assertIsNone(feature._arrival_context)

        feature.controller.driver = 'new-peer-without-a-snapshot'
        self.assertIsNone(feature.arrival_view(peer, 'left', 0, 540, current=lambda: True))
        feature.controller.driver = peer
        self.assertIsNone(feature.arrival_view(peer, 'left', 0, 540, current=lambda: False))
        feature.controller.redirecting = True
        self.assertIsNone(feature.arrival_view(peer, 'left', 0, 540, current=lambda: True))

    def test_a_new_arrival_or_shortcut_cannot_inherit_a_previous_snapshot(self):
        from core import effects
        from effects_overlay import EffectsOverlay
        frame = object()
        player = effects.Player()
        player.arrive(10, 'edge', (0, 540), 'left', portal_view=(frame, 10.6))
        player.arrive(10.05, 'edge', (1919, 540), 'right')
        overlay = SimpleNamespace(player=player)
        EffectsOverlay.portal_arrival(overlay, (frame, 10.6))
        self.assertIsNone(player.arrival['portal_view'])
        player.switched(10.4, (960, 540), 'left', effects.effect('two_portals'))
        EffectsOverlay.portal_arrival(overlay, (frame, 10.6))
        self.assertIsNone(player.arrival.get('portal_view'))

    def test_native_raster_replay_masks_an_in_memory_synthetic_frame(self):
        import AppKit
        import Foundation
        import Quartz as q
        import effects_overlay
        from portal_capture_mac import _ScreenCaptureKit
        from core import effects, fx_two_portals
        info = q.kCGImageAlphaPremultipliedLast | q.kCGBitmapByteOrder32Big
        space = q.CGColorSpaceCreateWithName(q.kCGColorSpaceSRGB)
        source = q.CGBitmapContextCreate(None, 32, 32, 8, 0, space, info)
        q.CGContextSetRGBFillColor(source, 1, 0, 0, 1)
        q.CGContextFillRect(source, ((0, 0), (32, 32)))
        native = SimpleNamespace(q=q, foundation=Foundation)
        frame = _ScreenCaptureKit._encode(native, q.CGBitmapContextCreateImage(source))
        self.assertIsNotNone(frame)
        state = effects.state(200, 100, 'mac', 'edge', ['#187bcd'],
            point=effects.point(100, 0), region=SimpleNamespace(edge='top', kind='edge'),
            since=None, pressure=.65, portal_frame=frame)
        pen = effects.Pen()
        fx_two_portals._portal(pen, state, True)
        destination = q.CGBitmapContextCreate(None, 200, 100, 8, 0, space, info)
        q.CGContextTranslateCTM(destination, 0, 100)
        q.CGContextScaleCTM(destination, 1, -1)
        effects_overlay.replay(q, destination, [pen])
        image = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(q.CGBitmapContextCreateImage(destination))
        self.assertEqual(image.colorAtX_y_(0, 0).alphaComponent(), 0)
        red = []
        for y in range(0, 100, 4):
            for x in range(0, 200, 4):
                colour = image.colorAtX_y_(x, y)
                if colour.alphaComponent() > .8 and colour.redComponent() > .8 and colour.greenComponent() < .2:
                    red.append((x, y))
        self.assertGreater(len(red), 20)
        self.assertTrue(all(64 <= x <= 136 for x, _ in red))

    def test_capture_authority_is_local_and_default_off(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory)/'settings.json')
            store.load()
            self.assertFalse(store.current()['portal_peek_enabled'])
            store.set_portal_peek(True)
            store.load()
            self.assertTrue(store.current()['portal_peek_enabled'])
            from core import settings_sync
            self.assertNotIn('portal_peek_enabled', settings_sync.mac_values(store.current()))

    def test_initialisation_and_tick_with_switch_off_never_prompt_or_capture(self):
        capture = Mock()
        overlay = Mock()
        tray = SimpleNamespace(settings_store=Mock(), effects_overlay=overlay,
            controller=SimpleNamespace(book=Mock()), _quitting=False)
        tray.settings_store.current.return_value = {'portal_peek_enabled':False}
        tray.controller.book.peers.return_value = []
        with patch('portal_feature_mac.PortalCapture', return_value=capture), patch('portal_feature_mac.AppTimer') as timer:
            feature = PortalFeature(tray)
            self.addCleanup(feature.close)
            feature.tick()
            feature.tick()
            capture.request_permission.assert_not_called()
            capture.capture.assert_not_called()
            overlay.portal_peek.assert_called_with(None, None)
            timer.return_value.start.assert_not_called()
