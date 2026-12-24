"""Single-monitor, fresh-consent portal leases and bounded screen stills."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_beam_wayland import WindowPortalCapture
from screen_view_wayland import ScreenPortalCapture
from portal import SESSION
from portal_screencast import PipeWireConsumer


class Portal:
    def __init__(self, streams=None):
        self.streams = streams if streams is not None else [(7, {'source_type': 1, 'size': (800, 600)})]
        self.options, self.events = {}, []
        self.closed = False
        self.fd, self.write = os.pipe()

    def version(self, interface): return 4
    def token(self): return 'session1'
    def request(self, interface, method, signature, body, session=None):
        self.options[method] = body('request1')[-1]
        if method == 'CreateSession': return {'session_handle': '/test/session'}
        if method == 'Start': return {'streams': self.streams, 'restore_token': 'ignored'}
        return {}
    def call(self, interface, method, signature='', body=()):
        if method == 'Get': return (('u', 3),)
        if method == 'OpenPipeWireRemote': return (os.dup(self.fd),)
        return ()
    def signals(self, timeout=0):
        events, self.events = self.events, []
        return events
    def close(self): self.closed = True


class ScreenPortalTests(unittest.TestCase):
    def adapter(self, streams=None):
        portal, consumer = Portal(streams), Mock()
        self.addCleanup(os.close, portal.fd)
        self.addCleanup(os.close, portal.write)
        capture = ScreenPortalCapture(connect=lambda stopping: portal, consumer=consumer, safety=lambda: True)
        self.addCleanup(capture.close)
        return capture, portal, consumer

    def test_fresh_single_monitor_consent_and_no_automatic_connection(self):
        capture, portal, consumer = self.adapter()
        self.assertEqual(portal.options, {})
        rows = capture.screens()
        self.assertEqual(len(rows), 1)
        options = portal.options['SelectSources']
        self.assertEqual(options['types'], ('u', 1))
        self.assertEqual(options['multiple'], ('b', False))
        self.assertEqual(options['persist_mode'], ('u', 0))
        self.assertNotIn('restore_token', options)
        consumer.capture_screen.return_value = 'frame'
        self.assertEqual(capture.capture(rows[0][0]), 'frame')
        self.assertEqual(consumer.capture_screen.call_args.args[1][1]['source_type'], 1)
        capture.stop()
        self.assertIsNone(capture.capture(rows[0][0]))

    def test_rejects_window_missing_source_and_multiple_monitors(self):
        for streams in ([], [(7, {'source_type': 2})], [(7, {})],
                        [(7, {'source_type': 1})] * 2, [(True, {'source_type': 1})]):
            with self.subTest(streams=streams):
                capture, portal, _ = self.adapter(streams)
                self.assertEqual(capture.screens(), [])
                self.assertTrue(portal.closed)

    def test_revocation_or_stop_during_capture_discards_pixels(self):
        for revoke in (True, False):
            capture, portal, consumer = self.adapter()
            key = capture.screens()[0][0]
            def consume(*args):
                if revoke: portal.events.append(('/test/session', SESSION, 'Closed', ()))
                else: capture.stop()
                return 'late-frame'
            consumer.capture_screen.side_effect = consume
            self.assertIsNone(capture.capture(key))

    def test_app_beam_still_rejects_monitor(self):
        portal = Portal()
        self.addCleanup(os.close, portal.fd)
        self.addCleanup(os.close, portal.write)
        capture = WindowPortalCapture(connect=lambda stopping: portal, consumer=Mock(), safety=lambda: True)
        self.addCleanup(capture.close)
        self.assertEqual(capture.windows(), [])
        self.assertEqual(portal.options['SelectSources']['types'], ('u', 2))

    def test_consumer_uses_screen_envelope_and_portrait_orientation(self):
        consumer = PipeWireConsumer.__new__(PipeWireConsumer)
        consumer._pull = Mock(return_value='frame')
        descriptor, write = os.pipe()
        self.addCleanup(os.close, descriptor)
        self.addCleanup(os.close, write)
        for size, output in (((1920, 1080), (960, 540)), ((1080, 1920), (540, 960))):
            self.assertEqual(consumer.capture_screen(descriptor, (7, {'source_type': 1, 'size': size})), 'frame')
            args, kwargs = consumer._pull.call_args
            self.assertIn('pipewiresrc', args[0])
            self.assertEqual((kwargs['width'], kwargs['height']), output)
            self.assertEqual(kwargs['max_bytes'], 256 * 1024)
        self.assertIsNone(consumer.capture_screen(descriptor, (7, {'source_type': 2})))


if __name__ == '__main__':
    unittest.main()
