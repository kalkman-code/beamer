"""Synthetic access units and pairings only; no decoder, native imports or settings."""

import math
import select
import socket
import unittest

from nacl.bindings import crypto_aead_chacha20poly1305_ietf_encrypt

from core import protocol, video_contract as v
from core import video_wire as w
from core.tests.test_audio_security import pair, A, B
from core.tests import made_up_time, test_link


class Clock:
    def __init__(self):
        self.now = 1.

    def __call__(self):
        return self.now


def state(offer, serial=1, safe=True):
    return dict({k: offer[k] for k in v.COMMON - {'type'}}, type='video_state',
                serial=serial, state='live' if safe else 'stopped', safe=safe,
                reason='approved' if safe else 'locked')


@made_up_time.each_test
class VideoTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.a, self.b = pair()
        self.a.bind_media_peer(A, B)
        self.b.bind_media_peer(B, A)
        self.av = self.a.video_session(['video-v1'], ['video-v1'], clock=self.clock)
        self.bv = self.b.video_session(['video-v1'], ['video-v1'], clock=self.clock)
        self.tx, self.rx, self.offer = self.negotiate()

    def negotiate(self, offer=None):
        offer = offer or self.av.offer('synthetic-display', 'maximised', 24830, approved=True, safe=True)
        received = self.b.open(self.a.seal(offer)[4:])
        rx, accepted = self.bv.accept(received, peer_host='127.0.0.1', port=24831)
        reply = self.a.open(self.b.seal(accepted)[4:])
        tx = self.av.finish(reply, peer_host='127.0.0.1')
        tx.observe(state(offer))
        rx.observe(self.b.open(self.a.seal(state(offer))[4:]))
        return tx, rx, offer

    def packets(self, frame=1, payload=b'synthetic-access-unit', keyframe=True):
        return self.tx.seal_frame(frame, 123, payload, keyframe=keyframe)

    def receive(self, packets):
        result = None
        for packet in packets:
            result = self.rx.open(packet, ('127.0.0.1', 24830)) or result
        return result

    def test_fragmented_access_unit_reordered_without_raw_key_export(self):
        payload = b'generated' * 8000
        packets = self.packets(payload=payload)
        self.assertTrue(all(len(p) <= 1200 for p in packets))
        result = self.receive(reversed(packets))
        self.assertEqual((result.frame, result.captured_ns, result.keyframe, result.payload),
                         (1, 123, True, payload))
        self.assertFalse(hasattr(self.tx, 'key'))
        self.assertFalse(hasattr(self.av, 'key'))
        self.assertEqual(self.rx.buffered_bytes, 0)

    def test_tamper_header_tag_payload_and_replay(self):
        packet = self.packets()[0]
        for index in (0, 4, 80, w.HEADER.size, len(packet) - 1):
            damaged = packet[:index] + bytes([packet[index] ^ 1]) + packet[index+1:]
            with self.assertRaises(ValueError):
                self.receive([damaged])
        self.assertEqual(self.receive([packet]).payload, b'synthetic-access-unit')
        with self.assertRaises(ValueError):
            self.receive([packet])

    def test_foreign_datagrams_do_not_spend_the_real_peers_rate_budget(self):
        # Charging before the address check let any host on the network drain the credit, after
        # which the bound peer's own packets failed with "video rate exceeded".
        packets = self.packets()
        errors = set()
        for _ in range(600):
            try:
                self.rx.open(packets[0], ('127.0.0.1', 9))
            except ValueError as exc:
                errors.add(str(exc))
        self.assertEqual(errors, {'foreign video endpoint'})
        self.receive(packets)

    def test_foreign_endpoint_session_direction_and_audio_domains(self):
        packet = self.packets()[0]
        with self.assertRaises(ValueError):
            self.rx.open(packet, ('127.0.0.1', 9))
        with self.assertRaises(ValueError):
            self.tx.open(packet, ('127.0.0.1', 24831))
        other_a, other_b = pair()
        other_b.bind_media_peer(B, A)
        other = other_b.video_session(['video-v1'], ['video-v1'], clock=self.clock)
        foreign, _ = other.accept(self.offer, peer_host='127.0.0.1', port=24831)
        foreign.observe(state(self.offer))
        with self.assertRaises(ValueError):
            foreign.open(packet, ('127.0.0.1', 24830))
        audio = self.a.audio_channel(b'z'*16, sending=True, endpoint=('127.0.0.1', 24831), clock=self.clock)
        with self.assertRaises(ValueError):
            self.receive([audio.seal(0, 0, 0, b'opus')])

    def test_pending_offer_expiry_and_acceptance_substitution(self):
        self.clock.now += .1
        offer = self.av.renew(24830)
        for changed in (dict(offer, type='video_accept', profile='small'),
                        dict(offer, type='video_accept', epoch=1)):
            with self.assertRaises(ValueError):
                self.av.finish(changed, peer_host='127.0.0.1')
        self.clock.now += 30
        with self.assertRaises(ValueError):
            self.av.finish(dict(offer, type='video_accept'), peer_host='127.0.0.1')
        with self.assertRaises(ValueError):
            self.packets()

    def test_renewal_delayed_acceptance_cannot_bridge_safety_gap(self):
        offer = self.av.renew(24830)
        rx, accepted = self.bv.accept(offer, peer_host='127.0.0.1', port=24831)
        self.clock.now += 1.
        with self.assertRaises(ValueError):
            self.av.finish(accepted, peer_host='127.0.0.1')
        with self.assertRaises(ValueError):
            rx.observe(state(offer))

    def test_renewal_delayed_first_heartbeat_cannot_bridge_safety_gap(self):
        offer = self.av.renew(24830)
        rx, accepted = self.bv.accept(offer, peer_host='127.0.0.1', port=24831)
        tx = self.av.finish(accepted, peer_host='127.0.0.1')
        self.clock.now += 1.
        for handle in (tx, rx):
            with self.assertRaises(ValueError):
                handle.observe(state(offer))

    def test_fresh_offer_after_lost_offer_does_not_require_control_reconnect(self):
        self.av.offer('synthetic', 'small', 24830, approved=True, safe=True)
        self.clock.now += 30.
        offer = self.av.offer('synthetic', 'small', 24830, approved=True, safe=True)
        self.tx, self.rx, self.offer = self.negotiate(offer)
        self.assertIsNotNone(self.receive(self.packets()))

    def test_local_approval_required_and_old_peer_unavailable(self):
        with self.assertRaises(ValueError):
            self.av.offer('other', 'small', 24830)
        a, _ = pair()
        a.bind_media_peer(A, B)
        for own, peer in (([], ['video-v1']), (['video-v1'], [])):
            with self.assertRaises(ValueError):
                a.video_session(own, peer)

    def test_safety_heartbeat_replay_cannot_extend_authority(self):
        self.clock.now += .6
        with self.assertRaises(ValueError):
            self.rx.observe(state(self.offer))
        self.clock.now += .4
        with self.assertRaises(ValueError):
            self.receive(self.packets())
        self.assertEqual(self.rx.buffered_bytes, 0)

    def test_unsafe_revoke_flushes_and_fresh_approval_uses_next_epoch(self):
        old_packets = self.packets(payload=b'x' * 4000)
        self.assertIsNone(self.rx.open(old_packets[0], ('127.0.0.1', 24830)))
        self.assertGreater(self.rx.buffered_bytes, 0)
        self.rx.observe(state(self.offer, 2, False))
        self.assertEqual(self.rx.buffered_bytes, 0)
        with self.assertRaises(ValueError):
            self.rx.open(old_packets[1], ('127.0.0.1', 24830))
        self.tx, self.rx, self.offer = self.negotiate()
        self.assertEqual(self.offer['epoch'], 2)
        with self.assertRaises(ValueError):
            self.rx.open(old_packets[1], ('127.0.0.1', 24830))
        self.assertIsNotNone(self.receive(self.packets()))

    def test_reassembly_deadlines_inflight_bytes_and_completed_frame_floor(self):
        for frame in range(1, 4):
            self.clock.now += .04
            packets = self.packets(frame, b'x' * 4000)
            self.rx.open(packets[0], ('127.0.0.1', 24830))
            self.assertLessEqual(self.rx.inflight, 2)
        self.assertLessEqual(self.rx.buffered_bytes, 2 * w.MAX_FRAME)
        self.clock.now += .16
        self.rx.expire()
        self.assertEqual(self.rx.buffered_bytes, 0)
        with self.assertRaises(ValueError):
            self.rx.open(packets[1], ('127.0.0.1', 24830))
        self.clock.now += .04
        self.assertIsNotNone(self.receive(self.packets(4)))

    def test_60_second_key_expiry_even_with_heartbeats(self):
        for serial in range(2, 121):
            self.clock.now += .5
            self.tx.observe(state(self.offer, serial))
            self.rx.observe(state(self.offer, serial))
        self.clock.now = 61.
        with self.assertRaises(ValueError):
            self.packets()
        with self.assertRaises(ValueError):
            self.av.renew(24830)

    def test_ten_minute_session_safe_renewal_has_constant_state(self):
        previous = []
        serial = 1
        for tick in range(1, 1202):
            self.clock.now += .5
            serial += 1
            self.tx.observe(state(self.offer, serial))
            self.rx.observe(state(self.offer, serial))
            if tick % 100 == 0:
                previous.append(last_packets)
                old_tx, old_rx = self.tx, self.rx
                self.tx, self.rx, self.offer = self.negotiate(self.av.renew(24830))
                serial = 1
                with self.assertRaises(ValueError):
                    old_tx.seal_frame(tick + 1, 0, b'x', keyframe=True)
                self.assertEqual(old_rx.buffered_bytes, 0)
                with self.assertRaises(ValueError):
                    self.receive(previous[-1])
            last_packets = self.packets(tick + 2000)
            self.assertIsNotNone(self.receive(last_packets))
            self.assertEqual(len(self.av._slots), 1)
            self.assertEqual(len(self.bv._slots), 1)
        self.assertGreater(self.offer['epoch'], 10)

    def test_link_revoke_stops_handles_and_future_grants(self):
        packets = self.packets()
        self.b.revoke_media()
        self.a.revoke_media()
        for action in (lambda: self.receive(packets), lambda: self.packets(2),
                       lambda: self.av.offer('synthetic', 'small', 24830, approved=True, safe=True)):
            with self.assertRaises(ValueError):
                action()

    def test_rate_payload_frame_cadence_and_invalid_metadata(self):
        for payload in (b'', b'x' * (w.MAX_FRAME + 1)):
            with self.assertRaises(ValueError):
                self.packets(payload=payload)
        for frame in (True, -1, 2**64):
            with self.assertRaises(ValueError):
                self.packets(frame)
        self.packets()
        with self.assertRaises(ValueError):
            self.packets(2)
        self.clock.now += .04
        self.packets(2)
        with self.assertRaises(ValueError):
            self.packets(2)
        for _ in range(256):
            with self.assertRaises(ValueError):
                self.rx.open(b'bad', ('127.0.0.1', 24830))
        with self.assertRaisesRegex(ValueError, 'rate'):
            self.rx.open(b'bad', ('127.0.0.1', 24830))

    def test_clock_failure_and_feedback_rate_serial_bounds(self):
        feedback = dict({k: self.offer[k] for k in v.COMMON - {'type'}},
                        type='video_feedback', serial=1, received=1, lost=0, delay_ms=1, keyframe=True)
        self.tx.feedback(feedback)
        with self.assertRaises(ValueError):
            self.tx.feedback(feedback)
        for serial in range(2, 5):
            self.tx.feedback(dict(feedback, serial=serial))
        with self.assertRaises(ValueError):
            self.tx.feedback(dict(feedback, serial=5))
        self.clock.now = math.nan
        with self.assertRaises(ValueError):
            self.packets()

    def test_nonblocking_localhost_transport_and_oversized_datagrams(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as source, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer:
            source.bind(('127.0.0.1', 0))
            viewer.bind(('127.0.0.1', 0))
            offer = self.av.offer('synthetic', 'small', source.getsockname()[1], approved=True, safe=True)
            self.rx, accepted = self.bv.accept(self.b.open(self.a.seal(offer)[4:]), peer_host='127.0.0.1', port=viewer.getsockname()[1])
            self.tx = self.av.finish(self.a.open(self.b.seal(accepted)[4:]), peer_host='127.0.0.1')
            self.tx.observe(state(offer))
            self.rx.observe(state(offer))
            with self.assertRaises(ValueError):
                self.tx.send_frame(source, 1, 0, b'x', keyframe=True)
            source.setblocking(False)
            viewer.setblocking(False)
            source.sendto(b'x' * 1201, viewer.getsockname())
            self.assertTrue(select.select([viewer], [], [], 1)[0])
            with self.assertRaises(ValueError):
                self.rx.receive(viewer)
            self.tx.send_frame(source, 1, 0, b'synthetic', keyframe=True)
            self.assertTrue(select.select([viewer], [], [], 1)[0])
            self.assertEqual(self.rx.receive(viewer).payload, b'synthetic')

    def forged(self, packet, **changes):
        names = ('magic', 'stream', 'source', 'destination', 'grant', 'config', 'epoch',
                 'seq', 'frame', 'captured', 'total', 'index', 'count', 'flag')
        fields = dict(zip(names, w.HEADER.unpack(packet[:w.HEADER.size])))
        fields.update(changes)
        header = w.HEADER.pack(*(fields[k] for k in names))
        payload = b'x' * min(w.MAX_PAYLOAD, max(1, fields['total'] - fields['index'] * w.MAX_PAYLOAD))
        nonce = bytes(4) + fields['seq'].to_bytes(8, 'big')
        return header + crypto_aead_chacha20poly1305_ietf_encrypt(payload, header, nonce, self.tx._key)

    def test_authenticated_malformed_fragment_cannot_allocate_or_move_replay(self):
        packet = self.packets(payload=b'x' * 4000)[0]
        for changes in (dict(total=w.MAX_FRAME+1), dict(total=0), dict(count=0),
                        dict(count=257), dict(index=20), dict(flag=2)):
            with self.assertRaises(ValueError):
                self.receive([self.forged(packet, seq=4000, **changes)])
            self.assertEqual(self.rx.inflight, 0)
            self.assertEqual(self.rx._highest, -1)
        self.assertIsNone(self.receive([packet]))

    def test_inconsistent_authenticated_fragments_cannot_rewrite_frame_metadata(self):
        packets = self.packets(payload=b'x' * 4000)
        self.receive([packets[0]])
        for changes in (dict(captured=999), dict(flag=0)):
            with self.assertRaises(ValueError):
                self.receive([self.forged(packets[1], **changes)])
        self.assertEqual(self.receive(packets[1:]).payload, b'x' * 4000)

    def test_replay_window_rejects_ancient_packets_after_authenticated_jump(self):
        packet = self.packets()[0]
        jump = self.forged(packet, seq=5000, frame=2)
        self.assertIsNotNone(self.receive([jump]))
        with self.assertRaises(ValueError):
            self.receive([packet])

    def test_uninitialised_and_paused_channels_never_send(self):
        offer = self.av.offer('synthetic', 'small', 24830, approved=True, safe=True)
        rx, accepted = self.bv.accept(offer, peer_host='127.0.0.1', port=24831)
        tx = self.av.finish(accepted, peer_host='127.0.0.1')
        with self.assertRaises(ValueError):
            tx.seal_frame(0, 0, b'x', keyframe=True)
        tx.observe(state(offer))
        tx.observe(dict(state(offer, 2, False), state='paused', reason='paused'))
        with self.assertRaises(ValueError):
            tx.seal_frame(0, 0, b'x', keyframe=True)

    def test_pending_offer_cannot_be_replaced_or_replayed_and_ports_are_literal(self):
        offer = self.av.offer('synthetic', 'small', 24830, approved=True, safe=True)
        with self.assertRaises(ValueError):
            self.av.offer('synthetic', 'small', 24830, approved=True, safe=True)
        for host in ('::1', 'localhost', '224.0.0.1', '0.0.0.0'):
            with self.assertRaises(ValueError):
                self.bv.accept(offer, peer_host=host, port=24831)
        rx, accepted = self.bv.accept(offer, peer_host='127.0.0.1', port=24831)
        with self.assertRaises(ValueError):
            self.bv.accept(offer, peer_host='127.0.0.1', port=24831)
        self.av.finish(accepted, peer_host='127.0.0.1')
        with self.assertRaises(ValueError):
            self.av.finish(accepted, peer_host='127.0.0.1')

    def test_maximum_frame_and_windows_oversize_error(self):
        packets = self.packets(payload=b'x' * w.MAX_FRAME)
        self.assertLessEqual(len(packets), w.MAX_FRAGMENTS)
        self.assertEqual(len(self.receive(packets).payload), w.MAX_FRAME)

        class Oversized:
            def gettimeout(self):
                return 0.

            def recvfrom(self, size):
                error = OSError('message too long')
                error.winerror = 10040
                raise error

        with self.assertRaises(ValueError):
            self.rx.receive(Oversized())


@made_up_time.each_test
class VideoLinkLifecycleTests(unittest.TestCase):
    def exercise(self, unpair):
        machine = test_link.machine_with_peer()
        link = test_link.Side(machine).link()
        try:
            link.start()
            self.assertTrue(test_link.wait_for(lambda: link.live() and bool(machine.responder._links)))
            incoming = next(iter(machine.responder._links.values()))
            av = link._session.video_session(['video-v1'], ['video-v1'])
            bv = incoming.session.video_session(['video-v1'], ['video-v1'])
            offer = av.offer('synthetic', 'small', 24830, approved=True, safe=True)
            rx, accepted = bv.accept(offer, peer_host='127.0.0.1', port=24831)
            tx = av.finish(accepted, peer_host='127.0.0.1')
            tx.observe(state(offer))
            rx.observe(state(offer))
            packet = tx.seal_frame(0, 0, b'synthetic', keyframe=True)[0]
            if unpair:
                machine.settings.data['peers'] = []
                machine.responder.peers_changed()
            else:
                incoming.close()
            with self.assertRaises(ValueError):
                rx.open(packet, ('127.0.0.1', 24830))
            with self.assertRaises(ValueError):
                bv.accept(dict(offer, epoch=2), peer_host='127.0.0.1', port=24831)
            link.stop()
            with self.assertRaises(ValueError):
                tx.seal_frame(1, 0, b'x', keyframe=True)
        finally:
            link.stop()
            machine.stop()

    def test_unpair_revokes_video_synchronously(self):
        self.exercise(True)

    def test_both_close_paths_revoke_video(self):
        self.exercise(False)


if __name__ == '__main__':
    unittest.main()
