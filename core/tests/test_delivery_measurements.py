"""Catch empty/invalid samples, missed frames and incorrectly paired crossing events."""
import unittest

from tools import measure_delivery as probe


class DeliveryMeasurementsTests(unittest.TestCase):
    def test_completed_frames_determine_fps_and_budget(self):
        row = probe.frame_result([n / 30 for n in range(361)], [2.0] * 361)
        self.assertAlmostEqual(row['completed_fps'], 30)
        self.assertEqual(probe.frame_failures(row), [])
        row = probe.frame_result([n / 10 for n in range(61)], [2.0] * 61)
        self.assertTrue(any('fps' in item for item in probe.frame_failures(row)))

    def test_frame_gate_spans_both_adaptive_pacing_windows(self):
        row = probe.frame_result([n / 30 for n in range(211)], [2.0] * 211)
        self.assertTrue(any('duration' in item for item in probe.frame_failures(row)))

    def test_frame_gate_rejects_empty_short_or_nonfinite_measurements(self):
        for times in ([], [0], [0, float('nan')], [1, 0]):
            with self.subTest(times=times), self.assertRaises(ValueError):
                probe.frame_result(times, [1] * len(times))
        row = probe.frame_result([n / 30 for n in range(31)], [2] * 31)
        self.assertTrue(probe.frame_failures(row))

    def test_frame_gate_catches_slow_paints_and_stalls(self):
        row = probe.frame_result([n / 30 for n in range(151)], [20] * 151)
        self.assertTrue(any('paint' in item for item in probe.frame_failures(row)))
        row = probe.frame_result([n / 15 for n in range(91)], [2] * 91)
        self.assertTrue(any('gap' in item for item in probe.frame_failures(row)))

    def test_frame_gate_includes_boundary_stalls(self):
        row = probe.frame_result([n / 30 for n in range(151)], [2] * 151,
                                 started=0, ended=7)
        self.assertTrue(any('fps' in item for item in probe.frame_failures(row)))
        self.assertTrue(any('stall' in item for item in probe.frame_failures(row)))

    def test_latency_gate_rejects_timeouts_and_slow_acknowledgements(self):
        self.assertEqual(probe.latency_failures([1] * 100, attempted=100), [])
        for samples, attempted in (([], 100), ([1] * 99, 100), ([60] * 100, 100),
                                   ([float('nan')] * 100, 100)):
            self.assertTrue(probe.latency_failures(samples, attempted=attempted))

    def test_log_measurement_does_not_pair_overlapping_or_mismatched_events(self):
        def line(ms, result, edge='left', reason='acknowledged'):
            return f'2026-11-02 12:00:00,{ms:03} INFO thread crossing result={result} reason={reason} edge={edge}'
        result = probe.logged_crossings([
            line(0, 'pending', reason='take_sent'), line(7, 'accepted'),
            line(10, 'pending', reason='take_sent'), line(12, 'pending', reason='take_sent'),
            line(15, 'accepted'), line(20, 'pending', reason='take_sent'),
            line(22, 'accepted', edge='right'), line(30, 'accepted'),
            line(40, 'pending', reason='take_sent'), line(45, 'refused'), line(50, 'accepted')])
        self.assertEqual(result['acknowledgement_ms'], [7])
        self.assertEqual(result['ambiguous'], 3)
        self.assertEqual(result['refused'], 1)
        result = probe.logged_crossings([
            line(0, 'pending', reason='take_sent'), line(1, 'pending', reason='take_sent'),
            line(2, 'accepted'), line(3, 'pending', reason='take_sent'), line(4, 'accepted')])
        self.assertEqual(result['acknowledgement_ms'], [])

    def test_real_refusal_and_return_lines_end_the_pending_attempt(self):
        pending = '2026-11-02 12:00:00,000 INFO tap crossing result=pending reason=take_sent edge=left'
        accepted = '2026-11-02 12:00:00,010 INFO link crossing result=accepted reason=acknowledged edge=left'
        for terminal in ('crossing result=refused reason=busy',
                         'crossing return result=returned reason=switch edge=right'):
            lines = [pending, '2026-11-02 12:00:00,005 INFO link ' + terminal, pending, accepted]
            result = probe.logged_crossings(lines)
            self.assertEqual(result['acknowledgement_ms'], [10])
            self.assertEqual(result['incomplete'], 0)


if __name__ == '__main__':
    unittest.main()
