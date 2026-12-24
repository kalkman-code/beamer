"""Epoch renewal uses synthetic admitted sessions and a controllable clock."""

import unittest
import threading

from core import audio_wire, protocol
from core.audio_wire import BURST_PACKETS
from core.tests.test_audio_security import pair, A, B, C, STREAM
from core.tests import made_up_time, waiting


@made_up_time.each_test
class AudioRekeyTests(unittest.TestCase):
    def setUp(self):
        self.now = 1.
        self.a, self.b = pair()
        self.a.bind_media_peer(A, B)
        self.b.bind_media_peer(B, A)
        self.tx = self.a.audio_channel(STREAM, sending=True, endpoint=('127.0.0.1', 24822), clock=lambda: self.now)
        self.rx = self.b.audio_channel(STREAM, sending=False, endpoint=('127.0.0.1', 24823), clock=lambda: self.now)

    def renew(self):
        offer = self.a.audio_renew(STREAM)
        received = self.b.open(self.a.seal(offer)[4:])
        accepted = self.b.accept_audio_renew(received)
        self.a.finish_audio_renew(self.a.open(self.b.seal(accepted)[4:]))
        return offer, accepted

    def test_overlap_and_global_replay_window_without_sequence_reset(self):
        old = self.tx.seal(0, 0, 7, b'old')
        replay = self.tx.seal(1, 480, 8, b'played')
        self.rx.open(replay, ('127.0.0.1', 24823))
        self.now += 45
        self.renew()
        fresh = self.tx.seal(2, 960, 9, b'new')
        self.assertNotEqual(old[4:20], fresh[4:20])
        self.assertEqual(self.rx.open(fresh, ('127.0.0.1', 24823))[3], b'new')
        self.assertEqual(self.rx.open(old, ('127.0.0.1', 24823))[3], b'old')
        with self.assertRaises(ValueError):
            self.rx.open(replay, ('127.0.0.1', 24823))
        with self.assertRaises(ValueError):
            self.tx.seal(0, 0, 0, b'reset')

    def test_old_epoch_expires_and_bad_tag_cannot_move_replay_window(self):
        old = self.tx.seal(0, 0, 0, b'old')
        self.now += 45
        self.renew()
        fresh = self.tx.seal(128, 128 * 480, 0, b'new')
        with self.assertRaises(ValueError):
            self.rx.open(fresh[:-1] + bytes([fresh[-1] ^ 1]), ('127.0.0.1', 24823))
        self.now += 2
        with self.assertRaises(ValueError):
            self.rx.open(old, ('127.0.0.1', 24823))
        self.assertIsNone(self.rx._previous)
        self.rx.open(fresh, ('127.0.0.1', 24823))

    def test_replays_skips_foreign_peer_and_unrequested_accept_are_rejected(self):
        offer = self.a.audio_renew(STREAM)
        for changed in (dict(offer, epoch=True), dict(offer, epoch=3),
                        dict(offer, source=protocol.id_text(C)), dict(offer, port=1)):
            with self.assertRaises((ValueError, protocol.ProtocolError)):
                self.b.accept_audio_renew(changed)
        accepted = self.b.accept_audio_renew(offer)
        with self.assertRaises((ValueError, protocol.ProtocolError)):
            self.b.accept_audio_renew(offer)
        self.a.finish_audio_renew(accepted)
        with self.assertRaises((ValueError, protocol.ProtocolError)):
            self.a.finish_audio_renew(accepted)

    def test_revocation_during_negotiation_and_expiry_cannot_be_revived(self):
        offer = self.a.audio_renew(STREAM)
        accepted = self.b.accept_audio_renew(offer)
        self.tx.revoke()
        with self.assertRaises((ValueError, protocol.ProtocolError)):
            self.a.finish_audio_renew(accepted)
        self.b.revoke_media()
        with self.assertRaises((ValueError, protocol.ProtocolError)):
            self.b.accept_audio_renew(dict(offer, epoch=3))
        self.assertIsNone(self.rx._previous)

    def test_many_epochs_are_bounded_and_never_exhaust_initial_slot_budget(self):
        for seq in range(100):
            self.now += 45
            self.renew()
            packet = self.tx.seal(seq, seq * 480, 0, b'opus')
            self.assertEqual(self.rx.open(packet, ('127.0.0.1', 24823))[0], seq)
            self.assertEqual(len(self.a._media_channels), 1)
            self.assertEqual(len(self.b._media_channels), 1)
            self.assertFalse(self.a._media_renewals)
        self.assertEqual(self.tx.epoch, 101)
        with self.assertRaises(protocol.ProtocolError):
            self.a.audio_channel(STREAM, sending=True, endpoint=('127.0.0.1', 24822))

    def test_late_accept_and_backwards_clock_fail_closed(self):
        offer = self.a.audio_renew(STREAM)
        accepted = self.b.accept_audio_renew(offer)
        self.now += audio_wire.RENEW_REPLY_SECONDS
        with self.assertRaises((ValueError, protocol.ProtocolError)):
            self.a.finish_audio_renew(accepted)
        self.now = 0
        with self.assertRaises((ValueError, protocol.ProtocolError)):
            self.b.accept_audio_renew(dict(offer, epoch=3))

    def test_housekeeping_waits_for_media_lock_before_sampling_clock(self):
        began, sampled = threading.Event(), threading.Event()
        self.tx._clock = lambda: sampled.set() or self.now
        def housekeeping():
            began.set()
            self.tx.live()
        with self.tx._lock:
            worker = threading.Thread(target=housekeeping)
            worker.start()
            self.assertTrue(waiting.happened(began))
            self.assertFalse(sampled.wait(.03))
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertTrue(sampled.is_set())

    def test_renewal_cannot_extend_old_hard_expiry_or_revive_expired_handle(self):
        old = self.tx.seal(0, 0, 0, b'old')
        self.now += 59.5
        self.renew()
        self.now += .5
        with self.assertRaises(ValueError):
            self.rx.open(old, ('127.0.0.1', 24823))
        self.now += 60
        with self.assertRaises((ValueError, protocol.ProtocolError)):
            self.a.audio_renew(STREAM)
        self.assertIsNone(self.tx._key)

    def test_epoch_exhaustion_and_nonfinite_clock_are_terminal(self):
        self.tx.epoch = 2**64 - 1
        with self.assertRaises(protocol.ProtocolError):
            self.a.audio_renew(STREAM)
        self.assertFalse(self.a._media_renewals)
        self.now = float('nan')
        with self.assertRaises(ValueError):
            self.rx.live()
        self.assertIsNone(self.rx._key)

    def test_key_and_wire_identity_are_epoch_domain_separated(self):
        original = self.tx._key
        self.renew()
        binding = A + B + STREAM + (2).to_bytes(8, 'big')
        expected = protocol.hkdf_sha256(self.a._send_key, protocol.LINK_SALT,
                                        b'beamer-audio-epoch-v1\0' + binding)
        self.assertEqual(self.tx._key, expected)
        self.assertNotEqual(self.tx._key, original)
        self.assertEqual(self.tx._key, self.rx._key)
        packet = self.tx.seal(0, 0, 0, b'new')
        with self.assertRaises(ValueError):
            self.rx.open(packet, ('127.0.0.1', 8888))
        self.rx.open(packet, ('127.0.0.1', 24823))

    def test_packet_budget_is_not_reset_by_renewal(self):
        for seq in range(int(BURST_PACKETS)):
            self.tx.seal(seq, seq * 480, 0, b'opus')
        self.renew()
        with self.assertRaises(ValueError):
            seq = int(BURST_PACKETS)
            self.tx.seal(seq, seq * 480, 0, b'over budget')


if __name__ == '__main__':
    unittest.main()
