"""Paired encrypted transport and owner hand-off with no native display creation."""

import socket
import select
import threading
import time
import unittest
from types import SimpleNamespace

from core import headless_media, headless_routes, owner, protocol
from core.tests import made_up_time
from core.tests.test_audio_security import A, B, pair
from core.tests.test_headless_media_security import MODE

try:
    from core import headless_runtime as runtime
except ImportError:
    runtime = None


class Surface:
    def __init__(self):
        self.first_frame_ready = False
        self.transition_complete = False
        self.closed = []

    def prepare(self, mode, output_id, departure_edge, **kwargs):
        self.prepared = (mode, output_id, departure_edge)
        return True

    def submit_access_unit(self, payload, *, keyframe, timestamp, binding_token=None):
        self.first_frame_ready = keyframe
        return True

    def open(self):
        return self.first_frame_ready

    def close(self, reason):
        self.closed.append(reason)

    def emergency_release(self):
        self.closed.append('emergency')
        self.first_frame_ready = False


@made_up_time.each_test
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(runtime, 'headless native-adapter runtime is missing')
        self.now = [1.0]
        self.clock = lambda: self.now[0]
        self.a, self.b = pair()
        self.a.bind_media_peer(A, B)
        self.b.bind_media_peer(B, A)
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        self.sending = self.a.headless_media_session(caps, caps, clock=self.clock)
        self.receiving = self.b.headless_media_session(caps, caps, clock=self.clock)
        self.s1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for sock in (self.s1, self.s2):
            sock.bind(('127.0.0.1', 0))
            sock.setblocking(False)
            self.addCleanup(sock.close)
        self.offer = self.sending.offer('mini-display', '66' * 16, MODE, '55' * 16, 1,
                                        self.s1.getsockname()[1], approved=True, safe=True)
        self.rx, accepted = self.receiving.accept(self.b.open(self.a.seal(self.offer)[4:]),
                            peer_host='127.0.0.1', port=self.s2.getsockname()[1])
        self.tx = self.sending.finish(self.a.open(self.b.seal(accepted)[4:]), peer_host='127.0.0.1')
        state = headless_media.state_message(self.offer, 1, safe=True, reason='ready')
        self.tx.observe(state)
        self.rx.observe(self.b.open(self.a.seal(state)[4:]))

    def test_actual_udp_is_paced_without_starving_input_and_cleared_on_revoke(self):
        sender = runtime.MediaSender(self.tx, self.s1, clock=self.clock, max_packets=2)
        payload = b'encoded synthetic idr' * 200
        self.assertTrue(sender.send_access_unit(1, 100, payload, keyframe=True))
        self.assertLessEqual(sender.tick(), 2)
        self.assertGreater(sender.pending_bytes, 0)
        self.now[0] += .01
        while sender.pending_bytes:
            sender.tick()
            self.now[0] += .01
        frame = None
        deadline = time.monotonic() + .5
        while frame is None and time.monotonic() < deadline:
            if not select.select([self.s2], [], [], max(0, deadline - time.monotonic()))[0]:
                break
            try:
                frame = self.rx.receive(self.s2) or frame
            except BlockingIOError:
                continue
        self.assertIsNotNone(frame, 'the loopback access unit did not become ready')
        self.assertEqual(frame.payload, payload)
        sender.send_access_unit(2, 200, b'next', keyframe=False)
        self.tx.revoke()
        self.assertEqual(sender.pending_bytes, 0)
        self.assertFalse(sender.send_access_unit(3, 300, b'late', keyframe=True))

    def test_owner_waits_for_frame_and_animation_then_close_releases_immediately(self):
        host, mini = protocol.id_text(B), protocol.id_text(A)
        own = owner.Owner(host, self.clock)
        own.link_up(mini, True)
        surface = Surface()
        actions, restored = [], []
        controller = runtime.ViewerRuntime(own, self.receiving, self.rx, surface,
                       dispatch=actions.extend, restore=restored.append, clock=self.clock)
        route = headless_routes.compile_route(displays={'panel': dict(x=0,y=0,w=1920,h=1080)},
                    machine_id=host, peer=mini, source_display='panel', output_display='mini-display',
                    side='right', contact_span=(0,1), target_span=(0,1), live=True, authorised=True)['route']
        lease = dict(output='panel', pointer=(1919,500))
        self.assertTrue(controller.begin(route, self.offer, lease=lease, edge_offset=.5,
                                        reciprocal_accepted=True))
        self.rx._safe_at = None
        controller.tick()
        self.assertEqual(controller.visit.state, 'PREPARING', 'fresh control heartbeat is still in flight')
        self.rx.observe(headless_media.state_message(self.offer, 2, safe=True, reason='ready'))
        self.assertIsNone(own.on)
        received = None
        for packet in self.tx.seal_frame(1, 123, b'encoded-idr', keyframe=True):
            received = self.rx.open(packet, self.s1.getsockname()) or received
        self.assertFalse(controller.receive_frame(received, callback_token=999))
        self.assertTrue(controller.receive_frame(received, callback_token=controller.callback_token))
        controller.tick()
        self.assertEqual(controller.visit.state, 'ENTERING')
        own.accept(mini, dict(route=own.route, display_peer=True))
        move = dict(type='mousemove', data=dict(x=10,y=20))
        self.assertEqual(controller.input(move), [])
        controller.tick()
        self.assertEqual(controller.visit.state, 'ENTERING')
        surface.transition_complete = True
        controller.tick()
        self.assertEqual(controller.visit.state, 'REMOTE')
        self.assertTrue(any(isinstance(a, owner.Send) and a.message == move for a in actions))
        controller.close('return')
        self.assertIsNone(own.on)
        self.assertFalse(controller.local_input_suppressed)
        controller.tick()
        self.assertEqual(restored, [lease])
        self.assertTrue(controller.begin(route, self.offer, lease=lease, edge_offset=.5,
                                        reciprocal_accepted=True), 'closed presentation fence did not rearm')

    def test_emergency_invalidates_stale_callbacks_and_clears_media(self):
        own = owner.Owner(protocol.id_text(B), self.clock)
        surface = Surface()
        controller = runtime.ViewerRuntime(own, self.receiving, self.rx, surface,
                    dispatch=lambda actions: None, restore=lambda lease: None, clock=self.clock)
        controller.emergency('locked')
        self.assertFalse(surface.first_frame_ready)
        self.assertFalse(controller.local_input_suppressed)
        with self.assertRaises(ValueError):
            self.rx.check_live()

    def test_source_return_switch_closes_active_viewer_without_local_mouse_event(self):
        host, mini = protocol.id_text(B), protocol.id_text(A)
        own = owner.Owner(host, self.clock)
        own.link_up(mini, True)
        surface = Surface()
        restored = []
        controller = runtime.ViewerRuntime(own, self.receiving, self.rx, surface,
            dispatch=lambda actions:None, restore=restored.append, clock=self.clock)
        route = headless_routes.compile_route(displays={'panel': dict(x=0,y=0,w=1920,h=1080)},
            machine_id=host, peer=mini, source_display='panel', output_display='mini-display',
            side='right', contact_span=(0,1), target_span=(0,1), live=True, authorised=True)['route']
        lease = dict(output='panel', pointer=(1919,500))
        self.assertTrue(controller.begin(route, self.offer, lease=lease, edge_offset=.5,
                                         reciprocal_accepted=True))
        self.rx._safe_at = None
        self.rx.observe(headless_media.state_message(self.offer, 2, safe=True, reason='ready'))
        frame = None
        for packet in self.tx.seal_frame(1, 123, b'encoded-idr', keyframe=True):
            frame = self.rx.open(packet, self.s1.getsockname()) or frame
        self.assertTrue(controller.receive_frame(frame, callback_token=controller.callback_token))
        controller.tick()
        own.accept(mini, dict(route=own.route, display_peer=True))
        surface.transition_complete = True
        controller.tick()
        self.assertEqual(controller.visit.state, 'REMOTE')
        own.switch(mini, dict(route=own.route, next=host, edge='left', offset=.5,
                              display='panel', side='right'))
        self.assertIsNone(own.on)
        surface.transition_complete = False
        controller.tick()
        self.assertEqual(controller.visit.state, 'LEAVING')
        self.assertEqual(surface.closed, ['return'])
        surface.transition_complete = True
        controller.tick()
        self.assertEqual(restored, [lease])

    def test_byte_identity_owner_enters_sends_input_and_returns_from_headless_visit(self):
        own = owner.Owner(B, self.clock)
        own.link_up(A, True)
        actions = []
        surface = Surface()
        controller = runtime.ViewerRuntime(own, self.receiving, self.rx, surface,
            dispatch=actions.extend, restore=lambda lease:None, clock=self.clock)
        route = headless_routes.compile_route(displays={'panel': dict(x=0,y=0,w=1920,h=1080)},
            machine_id=protocol.id_text(B), peer=protocol.id_text(A), source_display='panel',
            output_display='mini-display', side='right', contact_span=(0,1),
            target_span=(0,1), live=True, authorised=True)['route']
        self.assertTrue(controller.begin(route, self.offer, lease={'output':'panel'},
                                         edge_offset=.5, reciprocal_accepted=True))
        self.rx._safe_at = None
        self.rx.observe(headless_media.state_message(self.offer, 2, safe=True, reason='ready'))
        frame = None
        for packet in self.tx.seal_frame(1, 123, b'encoded-idr', keyframe=True):
            frame = self.rx.open(packet, self.s1.getsockname()) or frame
        self.assertTrue(controller.receive_frame(frame, callback_token=controller.callback_token))
        controller.tick()
        self.assertEqual(controller.visit.state, 'ENTERING')
        self.assertEqual(own.on, A)
        focus = next(action.message for action in actions if isinstance(action, owner.Send)
                     and action.message['type'] == 'focus')
        self.assertEqual(focus['data']['target'], A)
        own.accept(A, {'route':own.route, 'display_peer':True})
        surface.transition_complete = True
        controller.tick()
        self.assertEqual(controller.visit.state, 'REMOTE')
        move = dict(type='mousemove', data=dict(x=1, y=2))
        controller.input(move)
        self.assertTrue(any(isinstance(action, owner.Send) and action.message == move
                            and action.peer == A for action in actions))
        own.switch(A, dict(route=own.route, next=B, edge='left', offset=.5,
                           display='panel', side='right'))
        surface.transition_complete = False
        controller.tick()
        self.assertEqual(controller.visit.state, 'LEAVING')
        self.assertEqual(surface.closed, ['return'])

    def test_queued_native_prepare_does_not_resurrect_an_emergency_visit(self):
        queued = []
        surface = Surface()
        controller = runtime.ViewerRuntime(owner.Owner(protocol.id_text(B), self.clock),
            self.receiving, self.rx, surface, dispatch=lambda actions:None,
            restore=lambda lease:None, clock=self.clock, schedule_native=queued.append)
        route = headless_routes.compile_route(displays={'panel': dict(x=0,y=0,w=1920,h=1080)},
            machine_id=protocol.id_text(B), peer=protocol.id_text(A), source_display='panel',
            output_display='mini-display', side='right', contact_span=(0,1),
            target_span=(0,1), live=True, authorised=True)['route']
        self.assertTrue(controller.begin(route, self.offer, lease={'output':'panel'},
                                         edge_offset=.5, reciprocal_accepted=True))
        self.assertEqual(len(queued), 1)
        self.assertFalse(hasattr(surface, 'prepared'))
        controller.emergency('locked')
        self.assertFalse(controller.local_input_suppressed)
        self.assertEqual(surface.closed, [], 'native teardown ran on the input worker')
        queued.pop(0)()
        self.assertFalse(hasattr(surface, 'prepared'), 'stale prepare reopened the closed visit')
        queued.pop(0)()
        self.assertEqual(surface.closed, ['emergency'])

    def test_queued_native_close_fences_restore_until_surface_closes(self):
        queued, restored = [], []
        host, mini = protocol.id_text(B), protocol.id_text(A)
        own = owner.Owner(host, self.clock)
        own.link_up(mini, True)
        surface = Surface()
        controller = runtime.ViewerRuntime(own, self.receiving, self.rx, surface,
            dispatch=lambda actions:None, restore=restored.append, clock=self.clock,
            schedule_native=queued.append)
        route = headless_routes.compile_route(displays={'panel': dict(x=0,y=0,w=1920,h=1080)},
            machine_id=host, peer=mini, source_display='panel', output_display='mini-display',
            side='right', contact_span=(0,1), target_span=(0,1), live=True, authorised=True)['route']
        lease = {'output':'panel'}
        self.assertTrue(controller.begin(route, self.offer, lease=lease,
                                         edge_offset=.5, reciprocal_accepted=True))
        queued.pop(0)()
        self.rx._safe_at = None
        self.rx.observe(headless_media.state_message(self.offer, 2, safe=True, reason='ready'))
        frame = None
        for packet in self.tx.seal_frame(1, 123, b'encoded-idr', keyframe=True):
            frame = self.rx.open(packet, self.s1.getsockname()) or frame
        self.assertTrue(controller.receive_frame(frame, callback_token=controller.callback_token))
        controller.tick()
        own.accept(mini, {'route':own.route, 'display_peer':True})
        surface.transition_complete = True
        controller.tick()
        self.assertEqual(controller.visit.state, 'REMOTE')
        controller.close('return')
        self.assertIsNone(own.on)
        controller.tick()
        self.assertEqual(controller.visit.state, 'LEAVING')
        self.assertEqual(restored, [])
        queued.pop(0)()
        controller.tick()
        self.assertEqual(restored, [lease])

    def test_failed_ui_queue_releases_input_without_native_teardown_on_caller(self):
        surface = Surface()
        failures = []
        def unavailable(_callback):
            error = RuntimeError('UI loop is gone')
            failures.append(error)
            raise error
        controller = runtime.ViewerRuntime(owner.Owner(protocol.id_text(B), self.clock),
            self.receiving, self.rx, surface, dispatch=lambda actions:None,
            restore=lambda lease:None, clock=self.clock, schedule_native=unavailable)
        route = headless_routes.compile_route(displays={'panel': dict(x=0,y=0,w=1920,h=1080)},
            machine_id=protocol.id_text(B), peer=protocol.id_text(A), source_display='panel',
            output_display='mini-display', side='right', contact_span=(0,1),
            target_span=(0,1), live=True, authorised=True)['route']
        with self.assertLogs(runtime.LOGGER, level='ERROR') as logged:
            self.assertFalse(controller.begin(route, self.offer, lease={'output':'panel'},
                                              edge_offset=.5, reciprocal_accepted=True))
            self.assertEqual(controller.visit.state, 'LOCAL')
            self.assertFalse(controller.local_input_suppressed)
            self.assertEqual(surface.closed, [], 'native teardown escaped onto the input worker')
            self.assertFalse(controller.begin(route, self.offer, lease={'output':'panel'},
                                              edge_offset=.5, reciprocal_accepted=True))
        self.assertEqual([(type(error), str(error)) for error in failures],
                         [(RuntimeError, 'UI loop is gone')] * 2)
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [('core.headless_runtime', 'ERROR', 'Could not queue headless native release', (), RuntimeError, failures[1])])
        self.assertIs(failures[1].__context__, failures[0])

    def test_service_never_creates_a_source_from_a_peer_offer(self):
        self.assertTrue(hasattr(runtime, 'LinkService'), 'trusted link media controller is missing')
        offers, channels, posts = [], [], []
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        service = runtime.LinkService(caps, on_offer=lambda key, offer: offers.append(offer),
                    on_channel=lambda *args: channels.append(args), on_stop=lambda key: None,
                    clock=self.clock)
        key = object()
        _unused, fresh = pair()
        fresh.bind_media_peer(B, A)
        service.attach(key, fresh, protocol.id_text(A), '127.0.0.1', caps, posts.append)
        service.handle(key, self.offer)
        self.assertEqual(offers, [self.offer])
        self.assertEqual(posts, [])
        self.assertEqual(channels, [])
        channel = service.accept_offer(key, self.offer, port=0)
        self.assertIs(channels[0][1], channel)
        self.assertIs(channels[0][3], False)
        self.assertEqual(posts[0]['type'], 'headless_accept')
        sock = service.socket_for(key, False)
        self.assertEqual(sock.gettimeout(), 0)
        self.assertEqual(posts[0]['port'], sock.getsockname()[1])
        service.handle(key, headless_media.state_message(self.offer, 1, safe=True, reason='ready'))
        self.assertTrue(hasattr(service, 'feedback'), 'viewer has no authenticated IDR request')
        self.assertTrue(service.feedback(key, keyframe=True))
        self.assertEqual(posts[-1]['type'], 'headless_feedback')
        self.assertTrue(posts[-1]['keyframe'])
        service.detach(key)
        self.assertEqual(sock.fileno(), -1)
        with self.assertRaises(ValueError):
            channel.check_live()

    def test_capture_controller_sends_fake_native_encoded_frame_over_paired_udp(self):
        self.assertTrue(hasattr(runtime, 'SourceRuntime'), 'source/link runtime glue is missing')
        from core.headless_source import HeadlessSource, GrantStore
        from core.tests.test_headless_source import FakeDisplay
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            grants = GrantStore(Path(directory) / 'approval.json')
            source = HeadlessSource(grants, FakeDisplay())
            viewer_id = B.hex()
            source.authorise_viewer(viewer_id, attended=True)
            self.assertTrue(source.prepare(MODE, viewer_id, locally_approved=True,
                     authorisation_context=dict(logged_in=True, unlocked=True, paused=False,
                                                session_id='12'*16)))
            states = []
            class Service:
                def source_state(_self, key, *, safe, reason):
                    states.append(safe)
                    message = headless_media.state_message(self.offer, len(states)+1,
                                                           safe=safe, reason=reason)
                    self.tx.observe(message)
                    self.rx.observe(message)
                def stop(_self, key):
                    self.sending.stop()
            controller = runtime.SourceRuntime(source, Service(), object(), self.tx, self.s1,
                                                clock=self.clock)
            self.assertTrue(controller.start())
            self.assertTrue(source._native.capture_callback(b'fake-native-recorded-frame', 123))
            self.assertGreater(controller.sender.pending_bytes, 0)
            self.assertGreater(controller.tick(), 0)
            self.assertTrue(select.select([self.s2], [], [], .5)[0])
            frame = self.rx.receive(self.s2)
            self.assertEqual(frame.payload, b'\x00\x00\x00\x01\x26\x01idr')
            self.assertTrue(frame.keyframe)
            controller.stop('locked')
            self.assertEqual(states, [True, False])
            self.assertFalse(source.safety_state['safe'])
            self.assertEqual(controller.sender.pending_bytes, 0)

    def test_media_workers_deliver_large_idr_without_waiting_for_app_ticks(self):
        self.assertTrue(hasattr(runtime, 'MediaReceiver'), 'independent receive worker is missing')
        # Bound loopback backlog: a descheduled receiver must not turn this worker test into UDP loss.
        credits = threading.BoundedSemaphore(32)

        def sendto(packet, address):
            if not credits.acquire(blocking=False):
                raise BlockingIOError
            try:
                return self.s1.sendto(packet, address)
            except BaseException:
                credits.release()
                raise

        def recvfrom(size):
            received = self.s2.recvfrom(size)
            credits.release()
            return received

        tx_socket = SimpleNamespace(gettimeout=self.s1.gettimeout, sendto=sendto)
        rx_socket = SimpleNamespace(gettimeout=self.s2.gettimeout,
                                    fileno=self.s2.fileno, recvfrom=recvfrom)
        sender = runtime.MediaSender(self.tx, tx_socket, clock=self.clock)
        receiver = runtime.MediaReceiver(self.rx, rx_socket)
        self.addCleanup(sender.stop)
        self.addCleanup(receiver.stop)
        sender.start_worker()
        receiver.start_worker()
        payload = b'IDR recorded synthetic bytes' * 20000
        self.assertTrue(sender.send_access_unit(1, 123, payload, keyframe=True))
        self.assertTrue(receiver.ready.wait(1), 'media progress depends on GUI app ticks')
        frame = receiver.pop()
        self.assertEqual(frame.payload, payload)

    def test_application_coordinator_negotiates_configured_peer_and_renews_epoch(self):
        self.assertTrue(hasattr(runtime, 'SessionCoordinator'), 'application orchestration is missing')
        from core.headless_source import HeadlessSource, GrantStore
        from core.tests.test_headless_source import FakeDisplay
        import tempfile
        from pathlib import Path
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        a, b = pair()
        a.bind_media_peer(A, B)
        b.bind_media_peer(B, A)
        with tempfile.TemporaryDirectory() as directory:
            source = HeadlessSource(GrantStore(Path(directory) / 'grants.json'), FakeDisplay())
            source.authorise_viewer(B.hex(), attended=True)
            installed = []
            host, peer = protocol.id_text(B), protocol.id_text(A)
            own = owner.Owner(host, self.clock)
            own.link_up(peer, True)
            def route(offer):
                return headless_routes.compile_route(displays={'panel':dict(x=0,y=0,w=1920,h=1080)},
                    machine_id=host, peer=peer, source_display='panel', output_display=offer['display'],
                    side='right', contact_span=(0,1), target_span=(0,1), live=True, authorised=True)['route']
            viewer = runtime.SessionCoordinator(caps, role='viewer', peer_id=peer, mode=MODE,
                viewer_factory=lambda media, channel, sock: runtime.ViewerRuntime(own, media, channel,
                    Surface(), dispatch=lambda actions:None, restore=lambda lease:None,
                    clock=self.clock, sock=sock),
                route_factory=route, install_viewer=lambda value, **kwargs: installed.append(value),
                clock=self.clock)
            sender = runtime.SessionCoordinator(caps, role='source', peer_id=host, mode=MODE,
                source_factory=lambda:source, local_context=lambda:dict(logged_in=True,unlocked=True,
                    paused=False,session_id='12'*16), clock=self.clock)
            self.addCleanup(viewer.stop)
            self.addCleanup(sender.stop)
            ka, kb = object(), object()
            viewer.attach(kb, b, peer, '127.0.0.1', caps,
                    lambda message: sender.handle(ka, a.open(b.seal(message)[4:])))
            sender.attach(ka, a, host, '127.0.0.1', caps,
                    lambda message: viewer.handle(kb, b.open(a.seal(message)[4:])))
            self.assertEqual(installed, [], 'crossing armed before the source delivered an IDR')
            source._native.capture_callback(b'first recorded frame', 123)
            value = viewer._sessions[kb]['runtime']
            self.assertTrue(value.receiver.ready.wait(1))
            viewer.tick()
            self.assertEqual(len(installed), 1)
            ticks, queued = [], []
            original_tick = value.tick
            value.tick = lambda:ticks.append(True)
            viewer.schedule = queued.append
            viewer.tick()
            viewer.tick()
            self.assertEqual(len(queued), 1, 'viewer ticks queued faster than the UI can drain them')
            queued.pop()()
            self.assertEqual(ticks, [True], 'the coordinator never advanced its viewer runtime')
            value.tick = original_tick
            viewer.schedule = lambda callback:callback()
            self.assertEqual(sender.service._links[ka]['offers'][True]['epoch'], 1)
            offer = sender._sessions[ka]['offer']
            binding = dict(visit_id=offer['visit'], output_id=offer['output'],
                           display_id=offer['display'], mode=offer['mode'],
                           generation=offer['mode_generation'])
            self.assertTrue(sender.authorised_input_binding(host, binding))
            self.assertFalse(sender.authorised_input_binding(peer, binding))
            self.assertFalse(sender.authorised_input_binding(host, dict(binding, display_id='1')))
            slot = sender.service._links[ka]
            original_post, held = slot['post'], []
            def defer_offer(message):
                if message['type'] == 'headless_offer':
                    held.append(message)
                    return True
                return original_post(message)
            slot['post'] = defer_offer
            for _ in range(180):
                self.now[0] += .25
                sender.tick()
            self.assertEqual(sender.service._links[ka]['offers'][True]['epoch'], 2)
            self.assertEqual(len(held), 1)
            self.assertTrue(sender.authorised_input_binding(host, binding),
                            'the accepted same-scope input grant vanished during renewal')
            sender.service.source_state(ka, safe=True, reason='ready')
            self.now[0] += .25
            source_runtime = sender._sessions[ka]['runtime']
            source_runtime.tick()
            self.assertFalse(source_runtime._stopped,
                             'a pending same-scope renewal killed capture at the next heartbeat')
            self.assertTrue(sender.authorised_input_binding(host, binding))
            self.now[0] += 3.01
            self.assertFalse(sender.authorised_input_binding(host, binding),
                             'an unanswered renewal retained input beyond its bounded grace')
            slot['post'] = original_post
            self.assertTrue(viewer.handle(kb, b.open(a.seal(held.pop())[4:])))
            self.assertTrue(sender.authorised_input_binding(host, binding))
            self.assertEqual(len(installed), 1, 'renewal must reuse the existing overlay')
            sender.suspend()
            self.assertFalse(sender.authorised_input_binding(host, binding))

    def test_asynchronous_detach_still_stops_the_prepared_source(self):
        from core.headless_source import HeadlessSource, GrantStore
        from core.tests.test_headless_source import FakeDisplay
        from pathlib import Path
        import tempfile
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        a, _b = pair()
        a.bind_media_peer(A, B)
        callbacks = []
        with tempfile.TemporaryDirectory() as directory:
            native = FakeDisplay()
            source = HeadlessSource(GrantStore(Path(directory) / 'grants.json'), native)
            source.authorise_viewer(B.hex(), attended=True)
            coordinator = runtime.SessionCoordinator(caps, role='source', peer_id=protocol.id_text(B),
                mode=MODE, source_factory=lambda:source,
                local_context=lambda:dict(logged_in=True,unlocked=True,paused=False,session_id='12'*16),
                schedule=callbacks.append, clock=self.clock)
            key = object()
            coordinator.attach(key, a, protocol.id_text(B), '127.0.0.1', caps, lambda message:True)
            callbacks.pop(0)()
            self.assertIsNotNone(source.prepared_binding)
            coordinator.detach(key)
            while callbacks:
                callbacks.pop(0)()
            self.assertTrue(native.destroyed, 'scheduled cleanup lost the detached state')

    def test_heartbeat_continues_while_native_capture_start_is_blocked(self):
        heartbeat = threading.Event()
        count = []
        class Source:
            safety_state = {'safe':True, 'state':'live'}
            def start(_self, sender):
                return heartbeat.wait(.8)
            def stop(_self, reason):
                pass
        class Service:
            def source_state(_self, key, *, safe, reason):
                if safe:
                    count.append(1)
                    if len(count) > 1:
                        heartbeat.set()
            def stop(_self, key):
                pass
        controller = runtime.SourceRuntime(Source(), Service(), object(), self.tx, self.s1,
                                            clock=self.clock)
        self.addCleanup(controller.stop)
        self.assertTrue(controller.start(), 'capture startup starved its media heartbeat')

    def test_failed_heartbeat_stops_source_and_releases_idle_input_authority(self):
        released = threading.Event()
        stopped = []
        class Source:
            safety_state = {'safe':True, 'state':'live'}
            def start(_self, sender):
                return True
            def stop(_self, reason):
                stopped.append(reason)
            def request_keyframe(_self):
                pass
        class Service:
            def source_state(_self, key, *, safe, reason):
                if safe and reason != 'starting':
                    raise ValueError('control post failed')
            def stop(_self, key):
                released.set()
        controller = runtime.SourceRuntime(Source(), Service(), object(), self.tx, self.s1,
                                            clock=self.clock)
        self.addCleanup(controller.stop)
        self.assertTrue(controller.start())
        self.now[0] += .25
        self.assertTrue(released.wait(1), 'failed heartbeat left source authority live until app tick')
        self.assertEqual(stopped, ['link_lost'])

    def test_pending_renewal_expiry_stops_source_and_releases_idle_authority(self):
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        released, stopped = [], []
        service = runtime.LinkService(caps, on_offer=lambda *args:None,
            on_channel=lambda *args:None, on_stop=released.append, clock=self.clock)
        key = object()
        service.attach(key, self.a, protocol.id_text(B), '127.0.0.1', caps,
                       lambda message:True)
        slot = service._links[key]
        slot['offers'][True], slot['channels'][True] = self.offer, self.tx
        slot['serial'] = 1
        class Source:
            safety_state = {'safe':True, 'state':'live'}
            def start(_self, sender):
                return True
            def stop(_self, reason):
                stopped.append(reason)
            def request_keyframe(_self):
                pass
        controller = runtime.SourceRuntime(Source(), service, key, self.tx, self.s1,
                                           clock=self.clock)
        self.assertTrue(controller.start())
        service.source_offer(key, self.offer['display'], self.offer['output'],
            self.offer['mode'], self.offer['visit'], self.offer['mode_generation'], 0,
            approved=True, safe=True)
        self.now[0] += 3.01
        controller.tick()
        self.assertTrue(controller._stopped)
        self.assertEqual(stopped, ['link_lost'])
        self.assertEqual(released, [key], 'renewal timeout left source ownership live while idle')

    def test_duplicate_paired_legs_cannot_prepare_two_sources(self):
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        callbacks = []
        coordinator = runtime.SessionCoordinator(caps, role='source', peer_id=protocol.id_text(B),
                mode=MODE, schedule=callbacks.append, clock=self.clock)
        self.addCleanup(coordinator.stop)
        first, second = object(), object()
        coordinator.attach(first, self.a, protocol.id_text(B), '127.0.0.1', caps, lambda m:True)
        coordinator.attach(second, self.a, protocol.id_text(B), '127.0.0.1', caps, lambda m:True)
        self.assertEqual(len(coordinator._sessions), 1)
        self.assertEqual(len(callbacks), 1, 'both TCP legs scheduled display creation')
        coordinator.detach(first)
        coordinator.attach(second, self.a, protocol.id_text(B), '127.0.0.1', caps, lambda m:True)
        self.assertIn(second, coordinator._sessions)

    def test_lock_unlock_retries_and_new_source_advances_generation(self):
        from unittest.mock import Mock
        context = dict(logged_in=True, unlocked=True, paused=False, session_id='12'*16)
        native = Mock()
        native.prepare.return_value = True
        native.prepared_binding = dict(display_id='fresh-display', generation=1)
        coordinator = runtime.SessionCoordinator([], role='source', peer_id=protocol.id_text(B),
            mode=MODE, source_factory=lambda:native, local_context=lambda:dict(context), clock=self.clock)
        service = Mock()
        service.source_offer.side_effect = lambda *a, **kw: {'mode_generation':a[5]}
        coordinator.service = service
        key = object()
        coordinator.attach(key, self.a, protocol.id_text(B), '127.0.0.1', [], lambda m:True)
        self.assertEqual(service.source_offer.call_args.args[5], 1)
        state = coordinator._sessions[key]
        state.update(installed=True, visited=True, source_ready=True, awaiting_channel=True)
        coordinator._stopped(key)
        self.assertFalse(state['installed'])
        self.assertFalse(state['visited'])
        context['unlocked'] = False
        coordinator.tick()
        self.assertEqual(service.source_offer.call_count, 1)
        context['unlocked'] = True
        coordinator.tick()
        self.assertEqual(service.source_offer.call_count, 2, 'unlock did not retry the stopped source')
        self.assertEqual(service.source_offer.call_args.args[5], 2)

    def test_missing_native_viewer_stops_admitted_channel(self):
        from unittest.mock import Mock
        coordinator = runtime.SessionCoordinator([], role='viewer', peer_id=protocol.id_text(A),
            mode=MODE, viewer_factory=Mock(side_effect=OSError('native library unavailable')))
        coordinator.service = Mock()
        key = object()
        coordinator.attach(key, self.b, protocol.id_text(A), '127.0.0.1', [], lambda m:True)
        coordinator._admitted(key, self.rx, self.offer, False)
        coordinator.service.stop.assert_called_once_with(key)

    def test_local_lock_revokes_media_without_detaching_authenticated_link(self):
        from unittest.mock import Mock
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        coordinator = runtime.SessionCoordinator(caps, role='source', peer_id=protocol.id_text(B),
            mode=MODE, schedule=lambda fn:None)
        key = object()
        coordinator.attach(key, self.a, protocol.id_text(B), '127.0.0.1', caps, lambda m:True)
        native = Mock()
        state = coordinator._sessions[key]
        state['source'], state['context'] = native, {'unlocked':True}
        coordinator.suspend()
        self.assertIn(key, coordinator._sessions)
        self.assertIn(key, coordinator.service._links)
        self.assertIsNone(state['source'])
        self.assertIsNone(state['context'])

    def test_source_unsafe_rechecks_receiver_even_without_more_input(self):
        from unittest.mock import Mock
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        rechecked = []
        coordinator = runtime.SessionCoordinator(caps, role='source', peer_id=protocol.id_text(B),
            mode=MODE, schedule=lambda fn:None, on_source_unsafe=lambda:rechecked.append(True))
        key = object()
        coordinator.attach(key, self.a, protocol.id_text(B), '127.0.0.1', caps, lambda m:True)
        coordinator._sessions[key]['runtime'] = Mock()
        coordinator.service.source_state = Mock()
        coordinator._source_state(key, {'safe':False, 'state':'revoked'})
        self.assertEqual(rechecked, [True])
        coordinator._stopped(key)
        self.assertEqual(rechecked, [True, True], 'media teardown left held input until another event')


if __name__ == '__main__':
    unittest.main()
