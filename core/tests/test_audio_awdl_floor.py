"""Measured traces into a MacBook on Wi-Fi with AWDL, replayed through the engine.

The wireless UDP trace has AWDL bursts (8.4% of packets over 50 ms, every ~0.524 s);
the second trace is the quiet control. The live 600 s run on the MacBook also woke the
playback thread up to 52 ms late (p95 10.3 ms); those wakes, not the bursts, caused 1,527 of
its 1,546 sheds and its native drops. Wake stalls are injected here from a seeded pattern.
"""

import gzip
import json
import math
import random
import struct
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.audio_codec import FRAME_BYTES, PERIOD, SAMPLES
from core.audio_engine import AudioMixer, OutputLead, LEAD_DECAY_SECONDS
from core.audio_runtime import MAC_MAX_PLAYBACK_LEAD, MAC_PLAYBACK_LEAD, PlaybackHub

FIXTURES = Path(__file__).resolve().parent / 'fixtures'
HELPER_MARGIN = .002  # mac_audio.swift trims anything scheduled sooner than this


class Constant:
    def decode(self, payload):
        return struct.pack('<960h', *([8000] * 960))

    def close(self):
        pass


def trace(name):
    with gzip.open(FIXTURES / name) as handle:
        return sorted(json.load(handle), key=lambda row: row[2])


def replay(rows, *, lead=None, stalls=(), repeat=1):
    """Poll every 2 ms like PlaybackHub; `stalls` maps a poll index to extra sleep seconds."""
    span = len(rows) * PERIOD  # copies continue the sender timeline without a pause
    arrivals = [(seq + copy * len(rows), at + copy * span) for copy in range(repeat) for seq, _, at in rows]
    arrivals.sort(key=lambda arrival: arrival[1])
    t0 = arrivals[0][1]
    mixer = AudioMixer(decoder_factory=Constant)
    mixer.add_source('s', delay=.040)
    arrived, latency, schedule = {}, [], []
    expired = 0
    i, now, poll, end = 0, t0, 0, arrivals[-1][1] + .5
    stalls = dict(stalls)
    while now < end:
        while i < len(arrivals) and arrivals[i][1] <= now:
            seq, at = arrivals[i]
            mixer.push('s', (seq, seq * SAMPLES, seq * 10_000_000, b'x'), at)
            arrived[seq] = at
            i += 1
            if i == len(arrivals):
                mixer.finish('s', seq + 1)
        due = mixer._next_tick
        if lead is not None and due is not None and now + 1e-9 >= due:
            lead.before_render(now, due, mixer)
        if mixer.render(now, max_lateness=lead.max_lateness if lead else .015) is not None:
            at = mixer.last_deadline + (lead.lead if lead else MAC_PLAYBACK_LEAD)
            if at < now + HELPER_MARGIN:
                expired += 1
            else:
                schedule.append(at)
            for frame in mixer.last_render:
                if frame.valid:
                    latency.append((at - arrived.pop(frame.seq)) * 1000)
        now += .002 + stalls.get(poll, 0.0)
        poll += 1
    stats = mixer.stats('s')
    latency.sort()
    gaps = [round(b - a - PERIOD, 6) for a, b in zip(schedule, schedule[1:])]
    return dict(stats=stats, expired=expired, gaps=gaps, polls=poll,
                p95=latency[int(.95 * len(latency))], glitch=(stats['missing'] + stats['buffer_holds']
                + stats['shed'] + expired) / stats['received'])


def wake_stalls(polls, seed=1111):
    """About 1.5% of 10 ms ticks wake 15-52 ms late, as the loaded MacBook did."""
    rng = random.Random(seed)
    return {poll: rng.uniform(.015, .050) for poll in range(polls) if rng.random() < .003}


