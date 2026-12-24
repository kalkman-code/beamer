"""Portal peeks use paired encrypted links, bounded queues and session revocation."""

import unittest
import threading
from unittest import mock

from core import protocol, receiver
from core.tests.responder_harness import B, CAPS, HERE, Machine, Settings, entry, wait_for
from core.tests.test_link import Side
from core.tests.test_portal_wire import frame, jpeg, request
from core.tests import made_up_time, waiting


class PortalHooks:
    def __init__(self):
        self.attached = []
        self.detached = []
        self.messages = []
        self.allowed = True

    def attach(self, key, session, peer_id, caps, post):
        self.attached.append((key, session, peer_id, caps, post))

    def detach(self, key):
        self.detached.append(key)

    def handle(self, key, message):
        self.messages.append((key, message))

    def may_send(self, key, message, session):
        return self.allowed and key is session and key not in self.detached


@made_up_time.each_test
class PortalLinkHookTests(unittest.TestCase):
    def connection(self, *, inbound_service=True, enabled=True):
        inbound, outbound = PortalHooks(), PortalHooks()
        inbound.enabled = outbound.enabled = enabled
        machine = Machine([entry(B, 'Near')], caps=list(CAPS))
        if inbound_service:
            machine.responder._portal_peek_service = inbound
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        link = side.link(portal_peek_service=outbound)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: side.ups))
        if inbound_service and enabled:
            self.assertTrue(wait_for(lambda: inbound.attached and outbound.attached))
        return machine, side, link, inbound, outbound

    def test_real_encrypted_bidirectional_frames_are_bound_to_unique_session(self):
        from core import portal_wire
        machine, side, link, inbound, outbound = self.connection()
        outgoing = portal_wire.envelope(request())
        incoming = portal_wire.envelope(frame())
        self.assertTrue(outbound.attached[0][4](outgoing))
        self.assertTrue(inbound.attached[0][4](incoming))
        self.assertTrue(wait_for(lambda: inbound.messages and outbound.messages))
        self.assertEqual(outgoing, inbound.messages[0][1])
        self.assertEqual(incoming, outbound.messages[0][1])
        self.assertNotIn(incoming, side.messages)
        self.assertIs(outbound.attached[0][0], link._session)
        self.assertIs(inbound.attached[0][0], machine.responder._links[B].session)
        old_post = outbound.attached[0][4]
        link.stop()
        self.assertTrue(wait_for(lambda: inbound.attached[0][0] in inbound.detached))
        self.assertIn(outbound.attached[0][0], outbound.detached)
        self.assertFalse(old_post(outgoing))

    def test_old_peer_does_not_advertise_or_accept_portal_messages(self):
        from core import portal_wire
        _machine, _side, link, _inbound, outbound = self.connection(inbound_service=False)
        self.assertEqual([], outbound.attached)
        self.assertNotIn(portal_wire.CAPABILITY, link._caps)
        self.assertFalse(link.post(portal_wire.envelope(request())))

    def test_default_off_services_leave_ordinary_capabilities_unchanged(self):
        from core import portal_wire
        _machine, _side, link, inbound, outbound = self.connection(enabled=False)
        self.assertEqual([], inbound.attached)
        self.assertEqual([], outbound.attached)
        self.assertEqual(frozenset(CAPS), link._caps)
        self.assertEqual(frozenset(CAPS), link._own_caps)
        self.assertNotIn(portal_wire.CAPABILITY, link._caps)

    def test_unsafe_or_superseded_links_never_dispatch(self):
        from core import portal_wire
        machine, _side, link, inbound, outbound = self.connection()
        message = portal_wire.envelope(request())
        for field in ('via_tunnel', '_secure_endpoint'):
            setattr(link, field, True)
            self.assertFalse(link.post(message))
            link._deal(message, 0)
            self.assertEqual([], outbound.messages)
            setattr(link, field, False)
        stale = machine.responder._links.pop(B)
        try:
            machine.responder._dispatch(stale, message)
            self.assertEqual([], inbound.messages)
        finally:
            machine.responder._links[B] = stale
        machine.settings.data['peers'][0].update(group_id='synthetic', group_existing=False)
        self.assertFalse(machine.responder.send(B, message))
        machine.responder._dispatch(stale, message)
        self.assertEqual([], inbound.messages)

    def test_only_latest_frame_waits_behind_input_and_disable_drops_queued_pixels(self):
        from core import portal_wire
        _machine, _side, link, inbound, outbound = self.connection()
        link._stall.set()
        try:
            for generation in (1, 2, 3):
                self.assertTrue(link.post(portal_wire.envelope(dict(frame(), generation=generation))))
            queued = [message for message in link._bulk_outbox if message['type'] == portal_wire.MESSAGE]
            self.assertEqual(1, len(queued))
            self.assertEqual(3, queued[0]['data']['generation'])
            self.assertGreater(link._queued_bytes, 0)
            outbound.allowed = False
        finally:
            link._stall.clear()
            with link._cond:
                link._cond.notify_all()
        link.flush()
        self.assertEqual([], inbound.messages)

    def test_responder_writer_rechecks_consent_before_sealing(self):
        from core import portal_wire
        settings = Settings([entry(B, 'Peer')])
        book = receiver.PeerBook(settings.load, settings.save)
        service = PortalHooks()
        server = receiver.LinkResponder(book, lambda: {}, status_callback=lambda *_: None,
                                         portal_peek_service=service)
        server._check_available = mock.Mock(side_effect=[True, True, False])
        session = mock.Mock(spec=['seal', 'revoke_media'])
        sock = mock.Mock(spec=['send', 'shutdown'])
        link = receiver._Link(sock, session, B, protocol.key_id(settings.data['peers'][0]['token']),
            '127.0.0.1', 'Peer', [portal_wire.CAPABILITY], None, [portal_wire.CAPABILITY],
            True, platform='macos', port=24820)
        self.addCleanup(link.close)
        server._links[B] = link
        self.assertTrue(server.send(B, portal_wire.envelope(frame())))
        service.allowed = False
        server._writer(link)
        session.seal.assert_not_called()


