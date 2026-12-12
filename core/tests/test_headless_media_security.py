"""Synthetic headless grant, session and bounded-fragment checks; no native imports."""

import copy
import unittest

from core import headless_media as h
from core import headless_media as hm
from core.tests.test_audio_security import pair, A, B


MODE = {
    'width': 1920, 'height': 1080,
    'visible': {'x': 0, 'y': 0, 'width': 1920, 'height': 1080},
    'scale': 1, 'codec': 'hevc', 'profile': 'main', 'level': '4.1',
    'cadence': 60, 'rate_bps': 12000000, 'max_access_unit': 4 * 1024 * 1024,
    'colour': 'bt709-sdr420-8',
}


def safe_state(offer, serial=1):
    return dict({key: offer[key] for key in h.COMMON - {'type'}},
                type='headless_state', serial=serial, state='live', safe=True, reason='ready')


class Clock:
    def __init__(self):
        self.now = 1.0

    def __call__(self):
        return self.now


class HeadlessMediaTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.a, self.b = pair()
        self.a.bind_media_peer(A, B)
        self.b.bind_media_peer(B, A)
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        self.av = self.a.headless_media_session(caps, caps, clock=self.clock)
        self.bv = self.b.headless_media_session(caps, caps, clock=self.clock)
        self.tx, self.rx, self.offer = self.negotiate()

    def negotiate(self, offer=None):
        offer = offer or self.av.offer('mini-display', '66' * 16, MODE, '55' * 16, 1,
                                       24830, approved=True, safe=True)
        received = self.b.open(self.a.seal(offer)[4:])
        rx, accepted = self.bv.accept(received, peer_host='127.0.0.1', port=24831)
        reply = self.a.open(self.b.seal(accepted)[4:])
        tx = self.av.finish(reply, peer_host='127.0.0.1')
        tx.observe(safe_state(offer))
        rx.observe(safe_state(offer))
        return tx, rx, offer

    def receive_idr(self):
        packets = self.tx.seal_frame(1, 123, b'encoded-idr', keyframe=True)
        result = None
        for packet in packets:
            result = self.rx.open(packet, ('127.0.0.1', 24830)) or result
        self.assertIsNotNone(result)
        self.assertTrue(result.keyframe)

    def test_media_requires_mutual_headless_capability_and_admitted_link(self):
        for own, peer in (([], ['headless_display_v1', 'display_peer_v1', 'displays']),
                          (['headless_display_v1', 'display_peer_v1', 'displays'], []),
                          (['video-v1'], ['video-v1'])):
            with self.assertRaises(ValueError):
                self.a.headless_media_session(own, peer, clock=self.clock)
        other, _ = pair()
        with self.assertRaises(ValueError):
            caps = ['headless_display_v1', 'display_peer_v1', 'displays']
            other.headless_media_session(caps, caps, clock=self.clock)

    def test_ready_requires_exact_binding_fresh_grant_idr_and_return(self):
        args = ('55' * 16, '66' * 16, 'mini-display', MODE, 1)
        self.assertFalse(self.bv.ready_for(*args, decoded_idr=True, reciprocal_accepted=True,
                                           direction='receive'))
        self.receive_idr()
        self.assertTrue(self.bv.ready_for(*args, decoded_idr=True, reciprocal_accepted=True,
                                          direction='receive'))
        self.assertFalse(self.av.ready_for(*args, decoded_idr=True, reciprocal_accepted=True,
                                           direction='receive'))
        self.assertFalse(self.bv.ready_for(*args, decoded_idr=False, reciprocal_accepted=True,
                                           direction='receive'))
        self.assertFalse(self.bv.ready_for(*args, decoded_idr=True, reciprocal_accepted=False,
                                           direction='receive'))
        self.assertFalse(self.bv.ready_for(*args[:-3], 'wrong-display', *args[-2:],
                                           decoded_idr=True, reciprocal_accepted=True,
                                           direction='receive'))
        self.assertFalse(self.bv.ready_for(*args[:-1], 2, decoded_idr=True,
                                           reciprocal_accepted=True, direction='receive'))
        self.assertFalse(self.bv.ready_for(*args, decoded_idr=1, reciprocal_accepted=True,
                                           direction='receive'))
        self.assertFalse(self.bv.ready_for(*args, decoded_idr=True, reciprocal_accepted=True,
                                           direction='send'))

    def test_readiness_expires_on_stale_state_lock_regrant_and_link_revoke(self):
        args = ('55' * 16, '66' * 16, 'mini-display', MODE, 1)
        self.clock.now += 1.0
        self.assertFalse(self.bv.ready_for(*args, decoded_idr=True, reciprocal_accepted=True,
                                           direction='receive'))

        self.tx, self.rx, self.offer = self.negotiate()
        self.rx.observe(h.state_message(self.offer, 2, safe=False, reason='locked'))
        self.assertFalse(self.bv.ready_for(*args, decoded_idr=True, reciprocal_accepted=True,
                                           direction='receive'))

        self.tx, self.rx, self.offer = self.negotiate()
        renewed = self.av.offer('mini-display', '66' * 16, MODE, '55' * 16, 2,
                                24830, approved=True, safe=True)
        self.tx, self.rx, self.offer = self.negotiate(renewed)
        self.assertFalse(self.bv.ready_for(*args, decoded_idr=True, reciprocal_accepted=True,
                                           direction='receive'))
        self.a.revoke_media()
        self.assertFalse(self.bv.ready_for('55' * 16, '66' * 16, 'mini-display', MODE, 2,
                                           decoded_idr=True, reciprocal_accepted=True,
                                           direction='receive'))

    def test_mutating_returned_offer_cannot_change_readiness_binding(self):
        self.offer['mode']['visible']['height'] = 1
        self.receive_idr()
        self.assertTrue(self.bv.ready_for('55' * 16, '66' * 16, 'mini-display', MODE, 1,
                                          decoded_idr=True, reciprocal_accepted=True,
                                          direction='receive'))

    def test_mutating_returned_acceptance_cannot_change_receiver_binding(self):
        offer = self.av.offer('mini-display', '66' * 16, MODE, '55' * 16, 2,
                              24830, approved=True, safe=True)
        received = self.b.open(self.a.seal(offer)[4:])
        rx, accepted = self.bv.accept(received, peer_host='127.0.0.1', port=24831)
        accepted_copy = copy.deepcopy(accepted)
        accepted['mode']['visible']['height'] = 1
        reply = self.a.open(self.b.seal(accepted_copy)[4:])
        tx = self.av.finish(reply, peer_host='127.0.0.1')
        tx.observe(safe_state(offer))
        rx.observe(safe_state(offer))
        packets = tx.seal_frame(1, 123, b'encoded-idr', keyframe=True)
        for packet in packets:
            received_frame = rx.open(packet, ('127.0.0.1', 24830))
        self.assertTrue(received_frame.keyframe)
        self.assertTrue(self.bv.ready_for('55' * 16, '66' * 16, 'mini-display', MODE, 2,
                                          decoded_idr=True, reciprocal_accepted=True,
                                          direction='receive'))

    def test_headless_packet_domain_binds_visit_output_and_mode(self):
        payload = b'frame' * 500
        packets = self.tx.seal_frame(1, 123, payload, keyframe=True)
        self.assertTrue(all(packet[:4] == b'HMD1' for packet in packets))
        result = None
        for packet in reversed(packets):
            result = self.rx.open(packet, ('127.0.0.1', 24830)) or result
        self.assertEqual(result.payload, payload)
        with self.assertRaises(ValueError):
            self.rx.open(packets[0], ('127.0.0.1', 24830))
        pip, _ = pair()
        pip.bind_media_peer(B, A)
        pip_session = pip.video_session(['video-v1'], ['video-v1'], clock=self.clock)
        with self.assertRaises(ValueError):
            pip_session.accept(self.offer, peer_host='127.0.0.1', port=24831)
        other_a, other_b = pair()
        other_b.bind_media_peer(B, A)
        caps = ['headless_display_v1', 'display_peer_v1', 'displays']
        foreign = other_b.headless_media_session(caps, caps, clock=self.clock)
        foreign_rx, _ = foreign.accept(self.offer, peer_host='127.0.0.1', port=24831)
        foreign_rx.observe(safe_state(self.offer))
        with self.assertRaises(ValueError):
            foreign_rx.open(packets[0], ('127.0.0.1', 24830))

    def test_access_unit_fragment_count_and_frame_rate_are_bounded(self):
        with self.assertRaises(ValueError):
            self.tx.seal_frame(1, 0, b'x' * (MODE['max_access_unit'] + 1), keyframe=True)
        payload = b'x' * 4_000_000
        packets = self.tx.seal_frame(1, 10, payload, keyframe=True)
        self.assertLessEqual(len(packets), hm.MAX_FRAGMENTS)
        with self.assertRaises(ValueError):
            self.tx.seal_frame(2, 11, b'x', keyframe=False)

    def test_negotiated_access_unit_limit_caps_transport_allocation(self):
        small = dict(MODE, max_access_unit=1024)
        offer = self.av.offer('mini-display', '66' * 16, small, '99' * 16, 2,
                              24830, approved=True, safe=True)
        tx, rx, offer = self.negotiate(offer)
        with self.assertRaises(ValueError):
            tx.seal_frame(1, 0, b'x' * 1025, keyframe=True)

    def test_mode_change_requires_a_new_generation(self):
        with self.assertRaises(ValueError):
            self.av.offer('mini-display', '66' * 16, dict(MODE, scale=2), '55' * 16, 1,
                          24830, approved=True, safe=True)

    def test_unsafe_state_revokes_old_epoch_and_flushes_fragments(self):
        packets = self.tx.seal_frame(1, 1, b'x' * 4000, keyframe=True)
        self.assertIsNone(self.rx.open(packets[0], ('127.0.0.1', 24830)))
        unsafe = dict(safe_state(self.offer, serial=2), state='locked', safe=False, reason='locked')
        self.rx.observe(unsafe)
        self.assertEqual(self.rx.buffered_bytes, 0)
        with self.assertRaises(ValueError):
            self.rx.open(packets[1], ('127.0.0.1', 24830))

    def test_protocol_capability_fallback_preserves_sixteen_cap_limit(self):
        caps = [f'c{index}' for index in range(13)] + [
            'headless_display_v1', 'display_peer_v1', 'displays', 'ping_rtt',
            'phone_layout_v1', 'phone_layout_macros_v1',
        ]
        from core import protocol
        offered = protocol.caps_for_peer(caps, 'windows')
        self.assertLessEqual(len(offered), protocol.MAX_CAPS)
        self.assertNotIn('phone_layout_v1', offered)
        self.assertNotIn('phone_layout_macros_v1', offered)
        self.assertIn('headless_display_v1', offered)
        self.assertIn('display_peer_v1', offered)
        self.assertIn('displays', offered)
        self.assertNotIn('ping_rtt', offered)

    def test_malformed_container_types_and_self_binding_fail_closed(self):
        from core.tests.test_headless_media_contract import offer as contract_offer
        for value in (dict(contract_offer(), type=[]),
                      dict(contract_offer(), source='11' * 16, destination='11' * 16)):
            with self.assertRaises(ValueError):
                h.validate(value)


if __name__ == '__main__':
    unittest.main()
