"""Incoming output controls, with synthetic stereo PCM and no native devices."""

import struct
import unittest
from unittest.mock import Mock, patch

from core.audio_codec import FRAME_BYTES, PERIOD, SAMPLES
from core.audio_engine import AudioMixer, pcm_level, smooth_level
from core.audio_runtime import PlaybackHub
from core.audio_wire import STREAM_KIND_MIC


def _pcm(left, right):
    return struct.pack('<hh', left, right) * SAMPLES


class _Decoder:
    def decode(self, payload):
        return payload or bytes(FRAME_BYTES)

    def close(self):
        pass


def _queue(mixer, peer, *frames):
    for seq, pcm in enumerate(frames):
        mixer.push(peer, (seq, seq * SAMPLES, seq * 10_000_000, pcm), seq * PERIOD)


class IncomingMasterTests(unittest.TestCase):
    def test_unity_keeps_the_original_pcm_and_single_source_meter(self):
        with AudioMixer(decoder_factory=_Decoder) as mixer:
            mixer.add_source('desk')
            pcm = _pcm(-32768, 32767)
            _queue(mixer, 'desk', pcm)
            self.assertEqual(mixer.master_gain, 1.0)
            self.assertIs(mixer.render(.020), pcm)
            source_level = smooth_level(0.0, pcm_level(pcm))
            self.assertEqual(mixer.master_level, smooth_level(0.0, source_level))

    def test_master_scales_the_clipped_sum_and_leaves_source_meters_alone(self):
        with AudioMixer(decoder_factory=_Decoder) as mixer:
            for peer in ('desk', 'laptop'):
                mixer.add_source(peer)
                _queue(mixer, peer, _pcm(24000, -22000))
            mixer.master_gain = .5
            output = mixer.render(.020)
            self.assertEqual(output, _pcm(16384, -16384))
            self.assertEqual(mixer.master_level, smooth_level(0.0, pcm_level(output)))
            level = round(smooth_level(0.0, pcm_level(_pcm(24000, -22000))), 3)
            self.assertEqual(mixer.source_levels(), {'desk': level, 'laptop': level})

    def test_source_boost_cannot_bypass_the_master_limit(self):
        with AudioMixer(decoder_factory=_Decoder) as mixer:
            mixer.add_source('desk', gain=2.0)
            _queue(mixer, 'desk', _pcm(-26000, 6000))
            mixer.master_gain = .25
            self.assertEqual(mixer.render(.020), _pcm(-8192, 3000))

    def test_zero_and_mute_consume_audio_and_release_the_output_meter(self):
        with AudioMixer(decoder_factory=_Decoder) as mixer:
            mixer.add_source('desk')
            _queue(mixer, 'desk', *(_pcm(n, -n) for n in (6000, 8000, 10000, 12000)))
            mixer.finish('desk', 4)
            mixer.master_gain = .5
            self.assertIsNone(mixer.render(.010))
            self.assertEqual(mixer.render(.020), _pcm(3000, -3000))
            level = mixer.master_level
            self.assertGreater(level, 0)
            mixer.master_muted = True
            self.assertEqual(mixer.render(.030), bytes(FRAME_BYTES))
            self.assertEqual(mixer.master_level, smooth_level(level, 0.0))
            mixer.master_gain = 0
            mixer.master_muted = False
            self.assertEqual(mixer.render(.040), bytes(FRAME_BYTES))
            self.assertGreater(mixer.source_levels()['desk'], 0)
            mixer.master_gain = .5
            self.assertEqual(mixer.render(.050), _pcm(6000, -6000))
            self.assertEqual(mixer.stats('desk')['played'], 4)
            self.assertIsNone(mixer.render(.060))


