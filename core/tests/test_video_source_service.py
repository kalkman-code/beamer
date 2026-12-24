"""Synthetic encoded source over real session-owned encrypted UDP."""

import socket
import unittest

from core import video_contract as v
from core.tests import made_up_time
from core.tests.test_audio_security import pair, A, B
from core.tests.test_video_security import Clock
from core.tests.responder_harness import wait_for


class Capture:
    def __init__(self):
        self.callback = None
        self.prepared = []
        self.stopped = 0

    def available(self):
        return True

    def prepare(self, display, profile):
        self.prepared.append((display, profile))
        return True

    def start(self, callback):
        self.callback = callback

    def stop(self):
        self.stopped += 1


@made_up_time.each_test
class VideoSourceTests(unittest.TestCase):
    def setUp(self):
        from core.video_source_service import VideoSourceService
        self.clock, self.capture = Clock(), Capture()
        self.a, self.b = pair()
        self.a.bind_media_peer(A, B)
        self.b.bind_media_peer(B, A)
        self.approved, self.safe = True, True
        self.authorised = True
        self.sent, self.indicators = [], []
        self.service = VideoSourceService(self.capture,
            local_approval=lambda serial: self.approved and serial == 7,
            safe=lambda: self.safe, indicator=lambda active: self.indicators.append(active),
            clock=self.clock)
        self.addCleanup(self.service.close)
        self.service.attach('link', self.a, B.hex(), '127.0.0.1', [v.CAPABILITY, 'screen-view-v1'],
                            lambda value: self.sent.append(value) or True, allowed=lambda: self.authorised)
        self.viewer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.viewer.bind(('127.0.0.1', 0))
        self.viewer.settimeout(.2)
        self.addCleanup(self.viewer.close)

    def start(self):
        self.assertTrue(self.service.start('link', 'physical-display', 'small', local_serial=7))
        offer = self.sent[-1]
        session = self.b.video_session([v.CAPABILITY], [v.CAPABILITY], clock=self.clock)
        received = self.b.open(self.a.seal(offer)[4:])
        self.rx, accepted = session.accept(received, peer_host='127.0.0.1', port=self.viewer.getsockname()[1])
        self.assertTrue(self.service.handle('link', self.a.open(self.b.seal(accepted)[4:])))
        self.assertTrue(wait_for(lambda: self.capture.callback is not None))
        self.rx.observe(self.sent[-1])

    def test_local_approval_then_acceptance_enables_encoded_udp_and_indicator(self):
        self.start()
        self.assertEqual(self.capture.prepared, [('physical-display', 'small')])
        self.assertEqual(self.indicators, [True])
        self.assertIsNotNone(self.capture.callback)
        self.capture.callback(b'bounded-h264-access-unit', 123, True)
        self.service.tick()
        packet, address = self.viewer.recvfrom(1201)
        frame = self.rx.open(packet, address)
        self.assertEqual(frame.payload, b'bounded-h264-access-unit')
        self.assertEqual((frame.frame, frame.captured_ns, frame.keyframe), (1, 123, True))

    def test_pocket_request_waits_for_local_start_and_keeps_requested_profile(self):
        from core import screen_view_request
        request = dict(type=screen_view_request.REQUEST, version=1,
                       request='a' * 32, profile='expanded')
        self.assertTrue(self.service.handle('link', request))
        self.assertEqual(self.sent[-1], screen_view_request.result('a' * 32, 'pending'))
        self.assertEqual(self.service.request_snapshot(),
                         dict(peer=B.hex(), profile='expanded'))
        self.assertEqual(self.capture.prepared, [])
        self.approved = False
        self.assertFalse(self.service.start('link', 'display', 'expanded', local_serial=7))
        self.assertEqual(self.capture.prepared, [])
        self.approved = True
        self.assertTrue(self.service.start('link', 'display', 'expanded', local_serial=7))
        self.assertEqual(self.sent[-1]['type'], 'video_offer')
        self.assertEqual(self.sent[-1]['profile'], 'expanded')
        self.assertEqual(self.service.snapshot()['request']['profile'], 'expanded')

    def test_phone_request_must_match_the_selected_peer_and_profile(self):
        self.service.handle('link', {'type': 'screen_view_request', 'version': 1,
            'request': 'd' * 32, 'profile': 'expanded'})

        self.assertFalse(self.service.start('link', 'display', 'small', local_serial=7))
        self.assertEqual(self.capture.prepared, [])
        self.assertTrue(self.service.start('link', 'display', 'expanded', local_serial=7))

    def test_expired_phone_request_is_removed_before_controls_read_it(self):
        self.service.handle('link', {'type': 'screen_view_request', 'version': 1,
            'request': 'e' * 32, 'profile': 'small'})
        self.clock.now += 31

        self.assertIsNone(self.service.request_snapshot())
        self.assertEqual(self.capture.prepared, [])

    def test_busy_source_and_unavailable_capture_refuse_new_phone_requests(self):
        self.start()
        busy = {'type': 'screen_view_request', 'version': 1,
                 'request': 'f' * 32, 'profile': 'small'}
        self.assertTrue(self.service.handle('link', busy))
        self.assertEqual(self.sent[-1]['status'], 'busy')

        self.service.stop()
        self.service.available = lambda: False
        unavailable = dict(busy, request='1' * 32)
        self.assertTrue(self.service.handle('link', unavailable))
        self.assertEqual(self.sent[-1]['status'], 'unavailable')

    def test_local_decline_clears_only_the_pending_phone_request(self):
        self.service.handle('link', {'type': 'screen_view_request', 'version': 1,
            'request': '2' * 32, 'profile': 'small'})

        self.assertTrue(self.service.decline_request(B.hex()))
        self.assertIsNone(self.service.request_snapshot())
        self.assertEqual(self.sent[-1]['status'], 'declined')

    def test_phone_cancel_removes_only_its_pending_request(self):
        from core import screen_view_request
        request = dict(type=screen_view_request.REQUEST, version=1,
                       request='b' * 32, profile='small')
        self.assertTrue(self.service.handle('link', request))
        self.assertFalse(self.service.handle('link', dict(type=screen_view_request.CANCEL,
            version=1, request='c' * 32)))
        self.assertTrue(self.service.handle('link', dict(type=screen_view_request.CANCEL,
            version=1, request='b' * 32)))
        self.assertIsNone(self.service.request_snapshot())
        self.assertEqual(self.capture.prepared, [])

    def test_phone_request_requires_the_negotiated_admission_capability(self):
        self.service._links['link']['caps'] = frozenset([v.CAPABILITY])
        self.assertFalse(self.service.handle('link', {
            'type': 'screen_view_request', 'version': 1,
            'request': 'c' * 32, 'profile': 'small'}))
        self.assertFalse(self.sent)
        self.assertEqual(self.capture.prepared, [])

    def test_expired_phone_request_is_cleared_and_reported(self):
        self.assertTrue(self.service.handle('link', {
            'type': 'screen_view_request', 'version': 1,
            'request': 'd' * 32, 'profile': 'expanded'}))

        self.clock.now += 31
        self.service.tick()

        self.assertIsNone(self.service.request_snapshot())
        self.assertEqual(self.sent[-1], {
            'type': 'screen_view_result', 'version': 1,
            'request': 'd' * 32, 'status': 'unavailable'})

    def test_no_capture_before_local_approval_or_after_remote_offer(self):
        self.approved = False
        self.assertFalse(self.service.start('link', 'display', 'small', local_serial=7))
        self.assertFalse(self.capture.prepared)
        self.assertFalse(self.service.handle('link', {'type': 'video_offer'}))
        self.assertIsNone(self.capture.callback)
        self.assertFalse(self.indicators)

    def test_remote_consent_ownership_blocks_local_capture_preparation(self):
        self.service.available = lambda: False
        self.assertFalse(self.service.start('link', 'display', 'small', local_serial=7))
        self.assertEqual(self.capture.prepared, [])
        self.assertIsNone(self.capture.callback)

    def test_safety_loss_revokes_before_next_frame_and_turns_indicator_off(self):
        self.start()
        callback = self.capture.callback
        self.safe = False
        callback(b'private-pixels', 124, True)
        self.service.tick()
        self.assertEqual(self.indicators, [True, False])
        self.assertTrue(wait_for(lambda: self.capture.stopped >= 1))
        with self.assertRaises(socket.timeout):
            self.viewer.recvfrom(1201)
        self.assertFalse(self.sent[-1]['safe'])

    def test_detach_discards_late_native_callback(self):
        self.start()
        callback = self.capture.callback
        self.service.detach('link')
        callback(b'late', 124, True)
        self.service.tick()
        self.assertEqual(self.indicators, [True, False])
        with self.assertRaises(socket.timeout):
            self.viewer.recvfrom(1201)

    def test_unaccepted_offer_times_out_without_capture(self):
        self.assertTrue(self.service.start('link', 'display', 'small', local_serial=7))
        self.clock.now += 31
        self.service.tick()
        self.assertIsNone(self.capture.callback)
        self.assertFalse(self.service.snapshot()['sharing'])

    def test_stop_refuses_queued_live_state_and_late_remote_acceptance(self):
        self.start()
        live = self.sent[-1]
        self.assertTrue(self.service.may_send('link', live))
        self.service.stop()
        self.assertFalse(self.service.may_send('link', live))
        self.assertTrue(self.service.may_send('link', self.sent[-1]))
        self.assertFalse(self.service.handle('link', dict(self.sent[0], type='video_accept')))

    def test_revocation_between_native_frame_and_next_send_discards_udp_immediately(self):
        self.start()
        self.capture.callback(b'queued-before-revocation', 123, True)
        self.authorised = False
        self.service.tick()
        with self.assertRaises(socket.timeout):
            self.viewer.recvfrom(1201)
        self.assertEqual(self.indicators, [True, False])
        self.assertFalse(self.service.snapshot()['sharing'])


if __name__ == '__main__':
    unittest.main()
