"""Bounded delivery blackouts, continuity and recovery without native audio."""

import struct
import unittest

from core.audio_engine import AudioMixer, FRAME_BYTES


class ConstantDecoder:
    def decode(self, payload):
        return struct.pack('<960h', *([12000] * 960))

    def close(self):
        pass


class WifiGapTests(unittest.TestCase):
    def mixer(self):
        mixer = AudioMixer(decoder_factory=ConstantDecoder)
        mixer.add_source('a', delay=.040)
        self.addCleanup(mixer.close)
        return mixer

    def push(self, mixer, seq, now):
        return mixer.push('a', (seq, seq * 480, seq * 10_000_000, b'x'), now)

    def test_half_second_delivery_blackout_keeps_playing_and_retains_frames(self):
        mixer = self.mixer()
        arrivals = [(max(seq * .01, 1.51) if 100 <= seq <= 151 else seq * .01, seq)
                    for seq in range(1800)]
        arrivals.sort()
        cursor, played, silence_ticks, maximum_delay = 0, [], 0, 0
        for tick in range(9000):
            now = tick * .002
            while cursor < len(arrivals) and arrivals[cursor][0] <= now + 1e-9:
                at, seq = arrivals[cursor]
                self.push(mixer, seq, at)
                cursor += 1
            due = mixer._next_tick is not None and now + 1e-9 >= mixer._next_tick
            pcm = mixer.render(now)
            if due and pcm is None:
                silence_ticks += 1
            played.extend(frame.seq for frame in mixer.last_render if frame.valid and pcm is not None)
            maximum_delay = max(maximum_delay, mixer.stats('a')['delay_ms'])
        state = mixer.stats('a')
        self.assertEqual(silence_ticks, 0)
        self.assertEqual(state['resets'], 0)
        self.assertEqual(state['missing'], 0)
        self.assertEqual(state['late'], 0)
        self.assertTrue(all(seq in played for seq in range(100, 152)))
        self.assertGreaterEqual(maximum_delay, 480)
        self.assertLessEqual(maximum_delay, 520)
        self.assertLessEqual(state['delay_ms'], 160)
        self.assertLessEqual(state['queued'], 64)

    def test_concealment_reaches_silence_without_an_abrupt_frame_boundary(self):
        mixer = self.mixer()
        self.push(mixer, 0, 0)
        mixer.render(.04)
        frames = [mixer.render(.05 + tick * .01) for tick in range(4)]
        samples = [struct.unpack('<960h', pcm) for pcm in frames]
        for left, right in zip(samples, samples[1:]):
            self.assertLessEqual(abs(left[-1] - right[0]), 30)
        self.assertEqual(samples[-1], (0,) * 960)
        self.assertTrue(self.push(mixer, 1, .09))
        recovery = struct.unpack('<960h', mixer.render(.09))
        self.assertLessEqual(abs(recovery[0]), 30)
        self.assertEqual(recovery[-1], 12000)

    def test_skipped_empty_deadlines_are_included_in_the_glitch_count(self):
        mixer = self.mixer()
        self.push(mixer, 0, 0)
        mixer.render(.04, max_lateness=.015)
        mixer.render(.05, max_lateness=.015)
        mixer.render(.30, max_lateness=.015)
        state = mixer.stats('a')
        self.assertEqual(state['buffer_holds'], 25)
        self.assertEqual(state['delay_ms'], 290)
        self.assertEqual(state['missing'], 0)

    def test_long_outage_remains_bounded_and_eventually_restarts(self):
        mixer = self.mixer()
        self.push(mixer, 0, 0)
        for tick in range(4, 100):
            mixer.render(tick * .01)
        self.assertEqual(mixer.stats('a')['resets'], 1)
        self.assertLessEqual(mixer.stats('a')['delay_ms'], 520)
        self.assertEqual(len(mixer.sources['a'].frames), 0)

    def test_authenticated_half_second_burst_is_admitted_but_rate_stays_bounded(self):
        from core.tests.test_audio_security import AudioSecurityTests
        from core.audio_wire import AudioRateLimitError
        now = [1.0]
        _, _, sender, receiver = AudioSecurityTests().channels(clock=lambda: now[0])
        for seq in range(64):
            packet = sender.seal(seq, seq * 480, seq * 10_000_000, b'x')
            self.assertEqual(receiver.open(packet, ('127.0.0.1', 24823))[0], seq)
        with self.assertRaises(AudioRateLimitError):
            sender.seal(64, 64 * 480, 640_000_000, b'x')
        now[0] += .0051
        packet = sender.seal(64, 64 * 480, 640_000_000, b'x')
        self.assertEqual(receiver.open(packet, ('127.0.0.1', 24823))[0], 64)
        with self.assertRaises(AudioRateLimitError):
            sender.seal(65, 65 * 480, 650_000_000, b'x')


if __name__ == '__main__':
    unittest.main()
