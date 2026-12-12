import unittest
import threading
from types import SimpleNamespace
from unittest.mock import patch

from runtime_trace import RuntimeTrace


class RuntimeTraceTests(unittest.TestCase):
    def test_native_sender_maxima_replace_the_absent_python_stage_timings(self):
        trace = RuntimeTrace()
        self.addCleanup(trace.report)
        trace.native_senders.append(SimpleNamespace(native_metrics=dict(sent=123,
            max_capture_to_send_ns=9_000_000, max_inter_send_ns=11_000_000)))
        result = trace.report()['maxima']['source_timing']
        self.assertEqual(result, dict(packets=123, max_capture_to_send_ms=9.,
            max_send_gap_ms=11., timing_mode='native_aggregate'))

    def test_capture_to_send_uses_qpc_only_for_windows_capture(self):
        for windows_capture, captured in ((True, 9_000_000_000), (False, 1_000_000_000)):
            with self.subTest(windows_capture=windows_capture), \
                    patch('runtime_trace.time.monotonic_ns', return_value=1_030_000_000), \
                    patch('runtime_trace.time.perf_counter_ns', return_value=9_030_000_000):
                trace = RuntimeTrace(windows_capture=windows_capture)
                self.addCleanup(trace.report)
                sent = []
                send = trace.track_send(lambda *args: sent.append(args))
                send('socket', 0, 0, captured, b'opus')
                send('socket', 1, 480, captured, b'opus')
                result = trace.report()
                self.assertEqual(result['maxima']['source_timing']['max_capture_to_send_ms'], 30.)
                self.assertEqual(result['maxima']['source_timing']['max_send_gap_ms'], 0.)
                self.assertEqual(sent[0], ('socket', 0, 0, captured, b'opus'))

    def test_rejection_reason_separates_expiry_from_pipe_pressure(self):
        self.assertEqual(RuntimeTrace.rejection_reason(10, 10), 'expired_deadline')
        self.assertEqual(RuntimeTrace.rejection_reason(11, 10), 'pipe_pressure')
        self.assertEqual(RuntimeTrace.rejection_reason(11, 10, pipe_blocked=True), 'pipe_pressure')

    def test_raw_socket_observation_precedes_authentication(self):
        from core.audio_wire import HEADER
        packet = HEADER.pack(b'AUD2', bytes(16), bytes(16), bytes(16), 42, 42 * 480, 9000) + b'unverified'
        trace = RuntimeTrace()
        self.addCleanup(trace.report)
        sock = SimpleNamespace(recvfrom=lambda size: (packet, ('127.0.0.1', 12345)))
        self.assertEqual(trace.trace_socket(sock).recvfrom(1201), (packet, ('127.0.0.1', 12345)))
        self.assertEqual(trace.raw_arrivals[-1]['sequence'], 42)
        self.assertEqual(trace.raw_arrivals[-1]['captured_ns'], 9000)
        self.assertFalse(trace.arrivals)

    def test_error_before_socket_receipt_does_not_reuse_a_previous_packet(self):
        trace = RuntimeTrace()
        self.addCleanup(trace.report)
        trace.last_raw[threading.get_ident()] = dict(sequence=41)
        def rejected():
            raise ValueError('oversized audio datagram')
        channel = SimpleNamespace(receive=rejected)
        trace.wrap(channel, 'receive', 'receive.authenticate')
        with self.assertRaises(ValueError):
            channel.receive()
        self.assertIsNone(trace.rejections[-1]['details']['raw'])

    def test_rejection_retains_recent_trace_events(self):
        trace = RuntimeTrace()
        trace.stop.set()
        trace.watcher.join(1)
        trace.events.extend({'stage': str(index)} for index in range(10))
        trace.reject('expired_deadline')
        self.assertEqual([event['stage'] for event in trace.rejections[-1]['preceding']],
                         [str(index) for index in range(2, 10)])

    def test_rejection_totals_survive_bounded_event_history(self):
        trace = RuntimeTrace()
        trace.stop.set()
        trace.watcher.join(1)
        for _ in range(200):
            trace.reject('pipe_pressure')
        result = trace.report()
        self.assertEqual(result['rejection_counts'], {'pipe_pressure': 200})
        self.assertEqual(len(result['rejections']), 128)

    def test_failure_totals_survive_bounded_windows(self):
        trace = RuntimeTrace()
        trace.stop.set()
        trace.watcher.join(1)
        for index in range(100):
            trace.mark(dict(stage='receive', sequence=index))
            trace.trigger('arrival_gap', sequence=index)
        result = trace.report()
        self.assertEqual(result['failure_counts'], {'arrival_gap': 100})
        self.assertEqual(len(result['failure_windows']), 96)
        self.assertEqual(result['failure_windows'][-1]['preceding'][-1]['sequence'], 99)
        self.assertEqual(result['failure_anchors']['arrival_gap']['first']['details']['sequence'], 0)

    def test_rare_deadline_failure_survives_frequent_arrival_windows(self):
        trace = RuntimeTrace()
        trace.stop.set()
        trace.watcher.join(1)
        trace.trigger('render_late', late_ms=120)
        trace.trigger('render_late', late_ms=30)
        for _ in range(200):
            trace.trigger('arrival_gap', gap_ms=40)
        result = trace.report()
        self.assertFalse(any(row['reason'] == 'render_late' for row in result['failure_windows']))
        self.assertEqual(result['failure_anchors']['render_late']['worst']['details']['late_ms'], 120)

    def test_write_descriptor_cleanup_survives_concurrent_pipe_close(self):
        trace = RuntimeTrace()
        trace.stop.set()
        trace.watcher.join(1)
        pipe = SimpleNamespace(fileno=lambda: 41)
        worker = SimpleNamespace(process=SimpleNamespace(stdin=pipe))
        fd = trace.track_native_write(worker, 100)
        worker.process.stdin = None
        trace.untrack_native_write(fd)
        self.assertEqual(trace.write_fd_deadlines, {})


if __name__ == '__main__':
    unittest.main()