class MacBookTraceTests(unittest.TestCase):
    def test_awdl_bursts_alone_are_already_absorbed_by_the_stall_hold(self):
        result = replay(trace('udp-wifi-bursts.json.gz'))
        self.assertEqual(result['stats']['shed'], 0)
        self.assertEqual(result['stats']['missing'], 0)
        self.assertEqual(result['expired'], 0)
        self.assertLess(result['glitch'], .003)
        self.assertLess(result['p95'], 200)

    def test_late_wakes_on_the_macbook_trace_shed_with_a_fixed_lead(self):
        rows = trace('udp-wifi-bursts.json.gz')
        result = replay(rows, stalls=wake_stalls(16000))
        self.assertGreater(result['glitch'], .003)

    def test_adaptive_lead_absorbs_the_same_late_wakes(self):
        rows = trace('udp-wifi-bursts.json.gz')
        # Exercise the generic policy separately from the Mac's native reserve.
        lead = OutputLead(.020, .050)
        result = replay(rows, lead=lead, stalls=wake_stalls(16000))
        self.assertLess(result['glitch'], .003, result['stats'])
        self.assertEqual(result['expired'], 0)
        self.assertLessEqual(lead.lead, MAC_MAX_PLAYBACK_LEAD)
        self.assertLess(result['p95'], 200)
        self.assertGreater(lead.grown, 0)
        # Growth leaves one gap per step; the output timeline never overlaps itself.
        self.assertGreaterEqual(min(result['gaps']), -1e-6)

    def test_quiet_mini_trace_keeps_the_base_lead_and_identical_playout(self):
        rows = trace('udp-quiet-link.json.gz')
        lead = OutputLead(MAC_PLAYBACK_LEAD, MAC_MAX_PLAYBACK_LEAD, base_lateness=.030)
        adaptive = replay(rows, lead=lead)
        fixed = replay(rows)
        self.assertEqual(lead.lead, MAC_PLAYBACK_LEAD)
        self.assertEqual((lead.grown, lead.shrunk), (0, 0))
        self.assertEqual(adaptive['stats'], fixed['stats'])
        self.assertEqual(adaptive['p95'], fixed['p95'])

    def test_grown_lead_returns_to_base_after_quiet_time_without_gap_or_overlap(self):
        rows = trace('udp-quiet-link.json.gz')
        lead = OutputLead(.020, .050)
        result = replay(rows, lead=lead, stalls={1000: .035}, repeat=4)
        self.assertEqual(lead.grown, 1)
        self.assertEqual(lead.lead, lead.base)
        self.assertEqual(lead.shrunk, 2)  # 20 -> 40 ms, back a period every 30 s
        self.assertGreaterEqual(min(result['gaps']), -1e-6)
        # One gap from the growth; every shrink is seamless.
        self.assertEqual(sum(gap > 1e-6 for gap in result['gaps']), 1)


class OutputLeadTests(unittest.TestCase):
    def test_on_time_ticks_never_change_the_lead(self):
        lead = OutputLead(.020, .050)
        mixer = Mock()
        for tick in range(10000):
            lead.before_render(tick * .01 + .012, tick * .01, mixer)
        self.assertEqual((lead.lead, lead.max_lateness), (.020, .015))
        mixer.skip_slot.assert_not_called()

    def test_a_late_tick_grows_the_lead_just_past_its_lateness_up_to_the_cap(self):
        lead = OutputLead(.020, .050)
        lead.before_render(1.032, 1.0, Mock())
        self.assertEqual(lead.lead, .040)
        self.assertGreaterEqual(lead.max_lateness, .032)
        lead.before_render(2.2, 2.0, Mock())
        self.assertEqual(lead.lead, .050)

    def test_shrink_waits_for_a_seamless_skip(self):
        lead = OutputLead(.020, .050)
        lead.before_render(1.025, 1.0, Mock())
        self.assertEqual(lead.lead, .030)
        mixer = Mock()
        mixer.skip_slot.return_value = False
        lead.before_render(1.0 + LEAD_DECAY_SECONDS + .1, 1.0 + LEAD_DECAY_SECONDS + .1, mixer)
        self.assertEqual(lead.lead, .030)
        mixer.skip_slot.return_value = True
        lead.before_render(1.0 + LEAD_DECAY_SECONDS + .2, 1.0 + LEAD_DECAY_SECONDS + .2, mixer)
        self.assertEqual(lead.lead, .020)

    def test_any_single_wake_decays_back_to_base_whatever_its_length_or_phase(self):
        # The ticks that catch up after a late wake are late too; they once pinned the lead
        # above base for the rest of the session after a 34 ms or longer wake.
        for wake in [w / 1000 for w in range(16, 61, 3)]:
            for phase in (0.0, .003, .007):
                lead = OutputLead(.020, .050)
                state = dict(due=0.0)

                def skip():
                    state['due'] = round(state['due'] + PERIOD, 9)
                    return True

                mixer = Mock(skip_slot=Mock(side_effect=skip))
                now, woke = 0.0, False
                while now < 200:
                    if now + 1e-9 < state['due']:
                        now += math.ceil((state['due'] - now - 1e-9) / .002) * .002
                    if not woke and now >= 5 + phase:
                        now, woke = now + wake, True
                    lead.before_render(now, state['due'], mixer)
                    if now + 1e-9 >= state['due']:
                        lateness = now - state['due']
                        skipped = max(0, math.ceil((lateness - lead.max_lateness - 1e-9) / PERIOD))
                        state['due'] = round(state['due'] + (skipped + 1) * PERIOD, 9)
                    now += .002
                with self.subTest(wake=wake, phase=phase):
                    self.assertGreaterEqual(lead.grown, 1)
                    self.assertEqual(lead.lead, .020)

    def test_cap_beyond_render_lateness_limit_is_refused(self):
        with self.assertRaises(ValueError):
            OutputLead(.020, .070)


