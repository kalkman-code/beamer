import struct
import unittest

from engine import AudioMixer, FRAME_BYTES, PERIOD, SPARE_FRAMES


class FakeDecoder:
    def __init__(self, samples):
        self.samples = samples
        self.calls = []
        self.closed = False

    def decode(self, payload):
        self.calls.append(payload)
        value = self.samples.get(payload, 0) if payload else -100
        return struct.pack('<' + 'h' * 960, *([value] * 960))

    def close(self):
        self.closed = True


class MixerTests(unittest.TestCase):
    def make_mixer(self, values=None, **kwargs):
        values = values or {}
        decoders = []

        def factory():
            decoder = FakeDecoder(values)
            decoders.append(decoder)
            return decoder

        return AudioMixer(decoder_factory=factory, **kwargs), decoders

    def frame(self, seq, payload=None, captured_ns=None):
        return seq, seq * 480, seq * 10_000_000 if captured_ns is None else captured_ns, payload or bytes([seq % 255 + 1])

    def test_sources_mix_with_saturation_and_valid_frame_metadata(self):
        mixer, _ = self.make_mixer({b'a': 24000, b'b': 24000})
        mixer.add_source('a')
        mixer.add_source('b')
        mixer.push('a', (0, 0, 123, b'a'), 0.0)
        mixer.push('b', (0, 0, 987, b'b'), 0.0)

        self.assertIsNone(mixer.render(0.019))
        output = mixer.render(0.020)

        self.assertEqual(len(output), FRAME_BYTES)
        self.assertEqual(struct.unpack_from('<h', output)[0], 32767)
        self.assertEqual({row.source_id for row in mixer.last_render}, {'a', 'b'})
        self.assertTrue(all(row.valid for row in mixer.last_render))
        self.assertEqual({row.captured_ns for row in mixer.last_render}, {123, 987})

    def test_only_registered_sources_are_accepted_and_limit_is_four(self):
        mixer, _ = self.make_mixer()
        for source_id in 'abcd':
            mixer.add_source(source_id)
        with self.assertRaises(ValueError):
            mixer.add_source('e')
        with self.assertRaises(KeyError):
            mixer.push('unknown', self.frame(0), 0.0)

    def test_loss_uses_at_most_three_plc_frames_then_silence(self):
        mixer, decoders = self.make_mixer({b'a': 1000})
        mixer.add_source('a', delay=0.060)
        mixer.push('a', (0, 0, 0, b'a'), 0.0)
        mixer.render(0.060)
        for tick in range(1, 5):
            output = mixer.render(0.060 + tick * PERIOD + 0.000001)
        self.assertEqual(decoders[0].calls.count(b''), 3)
        self.assertEqual(struct.unpack_from('<h', output)[0], 0)
        self.assertEqual(mixer.stats('a')['plc'], 3)
        self.assertEqual(mixer.stats('a')['silence'], 1)

    def test_finished_source_stops_after_declared_tail(self):
        mixer, decoders = self.make_mixer()
        mixer.add_source('a')
        mixer.finish('a', 1)
        self.assertTrue(mixer.push('a', (0, 0, 0, b'a'), 0.001))
        mixer.render(0.021)
        self.assertIsNone(mixer.render(0.031))
        self.assertEqual(decoders[0].calls, [b'a'])

    def test_scheduler_stall_discards_backlog_and_rebuffers_live_edge(self):
        mixer, _ = self.make_mixer()
        mixer.add_source('a')
        for seq in range(12):
            mixer.push('a', self.frame(seq), seq * PERIOD)

        self.assertIsNone(mixer.render(2.0))
        self.assertEqual(mixer.stats('a')['queued'], 0)
        mixer.push('a', self.frame(12), 2.001)
        self.assertIsNone(mixer.render(2.029))
        output = mixer.render(2.031)
        self.assertIsNotNone(output)
        self.assertEqual(mixer.last_render[0].seq, 12)
        self.assertGreaterEqual(mixer.stats('a')['resets'], 1)

    def test_short_scheduler_stall_skips_old_ticks_without_replay_burst(self):
        mixer, _ = self.make_mixer()
        mixer.add_source('a')
        for seq in range(10):
            mixer.push('a', self.frame(seq), seq * PERIOD)
        mixer.render(0.020)

        output = mixer.render(0.055)

        self.assertIsNotNone(output)
        self.assertEqual(mixer.last_deadline, 0.05)
        self.assertIsNone(mixer.render(0.056))
        self.assertGreaterEqual(mixer.last_render[0].seq, 2)

    def test_clock_drift_is_corrected_and_queue_stays_bounded(self):
        mixer, _ = self.make_mixer()
        mixer.add_source('a')
        sequence = 0
        next_arrival = 0.0
        max_queue = 0
        for tick in range(6001):
            now = tick * PERIOD
            while next_arrival <= now:
                mixer.push('a', self.frame(sequence), next_arrival)
                sequence += 1
                next_arrival += PERIOD * 0.999
            mixer.render(now)
            max_queue = max(max_queue, mixer.stats('a')['queued'])

        stats = mixer.stats('a')
        # Shedding waits until the queue has held more than SPARE_FRAMES for a window.
        self.assertLessEqual(max_queue, SPARE_FRAMES + 2)
        self.assertLessEqual(mixer.stats('a')['queued'], SPARE_FRAMES + 2)
        self.assertGreater(stats['drift_corrections'], 0)
        self.assertLessEqual(stats['delay_ms'], 60)

    def test_slow_source_clock_is_rebuffered_without_unbounded_loss(self):
        mixer, _ = self.make_mixer()
        mixer.add_source('a')
        sequence = 0
        next_arrival = 0.0
        max_queue = 0
        for tick in range(3001):
            now = tick * PERIOD
            while next_arrival <= now:
                mixer.push('a', self.frame(sequence), next_arrival)
                sequence += 1
                next_arrival += PERIOD * 1.001
            mixer.render(now)
            max_queue = max(max_queue, mixer.stats('a')['queued'])

        stats = mixer.stats('a')
        self.assertLessEqual(max_queue, 4)
        self.assertLessEqual(stats['queued'], 4)
        self.assertLessEqual(stats['delay_ms'], 60)
        self.assertLessEqual(stats['lost'], 5)

    def test_staggered_sources_share_one_output_cadence(self):
        mixer, _ = self.make_mixer({b'a': 1000, b'b': 1000})
        mixer.add_source('a')
        mixer.add_source('b')
        mixer.push('a', (0, 0, 0, b'a'), 0.0)
        mixer.push('b', (0, 0, 0, b'b'), 0.005)
        output_times = []
        for tick in range(1, 11):
            now = tick * 0.005
            if mixer.render(now) is not None:
                output_times.append(mixer.last_deadline)
        self.assertTrue(output_times)
        self.assertTrue(all(b - a >= PERIOD - 1e-9 for a, b in zip(output_times, output_times[1:])))
        self.assertEqual(len(output_times), len(set(output_times)))

    def test_gain_and_master_mute_are_applied(self):
        mixer, _ = self.make_mixer({b'a': 12000})
        mixer.add_source('a', gain=0.5)
        mixer.push('a', (0, 0, 0, b'a'), 0.0)
        self.assertEqual(struct.unpack_from('<h', mixer.render(0.020))[0], 6000)
        mixer.master_muted = True
        mixer.push('a', (1, 480, 10_000_000, b'a'), 0.030)
        self.assertEqual(struct.unpack_from('<h', mixer.render(0.050))[0], 0)

    def test_repeated_arrival_jitter_and_loss_raise_buffer_with_a_hard_cap(self):
        mixer, _ = self.make_mixer()
        mixer.add_source('a')
        for seq in range(12):
            mixer.push('a', (seq, seq * 480, seq * 20_000_000, bytes([seq + 1])), seq * 0.020)
        self.assertEqual(mixer.stats('a')['delay_ms'], 130)
        self.assertIsNone(mixer.render(0.020))
        mixer.render(0.130)
        stats = mixer.stats('a')
        self.assertGreater(stats['jitter_ms'], 0)
        self.assertEqual(stats['played'], 1)
        self.assertLessEqual(stats['delay_ms'], 160)
        self.assertEqual(stats['lost'], 0)

    def test_small_arrival_jitter_keeps_the_twenty_ms_start_tick(self):
        mixer, _ = self.make_mixer()
        mixer.add_source('a')
        mixer.push('a', (0, 0, 0, b'a'), 0.0)
        mixer.push('a', (1, 480, 10_000_000, b'b'), 0.011)
        self.assertEqual(mixer.stats('a')['delay_ms'], 20)
        self.assertIsNotNone(mixer.render(0.020))

    def test_finish_waits_for_final_in_flight_frame(self):
        mixer, _ = self.make_mixer({b'a': 1000, b'b': 2000})
        mixer.add_source('a')
        mixer.push('a', (0, 0, 0, b'a'), 0.0)
        mixer.finish('a', 2)
        mixer.render(0.020)
        self.assertTrue(mixer.last_render[0].valid)
        self.assertTrue(mixer.push('a', (1, 480, 10_000_000, b'b'), 0.025))
        mixer.finish('a', 2)
        mixer.render(0.030)
        self.assertTrue(mixer.last_render[0].valid)
        self.assertEqual(mixer.last_render[0].seq, 1)
        self.assertEqual(mixer.stats('a')['lost'], 0)
        self.assertIsNone(mixer.render(0.040))

    def test_idle_rejoin_starts_new_decoder_and_new_jitter_epoch(self):
        mixer, decoders = self.make_mixer()
        mixer.add_source('a')
        mixer.push('a', (0, 0, 0, b'a'), 0.0)
        mixer.render(0.020)
        for tick in range(3, 101):
            mixer.render(tick * PERIOD)
        self.assertTrue(mixer.push('a', (20, 9600, 200_000_000, b'b'), 1.0))
        self.assertTrue(decoders[0].closed)
        self.assertIsNone(mixer.render(1.019))
        output = mixer.render(1.021)
        self.assertIsNotNone(output, repr((mixer.last_deadline, mixer.stats('a'), mixer.sources['a'].ready_at)))
        self.assertEqual(mixer.stats('a')['resets'], 1)

    def test_close_releases_each_source_decoder(self):
        mixer, decoders = self.make_mixer()
        mixer.add_source('a')
        mixer.add_source('b')
        mixer.close()
        self.assertTrue(all(decoder.closed for decoder in decoders))


if __name__ == '__main__':
    unittest.main()
