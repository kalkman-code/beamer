"""Application lifecycle with synthetic capture and in-memory portal raster only."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from core import effects, protocol, return_edge
from core.portal_peek import Frame
from core.portal_presentation import pens
from portal_feature import PortalFeature


PEER = protocol.id_text(b"p" * 16)


class FakeCapture:
    def __init__(self):
        self.enabled = False
        self.request_permission = Mock(side_effect=self.approve)
        self.capture = Mock(side_effect=AssertionError("physical pixels must not be read"))

    def set_enabled(self, enabled):
        self.enabled = enabled

    def approve(self):
        self.enabled = True
        return True

    def available(self):
        return self.enabled

    def safe(self):
        return self.enabled

    def stop(self):
        self.enabled = False


class PortalFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        future_portals = patch('core.feature_flags.LIVE_PORTALS_ENABLED', True)
        future_portals.start()
        self.addCleanup(future_portals.stop)
        self.app = QWidget()
        self.addCleanup(self.app.close)
        self.app._closing = False
        self.app._config = SimpleNamespace(portal_peek_enabled=False, glow_style="two_portals", edge_glow=True)
        self.app._persist = Mock(return_value=True)
        self.app.portal_peek_settings = SimpleNamespace(reflect=Mock())
        self.callbacks = []
        self.app.bridge = SimpleNamespace(headless_callback=SimpleNamespace(emit=self.callbacks.append))
        self.entries = [{"id": PEER, "name": "Desk", "in_use": True,
            "platform": "windows", "port": 24820, "allow_drive": True, "side": "left"}]
        self.app.book = SimpleNamespace(peers=lambda: self.entries)
        self.app.sender = SimpleNamespace(redirecting=False, owner=None, crossing_paused=False,
            _last_on=PEER,
            edges_held=False, full_screen_app=None, _models=[], _cached_monitors=lambda: [],
            _cached_display_map=lambda: {}, links=SimpleNamespace(key_route_links=lambda: []))
        self.app.server = SimpleNamespace(owner=None, _lock=threading.RLock(), _links={})
        self.app.effects = SimpleNamespace(portal_peek=Mock())
        self.app._effect_overlay = Mock(return_value=self.app.effects)
        self.app._zones = lambda: []
        self.capture = FakeCapture()
        with patch("portal_feature.PortalCapture", return_value=self.capture):
            self.feature = PortalFeature(self.app)
        self.addCleanup(self.feature.close)

    def threads(self):
        pending = []
        class DeferredThread:
            def __init__(self, target, **_kwargs):
                pending.append(target)
            def start(self):
                pass
        return patch("portal_feature.threading.Thread", DeferredThread), pending

    def test_startup_and_idle_off_never_request_capture_or_create_overlay(self):
        for _ in range(4):
            self.feature.tick()
        self.capture.request_permission.assert_not_called()
        self.capture.capture.assert_not_called()
        self.app._effect_overlay.assert_not_called()
        self.assertFalse(self.capture.enabled)

    def test_sampling_timer_runs_only_while_locally_enabled(self):
        self.feature.tick()
        self.assertFalse(self.feature.timer.isActive())
        self.app._config.portal_peek_enabled = True
        self.feature.tick()
        self.assertTrue(self.feature.timer.isActive())
        self.app._config.portal_peek_enabled = False
        self.feature.tick()
        self.assertFalse(self.feature.timer.isActive())

    def test_unreadable_settings_never_request_permission_or_persist(self):
        self.app._config = None
        threads, pending = self.threads()
        with threads:
            self.feature.change(True)
        self.assertEqual(pending, [])
        self.capture.request_permission.assert_not_called()
        self.app._persist.assert_not_called()
        self.assertFalse(self.capture.enabled)

    def test_pause_remote_ownership_and_shutdown_revoke_source_resolution(self):
        self.feature.monitors = (return_edge.Rect(0, 0, 1920, 1080),)
        arrival = dict(edge="left", offset=.5, display=None, side=None)
        self.assertIsNotNone(self.feature.resolve(PEER, arrival))
        for target, field, value in ((self.app.sender, "crossing_paused", True),
                                     (self.app.sender, "edges_held", True),
                                     (self.app.sender, "redirecting", True),
                                     (self.app.sender, "owner", b"q" * 16),
                                     (self.app.server, "owner", b"q" * 16),
                                     (self.app, "_closing", True)):
            old = getattr(target, field)
            setattr(target, field, value)
            self.assertIsNone(self.feature.resolve(PEER, arrival), field)
            setattr(target, field, old)

    def test_capture_authority_revocation_does_not_revoke_the_other_direction(self):
        self.assertTrue(self.feature.allowed(PEER))
        self.assertTrue(self.feature.capture_allowed(PEER))
        self.entries[0]["allow_drive"] = False
        self.assertTrue(self.feature.allowed(PEER))
        self.assertFalse(self.feature.capture_allowed(PEER))

    def test_arrival_snapshot_is_bound_to_the_peer_edge_and_landing_point(self):
        self.feature.monitors = (return_edge.Rect(0, 0, 1920, 1080),)
        arrival = dict(edge='left', offset=.5, display=None, side=None)
        view = (object(), 10.6)
        self.feature.runtime.arrival_view = Mock(side_effect=lambda peer, matches:
            view if peer == PEER and matches(arrival) else None)
        self.assertEqual(self.feature.arrival_view(PEER, 'left', 0, 540), view)
        for peer, edge, x, y in ((PEER, 'right', 1919, 540), (PEER, 'left', 0, 900),
                                ('another-peer', 'left', 0, 540), (None, 'left', 0, 540)):
            self.assertIsNone(self.feature.arrival_view(peer, edge, x, y))
            self.assertIsNone(self.feature._arrival_context)

        self.app.server.owner = b'q'*16
        self.assertIsNone(self.feature.arrival_view(PEER, 'left', 0, 540, current=lambda: True))
        self.app.server.owner = b'p'*16
        self.assertIsNone(self.feature.arrival_view(PEER, 'left', 0, 540, current=lambda: False))
        self.app.sender.owner = b'q'*16
        self.assertIsNone(self.feature.arrival_view(PEER, 'left', 0, 540, current=lambda: True))

    def test_idle_tick_keeps_a_prefetched_arrival_but_receiving_revokes_source_work(self):
        self.app._config.portal_peek_enabled = True
        self.feature._signature = ((), (), 'two_portals', True, '[]')
        runtime = Mock(approaching=False)
        self.feature.runtime = runtime
        with patch('portal_feature.platform_parts.desktop.cursor_position', return_value=(0, 0)) as cursor:
            self.feature.tick()
            runtime.leave.assert_not_called()
            self.app.server.owner = b'p'*16
            self.feature.tick()
            cursor.assert_called_once_with()
        runtime.leave.assert_called_once_with(preserve_arrival=True)

    def test_clearing_an_actual_arrival_clears_the_renderer_context(self):
        self.app.effects.portal_arrival = Mock()
        self.feature._arrival_context = (PEER, 'left', 0, 540)
        self.feature.clear_arrival()
        self.assertIsNone(self.feature._arrival_context)
        self.app.effects.portal_arrival.assert_called_once_with(None)

    def test_enable_then_disable_before_permission_worker_starts_stays_disabled(self):
        deferred, pending = self.threads()
        with deferred:
            self.feature.change(True)
            self.feature.change(False)
            pending.pop()()
        for callback in self.callbacks:
            callback()
        self.assertFalse(self.capture.enabled)
        self.assertFalse(self.app._config.portal_peek_enabled)
        self.capture.request_permission.assert_not_called()

    def test_disable_while_permission_is_pending_closes_late_native_grant(self):
        def approve_late():
            self.feature.change(False)
            self.capture.enabled = True
            return True
        self.capture.request_permission.side_effect = approve_late
        deferred, pending = self.threads()
        with deferred:
            self.feature.change(True)
            pending.pop()()
        for callback in self.callbacks:
            callback()
        self.assertFalse(self.capture.enabled)
        self.assertFalse(self.app._config.portal_peek_enabled)

    def test_failed_persistence_releases_new_screen_permission_session(self):
        self.app._persist.return_value = False
        deferred, pending = self.threads()
        with deferred:
            self.feature.change(True)
            pending.pop()()
        for callback in self.callbacks:
            callback()
        self.assertFalse(self.app._config.portal_peek_enabled)
        self.assertFalse(self.capture.enabled)


class PortalMaskedReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_qpainter_debug_reports_physical_pixels_for_a_dpr_two_oval(self):
        import json
        import math
        import os
        from core import fx_two_portals
        from effect_overlay import replay

        source = QImage(160, 96, QImage.Format.Format_RGB32)
        source.fill(QColor('#cc331a'))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(source.save(buffer, 'JPEG', 80))
        frame = Frame(bytes(buffer.data()), 160, 96, 'jpeg')
        self.assertLessEqual(len(frame.data), 12*1024)
        pen = effects.Pen()
        pen.translate(50, 26)
        fx_two_portals._oval(pen, 20, 10)
        pen.portal_image(frame, -20, 14, 40, 20)
        target = QImage(200, 200, QImage.Format.Format_ARGB32_Premultiplied)
        target.setDevicePixelRatio(2)
        target.fill(0)
        painter = QPainter(target)
        try:
            with patch.dict(os.environ, {'BEAMER_PORTAL_IMAGE_DEBUG': '1'}), \
                    self.assertLogs('Beamer.portal_image', level='DEBUG') as logged:
                replay(painter, [pen])
        finally:
            painter.end()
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

    def test_labelled_aperture_image_stays_upright_in_qpainter_at_every_edge_and_corner(self):
        from effect_overlay import replay
        from portal_capture_qt import decode_frame
        from core.tests.portal_raster_fixture import (
            WIDTH, HEIGHT, LABELS, POSITIONS, portal_pen, mask_landmarks, nearest_label, glyph_rectangles)

        source = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGB32)
        painter = QPainter(source)
        try:
            for _name, rgb, dx, dy in LABELS:
                painter.fillRect(0 if dx < 0 else WIDTH//2, 0 if dy < 0 else HEIGHT//2,
                                 WIDTH//2, HEIGHT//2, QColor(*rgb))
            for x, y, width, height, rgb in glyph_rectangles():
                painter.fillRect(x, y, width, height, QColor(*rgb))
        finally:
            painter.end()
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(source.save(buffer, 'JPEG', 80))
        frame = Frame(bytes(buffer.data()), WIDTH, HEIGHT, 'jpeg')
        self.assertLessEqual(len(frame.data), 12*1024)
        decoded = decode_frame(frame)
        self.assertIsNotNone(decoded)
        for name, _rgb, dx, dy in LABELS:
            colour = decoded.pixelColor(WIDTH//4 if dx < 0 else WIDTH*3//4,
                                        HEIGHT//4 if dy < 0 else HEIGHT*3//4)
            self.assertEqual(nearest_label((colour.red(), colour.green(), colour.blue())), name,
                             'encoded source landmark')

        for departing in (True, False):
            for position in POSITIONS:
                with self.subTest(departing=departing, position=position):
                    pen = portal_pen(frame, position, departing, 'windows')
                    target = QImage(1000, 600, QImage.Format.Format_ARGB32_Premultiplied)
                    target.fill(0)
                    painter = QPainter(target)
                    try:
                        replay(painter, [pen])
                    finally:
                        painter.end()
                    for name, expected, x, y in mask_landmarks(pen):
                        colour = target.pixelColor(x, y)
                        rgb = (colour.red(), colour.green(), colour.blue())
                        self.assertGreater(colour.alpha(), 204, name)
                        self.assertEqual(nearest_label(rgb), name, (name, x, y, rgb))
                        self.assertLess(max(abs(a-b) for a,b in zip(rgb, expected)), 80, name)

    def test_arrival_frames_expire_on_the_original_deadline_on_every_edge_and_corner(self):
        frame = Frame(b'synthetic', 40, 24, 'jpeg')
        locations = (('top', (960, 0)), ('right', (1919, 540)), ('bottom', (960, 1079)),
                     ('left', (0, 540)), ('top', (0, 0)), ('top', (1919, 0)),
                     ('bottom', (0, 1079)), ('bottom', (1919, 1079)))
        for edge, at in locations:
            with self.subTest(edge=edge, at=at):
                player = effects.Player()
                player.arrive(10, 'edge', at, edge, portal_view=(frame, 10.15))
                live = player.frames(10.08, effects.effect('two_portals'), (1920, 1080, 'windows'),
                                     ['#187bcd'], False, True)
                self.assertEqual(sum(op[0] == 'image' for pen in live for op in pen.ops), 1)
                expired = player.frames(10.15, effects.effect('two_portals'), (1920, 1080, 'windows'),
                                        ['#187bcd'], False, True)
                self.assertFalse(any(op[0] == 'image' for pen in expired for op in pen.ops))
                self.assertTrue(any(op[0] == 'fill' for pen in expired for op in pen.ops))
                self.assertIsNone(player.arrival['portal_view'])

    def test_missing_or_replaced_arrival_uses_the_normal_cavity(self):
        from effect_overlay import EffectOverlay
        player = effects.Player()
        frame = Frame(b'synthetic', 40, 24, 'jpeg')
        player.arrive(10, 'edge', (0, 540), 'left', portal_view=(frame, 10.6))
        player.arrive(10.05, 'edge', (1919, 540), 'right')
        overlay = SimpleNamespace(player=player)
        EffectOverlay.portal_arrival(overlay, (frame, 10.6))
        self.assertIsNone(player.arrival['portal_view'])
        player.switched(10.4, (960, 540), 'left', effects.effect('two_portals'))
        EffectOverlay.portal_arrival(overlay, (frame, 10.6))
        self.assertIsNone(player.arrival.get('portal_view'))

    def test_active_departure_uses_one_image_and_checks_the_candidate_display(self):
        frame = Frame(b'synthetic', 40, 24, 'jpeg')
        player = effects.Player()
        player.push(10, 'edge', dict(kind='edge', edge='left', x=0, y=0, w=1, h=1080),
                    (0, 540), .65, display=(0, 0, 1920, 1080))
        candidate = dict(edge='left', point=(0, 540), screen=(0, 0, 1920, 1080))
        view = (frame, candidate, 10.6)
        live = player.frames(10.08, effects.effect('two_portals'), (1920, 1080, 'windows'),
                             ['#187bcd'], False, True, portal_view=view)
        self.assertEqual(sum(op[0] == 'image' for pen in live for op in pen.ops), 1)
        candidate['screen'] = (1920, 0, 1920, 1080)
        other = player.frames(10.08, effects.effect('two_portals'), (1920, 1080, 'windows'),
                              ['#187bcd'], False, True, portal_view=view)
        self.assertFalse(any(op[0] == 'image' for pen in other for op in pen.ops))

    def test_two_portals_replays_live_image_only_inside_its_oval(self):
        from effect_overlay import replay
        source = QImage(40, 24, QImage.Format.Format_RGB32)
        source.fill(QColor("#e53225"))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(source.save(buffer, "JPEG", 80))
        frame = Frame(bytes(buffer.data()), 40, 24, "jpeg")
        candidate = dict(point=(100, 0), screen=(0, 0, 200, 100), edge="top", corner=None)
        recorded = pens(frame, candidate, reduced=True)
        self.assertTrue(any(op[0] == "image" for pen in recorded for op in pen.ops))
        aperture = effects.Pen()
        aperture.ops = [op for pen in recorded for op in pen.ops if op[0] == "image"]
        target = QImage(200, 100, QImage.Format.Format_ARGB32_Premultiplied)
        target.fill(0)
        painter = QPainter(target)
        try:
            replay(painter, [aperture])
        finally:
            painter.end()
        # Authored distances grow with the shared Size, so the oval's centre and rim scale with it.
        scale = effects.edge_depth(200, 100) / effects._EFFECT_REFERENCE_DEPTH
        centre_y = round(24 * scale)
        self.assertGreater(target.pixelColor(100, centre_y).red(), 180)
        self.assertGreater(target.pixelColor(100, centre_y).alpha(), 0)
        self.assertEqual(target.pixelColor(100 - round(30 * scale), round(12 * scale)).alpha(), 0)
        self.assertEqual(target.pixelColor(0, 0).alpha(), 0)


if __name__ == "__main__":
    unittest.main()
