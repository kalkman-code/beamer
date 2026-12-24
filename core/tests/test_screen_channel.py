"""Generated VID1 packets over a fresh paired TCP channel, without capture."""

import base64
import socket
import time
import unittest

from core import protocol
from core.tests import made_up_time
from core.tests.responder_harness import wait_for
from core.tests.test_audio_security import A, B, TOKEN, pair
from core.tests.test_video_source_service import Capture
from core.video_source_service import VideoSourceService


@made_up_time.each_test
class ScreenChannelTests(unittest.TestCase):
    def setUp(self):
        self.capture, self.posts, self.indicators = Capture(), [], []
        self.desktop, self.phone = pair()
        self.desktop.bind_media_peer(A, B)
        self.phone.bind_media_peer(B, A)
        self.allowed = True
        self.service = VideoSourceService(self.capture, local_approval=lambda serial: serial == 7,
            safe=lambda: True, indicator=self.indicators.append)
        self.addCleanup(self.service.close)
        self.caps = ['video-v1', 'phone_screen_v1']
        self.attach()

    def attach(self):
        self.service.attach('link', self.desktop, B.hex(), '127.0.0.1', self.caps,
            lambda value: self.posts.append(value) or True, allowed=lambda: self.allowed)

    def start(self, **fields):
        return self.service.start('link', 'synthetic-display', 'small', local_serial=7,
            channel_request=dict(stream='a' * 32, direction='computer-to-phone', **fields))

    def connect(self, *, stream='a' * 32, direction='computer-to-phone', token=TOKEN):
        sock = socket.create_connection(('127.0.0.1', self.posts[-1]['port']), timeout=2)
        self.addCleanup(sock.close)
        session = protocol.LinkSession(token, protocol.ROLE_INITIATOR)
        sock.sendall(session.preamble())
        session.accept_preamble(protocol.recv_link_preamble(sock, time.monotonic() + 2))
        protocol.send_msg(sock, session, dict(type='phone_screen', data=dict(
            kind='start', stream=stream, direction=direction)))
        return sock, session

    def accepted(self):
        self.assertTrue(self.start())
        sock, session = self.connect()
        self.assertEqual(session.open(protocol.recv_frame(sock)), dict(type='phone_screen',
            data=dict(kind='accepted', stream='a' * 32, direction='computer-to-phone')))
        self.assertNotEqual(session.share, self.desktop.share)
        video = self.phone.video_session(self.caps, self.caps)
        receiver, accepted = video.accept(self.posts[0], peer_host='127.0.0.1',
            port=sock.getsockname()[1])
        self.assertTrue(self.service.handle('link', accepted))
        self.assertTrue(wait_for(lambda: self.capture.callback is not None))
        receiver.observe(self.posts[-1])
        return sock, session, receiver

    def test_existing_encrypted_video_packet_crosses_fresh_paired_channel(self):
        sock, session, receiver = self.accepted()
        self.capture.callback(b'synthetic-h264', 123, True)
        self.service.tick()
        outer = session.open(protocol.recv_frame(sock))
        self.assertEqual(outer['data']['kind'], 'packet')
        packet = base64.b64decode(outer['data']['payload'], validate=True)
        frame = receiver.open(packet, ('127.0.0.1', self.posts[0]['port']))
        self.assertEqual((frame.payload, frame.captured_ns), (b'synthetic-h264', 123))
        self.assertEqual(self.indicators, [True])

    def test_capability_alone_keeps_default_udp_transport(self):
        self.assertTrue(self.service.start('link', 'synthetic-display', 'small', local_serial=7))
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(('127.0.0.1', 0))
        udp.settimeout(2)
        self.addCleanup(udp.close)
        receiver, accepted = self.phone.video_session(self.caps, self.caps).accept(
            self.posts[0], peer_host='127.0.0.1', port=udp.getsockname()[1])
        self.assertTrue(self.service.handle('link', accepted))
        self.assertTrue(wait_for(lambda: self.capture.callback is not None))
        receiver.observe(self.posts[-1])
        self.capture.callback(b'udp-still-works', 123, True)
        self.service.tick()
        packet, address = udp.recvfrom(1201)
        self.assertEqual(receiver.open(packet, address).payload, b'udp-still-works')

    def test_explicit_channel_requires_peer_capability_before_prepare(self):
        self.caps = ['video-v1']
        self.attach()
        self.assertFalse(self.start())
        self.assertEqual(self.capture.prepared, [])
        self.assertEqual(self.posts, [])

    def test_invalid_channel_request_is_refused_before_prepare(self):
        for request in ({}, {'stream': '0' * 32, 'direction': 'computer-to-phone'},
                        {'stream': 'a' * 32, 'direction': 'phone-to-computer'},
                        {'stream': 'a' * 32, 'direction': 'computer-to-phone', 'extra': True}):
            with self.subTest(request=request):
                self.assertFalse(self.service.start('link', 'synthetic-display', 'small',
                    local_serial=7, channel_request=request))
        self.assertEqual(self.capture.prepared, [])

    def test_wrong_direction_closes_connection_without_capture(self):
        self.assertTrue(self.start())
        sock, _ = self.connect(direction='phone-to-computer')
        self.assertEqual(sock.recv(1), b'')
        self.assertIsNone(self.capture.callback)
        self.assertEqual(self.indicators, [])

    def test_wrong_grant_closes_connection_without_capture(self):
        self.assertTrue(self.start())
        sock, _ = self.connect(stream='b' * 32)
        self.assertEqual(sock.recv(1), b'')
        self.assertIsNone(self.capture.callback)

    def test_wrong_pairing_token_cannot_open_channel(self):
        self.assertTrue(self.start())
        with self.assertRaises((protocol.ProtocolError, protocol.ConnectionClosed, OSError)):
            self.connect(token=protocol.id_text(bytes(reversed(range(32)))))
        self.assertIsNone(self.capture.callback)

    def test_parent_session_revocation_closes_idle_channel(self):
        sock, _, _ = self.accepted()
        self.desktop.revoke_media()
        self.assertEqual(sock.recv(1), b'')
        self.service.tick()
        self.assertFalse(self.service.snapshot()['sharing'])

    def test_permission_revocation_closes_pending_listener(self):
        self.assertTrue(self.start())
        port = self.posts[-1]['port']
        self.allowed = False
        def refused():
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.1):
                    return False
            except OSError:
                return True
        self.assertTrue(wait_for(refused))

    def test_stop_closes_live_channel_and_rejects_late_frames(self):
        sock, _, _ = self.accepted()
        callback = self.capture.callback
        self.service.stop()
        callback(b'late', 124, True)
        self.service.tick()
        self.assertEqual(sock.recv(1), b'')
        self.assertFalse(self.service.snapshot()['sharing'])
        self.assertEqual(self.indicators, [True, False])

    def test_parent_permission_revocation_closes_idle_channel(self):
        sock, _, _ = self.accepted()
        self.allowed = False
        self.assertEqual(sock.recv(1), b'')
        self.service.tick()
        self.assertFalse(self.service.snapshot()['sharing'])
        self.assertEqual(self.indicators, [True, False])

    def test_detach_closes_pending_listener(self):
        self.assertTrue(self.start())
        port = self.posts[-1]['port']
        self.service.detach('link')
        with self.assertRaises(OSError):
            socket.create_connection(('127.0.0.1', port), timeout=.5)


if __name__ == '__main__':
    unittest.main()