class PlaybackMixTests(unittest.TestCase):
    def hub(self, **kwargs):
        with patch('core.audio_runtime.AudioMixer', return_value=AudioMixer(decoder_factory=_Decoder)):
            hub = PlaybackHub(Mock(), self.fail, start=False, **kwargs)
        self.addCleanup(hub.close)
        return hub

    def test_saved_master_applies_to_first_native_submission(self):
        hub = self.hub()
        hub.set_master(gain=.25, muted=False)
        channel = Mock()
        channel.receive.side_effect = BlockingIOError
        hub.add('desk', channel, Mock())
        _queue(hub.mixer, 'desk', _pcm(8000, -4000))
        with patch('core.audio_runtime.sys.platform', 'linux'), \
                patch('core.audio_runtime.WindowsAudioTask'), \
                patch('core.audio_runtime.time.monotonic', return_value=.040), \
                patch.object(hub.stop, 'wait', side_effect=(False, True)):
            hub._run()
        hub.player.write_frame.assert_called_once()
        self.assertEqual(hub.player.write_frame.call_args.args[0], _pcm(2000, -1000))
        self.assertEqual(hub.master_level(), round(hub.mixer.master_level, 3))

    def test_separate_outputs_keep_their_masters_and_ignore_inactive_peer_updates(self):
        speakers, headphones = self.hub(), self.hub()
        speakers.set_mix(gain=.25, muted=False, sources={'desk': (0, True)})
        headphones.set_master(gain=.75, muted=False)
        for hub in (speakers, headphones):
            hub.add('desk', Mock(), Mock())
            _queue(hub.mixer, 'desk', _pcm(4000, -8000))
        self.assertEqual(speakers.mixer.render(.040), _pcm(1000, -2000))
        self.assertEqual(headphones.mixer.render(.040), _pcm(3000, -6000))

    def test_solo_switches_queued_sources_and_keeps_their_individual_faders(self):
        hub = self.hub()
        for peer in ('desk', 'laptop'):
            hub.add(peer, Mock(), Mock())
        _queue(hub.mixer, 'desk', _pcm(8000, 0), _pcm(12000, 0), _pcm(4000, 0))
        _queue(hub.mixer, 'laptop', _pcm(0, 1000), _pcm(0, 6000), _pcm(0, 8000))
        hub.set_mix(gain=.5, muted=False, sources={'desk': (.25, False), 'laptop': (.5, True)})
        self.assertEqual(hub.mixer.render(.040), _pcm(1000, 0))
        hub.set_mix(gain=.25, muted=False, sources={'desk': (.25, True), 'laptop': (.5, False)})
        self.assertEqual(hub.mixer.render(.050), _pcm(0, 750))
        self.assertTrue(hub.set_muted('desk', False))
        self.assertTrue(hub.set_gain('laptop', .75))
        self.assertEqual(hub.mixer.render(.060), _pcm(250, 1500))
        for peer in ('desk', 'laptop'):
            self.assertEqual(hub.mixer.stats(peer)['played'], 3)

    def test_bad_update_leaves_the_previous_mix_intact(self):
        hub = self.hub()
        hub.add('desk', Mock(), Mock(), gain=.75)
        hub.add('laptop', Mock(), Mock(), gain=.25)
        hub.set_master(gain=.5, muted=False)
        for invalid in (-.1, 1.01, float('inf'), float('nan'), True, '1'):
            with self.subTest(gain=invalid), self.assertRaises(ValueError):
                hub.set_mix(gain=invalid, muted=True, sources={'desk': (1.0, True)})
        with self.assertRaises(ValueError):
            hub.set_mix(gain=.1, muted=True, sources={'desk': (0, True), 'laptop': (3, False)})
        self.assertEqual(hub.mixer.master_gain, .5)
        self.assertFalse(hub.mixer.master_muted)
        self.assertEqual(hub.mixer.sources['desk'].gain, .75)
        self.assertEqual(hub.mixer.sources['laptop'].gain, .25)

    def test_output_mix_does_not_change_microphone_audio(self):
        hub = self.hub(kind=STREAM_KIND_MIC)
        hub.add('mic', Mock(), Mock())
        hub.set_master(gain=0, muted=True)
        hub.set_mix(gain=.25, muted=True, sources={'mic': (0, True)})
        _queue(hub.mixer, 'mic', _pcm(3000, -4000))
        self.assertEqual(hub.mixer.render(.040), _pcm(3000, -4000))