class SkipSlotTests(unittest.TestCase):
    def mixer(self):
        mixer = AudioMixer(decoder_factory=Constant)
        mixer.add_source('a', delay=.020)
        self.addCleanup(mixer.close)
        return mixer

    def test_skip_needs_the_next_two_frames_and_advances_one_slot_crossfaded(self):
        mixer = self.mixer()
        for seq in range(3):
            mixer.push('a', (seq, seq * SAMPLES, 0, b'x'), seq * PERIOD)
        self.assertFalse(mixer.skip_slot())  # nothing has played yet
        self.assertIsNotNone(mixer.render(.020))
        self.assertTrue(mixer.skip_slot())
        self.assertIsNone(mixer.render(.030))  # the skipped slot
        self.assertIsNotNone(mixer.render(.040))
        self.assertEqual(mixer.last_render[0].seq, 2)
        self.assertFalse(mixer.skip_slot())  # nothing left queued
        self.assertEqual(len(mixer.last_render[0].pcm), FRAME_BYTES)
        self.assertEqual(mixer.stats('a')['shed'], 1)

    def test_skip_moves_every_playing_source_together_or_none(self):
        mixer = self.mixer()
        mixer.add_source('b', delay=.020)
        for source, count in (('a', 4), ('b', 2)):
            for seq in range(count):
                mixer.push(source, (seq, seq * SAMPLES, 0, b'x'), seq * PERIOD)
        self.assertIsNotNone(mixer.render(.020))
        self.assertFalse(mixer.skip_slot())  # b has only one frame left queued
        mixer.push('b', (2, 2 * SAMPLES, 0, b'x'), .020)
        self.assertTrue(mixer.skip_slot())
        mixer.render(.040)
        self.assertEqual({frame.source_id: frame.seq for frame in mixer.last_render}, {'a': 2, 'b': 2})
        self.assertEqual((mixer.stats('a')['shed'], mixer.stats('b')['shed']), (1, 1))


class PlaybackSchedulingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('core.audio_runtime._request_mac_audio_realtime', return_value=(True, '')))
        self.enterContext(patch('core.audio_runtime._mac_audio_wait', side_effect=lambda stop: stop.wait))
        self.enterContext(patch('core.audio_runtime._mac_audio_activity', return_value=Mock()))

    def test_mac_playback_thread_requests_interactive_qos(self):
        hub = PlaybackHub(None, lambda peer: None, start=False)
        library = Mock()
        library.pthread_set_qos_class_self_np.return_value = 0
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_runtime.ctypes.CDLL', return_value=library), \
                patch('core.audio_runtime.WindowsAudioTask'), \
                patch.object(hub.stop, 'wait', return_value=True):
            hub._run()
        library.pthread_set_qos_class_self_np.assert_called_once_with(0x21, 0)
        self.assertEqual((hub.audio_scheduling, hub.audio_scheduling_error), (True, ''))

    def test_refused_mac_qos_is_reported_and_playback_carries_on(self):
        hub = PlaybackHub(None, lambda peer: None, start=False)
        library = Mock()
        library.pthread_set_qos_class_self_np.return_value = 1
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_runtime.ctypes.CDLL', return_value=library), \
                patch('core.audio_runtime.WindowsAudioTask'), \
                patch.object(hub.stop, 'wait', side_effect=[False, True]):
            hub._run()
        self.assertFalse(hub.audio_scheduling)
        self.assertIn('returned 1', hub.audio_scheduling_error)


if __name__ == '__main__':
    unittest.main()
