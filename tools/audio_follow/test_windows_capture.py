from array import array
import math
import unittest

import windows_capture as capture


class WindowsCaptureTests(unittest.TestCase):
    def test_resamples_44100_in_arbitrary_chunks_without_changing_pitch(self):
        source = array('h', [round(4000 * math.sin(2 * math.pi * 997 * n / 44100))
                             for n in range(44101) for _ in range(2)])
        resampler = capture.PCMResampler(44100)
        result = bytearray()
        for offset in range(0, len(source), 274):
            result.extend(resampler.feed(source[offset:offset + 274].tobytes()))
        self.assertEqual(len(result), 192000)
        self.assertGreater(capture.tone_amplitude(result, 997), 3900)
        self.assertLess(capture.tone_amplitude(result, 1499), 2)

    def test_48000_identity_and_stereo_channels(self):
        source = array('h', [n for i in range(1000) for n in (i, -i)])
        self.assertEqual(capture.PCMResampler(48000).feed(source.tobytes()), source[:-2].tobytes())

    def test_resampler_rejects_invalid_rates_and_partial_frames(self):
        for rate in (0, -1, True, 44100.5, 8001):
            with self.assertRaises(ValueError):
                capture.PCMResampler(rate)
        with self.assertRaises(ValueError):
            capture.PCMResampler(44100).feed(b'odd')

    def test_isolation_gate_requires_active_target_and_rejects_interferer(self):
        def tone(hz):
            return array('h', [round(4000 * math.sin(2 * math.pi * hz * n / 48000))
                               for n in range(48000) for _ in range(2)]).tobytes()
        self.assertGreater(capture.verify_isolation(tone(997))['target_amplitude'], 3900)
        with self.assertRaisesRegex(RuntimeError, 'target'):
            capture.verify_isolation(bytes(192000))
        mixed = array('h', [a + b for a, b in zip(array('h', tone(997)), array('h', tone(1499)))])
        with self.assertRaisesRegex(RuntimeError, 'interferer'):
            capture.verify_isolation(mixed.tobytes())

    def test_no_endpoint_loopback_api_remains(self):
        self.assertFalse(hasattr(capture, 'wasapi_loopback_frames'))

    def test_native_clock_rejects_discontinuity_and_sample_gaps(self):
        capture.validate_packet_time(1_010_000_000, 0, 1_010_000_000)
        with self.assertRaisesRegex(RuntimeError, 'discontinuity'):
            capture.validate_packet_time(1_010_000_000, 1, 1_010_000_000)
        with self.assertRaisesRegex(RuntimeError, 'gap'):
            capture.validate_packet_time(1_030_000_000, 0, 1_010_000_000)
        with self.assertRaisesRegex(RuntimeError, 'timestamp'):
            capture.validate_packet_time(1_010_000_000, 4, None)


if __name__ == '__main__':
    unittest.main()
