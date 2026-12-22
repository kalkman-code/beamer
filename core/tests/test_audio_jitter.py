"""Deterministic authenticated-arrival timing; no native audio or desktop imports."""

import unittest
import threading
import struct
from types import SimpleNamespace
from unittest import mock

from core.audio_engine import AudioMixer, FRAME_BYTES


class Decoder:
    def decode(self, payload):
        return bytes(FRAME_BYTES)

    def close(self):
        pass


class JitterTests(unittest.TestCase):
    def test_four_frame_spare_keeps_the_measured_mac_reserve_without_changing_default(self):
        for spare, expected_shed in ((3, 1), (4, 0)):
            with self.subTest(spare=spare):
                mixer = AudioMixer(decoder_factory=Decoder, spare_frames=spare)
                self.addCleanup(mixer.close)
                mixer.add_source('a', delay=.040)
                for seq in range(4):
                    self.push(mixer, seq, 0.)
                source = mixer.sources['a']
                source.started = True
                source.ready_at = mixer._next_tick = 0.
                source.stable_since = 0.
                for tick in range(800):
                    now = tick * .01
                    if tick:
                        self.push(mixer, tick + 3, now)
                    mixer.render(now, max_lateness=.015)
                state = mixer.stats('a')
                self.assertEqual(state['shed'], expected_shed)
                self.assertEqual(state['plc'], 0)
                self.assertEqual(state['played'], 800)

    def test_receive_reserve_still_corrects_a_faster_source_clock(self):
        mixer = AudioMixer(decoder_factory=Decoder)
        self.addCleanup(mixer.close)
        mixer.add_source('a', reserve_frames=14)
        seq = 0
        for tick in range(12000):
            now = tick * .002
            if seq * .00995 <= now:
                self.push(mixer, seq, seq * .00995)
                seq += 1
            mixer.render(now, max_lateness=.030)
        state = mixer.stats('a')
        self.assertGreater(state['drift_corrections'], 0)
        self.assertEqual((state['delay_ms'], state['buffer_holds']), (140, 0))
        self.assertLess(state['peak_queue'], 22)

    def test_slower_source_clock_does_not_use_up_the_stall_budget(self):
        # Accelerate the mismatch to one 10 ms slip every two seconds.
        with AudioMixer(decoder_factory=Decoder, spare_frames=4) as mixer:
            mixer.add_source('a', reserve_frames=14)
            seq = 0
            for tick in range(12000):
                now = tick * .01
                if seq * .01005 <= now:
                    self.push(mixer, seq, seq * .01005)
                    seq += 1
                mixer.render(now)
            state = mixer.stats('a')
            self.assertGreater(state['buffer_holds'], 38)
            self.assertGreater(state['drift_corrections'], 0)
            self.assertGreaterEqual(state['delay_ms'], 140)
            self.assertLessEqual(state['delay_ms'], 150)
            self.assertEqual((state['late'], state['missing'], state['resets']), (0, 0, 0))
            self.assertEqual(state['played'] + state['queued'], seq)

    def test_overdue_queued_audio_advances_decoder_state_and_crossfades_the_splice(self):
        class StatefulDecoder:
            def __init__(self):
                self.calls = []

            def decode(self, payload):
                self.calls.append(payload)
                return struct.pack('<960h', *([len(self.calls) * 1000] * 960))

            def close(self):
                pass

        for missing in (None, 3):
            with self.subTest(missing=missing):
                mixer = AudioMixer(decoder_factory=StatefulDecoder)
                self.addCleanup(mixer.close)
                mixer.add_source('a', delay=.040)
                for seq in range(6):
                    if seq != missing:
                        mixer.push('a', (seq, seq * 480, seq * 10_000_000, bytes([seq])), seq * .01)
                mixer.render(.04)
                pcm = struct.unpack('<960h', mixer.render(.09))
                decoder = mixer.sources['a'].decoder
                self.assertEqual(pcm[-1], 6000, 'retained audio needs the complete decoder history')
                self.assertEqual(pcm[0], 2000, 'the splice starts with the first skipped audio')
                self.assertEqual(decoder.calls, [bytes([seq]) if seq != missing else b'' for seq in range(6)])
                self.assertEqual(mixer.stats('a')['missing'], int(missing is not None))
                for seq in range(6, 9):
                    mixer.push('a', (seq, seq * 480, seq * 10_000_000, bytes([seq])), seq * .01)
                repeated = struct.unpack('<960h', mixer.render(.12))
                self.assertEqual((repeated[0], repeated[-1]), (7000, 9000))
                # A new stream after an idle gap must not reuse a stale splice.
                mixer.render(.99)
                mixer.render(1.0)
                mixer.push('a', (20, 20 * 480, 200_000_000, b'restart'), 1.0)
                mixer.render(1.01)
                restarted = struct.unpack('<960h', mixer.render(1.02))
                self.assertEqual((restarted[0], restarted[-1]), (1000, 1000))
                mixer.finish('a', 21)
                mixer.render(1.03)
                mixer.render(1.3)
                self.assertEqual(mixer.sources['a'].decoder.calls, [b'restart'])

    def mixer(self):
        mixer = AudioMixer(decoder_factory=Decoder)
        mixer.add_source('a', delay=.040)
        self.addCleanup(mixer.close)
        return mixer

    def push(self, mixer, seq, now):
        return mixer.push('a', (seq, seq * 480, seq * 10_000_000, b'x'), now)

    def test_stalled_frame_still_plays_when_it_lands(self):
        mixer = self.mixer()
        self.push(mixer, 0, 0.)
        for tick in range(4, 15):
            mixer.render(tick * .01)
        self.assertTrue(self.push(mixer, 1, .145))
        mixer.render(.15)
        self.assertEqual((mixer.last_render[0].seq, mixer.last_render[0].valid), (1, True))
        state = mixer.stats('a')
        self.assertEqual((state['missing'], state['late'], state['buffer_holds']), (0, 0, 10))
        self.assertEqual(state['delay_ms'], 140)
        self.assertEqual(state['delay_transitions'][-1]['reason'], 'link stall')
        self.assertEqual(state['delay_transitions'][-1]['after_ms'], 140)

    def test_late_worker_wake_during_a_stall_keeps_the_delayed_frame(self):
        mixer = self.mixer()
        self.push(mixer, 0, 0.)
        mixer.render(.04, max_lateness=.015)
        mixer.render(.05, max_lateness=.015)
        mixer.render(.09, max_lateness=.015)
        self.assertTrue(self.push(mixer, 1, .091))
        mixer.render(.10, max_lateness=.015)
        self.assertEqual((mixer.last_render[0].seq, mixer.last_render[0].valid), (1, True))
        state = mixer.stats('a')
        self.assertEqual((state['missing'], state['shed'], state['late']), (0, 0, 0))

    def test_stall_growth_stops_at_the_delay_cap(self):
        mixer = self.mixer()
        self.push(mixer, 0, 0.)
        for tick in range(4, 60):
            mixer.render(tick * .01)
        state = mixer.stats('a')
        self.assertEqual(state['delay_ms'], 520)
        self.assertEqual(state['buffer_holds'], 48)
        self.assertGreater(state['missing'], 0)
        self.assertFalse(self.push(mixer, 1, .600))

    def test_arrival_phase_range_sees_bursts_that_ewma_averages_away(self):
        mixer = self.mixer()
        for seq in range(12):
            self.push(mixer, seq, .001 + seq * .01 + (.100 if seq == 11 else 0))
        self.assertGreaterEqual(mixer.stats('a')['target_delay_ms'], 120)

    def test_concealed_frame_is_reported_separately_from_unconcealed_loss(self):
        mixer = self.mixer()
        self.push(mixer, 0, 0.)
        self.push(mixer, 2, .02)
        mixer.render(.04)
        mixer.render(.05)
        stats = mixer.stats('a')
        self.assertEqual(stats['plc'], 1)
        self.assertEqual(stats['missing'], 1)
        self.assertEqual(stats['buffer_holds'], 0)
        self.assertEqual(stats['lost'], 0)
        self.assertEqual(stats['quality'], 'degraded')

    def test_loss_does_not_pin_the_buffer_high(self):
        mixer = self.mixer()
        sequence = 0
        arrivals = [(seq * .01 + (.1 if 10 <= seq < 20 else 0), seq) for seq in range(2000) if seq % 200 != 150]
        for tick in range(10001):
            now = tick * .002
            while sequence < len(arrivals) and arrivals[sequence][0] <= now + 1e-9:
                arrived, seq = arrivals[sequence]
                self.push(mixer, seq, arrived)
                sequence += 1
            mixer.render(now)
        state = mixer.stats('a')
        self.assertGreater(state['missing'], 5)
        self.assertLessEqual(state['delay_ms'], 60)

    def test_a_large_outlier_cannot_exceed_memory_or_delay_bounds(self):
        mixer = self.mixer()
        self.push(mixer, 0, 0.)
        self.push(mixer, 1, .300)
        self.assertEqual(mixer.stats('a')['target_delay_ms'], 160)
        self.assertLessEqual(mixer.stats('a')['queued'], mixer.capacity)
        self.assertEqual(mixer.stats('a')['quality'], 'degraded')

    def test_service_snapshot_exposes_concealed_and_degraded_playback(self):
        from core.audio_service import AudioService
        from core.tests.test_audio_service import Adapter
        mixer = self.mixer()
        self.push(mixer, 0, 0.)
        mixer.render(.04)
        mixer.render(.05)
        with mock.patch('core.audio_service.library_path', return_value='synthetic-test-codec'):
            service = AudioService(adapter=Adapter(), feature_enabled=True)
        service.stop.set()
        service.thread.join()
        try:
            service.backend.hub = SimpleNamespace(lock=threading.RLock(), mixer=mixer,
                dropped=0, max_iteration_ms=0.0, render_late_ms=[])
            service.backend.hub.observation = lambda: dict(sources=mixer.source_stats,
                dropped=0, max_iteration_ms=0.0, render_late_ms=[])
            state = service.snapshot()
        finally:
            service.backend.hub = None
            service.close()
        self.assertEqual(state['quality'], 'degraded')
        self.assertEqual(state['status'], 'Audio is breaking up. Check the connection.')
        self.assertEqual(state['playback']['a']['plc'], 1)

    def test_source_clock_offset_and_rate_do_not_drive_receiver_adaptation(self):
        mixers = [self.mixer(), self.mixer()]
        sequence = 0
        arrivals = [(seq * .01 + (.1 if 10 <= seq < 20 else 0), seq) for seq in range(200)]
        for tick in range(1000):
            now = tick * .002
            while sequence < len(arrivals) and arrivals[sequence][0] <= now + 1e-9:
                arrived, seq = arrivals[sequence]
                for mixer, origin, period in ((mixers[0], 0, 10_000_000),
                                               (mixers[1], 1_000_000_000_000, 10_001_000)):
                    mixer.push('a', (seq, seq * 480, origin + seq * period, b'x'), arrived)
                sequence += 1
            for mixer in mixers:
                mixer.render(now)
        self.assertGreater(mixers[0].stats('a')['buffer_holds'], 0)
        self.assertEqual(mixers[0].stats('a'), mixers[1].stats('a'))

    def test_clean_link_recovers_actual_buffer_after_transient_jitter(self):
        mixer = self.mixer()
        sequence = 0
        arrivals = [(seq * .01 + (.1 if 10 <= seq < 20 else 0), seq) for seq in range(2000)]
        for tick in range(10001):
            now = tick * .002
            while sequence < len(arrivals) and arrivals[sequence][0] <= now + 1e-9:
                arrived, seq = arrivals[sequence]
                self.push(mixer, seq, arrived)
                sequence += 1
            mixer.render(now)
        state = mixer.stats('a')
        self.assertGreaterEqual(max(row['after_ms'] for row in state['delay_transitions']), 100)
        self.assertLessEqual(state['delay_ms'], 80)
        recovery = [row for row in state['delay_transitions'] if row['reason'] == 'spare buffer']
        self.assertTrue(recovery)
        self.assertGreaterEqual(state['drift_corrections'], len(recovery))

    def test_recurring_jitter_dips_do_not_oscillate_between_hold_and_shed(self):
        for interval in (1.5, 6.0):
            with self.subTest(interval=interval):
                mixer = AudioMixer(decoder_factory=Decoder)
                self.addCleanup(mixer.close)
                mixer.add_source('a', delay=.040)
                total = 6000
                arrivals = []
                for seq in range(total):
                    nominal = seq * .01
                    phase = nominal % interval
                    at = nominal - phase + .045 if nominal >= .5 and phase < .045 else nominal
                    arrivals.append((at, seq))
                arrivals.sort()
                cursor = 0
                for tick in range(int(60.5 / .002)):
                    now = tick * .002
                    while cursor < len(arrivals) and arrivals[cursor][0] <= now + 1e-9:
                        at, seq = arrivals[cursor]
                        self.push(mixer, seq, at)
                        cursor += 1
                        if cursor == len(arrivals):
                            mixer.finish('a', total)
                    mixer.render(now, max_lateness=.015)
                state = mixer.stats('a')
                self.assertLessEqual(state['buffer_holds'], 8)
                self.assertLessEqual(state['shed'], 4)
                self.assertEqual((state['missing'], state['late']), (0, 0))
                self.assertLessEqual(state['delay_ms'], 100)

    def test_backed_off_shrink_window_recovers_after_recurring_jitter_ends(self):
        mixer = AudioMixer(decoder_factory=Decoder)
        self.addCleanup(mixer.close)
        mixer.add_source('a', delay=.040)
        total = 3000
        arrivals = []
        for seq in range(total):
            nominal = seq * .01
            phase = nominal % 1.5
            at = nominal - phase + .045 if .5 <= nominal < 10.0 and phase < .045 else nominal
            arrivals.append((at, seq))
        arrivals.sort()
        cursor = 0
        for tick in range(int(30.5 / .002)):
            now = tick * .002
            while cursor < len(arrivals) and arrivals[cursor][0] <= now + 1e-9:
                at, seq = arrivals[cursor]
                self.push(mixer, seq, at)
                cursor += 1
                if cursor == len(arrivals):
                    mixer.finish('a', total)
            mixer.render(now, max_lateness=.015)
        state = mixer.stats('a')
        self.assertLessEqual(state['buffer_holds'], 5)
        self.assertLessEqual(state['delay_ms'], 40)


if __name__ == '__main__':
    unittest.main()
