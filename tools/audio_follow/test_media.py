import math
import os
import unittest
from array import array

import media
from media import Cipher, JitterBuffer, Opus, FRAME_BYTES, SAMPLES


class MediaTests(unittest.TestCase):
    def test_congestion_cuts_rate_with_a_floor_and_recovers_slowly(self):
        self.assertEqual(media.congestion_bitrate(96000, 6, 100), 48000)
        self.assertEqual(media.congestion_bitrate(48000, 6, 100), 24000)
        self.assertEqual(media.congestion_bitrate(24000, 100, 100), 24000)
        self.assertEqual(media.congestion_bitrate(24000, 0, 500), 32000)
        self.assertEqual(media.congestion_bitrate(96000, 0, 500), 96000)
        self.assertEqual(media.congestion_bitrate(48000, 0, 100), 48000)

    def setUp(self):
        self.key = bytes(range(32))
        self.stream = bytes(range(16))
        self.tx = Cipher(self.key, self.stream)
        self.rx = Cipher(self.key, self.stream)

    def test_reordering_is_allowed_but_replay_is_not(self):
        packets = [self.tx.seal(i, i * 480, 1000 + i, b'opus') for i in range(3)]
        self.assertEqual(self.rx.open(packets[2]), (2, 960, 1002, b'opus'))
        self.assertEqual(self.rx.open(packets[0])[0], 0)
        with self.assertRaises(ValueError):
            self.rx.open(packets[2])

    def test_bad_tag_does_not_spend_sequence(self):
        packet = self.tx.seal(0, 0, 123, b'opus')
        with self.assertRaises(ValueError):
            self.rx.open(packet[:-1] + bytes([packet[-1] ^ 1]))
        self.assertEqual(self.rx.open(packet)[3], b'opus')

    def test_header_and_session_are_authenticated(self):
        packet = self.tx.seal(0, 0, 123, b'opus')
        for index in (0, 5, 23, 30, 40):
            corrupt = bytearray(packet)
            corrupt[index] ^= 1
            with self.assertRaises(ValueError):
                Cipher(self.key, self.stream).open(bytes(corrupt))
        with self.assertRaises(ValueError):
            Cipher(b'x' * 32, self.stream).open(packet)

    def test_bounds_and_nonce_reuse_are_refused(self):
        for packet in (b'', b'x' * 1201):
            with self.assertRaises(ValueError):
                self.rx.open(packet)
        with self.assertRaises(ValueError):
            self.tx.seal(0, 0, 0, b'x' * 1200)
        self.tx.seal(0, 0, 0, b'x')
        with self.assertRaises(ValueError):
            self.tx.seal(0, 0, 0, b'x')
        with self.assertRaises(ValueError):
            Cipher(self.key, self.stream).seal(2**64, 0, 0, b'x')

    def test_replay_window_rejects_old_packet(self):
        old = self.tx.seal(0, 0, 0, b'x')
        newest = self.tx.seal(130, 62400, 0, b'x')
        self.rx.open(newest)
        with self.assertRaises(ValueError):
            self.rx.open(old)

    def test_jitter_deadlines_reorder_loss_and_late_drop(self):
        jitter = JitterBuffer(0.02)
        jitter.push((0, 0, 100, b'a'), 1.0)
        jitter.push((2, 960, 300, b'c'), 1.005)
        self.assertIsNone(jitter.pop(1.019))
        self.assertEqual(jitter.pop(1.02), (0, 0, 100, b'a'))
        self.assertEqual(jitter.pop(1.030001), (1, 480, 0, b''))
        self.assertFalse(jitter.push((1, 480, 200, b'b'), 1.031))
        self.assertEqual(jitter.pop(1.040001)[3], b'c')
        self.assertEqual(jitter.lost, 1)

    def test_jitter_is_bounded_and_stall_does_not_replay_backlog(self):
        jitter = JitterBuffer(0.02)
        jitter.push((0, 0, 1, b'a'), 0)
        self.assertFalse(jitter.push((1000, 480000, 1, b'x'), 0))
        for i in range(1, 10):
            jitter.push((i, i * 480, 1, b'a'), 0)
        frame = jitter.pop(2.0)
        self.assertGreaterEqual(frame[0], 7)
        self.assertLessEqual(len(jitter.frames), 2)
        self.assertEqual(jitter.resets, 1)

    def test_jitter_recovers_after_arrivals_jump_during_scheduler_stall(self):
        jitter = JitterBuffer(.02)
        jitter.push((0, 0, 1, b'a'), 0)
        jitter.pop(.02)
        self.assertTrue(jitter.push((30, 14400, 1, b'b'), .3))
        self.assertIsNone(jitter.pop(.31))
        self.assertEqual(jitter.pop(.320001)[0], 30)
        self.assertEqual(jitter.resets, 1)


class CodecTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('AUD1_OPUS_LIBRARY'), 'set AUD1_OPUS_LIBRARY for real codec')
    def test_real_codec_reduces_packet_size_after_congestion(self):
        with Opus() as codec:
            before = codec.encode(bytes(FRAME_BYTES))
            codec.set_bitrate(24000)
            after = codec.encode(bytes(FRAME_BYTES))
            self.assertLess(len(after), len(before))
            self.assertEqual(len(codec.decode(after)), FRAME_BYTES)

    @unittest.skipUnless(os.environ.get('AUD1_OPUS_LIBRARY'), 'set AUD1_OPUS_LIBRARY for real codec')
    def test_real_codec_preserves_signal_and_conceals_a_gap(self):
        pcm = array('h', [int(4000 * math.sin(2 * math.pi * 440 * n / 48000))
                          for n in range(SAMPLES) for _ in range(2)]).tobytes()
        with Opus() as codec:
            output = b''.join(codec.decode(codec.encode(pcm)) for _ in range(5))
            self.assertEqual(len(output), FRAME_BYTES * 5)
            self.assertGreater(max(array('h', output)), 1000)
            self.assertEqual(len(codec.decode(b'')), FRAME_BYTES)
            self.assertGreater(codec.lookahead, 0)
            with self.assertRaises(ValueError):
                codec.encode(pcm[:-2])


if __name__ == '__main__':
    unittest.main()
