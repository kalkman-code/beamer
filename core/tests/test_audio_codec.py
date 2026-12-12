"""Exercise the real low-delay codec without a capture/output device."""

import os
import random
import struct
import unittest

from core.audio_codec import Opus
from core.audio_engine import AudioMixer


@unittest.skipUnless(os.environ.get('AUD1_OPUS_LIBRARY'), 'explicit test codec library required')
class CodecTests(unittest.TestCase):
    def test_late_playback_skip_preserves_the_real_opus_decoder_history(self):
        rng = random.Random(35)
        with Opus() as encoder, Opus() as decoder:
            packets = [encoder.encode(struct.pack('<960h', *(rng.randint(-4000, 4000)
                        for _ in range(960)))) for _ in range(10)]
            reference = [decoder.decode(packet) for packet in packets]
        mixer = AudioMixer()
        self.addCleanup(mixer.close)
        mixer.add_source('a', delay=.040)
        for seq, payload in enumerate(packets):
            mixer.push('a', (seq, seq * 480, seq * 10_000_000, payload), seq * .01)
        self.assertTrue(mixer.render(.04) == reference[0])
        splice = mixer.render(.09)
        self.assertTrue(splice[:4] == reference[1][:4], 'splice must start at the first skipped audio')
        self.assertTrue(splice[-4:] == reference[5][-4:])
        self.assertTrue(mixer.render(.10) == reference[6],
                        'the next retained Opus frame must match continuous decoding byte for byte')

    def test_stream_settings_are_measured_once_and_changes_are_logged(self):
        rng = random.Random(12)
        pcm = struct.pack('<960h', *(rng.randint(-4000, 4000) for _ in range(960)))
        with Opus() as codec:
            with self.assertLogs('core.audio_codec', 'INFO') as logs:
                for _ in range(4):
                    payload = codec.encode(pcm)
                    codec.decode(payload)
            self.assertEqual(len(logs.output), 2, logs.output)
            for direction, text in zip(('send', 'receive'), logs.output):
                for field in (f'direction={direction}', 'sample_rate=48000', 'channels=2',
                              'bitrate=96000', 'bandwidth=fullband', 'frame_samples=480'):
                    self.assertIn(field, text)
            with self.assertLogs('core.audio_codec', 'INFO') as changed:
                codec.set_bitrate(64000)
                codec.decode(codec.encode(pcm))
            self.assertEqual(len(changed.output), 2, changed.output)
            self.assertTrue(all('changed' in text and 'bitrate=64000' in text for text in changed.output))

    def test_ten_millisecond_pcm_stays_within_secure_media_payload(self):
        with Opus() as codec:
            pcm = struct.pack('<960h', *([1000] * 960))
            payload = codec.encode(pcm)
            self.assertGreater(len(payload), 0)
            self.assertLessEqual(len(payload), 1108)
            self.assertEqual(len(codec.decode(payload)), 1920)

    def test_partial_pcm_and_oversized_payload_are_refused(self):
        with Opus() as codec:
            with self.assertRaises(ValueError):
                codec.encode(bytes(1919))
            with self.assertRaises(ValueError):
                codec.decode(bytes(1109))
