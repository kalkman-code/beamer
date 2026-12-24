import base64
import threading
import time
import unittest

from core import app_beam, feature_flags
from core.tests.test_portal_wire import jpeg
from core.tests import made_up_time, waiting


class Capture:
    def __init__(self):
        self.calls = []

    def available(self):
        return True

    def capture(self, window, quality):
        self.calls.append((window, quality))
        return jpeg(640, 360)


@made_up_time.each_test
class AppBeamTests(unittest.TestCase):
    def test_stop_revokes_portal_selection_on_disconnect_and_timeout(self):
        from unittest.mock import Mock
        service = self.service(enabled=True)
        service.capture.stop = Mock()
        service.attach('link', 'desktop', [app_beam.CAPABILITY], lambda _: True)
        service.offer('link', 'window', 'Editor', 'balanced')
        service.detach('link')
        service.capture.stop.assert_called_once_with()
        self.assertEqual(service.snapshot()['state'], 'idle')

    def service(self, **kwargs):
        service = app_beam.Service(Capture(), allowed=lambda peer: peer == 'desktop',
                                   safe=lambda: True, **kwargs)
        self.addCleanup(service.close)
        return service

    def test_flag_off_prevents_advertisement_and_native_work(self):
        self.assertFalse(feature_flags.APP_BEAM_ENABLED)
        service = self.service()
        service.attach('link', 'desktop', [app_beam.CAPABILITY], lambda _: True)
        self.assertFalse(service.offer('link', '12:34', 'Editor', 'balanced'))
        self.assertEqual(service.capture.calls, [])
        self.assertNotIn(app_beam.CAPABILITY, app_beam.capabilities([], 'macos', enabled=False))
        self.assertNotIn(app_beam.CAPABILITY, app_beam.capabilities([], 'ios', enabled=True))

    def test_stream_requires_receiver_approval_and_bounds_frames(self):
        source = self.service(enabled=True)
        viewer = self.service(enabled=True)
        sent = []
        def send_to_viewer(message):
            sent.append(message)
            viewer.handle('in', message)
            return True
        source.attach('out', 'desktop', [app_beam.CAPABILITY], send_to_viewer)
        viewer.attach('in', 'desktop', [app_beam.CAPABILITY], lambda m: source.handle('out', m) or True)
        self.assertTrue(source.offer('out', '12:34', 'Editor', 'balanced'))
        source.tick()
        self.assertEqual(source.capture.calls, [])
        deadline = time.monotonic() + 2
        while viewer.snapshot()['incoming'] is None and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertIsNotNone(viewer.snapshot()['incoming'])
        viewer.decide(True)
        while viewer.snapshot()['state'] != 'viewing' and time.monotonic() < deadline:
            time.sleep(.005)
        viewer.tick()
        source.tick()
        while viewer.snapshot()['image'] is None and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertEqual(viewer.snapshot()['image'], jpeg(640, 360))
        self.assertEqual(source.capture.calls, [('12:34', 'balanced')])
        frame = next(m for m in sent if m['data']['kind'] == 'frame')
        self.assertTrue(source.may_send('out', frame))
        source.capture.available = lambda: False
        self.assertFalse(source.may_send('out', frame))
        source.stop()
        self.assertFalse(source.may_send('out', frame))
        self.assertIsNone(viewer.snapshot()['image'])

    def test_disconnect_and_revocation_clear_pixels_and_session(self):
        service = self.service(enabled=True)
        service.attach('old', 'desktop', [app_beam.CAPABILITY], lambda _: True)
        service.offer('old', '12:34', 'Editor', 'balanced')
        service.detach('old')
        service.attach('new', 'desktop', [app_beam.CAPABILITY], lambda _: True)
        self.assertEqual(service.snapshot()['state'], 'idle')
        self.assertFalse(service.offer('old', '12:34', 'Editor', 'balanced'))
        service.offer('new', '12:34', 'Editor', 'balanced')
        service.safe = lambda: False
        service.tick()
        self.assertEqual(service.snapshot()['state'], 'idle')

    def test_late_capture_cannot_send_after_stop(self):
        service = self.service(enabled=True)
        sent, entered, release = [], threading.Event(), threading.Event()
        service.attach('link', 'desktop', [app_beam.CAPABILITY], lambda m: sent.append(m) or True)
        service.offer('link', '12:34', 'Editor', 'balanced')
        stream = sent[0]['data']['stream']
        service.handle('link', app_beam.message('accept', stream))
        service.handle('link', app_beam.message('pull', stream))
        def capture(*_):
            entered.set()
            release.wait(2)
            return jpeg(640, 360)
        service.capture.capture = capture
        service.tick()
        self.assertTrue(waiting.happened(entered))
        service.stop()
        release.set()
        service.close()
        self.assertFalse(any(m['data']['kind'] == 'frame' for m in sent))

    def test_closed_schema_rejects_malformed_or_oversized_pixels(self):
        stream = 'a' * 32
        good = app_beam.message('frame', stream, image=base64.b64encode(jpeg(640, 360)).decode(),
                                serial=1, width=640, height=360)
        self.assertEqual(app_beam.read(good), good)
        for change in ({'width': 1}, {'width': True}, {'height': 9999},
                       {'serial': True}, {'image': '!' * 50}, {'image': 'a' * 100000},
                       {'extra': True}):
            self.assertIsNone(app_beam.read(dict(good, data=dict(good['data'], **change))))
        self.assertIsNone(app_beam.read(app_beam.message('offer', stream,
                            label='Editor', quality='unknown')))

    def test_approval_timeout_never_captures(self):
        service = self.service(enabled=True)
        service.attach('link', 'desktop', [app_beam.CAPABILITY], lambda _: True)
        service.handle('link', app_beam.message('offer', 'a' * 32, label='Editor', quality='balanced'))
        service.stop()
        service.decide(True)
        self.assertEqual(service.capture.calls, [])
        self.assertEqual(service.snapshot()['state'], 'idle')

    def test_expired_accept_or_pull_cannot_revive_a_stream_before_tick(self):
        for kind in ('accept', 'pull'):
            with self.subTest(kind=kind):
                now = [100.0]
                service = self.service(enabled=True, clock=lambda: now[0])
                sent = []
                service.attach('link', 'desktop', [app_beam.CAPABILITY], lambda m: sent.append(m) or True)
                service.offer('link', '12:34', 'Editor', 'balanced')
                stream = sent[0]['data']['stream']
                if kind == 'pull':
                    service.handle('link', app_beam.message('accept', stream))
                now[0] += 31
                self.assertFalse(service.handle('link', app_beam.message(kind, stream)))
                self.assertEqual(service.snapshot()['state'], 'idle')
                self.assertEqual(service.capture.calls, [])
