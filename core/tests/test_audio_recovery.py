"""Waveform and latency gates for interrupted desktop playback; no devices or UI."""

import struct
import unittest
import math
import os

from core.audio_engine import AudioMixer, OutputLead


class PhaseDecoder:
    def decode(self, payload):
        # A concealed waveform and the real packet can have opposite phase.
        value = -12000 if payload == b'opposite' else 12000
        return struct.pack('<960h', *([value] * 960))

    def close(self):
        pass


class AudioRecoveryTests(unittest.TestCase):
    def test_recovery_join_cannot_add_clipping_to_an_unclipped_transient(self):
        class TransientDecoder(PhaseDecoder):
            def decode(self, payload):
                if payload == b'transient':
                    return struct.pack('<960h', *(28000 if sample % 2 else -28000
                        for sample in range(480) for _ in range(2)))
                return super().decode(payload)

        with AudioMixer(decoder_factory=TransientDecoder) as mixer:
            mixer.add_source('desk', delay=.040)
            mixer.push('desk', (0, 0, 0, b'tone'), 0.)
            mixer.push('desk', (2, 960, 20_000_000, b'transient'), .020)
            mixer.render(.040)
            mixer.render(.050)
            values = struct.unpack('<960h', mixer.render(.060))
            peak = max(abs(value) for value in values)
            print(f'unclipped_transient_recovery_peak={peak}', flush=True)
            self.assertLessEqual(peak, 28000, 'a join must stay inside the input and previous-tail bounds')

    @unittest.skipUnless(os.environ.get('AUD1_OPUS_LIBRARY'), 'explicit codec required')
    def test_real_opus_recovery_is_continuous_and_preserves_clean_packets(self):
        from core.audio_codec import Opus
        with Opus() as encoder, Opus() as reference, AudioMixer() as mixer:
            mixer.add_source('desk', delay=.040)
            packets, decoded = [], []
            for seq in range(200):
                pcm = struct.pack('<960h', *(round(8000 * math.sin(
                    (seq * 480 + sample) * 2 * math.pi * 997 / 48000))
                    for sample in range(480) for _ in range(2)))
                packets.append(encoder.encode(pcm))
                decoded.append(reference.decode(packets[-1]))
            previous = None
            previous_valid = True
            joins = []
            for tick in range(204):
                if tick < 200 and tick not in (50, 100, 101):
                    mixer.push('desk', (tick, tick * 480, tick * 10_000_000, packets[tick]), tick * .01)
                if mixer.render(tick * .01) is None:
                    continue
                frame = mixer.last_render[0]
                values = struct.unpack('<960h', frame.pcm)
                if frame.valid and not previous_valid:
                    joins.append(max(abs(values[c] - previous[-2 + c]) for c in range(2)))
                    self.assertLessEqual(max(abs(values[i] - values[i - 2])
                        for i in range(2, 98)), 2500, 'the recovery ramp must not hide a large internal step')
                if frame.seq < 50:
                    self.assertEqual(frame.pcm, decoded[frame.seq])
                previous, previous_valid = values, frame.valid
            print(f'real_opus_recovery_steps={joins}', flush=True)
            self.assertEqual(joins, [0, 0])

    def test_resampling_is_identical_across_irregular_capture_chunks(self):
        from core.audio_windows import PCMResampler
        for rate in (8000, 16000, 22050, 32000, 44100, 48000, 96000):
            pcm = struct.pack('<' + 'h' * ((rate // 10 + 1) * 2), *(
                round(8000 * math.sin(sample * 2 * math.pi * 997 / rate))
                for sample in range(rate // 10 + 1) for _ in range(2)))
            expected = PCMResampler(rate).feed(pcm)
            streaming = PCMResampler(rate)
            actual = b''.join(streaming.feed(pcm[offset:offset + 548])
                for offset in range(0, len(pcm), 548))
            self.assertEqual(actual, expected, f'{rate} Hz chunk boundaries must add no static')

    def test_recovery_from_concealment_has_no_sample_step(self):
        with AudioMixer(decoder_factory=PhaseDecoder) as mixer:
            mixer.add_source('desk', delay=.040)
            mixer.push('desk', (0, 0, 0, b'tone'), 0.)
            mixer.push('desk', (2, 960, 20_000_000, b'opposite'), .020)
            mixer.render(.040)
            concealed = struct.unpack('<960h', mixer.render(.050))
            recovered = struct.unpack('<960h', mixer.render(.060))
            jump = max(abs(recovered[c] - concealed[-2 + c]) for c in range(2))
            print(f'concealment_recovery_step={jump}', flush=True)
            self.assertLessEqual(jump, 1, 'phase changes after PLC must not create a click')
            self.assertEqual(recovered[-1], -12000, 'smoothing must converge to the real packet')

    def test_burst_latency_returns_to_reserve_within_five_seconds(self):
        for spike in (.080, .180, .400):
            with self.subTest(spike_ms=spike * 1000):
                with AudioMixer(decoder_factory=PhaseDecoder, spare_frames=4) as mixer:
                    mixer.add_source('desk', delay=.040)
                    released = 2. + spike
                    arrivals = sorted((max(seq * .01, released)
                        if 2. <= seq * .01 < released else seq * .01, seq)
                        for seq in range(1200))
                    index, latency = 0, []
                    for tick in range(6000):
                        now = tick * .002
                        while index < len(arrivals) and arrivals[index][0] <= now + 1e-9:
                            at, seq = arrivals[index]
                            mixer.push('desk', (seq, seq * 480, seq * 10_000_000, b'tone'), at)
                            index += 1
                        if mixer.render(now, max_lateness=.030) is not None:
                            frame = mixer.last_render[0]
                            if frame.valid and released + 5 <= now < released + 6:
                                latency.append((mixer.last_deadline + .080 - frame.seq * .01) * 1000)
                    print(f'spike_ms={spike * 1000:.0f} recovered_latency_ms={max(latency):.1f}', flush=True)
                    self.assertLessEqual(max(latency), 140.001,
                        'post-spike latency must return to the native lead plus spare reserve')
                    self.assertLessEqual(mixer.stats('desk')['peak_queue'], 64)

    def test_scheduler_lead_returns_to_base_within_six_seconds(self):
        from unittest.mock import Mock
        lead = OutputLead(.080, .110, base_lateness=.030, decay_seconds=5.)
        mixer = Mock()
        mixer.skip_slot.return_value = True
        lead.before_render(1.060, 1., mixer)
        self.assertGreater(lead.lead, lead.base)
        for tick in range(1, 601):
            now = 1.060 + tick * .01
            lead.before_render(now, now, mixer)
        print(f'recovered_output_lead_ms={lead.lead * 1000:.1f}', flush=True)
        self.assertEqual(lead.lead, lead.base)

    def test_combined_network_and_worker_spike_preserves_native_reserve_and_recovers(self):
        with AudioMixer(decoder_factory=PhaseDecoder, spare_frames=4) as mixer:
            mixer.add_source('desk', delay=.040)
            lead = OutputLead(.080, .110, base_lateness=.030, decay_seconds=5.)
            arrivals = sorted((max(seq * .01, 2.4) if 2 <= seq * .01 < 2.4
                else seq * .01, seq) for seq in range(1400))
            index, now, last_schedule = 0, 0., None
            recovered = []
            while now < 13.:
                while index < len(arrivals) and arrivals[index][0] <= now + 1e-9:
                    at, seq = arrivals[index]
                    mixer.push('desk', (seq, seq * 480, seq * 10_000_000, b'tone'), at)
                    index += 1
                due = mixer._next_tick
                if due is not None and now + 1e-9 >= due:
                    lead.before_render(now, due, mixer)
                if mixer.render(now, max_lateness=lead.max_lateness) is not None:
                    scheduled = mixer.last_deadline + lead.lead
                    self.assertGreaterEqual(scheduled - now, .050 - 1e-8)
                    if last_schedule is not None:
                        self.assertGreaterEqual(scheduled - last_schedule, .01 - 1e-8)
                    last_schedule = scheduled
                    frame = mixer.last_render[0]
                    if frame.valid and 8.4 <= now < 9.4:
                        recovered.append((scheduled - frame.seq * .01) * 1000)
                next_poll = now + .002
                now = next_poll + (.060 if now < 2.5 <= next_poll else 0.)
            print(f'combined_recovered_latency_ms={max(recovered):.1f}', flush=True)
            self.assertLessEqual(max(recovered), 140.001)
            self.assertEqual(lead.lead, lead.base)

    def test_actual_mac_policy_keeps_the_measured_recurring_wakes_below_glitch_budget(self):
        from unittest.mock import patch
        from core.audio_runtime import _output_lead
        from core.tests.test_audio_awdl_floor import replay, trace, wake_stalls
        with patch('core.audio_runtime.sys.platform', 'darwin'):
            lead = _output_lead()
        self.assertEqual(lead.decay_seconds, 5.)
        result = replay(trace('udp-wifi-bursts.json.gz'),
            lead=lead, stalls=wake_stalls(16000))
        print(f'mac_trace_glitch_ratio={result["glitch"]:.6f} stats={result["stats"]}', flush=True)
        self.assertLess(result['glitch'], .003)
        self.assertEqual(result['expired'], 0)

    def test_sender_clock_skew_does_not_leave_unbounded_latency_after_a_burst(self):
        for ppm in (-250, 250):
            with self.subTest(ppm=ppm):
                period = .01 * (1 + ppm / 1_000_000)
                with AudioMixer(decoder_factory=PhaseDecoder, spare_frames=4) as mixer:
                    mixer.add_source('desk', delay=.040)
                    arrivals = sorted((max(seq * period, 2.18)
                        if 2. <= seq * period < 2.18 else seq * period, seq)
                        for seq in range(6500))
                    index, ages = 0, []
                    for tick in range(30000):
                        now = tick * .002
                        while index < len(arrivals) and arrivals[index][0] <= now + 1e-9:
                            at, seq = arrivals[index]
                            mixer.push('desk', (seq, seq * 480, round(seq * period * 1e9), b'tone'), at)
                            index += 1
                        if mixer.render(now, max_lateness=.030) is not None:
                            frame = mixer.last_render[0]
                            if frame.valid and now >= 50.:
                                ages.append((mixer.last_deadline + .080 - frame.seq * period) * 1000)
                    print(f'clock_skew_ppm={ppm} final_latency_ms={min(ages):.1f}..{max(ages):.1f}', flush=True)
                    self.assertLess(max(ages), 160.)
                    self.assertGreater(min(ages), 80.)
                    self.assertLessEqual(mixer.stats('desk')['peak_queue'], 64)

    def test_default_wake_window_does_not_forget_older_peaks_at_full_render_cadence(self):
        from unittest.mock import Mock
        lead = OutputLead(.020, .050)
        mixer = Mock()
        mixer.skip_slot.return_value = True
        lead.before_render(.044, 0., mixer)
        for tick in range(1, 3011):
            now = .044 + tick * .01
            late = .044 - tick * .000005
            lead.before_render(now, now - late, mixer)
        self.assertEqual(lead.lead, .050,
            'a full 30-second maximum must retain more than 512 decreasing wake observations')


if __name__ == '__main__':
    unittest.main()