class SyntheticCapture:
    def __init__(self):
        self.enabled = False
        self.calls = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block = False

    def set_enabled(self, enabled): self.enabled = enabled
    def available(self): return self.enabled
    def safe(self): return True
    def stop(self): self.enabled = False

    def capture(self, region):
        from core.portal_peek import Frame
        self.calls.append(region)
        self.entered.set()
        if self.block:
            self.release.wait(2)
        return Frame(jpeg(), 16, 9, 'jpeg')


@made_up_time.each_test
class PortalRuntimeLinkTests(unittest.TestCase):
    def connection(self):
        from core.portal_runtime import PortalRuntime
        source_capture, viewer_capture = SyntheticCapture(), SyntheticCapture()
        source = PortalRuntime(source_capture, lambda peer, arrival: (0, 0, 640, 384), lambda peer: True)
        viewer = PortalRuntime(viewer_capture, lambda peer, arrival: (0, 0, 640, 384), lambda peer: True)
        for runtime in (source, viewer):
            runtime.set_enabled(True)
            self.addCleanup(runtime.close)
        machine = Machine([entry(B, 'Near')], caps=list(CAPS))
        machine.responder._portal_peek_service = source
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        link = side.link(portal_peek_service=viewer)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: source._sessions and viewer._sessions
            and all(entry['opted'] for entry in source._sessions.values())
            and all(entry['opted'] for entry in viewer._sessions.values())))
        return source, viewer, source_capture, viewer_capture

    def test_real_runtime_worker_frame_crosses_encrypted_link_to_canonical_byte_peer(self):
        source, viewer, source_capture, _viewer_capture = self.connection()
        self.assertTrue(viewer.approach(HERE, request()['arrival']))
        self.assertTrue(wait_for(lambda: viewer.frame is not None))
        self.assertEqual((16, 9), (viewer.frame.width, viewer.frame.height))
        self.assertEqual([(0, 0, 640, 384)], source_capture.calls)
        viewer.leave()
        self.assertIsNone(viewer.frame)

    def test_disable_and_route_change_discard_native_capture_finishing_late(self):
        for revoke in ('disable', 'route'):
            with self.subTest(revoke=revoke):
                source, viewer, capture, _viewer_capture = self.connection()
                capture.block = True
                self.assertTrue(viewer.approach(HERE, request()['arrival']))
                self.assertTrue(waiting.happened(capture.entered))
                if revoke == 'disable':
                    source.set_enabled(False)
                else:
                    source.leave(force=True)
                capture.release.set()
                self.assertTrue(wait_for(lambda: not source._busy))
                self.assertIsNone(viewer.frame)


if __name__ == '__main__':
    unittest.main()
