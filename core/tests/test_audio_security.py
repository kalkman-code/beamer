"""Synthetic pairings only; no native audio, real settings or GUI imports."""

import socket
import select
import unittest
import hashlib
import hmac

from nacl.bindings import crypto_aead_chacha20poly1305_ietf_decrypt
from nacl.exceptions import CryptoError

from core import protocol, receiver
from core.tests import made_up_time, test_link


A, B, C = b'a' * 16, b'b' * 16, b'c' * 16
TOKEN = protocol.id_text(bytes(range(32)))
STREAM = b's' * 16


def pair(token=TOKEN):
    a = protocol.LinkSession(token, protocol.ROLE_INITIATOR)
    b = protocol.LinkSession(token, protocol.ROLE_RESPONDER)
    b.accept_preamble(a.preamble())
    a.accept_preamble(b.preamble())
    b.open(a.seal({'type': 'hello'})[4:])
    a.open(b.seal({'type': 'welcome'})[4:])
    return a, b


@made_up_time.each_test
class AudioSecurityTests(unittest.TestCase):
    def channels(self, clock=lambda: 1.):
        a, b = pair()
        a.bind_media_peer(A, B)
        b.bind_media_peer(B, A)
        tx = a.audio_channel(STREAM, sending=True, endpoint=('127.0.0.1', 24822), clock=clock)
        rx = b.audio_channel(STREAM, sending=False, endpoint=('127.0.0.1', 24823), clock=clock)
        return a, b, tx, rx

    def test_media_hkdf_domain_is_independent_of_control_keys(self):
        a, _, tx, _ = self.channels()
        packet = tx.seal(0, 0, 123, b'opus')
        prk = hmac.new(protocol.LINK_SALT, a._send_key, hashlib.sha256).digest()
        key = hmac.new(prk, b'beamer-audio-v1\0' + A + B + STREAM + b'\x01', hashlib.sha256).digest()
        self.assertEqual(crypto_aead_chacha20poly1305_ietf_decrypt(packet[76:], packet[:76], bytes(12), key), b'opus')
        with self.assertRaises(CryptoError):
            crypto_aead_chacha20poly1305_ietf_decrypt(packet[76:], packet[:76], bytes(12), a._send_key)
        wrong = hmac.new(prk, b'beamer-audio-v1\0' + A + C + STREAM + b'\x01', hashlib.sha256).digest()
        with self.assertRaises(CryptoError):
            crypto_aead_chacha20poly1305_ietf_decrypt(packet[76:], packet[:76], bytes(12), wrong)

    def test_control_offer_accept_uses_control_peer_host_and_authenticated_ports(self):
        a, b = pair()
        a.bind_media_peer(A, B)
        b.bind_media_peer(B, A)
        self.assertTrue(hasattr(a, 'audio_offer'), 'missing authenticated audio negotiation')
        offer = a.audio_offer(STREAM, 24823)
        received = b.open(a.seal(offer)[4:])
        rx, accepted = b.accept_audio_offer(received, peer_host='127.0.0.1', port=24822)
        reply = a.open(b.seal(accepted)[4:])
        tx = a.finish_audio_offer(offer, reply, peer_host='127.0.0.1')
        packet = tx.seal(0, 0, 0, b'opus')
        self.assertEqual(rx.open(packet, ('127.0.0.1', 24823))[3], b'opus')
        for changed in (dict(received, source=protocol.id_text(C)), dict(received, port=0),
                        dict(received, port=True), dict(received, version=2), dict(received, host='8.8.8.8')):
            with self.assertRaises((ValueError, protocol.ProtocolError)):
                b.accept_audio_offer(changed, peer_host='127.0.0.1', port=24822)
        with self.assertRaises((ValueError, protocol.ProtocolError)):
            a.finish_audio_offer(offer, dict(reply, stream=protocol.id_text(b't' * 16)), peer_host='127.0.0.1')

    def test_export_requires_authenticated_frame_and_admitted_identity(self):
        a = protocol.LinkSession(TOKEN, protocol.ROLE_INITIATOR)
        self.assertTrue(hasattr(a, 'bind_media_peer'), 'missing authenticated media binding')
        with self.assertRaises(protocol.ProtocolError):
            a.bind_media_peer(A, B)
        a, b = pair()
        with self.assertRaises(protocol.ProtocolError):
            a.audio_channel(STREAM, sending=True, endpoint=('127.0.0.1', 24822))
        for own, peer in ((A, A), (bytes(16), B), (A, b'x')):
            with self.assertRaises(ValueError):
                a.bind_media_peer(own, peer)
        a.bind_media_peer(A, B)
        with self.assertRaises(protocol.ProtocolError):
            a.bind_media_peer(A, C)

    def test_reordering_replay_and_bad_tag_leave_window_intact(self):
        _, _, tx, rx = self.channels()
        packets = [tx.seal(i, i * 480, 123, b'opus') for i in range(4)]
        damaged = packets[3][:-1] + bytes([packets[3][-1] ^ 1])
        with self.assertRaises(ValueError):
            rx.open(damaged, ('127.0.0.1', 24823))
        for i in (3, 0, 2, 1):
            self.assertEqual(rx.open(packets[i], ('127.0.0.1', 24823)), (i, i * 480, 123, b'opus'))
        with self.assertRaises(ValueError):
            rx.open(packets[3], ('127.0.0.1', 24823))

    def test_foreign_peer_direction_session_stream_and_endpoint_are_refused(self):
        a, b, tx, rx = self.channels()
        packet = tx.seal(0, 0, 123, b'opus')
        with self.assertRaises(ValueError):
            rx.open(packet, ('127.0.0.1', 9999))
        self.assertEqual(rx.open(packet, ('127.0.0.1', 24823))[3], b'opus')
        other_a, other_b = pair()
        other_a.bind_media_peer(A, B)
        other_b.bind_media_peer(B, A)
        foreign_a, foreign_b = pair()
        foreign_b.bind_media_peer(C, A)
        candidates = (
            a.audio_channel(STREAM, sending=False, endpoint=('127.0.0.1', 24823)),
            b.audio_channel(b't' * 16, sending=False, endpoint=('127.0.0.1', 24823)),
            other_b.audio_channel(STREAM, sending=False, endpoint=('127.0.0.1', 24823)),
            foreign_b.audio_channel(STREAM, sending=False, endpoint=('127.0.0.1', 24823)),
        )
        for candidate in candidates:
            with self.assertRaises(ValueError):
                candidate.open(packet, ('127.0.0.1', 24823))

    def test_revocation_stops_existing_handles_and_future_exports(self):
        a, b, tx, rx = self.channels()
        packet = tx.seal(0, 0, 0, b'opus')
        b.revoke_media()
        with self.assertRaises(ValueError):
            rx.open(packet, ('127.0.0.1', 24823))
        with self.assertRaises(protocol.ProtocolError):
            b.audio_channel(b't' * 16, sending=False, endpoint=('127.0.0.1', 24823))
        a.revoke_media()
        with self.assertRaises(ValueError):
            tx.seal(1, 480, 0, b'opus')

    def test_route_revocation_cannot_reset_nonce_or_replay_state(self):
        a, _, tx, _ = self.channels()
        tx.seal(0, 0, 0, b'x')
        tx.revoke()
        with self.assertRaises(protocol.ProtocolError):
            a.audio_channel(STREAM, sending=True, endpoint=('127.0.0.1', 24822))

    def test_packet_bounds_and_wrong_direction(self):
        _, _, tx, rx = self.channels()
        for seq, sample, payload in ((0, 0, b''), (0, 0, b'x' * 1200), (1, 0, b'x'), (2**64, 0, b'x')):
            with self.assertRaises(ValueError):
                tx.seal(seq, sample, 0, payload)
        for packet in (b'', b'x' * 1201):
            with self.assertRaises(ValueError):
                rx.open(packet, ('127.0.0.1', 24823))
        with self.assertRaises(ValueError):
            rx.seal(0, 0, 0, b'x')
        with self.assertRaises(ValueError):
            tx.open(b'x', ('127.0.0.1', 24822))
        packet = tx.seal(0, 0, 0, b'x' * 1108)
        self.assertEqual(len(packet), 1200)
        self.assertEqual(len(rx.open(packet, ('127.0.0.1', 24823))[3]), 1108)

    def test_rate_expiry_and_channel_count_are_bounded(self):
        now = [1.]
        a, _, tx, rx = self.channels(clock=lambda: now[0])
        packets = [tx.seal(i, i * 480, 0, b'x') for i in range(64)]
        with self.assertRaises(ValueError):
            tx.seal(64, 30720, 0, b'x')
        for _ in range(64):
            with self.assertRaises(ValueError):
                rx.open(b'bad', ('127.0.0.1', 24823))
        with self.assertRaises(ValueError):
            rx.open(packets[0], ('127.0.0.1', 24823))
        now[0] += .01
        self.assertEqual(rx.open(packets[0], ('127.0.0.1', 24823))[0], 0)
        tx.seal(64, 30720, 0, b'x')
        for i in range(1, 8):
            a.audio_channel(i.to_bytes(16, 'big'), sending=True, endpoint=('127.0.0.1', 24822))
        with self.assertRaises(protocol.ProtocolError):
            a.audio_channel(b'u' * 16, sending=True, endpoint=('127.0.0.1', 24822))
        now[0] += 60
        with self.assertRaises(ValueError):
            tx.seal(65, 31200, 0, b'x')

    def test_authenticated_header_and_expired_replay_window(self):
        now = [1.]
        _, _, tx, rx = self.channels(clock=lambda: now[0])
        first = tx.seal(0, 0, 0, b'x')
        latest = tx.seal(128, 128 * 480, 0, b'x')
        for index in (0, 4, 20, 36, 52, 60, 76):
            changed = bytearray(latest)
            changed[index] ^= 1
            with self.assertRaises(ValueError):
                rx.open(bytes(changed), ('127.0.0.1', 24823))
        rx.open(latest, ('127.0.0.1', 24823))
        with self.assertRaises(ValueError):
            rx.open(first, ('127.0.0.1', 24823))

    def test_real_udp_reads_only_one_bounded_datagram(self):
        a, b = pair()
        a.bind_media_peer(A, B)
        b.bind_media_peer(B, A)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sender.bind(('127.0.0.1', 0))
            sock.bind(('127.0.0.1', 0))
            sender.setblocking(False)
            sock.setblocking(False)
            tx = a.audio_channel(STREAM, sending=True, endpoint=sock.getsockname())
            rx = b.audio_channel(STREAM, sending=False, endpoint=sender.getsockname())
            sender.sendto(b'x' * 5000, sock.getsockname())
            self.assertTrue(select.select([sock], [], [], 1)[0])
            with self.assertRaises(ValueError):
                rx.receive(sock)
            tx.send(sender, 0, 0, 123, b'opus')
            self.assertTrue(select.select([sock], [], [], 1)[0])
            self.assertEqual(rx.receive(sock), (0, 0, 123, b'opus'))

    def test_unsupported_ipv6_is_refused_before_negotiating_a_channel(self):
        a, b = pair()
        a.bind_media_peer(A, B)
        with self.assertRaises(ValueError):
            a.audio_channel(STREAM, sending=True, endpoint=('::1', 24822))

    def test_broadcast_multicast_and_unspecified_endpoints_are_refused(self):
        a, b = pair()
        a.bind_media_peer(A, B)
        for host in ('255.255.255.255', '240.0.0.1', '224.0.0.251', '239.255.255.250', '0.0.0.0'):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, 'IPv4 unicast'):
                a.audio_channel(STREAM, sending=True, endpoint=(host, 24822))
        a.audio_channel(STREAM, sending=True, endpoint=('192.168.1.255', 24822)).revoke()

    def test_windows_oversized_datagram_is_a_rejection_not_a_transport_failure(self):
        _, _, _, rx = self.channels()

        class OversizedSocket:
            def gettimeout(self):
                return 0.

            def recvfrom(self, size):
                error = OSError('message too long')
                error.winerror = 10040
                raise error

        with self.assertRaises(ValueError):
            rx.receive(OversizedSocket())

    def test_transport_cannot_block_revocation_on_a_blocking_socket(self):
        _, _, tx, rx = self.channels()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(('127.0.0.1', 0))
            sock.settimeout(.01)
            with self.assertRaises(ValueError):
                tx.send(sock, 0, 0, 0, b'x')
            with self.assertRaises(ValueError):
                rx.receive(sock)

    def test_pending_offers_share_the_channel_budget(self):
        a, b = pair()
        a.bind_media_peer(A, B)
        for i in range(1, 9):
            a.audio_offer(i.to_bytes(16, 'big'), 24823)
        with self.assertRaises(protocol.ProtocolError):
            a.audio_channel(STREAM, sending=True, endpoint=('127.0.0.1', 24822))


