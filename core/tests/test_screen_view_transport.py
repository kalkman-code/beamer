"""Loopback phone envelopes and synthetic H264 only; no capture or native UI."""

import base64
import json
import os
from pathlib import Path
import socket
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import protocol, screen_view_contract as contract
from core import feature_flags
from core.screen_view_service import ScreenViewService, request_message, cancel_message
from core.tests.responder_harness import Machine, Initiator, entry, B, HERE, wait_for
from core.tests import made_up_time, waiting


class Source:
    def __init__(self):
        self.approval = None
        self.frames = None
        self.stopped = []

    def available(self): return True
    def observe_safety(self): return True
    def request_keyframe(self): return True

    def request_approval(self, name, profile, approved, declined):
        self.approval = (name, profile, approved, declined)

    def start(self, approval, frames, unsafe, *, on_safe=None):
        self.frames = frames

    def stop(self, reason):
        self.stopped.append(reason)


@made_up_time.each_test
@patch.object(feature_flags, "PHONE_FEATURES", True)
class ScreenViewTransportTests(unittest.TestCase):
    def test_outbound_phone_envelopes_owner_routing_and_queued_offer_revocation(self):
        from core.tests.test_link import Side, Scripted, scripted_session
        from core.tests.test_video_link_hooks import VideoHooks
        from core.tests.responder_harness import TOKENS
        source = Source()
        service = ScreenViewService(source=source)
        self.addCleanup(service.close)
        caps = ['video-v1', 'screen-view-v1']
        messages, errors = [], []
        finished = threading.Event()
        def phone(connection):
            try:
                session, hello = scripted_session(connection, TOKENS[B])
                protocol.send_msg(connection, session, protocol.welcome_v6(HERE, 'Pocket', 'ios', '1.6.0', caps, True))
                protocol.send_msg(connection, session, contract.to_wire(request_message('a' * 32, 'small'), wrapped=True))
                connection.settimeout(4)
                while True:
                    message = protocol.recv_msg(connection, session)
                    messages.append(message)
                    if message.get('type') == 'screen_view_result' and message['data']['status'] == 'stopped':
                        return
            except Exception as error:
                errors.append(repr(error))
            finally:
                finished.set()
        server = Scripted(phone)
        self.addCleanup(server.stop)
        side = Side(None)
        side.peer()['port'] = server.port
        side.peer()['platform'] = 'ios'
        identity = side.identity
        side.identity = lambda: identity(caps=caps)
        local_video = VideoHooks()
        local_video.busy = lambda: False
        local_video.may_send = lambda *_args: False
        link = side.link(screen_stream_service=service, video_service=local_video)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: source.approval is not None), (side.states, errors))
        self.assertTrue(wait_for(lambda: messages), errors)
        self.assertEqual(contract.from_wire(messages[0], wrapped=True)['status'], 'pending')
        link._deal(contract.to_wire(dict(type='video_state', version=1, source=B.hex(), destination=HERE.hex(),
            stream='b' * 32, grant='c' * 32, epoch=1, serial=1, state='live', safe=True, reason='live'), wrapped=True), 0)
        self.assertEqual(local_video.messages, [])
        link._stall.set()
        source.approval[2](SimpleNamespace(profile='small', display_id='synthetic'))
        source.frames(b'fixture', True, 1001)
        self.assertTrue(wait_for(lambda: any(m.get('type') == 'video_offer' for m in link._outbox)))
        queued = next(m for m in link._outbox if m.get('type') == 'video_offer')
        current = link._session
        self.assertTrue(service.may_send(HERE, queued, session=current))
        self.assertFalse(service.may_send(HERE, queued, session=object()))
        self.assertTrue(service.cancel(HERE))
        self.assertFalse(link.post(queued))
        link._stall.clear()
        with link._cond: link._cond.notify_all()
        self.assertTrue(waiting.happened(finished), errors)
        self.assertEqual(errors, [])
        self.assertFalse(any(m.get('type') == 'video_offer' for m in messages))
        self.assertEqual(contract.from_wire(messages[-1], wrapped=True)['status'], 'stopped')

    def test_phone_consent_first_h264_frame_and_stop_on_authenticated_link(self):
        source = Source()
        service = ScreenViewService(source=source)
        self.addCleanup(service.close)
        caps = ['video-v1', 'screen-view-v1']
        machine = Machine([entry(B, 'Pocket', platform='ios', port=0)], caps=caps)
        machine.responder._screen_stream_service = service
        service.set_consent_callback(machine.responder._screen_consent)
        machine.start()
        self.addCleanup(machine.stop)
        client = Initiator(machine)
        self.addCleanup(client.close)
        client.handshake(client.hello(platform='ios', port=0, caps=caps))
        client.session.bind_media_peer(B, HERE)
        self.assertTrue(wait_for(lambda: B.hex() in service.peers))
        request = contract.to_wire(request_message('d' * 32, 'small'), wrapped=True)
        client.send(request)
        pending = client._claim(lambda m: m.get('type') == 'screen_view_result', 2)
        self.assertEqual(contract.from_wire(pending, wrapped=True)['status'], 'pending')
        self.assertTrue(wait_for(lambda: source.approval is not None))
        self.assertIsNone(source.frames)
        self.assertTrue(service.consent_pending.is_set())
        self.assertEqual(source.approval[:2], ('Peer', 'small'))
        source.approval[2](SimpleNamespace(profile='small', display_id='synthetic'))
        self.assertFalse(service.consent_pending.is_set())
        payload = base64.b64decode(json.loads((Path(__file__).parent / 'fixtures/screen-view-grey.json').read_text())['payload_base64'])
        self.assertEqual(len(payload), 791)
        source.frames(payload, True, 1001)
        wire_offer = client._claim(lambda m: m.get('type') == 'video_offer', 2)
        self.assertIsNotNone(wire_offer)
        offer = contract.from_wire(wire_offer, wrapped=True)
        viewer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(viewer.close)
        viewer.bind(('127.0.0.1', 0))
        viewer.settimeout(2)
        video = client.session.video_session(caps, caps)
        channel, accepted = video.accept(offer, peer_host='127.0.0.1', port=viewer.getsockname()[1])
        wire_accept = contract.to_wire(accepted, wrapped=True)
        client.send(wire_accept)
        live = client._claim(lambda m: m.get('type') == 'video_state', 2)
        self.assertIsNotNone(live)
        channel.observe(contract.from_wire(live, wrapped=True))
        packet, address = viewer.recvfrom(1201)
        frame = channel.open(packet, address)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.payload, payload)
        self.assertTrue(frame.keyframe)
        cancel = contract.to_wire(cancel_message('d' * 32), wrapped=True)
        client.send(cancel)
        stopped = client._claim(lambda m: m.get('type') == 'video_state' and m['data'].get('state') == 'stopped', 2)
        self.assertIsNotNone(stopped)
        channel.observe(contract.from_wire(stopped, wrapped=True))
        with self.assertRaises(ValueError):
            channel.open(packet, address)
        self.assertTrue(wait_for(lambda: not service.owns(B)))
        self.assertTrue(source.stopped)
        self.assertEqual(machine.injected(), [])
        self.assertFalse(service.may_send(B, offer, session=service.peers[B.hex()].session))
        output = os.environ.get('BEAMER_SCREEN_STREAM_PROOF')
        if output:
            binding = {k: offer[k] for k in sorted(offer) if k not in ('type', 'port')}
            context = json.dumps(binding, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
            key = protocol.hkdf_sha256(client.session._recv_key, protocol.LINK_SALT, b'beamer-video-v1\0' + context)
            Path(output).write_text(json.dumps(dict(request=request, pending=pending, offer=wire_offer,
                accepted=wire_accept, live=live, cancel=cancel, stopped=stopped,
                synthetic_key=base64.b64encode(key).decode('ascii'), packet=base64.b64encode(packet).decode('ascii'))))

    def test_phone_envelope_rejects_flat_and_mixed_controls(self):
        request = request_message('a' * 32, 'small')
        with self.assertRaises(ValueError): contract.from_wire(request, wrapped=True)
        wrapped = contract.to_wire(request, wrapped=True)
        self.assertEqual(contract.from_wire(wrapped, wrapped=True), request)
        with self.assertRaises(ValueError): contract.from_wire(dict(wrapped, version=1), wrapped=True)
        with self.assertRaises(ValueError): contract.from_wire(dict(wrapped, data=dict(wrapped['data'], type='screen_view_cancel')), wrapped=True)


if __name__ == '__main__':
    unittest.main()
