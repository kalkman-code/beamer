"""Window-only portal leases; no desktop connection or real pixels."""

import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_beam_wayland import WindowPortalCapture
from portal import Refused, SESSION
from portal_screencast import SCREENCAST
from core.app_beam import MAX_BYTES
from core.tests import waiting


class Portal:
    def __init__(self, streams=None):
        self.streams = streams if streams is not None else [(7, {'source_type': 2, 'size': (800, 600)})]
        self.options = {}
        self.closed = False
        self.events = []
        self.fd, self.write = os.pipe()

    def version(self, _interface): return 4
    def token(self): return 'session1'

    def request(self, interface, method, signature, body, session=None):
        self.options[method] = body('request1')[-1]
        if method == 'CreateSession': return {'session_handle': '/test/session'}
        if method == 'Start': return {'streams': self.streams, 'restore_token': 'never-store-this'}
        return {}

    def call(self, interface, method, signature='', body=(), path=None):
        if method == 'Get': return (('u', 2),)
        if method == 'OpenPipeWireRemote': return (os.dup(self.fd),)
        return ()

    def signals(self, _timeout=0):
        events, self.events = self.events, []
        return events

    def close(self): self.closed = True


class WindowPortalTests(unittest.TestCase):
    def adapter(self, portal=None, consumer=None, safe=lambda: True):
        portal = portal or Portal()
        self.addCleanup(os.close, portal.fd)
        self.addCleanup(os.close, portal.write)
        consumer = consumer or Mock()
        capture = WindowPortalCapture(connect=lambda stopping: portal, consumer=consumer, safety=safe)
        self.addCleanup(capture.close)
        return capture, portal, consumer

    def test_no_connection_until_explicit_choice_and_exact_window_options(self):
        capture, portal, _ = self.adapter()
        self.assertTrue(capture.available())
        self.assertEqual(portal.options, {})
        rows = capture.windows()
        self.assertEqual(len(rows), 1)
        options = portal.options['SelectSources']
        self.assertEqual(options['types'], ('u', 2))
        self.assertEqual(options['multiple'], ('b', False))
        self.assertEqual(options['persist_mode'], ('u', 0))
        self.assertNotIn('restore_token', options)
        self.assertIsNone(capture.capture('not-selected', 'balanced'))
        self.assertIsNone(capture.capture(rows[0][0], 'unknown'))

    def test_refuses_monitor_ambiguous_missing_or_invalid_streams(self):
        for streams in ([], [(7, {'source_type': 1})], [(7, {})],
                        [(7, {'source_type': 2})] * 2, [(True, {'source_type': 2})],
                        [(7, {'source_type': 2, 'size': (0, 600)})]):
            with self.subTest(streams=streams):
                capture, portal, _ = self.adapter(Portal(streams))
                self.assertEqual(capture.windows(), [])
                self.assertTrue(portal.closed)

    def test_missing_size_is_allowed_and_dimensions_are_bounded_by_quality(self):
        capture, _, consumer = self.adapter(Portal([(7, {'source_type': 2})]))
        key = capture.windows()[0][0]
        consumer.capture_window.return_value = b'encoded-window'
        self.assertEqual(capture.capture(key, 'low'), b'encoded-window')
        args = consumer.capture_window.call_args.args
        self.assertEqual(args[1], (7, {'source_type': 2}))
        self.assertEqual(args[2], 'low')
        self.assertLessEqual(len(consumer.capture_window.return_value), MAX_BYTES)

    def test_denied_or_old_portal_never_opens_remote_or_falls_back(self):
        capture, portal, consumer = self.adapter()
        portal.version = lambda _: 2
        self.assertEqual(capture.windows(), [])
        consumer.capture_window.assert_not_called()
        capture, portal, _ = self.adapter()
        portal.request = Mock(side_effect=Refused('cancelled'))
        self.assertEqual(capture.windows(), [])
        self.assertTrue(portal.closed)

    def test_stop_and_session_closed_invalidate_choice_and_close_remote_fd(self):
        capture, portal, consumer = self.adapter()
        key = capture.windows()[0][0]
        descriptor = capture._fd
        portal.events = [('/test/session', SESSION, 'Closed', ())]
        self.assertIsNone(capture.capture(key, 'balanced'))
        with self.assertRaises(OSError): os.fstat(descriptor)
        self.assertTrue(portal.closed)
        consumer.capture_window.assert_not_called()
        capture.stop()
        self.assertIsNone(capture.capture(key, 'balanced'))

    def test_stop_during_capture_preserves_lease_but_discards_late_pixels(self):
        capture, _, consumer = self.adapter()
        key = capture.windows()[0][0]
        def frame(fd, *_):
            capture.stop()
            os.fstat(fd)
            return b'late-window'
        consumer.capture_window.side_effect = frame
        self.assertIsNone(capture.capture(key, 'balanced'))
        with self.assertRaises(OSError): os.fstat(consumer.capture_window.call_args.args[0])

    def test_unsafe_selection_and_capture_never_use_consumer(self):
        safe = [True]
        capture, portal, consumer = self.adapter(safe=lambda: safe[0])
        key = capture.windows()[0][0]
        safe[0] = False
        self.assertIsNone(capture.capture(key, 'balanced'))
        self.assertTrue(portal.closed)
        self.assertEqual(capture.windows(), [])
        consumer.capture_window.assert_not_called()

    def test_close_cancels_pending_choice_and_prevents_late_selection(self):
        entered, release = threading.Event(), threading.Event()
        capture, portal, _ = self.adapter()
        request = portal.request
        def wait(*args, **kwargs):
            if args[1] == 'Start':
                entered.set()
                release.wait(waiting.HANG_SECONDS)
            return request(*args, **kwargs)
        portal.request = wait
        result = []
        thread = threading.Thread(target=lambda: result.extend(capture.windows()))
        thread.start()
        self.assertTrue(waiting.happened(entered))
        capture.close()
        release.set()
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, [])
        self.assertFalse(capture.available())
        self.assertTrue(portal.closed)

    def test_session_closed_under_its_chooser_ends_the_wait(self):
        import portal
        from portal_fakes import FakeBus

        for method in ('SelectSources', 'Start'):
            with self.subTest(method=method):
                bus = FakeBus(versions={'org.freedesktop.portal.ScreenCast': 6})
                self.addCleanup(os.close, bus._read)
                self.addCleanup(os.close, bus._write)
                bus.answers['CreateSession'] = (0, {'session_handle': '/test/session'})
                bus.answers[method] = lambda _body, bus=bus: bus.emit('/test/session', portal.SESSION, 'Closed', ())
                deadline = time.monotonic() + waiting.HANG_SECONDS
                capture, _, _ = self.adapter()
                capture._connect = lambda stopping: portal.Portal(
                    bus, lambda: stopping() or time.monotonic() > deadline)
                self.assertEqual(capture.windows(), [])
                self.assertEqual(len(bus.made(method)), 1)
                self.assertLess(time.monotonic(), deadline)
                self.assertTrue(bus.closed)

    def test_stop_while_connecting_never_starts_a_late_chooser(self):
        entered, release = threading.Event(), threading.Event()
        capture, portal, _ = self.adapter()
        def connect(stopping):
            entered.set()
            release.wait(waiting.HANG_SECONDS)
            self.assertTrue(stopping())
            return portal
        capture._connect = connect
        result = []
        thread = threading.Thread(target=lambda: result.extend(capture.windows()))
        thread.start()
        self.assertTrue(waiting.happened(entered))
        capture.stop()
        release.set()
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, [])
        self.assertEqual(portal.options, {})
        self.assertTrue(portal.closed)

    def test_stop_while_checking_safety_never_connects(self):
        entered, release = threading.Event(), threading.Event()
        def safe():
            entered.set()
            release.wait(waiting.HANG_SECONDS)
            return True
        capture, portal, _ = self.adapter(safe=safe)
        capture._connect = Mock(return_value=portal)
        result = []
        thread = threading.Thread(target=lambda: result.extend(capture.windows()))
        thread.start()
        self.assertTrue(waiting.happened(entered))
        capture.stop()
        release.set()
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, [])
        capture._connect.assert_not_called()

    def test_stop_before_queued_selection_begins_never_connects(self):
        capture, portal, _ = self.adapter()
        capture._connect = Mock(return_value=portal)
        selection = capture.prepare_selection()
        capture.stop()
        self.assertEqual(capture.windows(selection), [])
        capture._connect.assert_not_called()

    def test_repeated_frames_open_fresh_pipewire_remote_and_never_reuse_a_socket(self):
        capture, portal, consumer = self.adapter()
        opened = []
        call = portal.call
        def tracked(*args, **kwargs):
            result = call(*args, **kwargs)
            if args[1] == 'OpenPipeWireRemote':
                opened.append(result[0])
            return result
        portal.call = tracked
        key = capture.windows()[0][0]
        consumer.capture_window.return_value = b'window'
        self.assertEqual(capture.capture(key, 'balanced'), b'window')
        self.assertEqual(capture.capture(key, 'balanced'), b'window')
        self.assertEqual(len(opened), 2)
        self.assertEqual(consumer.capture_window.call_count, 2)
        for fd in opened:
            with self.assertRaises(OSError): os.fstat(fd)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux GStreamer ABI')
    def test_linux_consumer_encodes_synthetic_window_sizes_without_portal_pixel_limits(self):
        from core.app_beam import dimensions, QUALITIES
        from portal_screencast import PipeWireConsumer
        consumer = PipeWireConsumer()
        for quality, (width, height, _) in QUALITIES.items():
            with self.subTest(quality=quality):
                frame = consumer._pull(
                    f'videotestsrc num-buffers=1 pattern=black ! video/x-raw,width={width},height={height} '
                    '! videoconvert ! jpegenc quality=55 ! '
                    'appsink name=portal_sink max-buffers=1 drop=true sync=false',
                    width=width, height=height, max_bytes=MAX_BYTES, dimensions=dimensions)
                self.assertIsNotNone(frame)
                self.assertEqual(dimensions(frame.data), (width, height))
                self.assertLessEqual(len(frame.data), MAX_BYTES)

    def test_consumer_window_pipeline_never_uses_monitor_crop_or_unbounded_dimensions(self):
        from portal_screencast import PipeWireConsumer
        consumer = object.__new__(PipeWireConsumer)
        consumer._pull = Mock(return_value=None)
        read_fd, write_fd = os.pipe()
        try:
            self.assertIsNone(consumer.capture_window(read_fd, (7, {'source_type': 1}), 'balanced'))
            consumer._pull.assert_not_called()
            self.assertIsNone(consumer.capture_window(read_fd, (7, {'source_type': 2}), 'balanced'))
            description = consumer._pull.call_args.args[0]
            self.assertIn('path=7', description)
            self.assertIn('width=960,height=600', description)
            self.assertNotIn('videocrop', description)
            self.assertEqual(consumer._pull.call_args.kwargs['max_bytes'], MAX_BYTES)
        finally:
            os.close(read_fd)
            os.close(write_fd)


if __name__ == '__main__':
    unittest.main()