@made_up_time.each_test
class AudioLinkLifecycleTests(unittest.TestCase):
    def test_unpair_revokes_incoming_channel_synchronously(self):
        machine = test_link.machine_with_peer()
        side = test_link.Side(machine)
        link = side.link()
        try:
            link.start()
            self.assertTrue(test_link.wait_for(lambda: link.live() and bool(machine.responder._links)))
            incoming = next(iter(machine.responder._links.values()))
            rx = incoming.session.audio_channel(STREAM, sending=False, endpoint=('127.0.0.1', 24823))
            machine.settings.data['peers'] = []
            machine.responder.peers_changed()
            with self.assertRaises(ValueError):
                rx.open(b'x', ('127.0.0.1', 24823))
            with self.assertRaises(protocol.ProtocolError):
                incoming.session.audio_channel(b't' * 16, sending=False, endpoint=('127.0.0.1', 24823))
        finally:
            link.stop()
            machine.stop()

    def test_real_handshake_binds_ids_and_both_close_paths_revoke(self):
        machine = test_link.machine_with_peer()
        side = test_link.Side(machine)
        link = side.link()
        try:
            link.start()
            self.assertTrue(test_link.wait_for(lambda: link.live()))
            session = link._session
            tx = session.audio_channel(STREAM, sending=True, endpoint=('127.0.0.1', 24822))
            self.assertTrue(test_link.wait_for(lambda: bool(machine.responder._links)))
            incoming = next(iter(machine.responder._links.values()))
            rx = incoming.session.audio_channel(STREAM, sending=False, endpoint=('127.0.0.1', 24823))
            packet = tx.seal(0, 0, 0, b'x')
            self.assertEqual(rx.open(packet, ('127.0.0.1', 24823))[3], b'x')
            incoming.close()
            with self.assertRaises(ValueError):
                rx.open(packet, ('127.0.0.1', 24823))
            link.stop()
            with self.assertRaises(ValueError):
                tx.seal(1, 480, 0, b'x')
        finally:
            link.stop()
            machine.stop()


if __name__ == '__main__':
    unittest.main()
