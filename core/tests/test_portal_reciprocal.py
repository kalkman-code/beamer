"""Reciprocal snapshots use requested source pixels before input leaves home."""
import unittest

from core.portal_peek import Frame
from core.portal_runtime import PortalRuntime
from core.portal_wire import CAPABILITY, envelope


ORIGIN = dict(edge='right', offset=.5, display=None, side=None)
DESTINATION = dict(edge='left', offset=.5, display=None, side=None)


class Capture:
    def __init__(self):
        self.enabled = False
        self.permission = self.unlocked = True
        self.calls = []
        self.during = lambda: None

    def set_enabled(self, enabled): self.enabled = enabled
    def available(self): return self.enabled and self.permission
    def safe(self): return self.enabled and self.unlocked
    def stop(self): self.enabled = False

    def capture(self, region):
        self.calls.append(region)
        self.during()
        return Frame(b'jpeg', 160, 96, 'jpeg')


class ReciprocalTests(unittest.TestCase):
    def setUp(self):
        self.now = 1.
        self.messages = {'a': [], 'b': []}
        self.jobs = {'a': [], 'b': []}
        self.keys = {'a': object(), 'b': object()}
        self.access = {'a': True, 'b': True}
        self.routes = {'a': True, 'b': True}
        self.paired = {'a': True, 'b': True}
        self.captures = {name: Capture() for name in ('a', 'b')}
        self.runtimes = {}
        for name, peer in (('a', 'b'), ('b', 'a')):
            runtime = PortalRuntime(self.captures[name],
                lambda p, arrival, n=name: (0, 0, 640, 384) if self.routes[n] and self.access[n] else None,
                lambda p, n=name: self.paired[n], capture_allowed=lambda p, n=name: self.access[n],
                route_allowed=lambda p, arrival, n=name: self.routes[n],
                clock=lambda: self.now, submit=self.jobs[name].append)
            self.runtimes[name] = runtime
            runtime.attach(self.keys[name], self.keys[name], peer, (CAPABILITY,), self.messages[name].append)
            runtime.set_enabled(True)
            runtime.handle(self.keys[name], {'data': dict(kind='state', enabled=True)})
            self.messages[name].clear()
            self.addCleanup(runtime.close)

    def deliver(self, source, target):
        messages = list(self.messages[source])
        self.messages[source].clear()
        for message in messages:
            self.runtimes[target].handle(self.keys[target], message)
        return messages

    def work(self, name):
        jobs = list(self.jobs[name])
        self.jobs[name].clear()
        for job in jobs:
            job()

    def start(self):
        self.assertTrue(self.runtimes['a'].approach('b', DESTINATION, origin=ORIGIN))
        request = self.deliver('a', 'b')[0]
        reciprocal = next(message for message in self.messages['b']
                          if message['data']['kind'] == 'reciprocal_request')
        self.deliver('b', 'a')
        return request, reciprocal

    def snapshot(self):
        self.start()
        self.work('a')
        self.deliver('a', 'b')
        return self.runtimes['b'].arrival_view('a')

    def test_negotiates_v2_and_refuses_v1_only_peer(self):
        self.assertEqual(CAPABILITY, 'portal_peek_v2')
        self.runtimes['a'].detach(self.keys['a'])
        self.runtimes['a'].attach(self.keys['a'], self.keys['a'], 'b', ('portal_peek_v1',), self.messages['a'].append)
        self.assertFalse(self.runtimes['a'].approach('b', DESTINATION, origin=ORIGIN))

    def test_source_is_requested_and_both_views_remain_distinct(self):
        request, reciprocal = self.start()
        self.assertEqual(self.captures['a'].calls, [])
        self.assertEqual(reciprocal['data']['approach_token'], request['data']['token'])
        self.work('a')
        self.deliver('a', 'b')
        self.work('b')
        self.deliver('b', 'a')
        self.assertIsNotNone(self.runtimes['a'].frame)
        self.assertIsNone(self.runtimes['a'].arrival_view('b'))
        self.assertIsNone(self.runtimes['b'].frame)
        frame, until = self.runtimes['b'].arrival_view('a')
        self.assertEqual((frame.width, frame.height, until), (160, 96, 1.6))

    def test_crossing_keeps_received_snapshot_without_extending_lease(self):
        frame, until = self.snapshot()
        self.access['b'] = False
        self.runtimes['b'].leave(preserve_arrival=True)
        self.assertEqual(self.runtimes['b'].arrival_view('a'), (frame, until))
        self.now = until
        self.assertIsNone(self.runtimes['b'].arrival_view('a'))

    def test_ordinary_and_forced_leave_clear_arrival(self):
        self.assertIsNotNone(self.snapshot())
        self.runtimes['b'].leave()
        self.assertIsNone(self.runtimes['b'].arrival_view('a'))

    def test_force_overrides_preserve(self):
        self.assertIsNotNone(self.snapshot())
        self.runtimes['b'].leave(force=True, preserve_arrival=True)
        self.assertIsNone(self.runtimes['b'].arrival_view('a'))

    def test_snapshot_is_peer_session_and_route_bound(self):
        self.assertIsNotNone(self.snapshot())
        self.assertIsNone(self.runtimes['b'].arrival_view('other'))
        self.routes['b'] = False
        self.assertIsNone(self.runtimes['b'].arrival_view('a'))

    def test_all_view_revocations_clear_retained_image(self):
        for gate in ('permission', 'unlocked', 'optout', 'peer_optout', 'pairing', 'detach'):
            with self.subTest(gate=gate):
                self.setUp()
                self.assertIsNotNone(self.snapshot())
                runtime = self.runtimes['b']
                runtime.leave(preserve_arrival=True)
                if gate in ('permission', 'unlocked'):
                    setattr(self.captures['b'], gate, False)
                elif gate == 'optout': runtime.set_enabled(False)
                elif gate == 'peer_optout': runtime.handle(self.keys['b'], {'data': dict(kind='state', enabled=False)})
                elif gate == 'pairing': self.paired['b'] = False
                else: runtime.detach(self.keys['b'])
                self.assertIsNone(runtime.arrival_view('a'))

    def test_no_capture_if_source_authority_changes_before_worker(self):
        self.start()
        self.access['a'] = False
        self.work('a')
        self.assertEqual(self.captures['a'].calls, [])
        self.assertEqual(self.messages['a'], [])

    def test_no_transmission_if_source_authority_changes_during_capture(self):
        self.start()
        self.captures['a'].during = lambda: self.access.update(a=False)
        self.work('a')
        self.assertEqual(self.messages['a'], [])

    def test_writer_rechecks_source_authority_and_original_approach(self):
        self.start()
        self.work('a')
        message = self.messages['a'][-1]
        runtime = self.runtimes['a']
        self.assertTrue(runtime.may_send(self.keys['a'], message, self.keys['a']))
        self.access['a'] = False
        self.assertFalse(runtime.may_send(self.keys['a'], message, self.keys['a']))
        self.access['a'] = True
        runtime.leave()
        self.assertFalse(runtime.may_send(self.keys['a'], message, self.keys['a']))

    def test_wrong_origin_reference_and_unsolicited_reciprocal_are_rejected(self):
        self.runtimes['a'].approach('b', DESTINATION, origin=ORIGIN)
        request = self.deliver('a', 'b')[0]
        message = next(m for m in self.messages['b'] if m['data']['kind'] == 'reciprocal_request')
        for changes in ({'arrival': DESTINATION}, {'approach_token': '0'*32}, {'approach_generation': 99}):
            bad = dict(message, data=dict(message['data'], **changes))
            self.assertFalse(self.runtimes['a'].handle(self.keys['a'], bad))
        self.assertEqual(self.jobs['a'], [])
        self.runtimes['a'].leave()
        self.assertFalse(self.runtimes['a'].handle(self.keys['a'], message))

    def test_leave_preserve_does_not_keep_pending_requests_or_sends(self):
        self.start()
        self.runtimes['b'].leave(preserve_arrival=True)
        self.work('a')
        self.deliver('a', 'b')
        self.assertIsNone(self.runtimes['b'].arrival_view('a'))

    def test_source_capture_remains_globally_rate_limited(self):
        self.start()
        self.work('a')
        runtime = self.runtimes['a']
        normal = {'data': dict(kind='request', token='f'*32, generation=30, arrival=ORIGIN)}
        self.assertFalse(runtime.handle(self.keys['a'], normal))
        self.assertEqual(len(self.captures['a'].calls), 1)

    def test_wire_validates_origin_and_reciprocal_reference(self):
        request = dict(kind='request', token='a'*32, generation=1, arrival=DESTINATION, origin=ORIGIN)
        self.assertIsNotNone(envelope(request))
        self.assertIsNone(envelope(dict(request, origin=dict(ORIGIN, offset=2))))
        reciprocal = dict(kind='reciprocal_request', token='b'*32, generation=1,
            arrival=ORIGIN, approach_token='a'*32, approach_generation=1)
        self.assertIsNotNone(envelope(reciprocal))
        self.assertIsNone(envelope(dict(reciprocal, approach_generation=True)))

    def test_send_callback_cannot_extend_request_lease(self):
        runtime = self.runtimes['a']
        entry = runtime._sessions[self.keys['a']]
        send = entry['view'].send
        def delayed(peer, data):
            self.now += .1
            return send(peer, data)
        entry['view'].send = delayed
        runtime.approach('b', DESTINATION, origin=ORIGIN)
        request = self.deliver('a', 'b')[0]
        self.assertEqual(entry['outgoing']['request'][3], 1.6)
        self.deliver('b', 'a')
        self.work('a')
        response = self.messages['a'][-1]
        self.assertTrue(runtime.may_send(self.keys['a'], response, self.keys['a']))
        self.now = 1.6
        self.assertFalse(runtime.may_send(self.keys['a'], response, self.keys['a']))

    def test_arrival_callback_cannot_extend_reciprocal_request_lease(self):
        runtime = self.runtimes['b']
        entry = runtime._sessions[self.keys['b']]
        send = entry['arrival'].send
        def delayed(peer, data):
            self.now += .1
            return send(peer, data)
        entry['arrival'].send = delayed
        frame, deadline = self.snapshot()
        self.assertEqual(deadline, 1.6)
        self.now = 1.6
        self.assertIsNone(runtime.arrival_view('a'))

    def test_reciprocal_request_cannot_outlive_original_approach(self):
        self.start()
        self.now = 1.6
        self.work('a')
        self.assertEqual(self.captures['a'].calls, [])
        self.assertEqual(self.messages['a'], [])

    def test_renewed_approach_invalidates_old_reciprocal_capture(self):
        self.start()
        self.now += .34
        self.runtimes['a'].approach('b', DESTINATION, origin=dict(ORIGIN, offset=.6))
        self.work('a')
        self.assertEqual(self.captures['a'].calls, [])
        self.assertFalse(any(m['data']['kind'] == 'reciprocal_frame' for m in self.messages['a']))

    def test_all_source_gates_prevent_pixels(self):
        for gate in ('permission', 'unlocked', 'optout', 'peer_optout', 'route', 'pairing'):
            with self.subTest(gate=gate):
                self.setUp()
                self.start()
                if gate in ('permission', 'unlocked'):
                    setattr(self.captures['a'], gate, False)
                elif gate == 'optout': self.runtimes['a'].set_enabled(False)
                elif gate == 'peer_optout': self.runtimes['a'].handle(self.keys['a'], {'data': dict(kind='state', enabled=False)})
                elif gate == 'route': self.routes['a'] = False
                else: self.paired['a'] = False
                self.work('a')
                self.assertEqual(self.captures['a'].calls, [])
                self.assertFalse(any(m['data']['kind'] == 'reciprocal_frame' for m in self.messages['a']))

    def test_arrival_predicate_binds_actual_destination_without_mutating_it(self):
        self.assertIsNotNone(self.snapshot())
        runtime = self.runtimes['b']
        self.assertIsNone(runtime.arrival_view('a', matches=lambda arrival: arrival['edge'] == 'right'))
        self.assertIsNotNone(runtime.arrival_view('a', matches=lambda arrival: arrival == DESTINATION))
        self.assertIsNone(runtime.arrival_view('a', matches=lambda arrival: arrival.clear()))
        self.assertIsNotNone(runtime.arrival_view('a', matches=lambda arrival: arrival == DESTINATION))

    def test_wrong_reciprocal_frame_token_cannot_fill_arrival(self):
        self.start()
        self.work('a')
        message = self.messages['a'][-1]
        bad = dict(message, data=dict(message['data'], token='0'*32))
        self.assertFalse(self.runtimes['b'].handle(self.keys['b'], bad))
        self.assertIsNone(self.runtimes['b'].arrival_view('a'))
        self.deliver('a', 'b')
        self.assertIsNotNone(self.runtimes['b'].arrival_view('a'))

    def test_no_origin_means_no_reciprocal_capture_or_arrival_image(self):
        self.runtimes['a'].approach('b', DESTINATION)
        self.deliver('a', 'b')
        self.assertEqual(self.messages['b'], [])
        self.assertEqual(self.jobs['a'], [])
        self.assertIsNone(self.runtimes['b'].arrival_view('a'))
