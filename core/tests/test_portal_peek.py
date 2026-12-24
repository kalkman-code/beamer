"""Synthetic opt-in and lease checks; no screen capture or native imports."""

import base64
import copy
import threading
import unittest

from core import portal_peek as peek
from core.tests import waiting


ARRIVAL = {'edge': 'left', 'offset': 0.25, 'display': 'main', 'side': 'left'}
REGION = (0, 100, 160, 96)


class Clock:
    def __init__(self):
        self.now = 1.0

    def __call__(self):
        return self.now


class PortalPeekTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.sent = []
        self.captured = []
        self.resolved = []
        self.service = peek.PortalPeek(self.capture, lambda peer, message: self.sent.append((peer, message)),
                                       self.resolve, clock=self.clock)

    def capture(self, region):
        self.captured.append(region)
        return peek.Frame(b'jpeg', 160, 96, 'jpeg')

    def resolve(self, arrival):
        self.resolved.append(arrival)
        return REGION

    def ready(self, peer='peer'):
        self.service.set_enabled(True)
        self.service.set_capture_access(permission=True, safe_desktop=True)
        self.service.set_peer(peer, authenticated=True, direct=True,
                              capability=True, opted_in=True)

    def request(self, token='a' * 32, generation=1):
        return {'kind': 'request', 'token': token, 'generation': generation,
                'arrival': dict(ARRIVAL)}

    def frame_message(self, request, frame=b'jpeg', width=160, height=96, codec='jpeg'):
        return {'kind': 'frame', 'token': request['token'],
                'generation': request['generation'], 'width': width,
                'height': height, 'codec': codec,
                'image': base64.b64encode(frame).decode('ascii')}

    def test_default_off_never_calls_capture_resolver_or_send(self):
        self.service.set_peer('peer', authenticated=True, direct=True,
                              capability=True, opted_in=True)
        self.service.set_capture_access(permission=True, safe_desktop=True)
        self.assertFalse(self.service.approach('peer', ARRIVAL))
        self.assertFalse(self.service.receive('peer', self.request()))
        self.assertEqual((self.captured, self.resolved, self.sent), ([], [], []))
        self.assertIsNone(self.service.frame)

    def test_missing_any_local_capture_gate_refuses_before_resolving(self):
        for permission, safe in ((False, True), (True, False), (False, False)):
            with self.subTest(permission=permission, safe=safe):
                self.ready()
                self.service.set_capture_access(permission=permission, safe_desktop=safe)
                self.assertFalse(self.service.receive('peer', self.request()))
        self.assertEqual((self.captured, self.resolved, self.sent), ([], [], []))

    def test_missing_any_peer_gate_refuses_requests_and_capture(self):
        gates = dict(authenticated=True, direct=True, capability=True, opted_in=True)
        for missing in gates:
            with self.subTest(missing=missing):
                self.ready()
                self.service.set_peer('peer', **dict(gates, **{missing: False}))
                self.assertFalse(self.service.approach('peer', ARRIVAL))
                self.assertFalse(self.service.receive('peer', self.request()))
        self.assertEqual((self.captured, self.resolved, self.sent), ([], [], []))

    def test_captures_only_locally_resolved_region_and_sends_bounded_frame(self):
        self.ready()
        self.assertTrue(self.service.receive('peer', self.request()))
        self.assertEqual(self.resolved, [ARRIVAL])
        self.assertEqual(self.captured, [REGION])
        peer, response = self.sent[0]
        self.assertEqual(peer, 'peer')
        self.assertEqual(response, self.frame_message(self.request()))

    def test_remote_coordinates_and_invalid_arrival_never_reach_resolver(self):
        self.ready()
        for arrival in (dict(ARRIVAL, x=100), dict(ARRIVAL, offset=float('nan')),
                        dict(ARRIVAL, offset=True), dict(ARRIVAL, edge='diagonal'),
                        dict(ARRIVAL, offset=1.1), dict(ARRIVAL, display='x' * 129)):
            request = dict(self.request(), arrival=arrival)
            self.assertFalse(self.service.receive('peer', request))
        self.assertEqual((self.captured, self.resolved, self.sent), ([], [], []))

    def test_capture_cadence_is_three_frames_per_second_globally(self):
        self.ready()
        self.service.set_peer('other', authenticated=True, direct=True,
                              capability=True, opted_in=True)
        self.assertTrue(self.service.receive('peer', self.request()))
        self.service.leave()
        self.assertFalse(self.service.receive('other', self.request('b' * 32)))
        self.clock.now += 1 / 3
        self.assertTrue(self.service.receive('other', self.request('c' * 32)))
        self.assertEqual(len(self.captured), 2)

    def test_single_active_peer_cannot_be_replaced_by_an_incoming_request(self):
        self.ready()
        self.service.set_peer('other', authenticated=True, direct=True,
                              capability=True, opted_in=True)
        self.assertTrue(self.service.receive('peer', self.request()))
        self.clock.now += 0.34
        self.assertFalse(self.service.receive('other', self.request('b' * 32)))
        self.assertEqual(len(self.captured), 1)
        self.clock.now += 0.27
        self.assertTrue(self.service.receive('other', self.request('c' * 32)))

    def test_only_matching_pending_peer_token_generation_is_accepted(self):
        self.ready()
        self.assertTrue(self.service.approach('peer', ARRIVAL))
        request = self.sent[-1][1]
        message = self.frame_message(request)
        self.assertFalse(self.service.receive('other', message))
        self.assertFalse(self.service.receive('peer', dict(message, token='b' * 32)))
        self.assertFalse(self.service.receive('peer', dict(message, generation=message['generation'] + 1)))
        self.assertTrue(self.service.receive('peer', message))
        self.assertEqual(self.service.frame, peek.Frame(b'jpeg', 160, 96, 'jpeg'))

    def test_pending_frame_expires_at_short_lease_deadline(self):
        self.ready()
        self.service.approach('peer', ARRIVAL)
        request = self.sent[-1][1]
        self.clock.now += 0.6
        self.assertFalse(self.service.receive('peer', self.frame_message(request)))
        self.assertIsNone(self.service.frame)

    def test_latest_only_frame_expires_without_incoming_messages(self):
        self.ready()
        self.service.approach('peer', ARRIVAL)
        request = self.sent[-1][1]
        self.service.receive('peer', self.frame_message(request, b'first'))
        self.assertFalse(self.service.receive('peer', self.frame_message(request, b'replay')))
        self.assertEqual(self.service.frame.data, b'first')
        self.service.approach('peer', ARRIVAL)
        request = self.sent[-1][1]
        self.service.receive('peer', self.frame_message(request, b'last'))
        self.assertEqual(self.service.frame.data, b'last')
        self.clock.now += 0.6
        self.assertIsNone(self.service.frame)

    def test_leave_disable_and_disconnect_clear_frames_and_pending_tokens(self):
        for revoke in (self.service.leave, lambda: self.service.set_enabled(False),
                       lambda: self.service.disconnect('peer')):
            with self.subTest(revoke=revoke):
                self.ready()
                self.service.approach('peer', ARRIVAL)
                request = self.sent[-1][1]
                message = self.frame_message(request)
                self.assertTrue(self.service.receive('peer', message))
                revoke()
                self.assertIsNone(self.service.frame)
                self.assertFalse(self.service.receive('peer', message))

    def test_each_approach_replaces_token_and_rejects_earlier_frames(self):
        self.ready()
        self.service.approach('peer', ARRIVAL)
        old = self.sent[-1][1]
        self.service.approach('peer', dict(ARRIVAL, offset=0.75))
        current = self.sent[-1][1]
        self.assertNotEqual(old['token'], current['token'])
        self.assertFalse(self.service.receive('peer', self.frame_message(old)))
        self.assertTrue(self.service.receive('peer', self.frame_message(current)))

    def test_disable_leave_disconnect_permission_and_expiry_during_capture_drop_result(self):
        actions = (lambda: self.service.set_enabled(False), self.service.leave,
                   lambda: self.service.disconnect('peer'),
                   lambda: self.service.set_capture_access(permission=False, safe_desktop=True),
                   lambda: self.service.set_capture_access(permission=True, safe_desktop=False),
                   lambda: setattr(self.clock, 'now', self.clock.now + 0.6))
        for index, revoke in enumerate(actions, 1):
            with self.subTest(revoke=revoke):
                self.ready()
                self.clock.now += 1
                self.sent.clear()

                def capture(region):
                    revoke()
                    return peek.Frame(b'jpeg', 160, 96, 'jpeg')

                self.service.capture = capture
                self.assertFalse(self.service.receive('peer', self.request(generation=index)))
                self.assertEqual(self.sent, [])

    def test_invalid_encoded_frames_are_rejected_in_both_directions(self):
        self.ready()
        for index, frame in enumerate((peek.Frame(b'', 160, 96, 'jpeg'),
                      peek.Frame(b'x' * (12 * 1024 + 1), 160, 96, 'jpeg'),
                      peek.Frame(b'x', 161, 96, 'jpeg'), peek.Frame(b'x', 160, 97, 'jpeg'),
                      peek.Frame(b'x', True, 96, 'jpeg'), peek.Frame(b'x', 160, 96, 'png')), 1):
            with self.subTest(frame=repr(frame)[:80]):
                self.clock.now += 1
                self.service.capture = lambda region: frame
                self.assertFalse(self.service.receive('peer', self.request(generation=index)))
                self.assertEqual(self.sent, [])
                self.service.approach('peer', ARRIVAL)
                request = self.sent.pop()[1]
                message = self.frame_message(request, frame.data, frame.width, frame.height, frame.codec)
                self.assertFalse(self.service.receive('peer', message))
                self.service.leave()

    def test_invalid_wire_frame_is_silent_and_does_not_replace_latest(self):
        self.ready()
        for value in ('!', 'a' * 20000, None, 123):
            self.service.approach('peer', ARRIVAL)
            request = self.sent[-1][1]
            valid = self.frame_message(request)
            self.assertFalse(self.service.receive('peer', dict(valid, image=value)))
            self.assertFalse(self.service.receive('peer', valid))
        self.service.approach('peer', ARRIVAL)
        request = self.sent[-1][1]
        valid = self.frame_message(request)
        self.assertTrue(self.service.receive('peer', valid))
        self.assertFalse(self.service.receive('peer', self.frame_message(request, b'replay')))
        self.assertEqual(self.service.frame.data, b'jpeg')

    def test_failures_resolve_capture_and_send_are_silent(self):
        def fail(*args):
            raise RuntimeError('synthetic adapter failure')

        for stage in ('resolve', 'capture', 'send'):
            with self.subTest(stage=stage):
                self.setUp()
                self.ready()
                setattr(self.service, stage, fail)
                self.assertFalse(self.service.receive('peer', self.request()))
                self.assertIsNone(self.service.frame)

    def test_malformed_envelopes_do_not_capture(self):
        self.ready()
        for value in (None, [], {}, {'kind': 'request'},
                      dict(self.request(), token='bad'),
                      dict(self.request(), generation=True),
                      dict(self.request(), generation=0),
                      dict(self.request(), ttl=1000)):
            self.assertFalse(self.service.receive('peer', copy.deepcopy(value)))
        self.assertEqual((self.captured, self.resolved, self.sent), ([], [], []))

    def test_extreme_remote_offset_is_silently_rejected(self):
        self.ready()
        self.assertFalse(self.service.receive('peer', dict(
            self.request(), arrival=dict(ARRIVAL, offset=10 ** 1000))))
        self.assertEqual((self.captured, self.resolved, self.sent), ([], [], []))

    def test_disabling_on_another_thread_during_capture_prevents_send(self):
        self.ready()
        started, finish = threading.Event(), threading.Event()
        outcomes = []

        def capture(region):
            started.set()
            finish.wait(2)
            return peek.Frame(b'jpeg', 160, 96, 'jpeg')

        self.service.capture = capture
        worker = threading.Thread(target=lambda: outcomes.append(
            self.service.receive('peer', self.request())))
        worker.start()
        try:
            self.assertTrue(waiting.happened(started))
            self.service.set_enabled(False)
        finally:
            finish.set()
            waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertEqual(outcomes, [False])
        self.assertEqual(self.sent, [])

    def test_resolver_revocation_prevents_capture(self):
        self.ready()

        def resolve(arrival):
            self.service.set_enabled(False)
            return REGION

        self.service.resolve = resolve
        self.assertFalse(self.service.receive('peer', self.request()))
        self.assertEqual((self.captured, self.sent), ([], []))

    def test_capture_request_cannot_be_replayed_after_cadence_or_leaving(self):
        self.ready()
        request = self.request()
        self.assertTrue(self.service.receive('peer', request))
        self.clock.now += 0.34
        self.assertFalse(self.service.receive('peer', request))
        self.service.leave()
        self.clock.now += 1
        self.assertFalse(self.service.receive('peer', request))
        self.assertEqual(len(self.captured), 1)
        self.assertTrue(self.service.receive('peer', self.request('b' * 32, generation=2)))

    def test_oldest_capture_request_still_rejected_after_one_hundred_requests(self):
        self.ready()
        for index in range(100):
            self.clock.now += 1
            self.assertTrue(self.service.receive('peer', self.request(f'{index:032x}', generation=index + 1)))
        self.service.leave()
        self.clock.now += 1
        self.assertFalse(self.service.receive('peer', self.request(f'{0:032x}', generation=1)))
        self.assertFalse(self.service.receive('peer', self.request('f' * 32, generation=100)))
        self.assertEqual(len(self.captured), 100)

    def test_oversized_local_source_crops_do_not_capture(self):
        self.ready()
        for index, region in enumerate(((0, 0, 16384, 16384), (0, 0, 641, 96),
                                        (0, 0, 160, 385), (0, 0, 0, 96))):
            with self.subTest(region=region):
                self.clock.now += 1
                self.service.resolve = lambda arrival: region
                self.assertFalse(self.service.receive('peer', self.request(f'{index:032x}', generation=index + 1)))
        self.assertEqual((self.captured, self.sent), ([], []))

    def test_frame_diagnostics_do_not_include_image_bytes(self):
        frame = peek.Frame(b'private-frame-pixels', 160, 96, 'jpeg')
        self.assertNotIn('private-frame-pixels', repr(frame))

    def test_each_capture_failure_revokes_previous_frame_and_lease(self):
        def fail(*args):
            raise RuntimeError('synthetic')

        for stage, failure in (('resolve', fail), ('resolve', lambda arrival: None),
                               ('capture', fail), ('capture', lambda region: None),
                               ('capture', lambda region: peek.Frame(b'x', 200, 96, 'jpeg')),
                               ('send', fail), ('send', lambda peer, message: False)):
            with self.subTest(stage=stage, failure=failure):
                self.setUp()
                self.ready()
                self.service.approach('peer', ARRIVAL)
                request = self.sent[-1][1]
                self.assertTrue(self.service.receive('peer', self.frame_message(request)))
                self.clock.now += 0.34
                setattr(self.service, stage, failure)
                self.assertFalse(self.service.receive('peer', self.request()))
                self.assertIsNone(self.service.frame)
                self.assertIsNone(self.service._active_peer)

    def test_failed_old_capture_cannot_revoke_newer_pending_request(self):
        self.ready()
        current = []

        def capture(region):
            self.assertTrue(self.service.approach('peer', ARRIVAL))
            current.append(self.sent[-1][1])
            return None

        self.service.capture = capture
        self.assertFalse(self.service.receive('peer', self.request()))
        self.assertTrue(self.service.receive('peer', self.frame_message(current[0])))
        self.assertEqual(self.service.frame.data, b'jpeg')

    def test_failed_old_approach_send_cannot_revoke_newer_pending_request(self):
        self.ready()
        original = self.service.send
        current = []

        def send(peer, message):
            self.service.send = original
            self.assertTrue(self.service.approach(peer, ARRIVAL))
            current.append(self.sent[-1][1])
            return False

        self.service.send = send
        self.assertFalse(self.service.approach('peer', ARRIVAL))
        self.assertTrue(self.service.receive('peer', self.frame_message(current[0])))

    def test_peer_observations_are_bounded_and_unadmitted_peers_are_not_stored(self):
        for index in range(1000):
            self.service.set_peer(f'unadmitted-{index}')
        self.assertEqual(len(self.service._peers), 0)
        self.ready()
        for index in range(37):
            self.service.set_peer(f'admitted-{index}', authenticated=True, direct=True,
                                  capability=True, opted_in=True)
        self.assertEqual(len(self.service._peers), 32)
        self.assertFalse(self.service.approach('admitted-100', ARRIVAL))

    def test_generation_reset_requires_trusted_disconnect_not_opt_in_toggle(self):
        self.ready()
        request = self.request(generation=100)
        self.assertTrue(self.service.receive('peer', request))
        self.service.set_peer('peer')
        self.ready()
        self.clock.now += 1
        self.assertFalse(self.service.receive('peer', self.request(generation=1)))
        self.service.disconnect('peer')
        self.ready()
        self.assertTrue(self.service.receive('peer', self.request(generation=1)))
