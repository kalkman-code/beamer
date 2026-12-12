"""Whole-run acceptance accounting, without native devices or capture."""

import io
import json
import threading
from contextlib import redirect_stdout
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import service_probe
from service_probe import Measurements, continuous, report
from runtime_trace import RuntimeTrace


class ServiceProbeTests(unittest.TestCase):
    def test_trace_mode_selects_windows_capture_clock_only_for_windows_sender(self):
        original_report = RuntimeTrace.report
        for mode, captured in (('send-windows', 9_000_000_000), ('send-linux', 1_000_000_000)):
            def report_send(trace):
                trace.track_send(lambda *args: None)('socket', 0, 0, captured, b'opus')
                return original_report(trace)

            output = io.StringIO()
            with self.subTest(mode=mode), \
                    patch('sys.argv', ['service_probe', mode, '--trace']), \
                    patch('runtime_trace.time.monotonic_ns', return_value=1_030_000_000), \
                    patch('runtime_trace.time.perf_counter_ns', return_value=9_030_000_000), \
                    patch.object(RuntimeTrace, 'install'), \
                    patch.object(RuntimeTrace, 'report', report_send), \
                    patch.object(service_probe, 'network', return_value={'status': 'ok'}), \
                    redirect_stdout(output):
                service_probe.main()
            result = json.loads(output.getvalue())
            self.assertEqual(result['stage_summary']['maxima']['source_timing']['max_capture_to_send_ms'], 30.)

    def hub(self):
        stats = dict(resets=0, received=60_000, late=0, shed=0, missing=0, lost=0, buffer_holds=0)
        hub = SimpleNamespace(lock=threading.RLock(), latencies=[20.] * 6000,
            latency_count=6000, submissions=[], submission_count=0,
            mixer=SimpleNamespace(source_stats={'source': stats}), rendered=60_000,
            submitted=60_000, dropped=0, render_late_ms=[], max_iteration_ms=1.,
            stop=threading.Event())
        def observation(**kwargs):
            return dict(sources=hub.mixer.source_stats,
                        **{name: getattr(hub, name) for name in ('latencies', 'submissions',
                            'latency_count', 'submission_count', 'rendered', 'submitted',
                            'dropped', 'render_late_ms', 'max_iteration_ms')})
        hub.observation = observation
        return hub

    def test_measurement_and_report_do_not_take_playback_lock(self):
        hub = self.hub()
        class ForbiddenLock:
            def __enter__(self):
                raise AssertionError('observer acquired playback lock')
        hub.lock = ForbiddenLock()
        measurements = Measurements()
        measurements.sample(hub)
        self.assertEqual(report(hub, 600, measurements=measurements)['latency_samples'], 6000)

    def test_whole_run_gate_cannot_hide_bad_latency_in_earlier_minutes(self):
        hub = self.hub()
        measurements = Measurements()
        measurements.latencies = [250.] * 54_000 + [20.] * 6000
        result = report(hub, 600, measurements=measurements)
        self.assertEqual(result['latency_samples'], 60_000)
        self.assertEqual(result['tail_latency_ms']['p95'], 20.)
        self.assertEqual(result['receiver_udp_to_native_submit_ms']['p95'], 250.)
        self.assertEqual(result['status'], 'degraded')

    def test_collector_copies_only_new_values_and_refuses_lost_coverage(self):
        hub = self.hub()
        measurements = Measurements()
        measurements.sample(hub)
        measurements.sample(hub)
        self.assertEqual(len(measurements.latencies), 6000)
        hub.latencies[-1] = 30.
        hub.latency_count += 1
        measurements.sample(hub)
        self.assertEqual(measurements.latencies[-1], 30.)
        self.assertEqual(len(measurements.latencies), 6001)
        hub.latency_count += 6001
        with self.assertRaisesRegex(RuntimeError, 'coverage'):
            measurements.sample(hub)

    def test_ten_minute_collection_is_repeatable_and_rejects_counter_restart(self):
        results = []
        for _ in range(2):
            hub = self.hub()
            measurements = Measurements()
            for count in range(6000, 60_001, 6000):
                hub.latency_count = count
                measurements.sample(hub)
            measurements.elapsed = 600.
            result = report(hub, 600, measurements=measurements)
            self.assertEqual(result['latency_samples'], 60_000)
            self.assertEqual(result['measurement_scope'], 'whole run')
            self.assertEqual(result['status'], 'ok')
            results.append(result)
            hub.latency_count = 0
            with self.assertRaisesRegex(RuntimeError, 'coverage'):
                measurements.sample(hub)
        self.assertEqual(results[0], results[1])

    def test_dead_output_or_control_link_fails_before_reporting(self):
        hub = self.hub()
        service = SimpleNamespace(lock=threading.RLock(), product=SimpleNamespace(streams={'source': object()}),
                                  links={'link': SimpleNamespace(handles={})})
        hub.stop.set()
        result = continuous(service, hub, 600)
        self.assertIn('stopped', result.failure)
        self.assertEqual(report(hub, 600, measurements=result)['status'], 'degraded')
        hub.stop.clear()
        stopped = threading.Event()
        stopped.set()
        self.assertIn('stopped', continuous(service, hub, 600, stopped).failure)


if __name__ == '__main__':
    unittest.main()
