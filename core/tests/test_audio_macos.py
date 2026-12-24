"""Mac adapter policy tests; no Apple framework or native helper is loaded."""

import os
import json
import struct
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch

from core.audio_macos import (
    MacAudioAdapter,
    NativeAudioWorker,
    UnsupportedTapFormatError,
    is_unsupported_tap_format_error,
)


class MacAudioAdapterTests(unittest.TestCase):
    def test_output_admits_the_bounded_native_reserve_and_rejects_more_than_120_ms(self):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker.closed = False
        worker.process = Mock()
        worker.process.poll.return_value = None
        pcm = bytes(1920)
        with patch('core.audio_macos.time.monotonic_ns', return_value=1_000_000_000), \
                patch('core.audio_macos.os.write', return_value=1928) as write:
            self.assertTrue(worker._write_frame(pcm, 1_120_000_000))
            self.assertEqual(write.call_count, 1)
            with self.assertRaisesRegex(ValueError, 'queue limit'):
                worker._write_frame(pcm, 1_120_000_001)
            self.assertEqual(write.call_count, 1)

    def adapter(self):
        return MacAudioAdapter(helper='/synthetic/beamer-audio', supported=True)

    @unittest.skipIf(os.name == 'nt', 'select on POSIX pipes')
    def test_mixer_and_settings_request_fresh_lists_on_one_worker_until_close(self):
        def pipe():
            r, w = os.pipe()
            return (self.enterContext(os.fdopen(r, 'rb', buffering=0)),
                    self.enterContext(os.fdopen(w, 'wb', buffering=0)))

        requests, stdin = pipe()
        os.set_blocking(requests.fileno(), False)
        stdout, replies = pipe()
        stderr, _ = pipe()
        process = Mock(stdin=stdin, stdout=stdout, stderr=stderr)
        process.poll.return_value = 0
        replies.write(b'ready\n')
        adapter = self.adapter()
        self.addCleanup(adapter.close)
        with patch('core.audio_macos.subprocess.Popen', return_value=process) as start:
            for n in range(240):
                row = dict(id=str(2000000 + n), name='Changing', available=True,
                           app_id='macos:example', audio=bool(n % 2), window=True)
                replies.write(json.dumps([row, dict(row, id=str(os.getpid()))]).encode() + b'\n')
                read = adapter.poll_sources if n % 2 else adapter.mixer_sources
                self.assertEqual(read(), [row])
            self.assertEqual(requests.read(240), b'S' * 240)
            adapter.close()
            adapter.close()
            self.assertEqual(adapter.mixer_sources(), [])
            self.assertTrue(stdin.closed and stdout.closed and stderr.closed)
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0], [adapter.helper, 'sources-watch'])

    def test_failed_source_poll_does_not_relaunch_per_retry_or_clear_the_mix(self):
        adapter = self.adapter()
        self.addCleanup(adapter.close)
        worker, replacement = Mock(), Mock()
        worker.source_list.return_value = b'not json\n'
        replacement.source_list.return_value = b'[]\n'
        with patch.object(adapter, '_worker', side_effect=[worker, replacement]) as start, \
                patch('core.audio_macos.time.monotonic', return_value=100) as now:
            with self.assertRaises(ValueError):
                adapter.mixer_sources()
            worker.close.assert_called_once()
            for _ in range(50):
                with self.assertRaises(OSError):
                    adapter.mixer_sources()
            start.assert_called_once()
            now.return_value += 31
            self.assertEqual(adapter.poll_sources(), [])
            self.assertEqual(start.call_count, 2)
        adapter.close()
        replacement.close.assert_called_once()

    def test_failed_source_watch_start_never_falls_back_to_a_launch_per_poll(self):
        adapter = self.adapter()
        self.addCleanup(adapter.close)
        with patch.object(adapter, '_worker', side_effect=OSError('Unavailable')) as launch, \
                patch('core.audio_macos.subprocess.run') as once:
            for read in (adapter.poll_sources, adapter.mixer_sources, adapter.mixer_sources):
                with self.assertRaises(OSError):
                    read()
            launch.assert_called_once()
            once.assert_not_called()
            adapter.close()
            self.assertEqual(adapter.poll_sources(), [])
            self.assertEqual(MacAudioAdapter(supported=False).poll_sources(), [])
            launch.assert_called_once()

    def test_source_watch_bounds_output_and_does_not_accept_partial_records(self):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker.process = Mock()
        worker._process_lock = threading.RLock()
        worker.closed = False
        worker._drain_stderr = Mock()
        for chunks, error in (([b'[', b''], OSError), ([b' ' * 65536, b'\n'], ValueError),
                              ([b'[]\n[]\n'], ValueError), ([b'[]', b'\n'], None)):
            with self.subTest(error=error), patch('core.audio_macos.os.write', return_value=1), \
                    patch('core.audio_macos.select.select', return_value=([1], [], [])), \
                    patch('core.audio_macos.os.read', side_effect=chunks):
                if error:
                    with self.assertRaises(error):
                        worker.source_list()
                else:
                    self.assertEqual(worker.source_list(), b'[]\n')
        with patch('core.audio_macos.os.write', return_value=1), \
                patch('core.audio_macos.select.select', return_value=([], [], [])):
            with self.assertRaises(TimeoutError):
                worker.source_list()

    def test_snapshot_never_starts_capture_or_claims_native_permission(self):
        adapter = self.adapter()
        with patch.object(adapter, 'enumerate_outputs', return_value=[]), patch.object(adapter, '_worker') as worker:
            self.assertEqual(adapter.snapshot()['permission'], 'not_determined')
            worker.assert_not_called()

    def test_active_and_dormant_reads_use_the_same_notification_cache(self):
        adapter = self.adapter()
        self.addCleanup(adapter.close)
        with patch('core.audio_macos.OutputMonitor') as start:
            monitor = start.return_value
            monitor.snapshot.return_value = [dict(id='phones', name='Headphones', available=True)]
            monitor.device_snapshot.return_value = (monitor.snapshot.return_value, [
                dict(id='mic', name='USB mic', available=True)])
            for active in (False, True, False):
                state = adapter.snapshot(active=active)
                self.assertEqual(state['outputs'][0]['id'], 'phones')
                self.assertEqual(state['mic_inputs'][0]['id'], 'mic')
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0], ['/synthetic/beamer-audio', 'outputs-watch'])
            self.assertFalse(start.call_args.kwargs['close_fds'])

    def test_audio_helper_runs_and_worker_request_posix_spawn(self):
        adapter = self.adapter()
        with patch('core.audio_macos.subprocess.run', return_value=Mock(stdout=b'ready\n')) as run:
            adapter.system_audio_permission()
        self.assertEqual([call.kwargs['close_fds'] for call in run.call_args_list], [False])
        with patch('core.audio_macos.subprocess.Popen') as popen:
            with patch('core.audio_macos.os.set_blocking'):
                process = popen.return_value
                process.stdout = Mock(fileno=Mock(return_value=3))
                process.stdin = Mock(fileno=Mock(return_value=4))
                process.stderr = Mock(fileno=Mock(return_value=5))
                with patch('core.audio_macos.select.select', return_value=([process.stdout], [], [])), \
                        patch('core.audio_macos.os.read', side_effect=[b'r', b'e', b'a', b'd', b'y', b'\n']):
                    NativeAudioWorker(['/synthetic/beamer-audio'])
        self.assertFalse(popen.call_args.kwargs['close_fds'])

    def test_selected_pid_set_is_required_and_bounded(self):
        adapter = self.adapter()
        for values in ((), (0,), (-1,), (True,), tuple(range(1, 34))):
            with self.assertRaises(ValueError):
                adapter.set_sources(values)
        adapter.set_sources((42, 42, 43))
        self.assertEqual(adapter.sources, (42, 43))
        with self.assertRaises(PermissionError):
            adapter.capture((42, 43))

    def test_permission_is_proven_by_selected_native_tap_then_closed(self):
        adapter = self.adapter()
        adapter.set_sources((42, 43))
        worker = Mock()
        with patch.object(adapter, '_worker', return_value=worker) as start:
            self.assertEqual(adapter.request_permission(), 'ready')
            start.assert_called_once_with(['tap-permission', '42,43'])
            worker.close.assert_called_once()
        with patch.object(adapter, '_worker', return_value=worker):
            self.assertIs(adapter.capture((42, 43)), worker)
            with self.assertRaises(PermissionError):
                adapter.capture((44,))

    def test_failed_tap_never_authorises_capture(self):
        adapter = self.adapter()
        adapter.set_sources((42,))
        with patch.object(adapter, '_worker', side_effect=OSError('Selected source has no Core Audio process object')):
            self.assertEqual(adapter.request_permission(), 'denied')
        self.assertIn('no Core Audio process object', adapter.last_error)
        with self.assertRaises(PermissionError):
            adapter.capture((42,))

    def test_source_enumeration_preserves_capture_capability_for_window_only_apps(self):
        adapter = self.adapter()
        values = [dict(id='42', app_id='macos:com.example.App', name='App',
                       audio=False, window=True, capture=False, available=True)]
        worker = Mock()
        worker.source_list.return_value = json.dumps(values).encode() + b'\n'
        with patch.object(adapter, '_worker', return_value=worker):
            self.assertEqual(adapter.enumerate_sources(), [dict(
                id='42', app_id='macos:com.example.App', name='App',
                audio=False, window=True, capture=False, available=True)])

    def test_output_uid_must_be_present_and_never_falls_back(self):
        adapter = self.adapter()
        with patch.object(adapter, 'enumerate_outputs', return_value=[dict(id='headphones', available=True)]), patch.object(adapter, '_worker') as worker:
            for uid in ('', 'speakers', 'headphones\n'):
                with self.assertRaises(ValueError):
                    adapter.playback(uid)
            adapter.playback('headphones')
            worker.assert_called_once_with(['playback-device', 'headphones'])

    def test_source_enumeration_is_bounded_and_excludes_beamer(self):
        adapter = self.adapter()
        values = [dict(id='42', name='Synthetic source', available=True),
                  dict(id=str(os.getpid()), name='Beamer', available=True),
                  dict(id='-1', name='Invalid', available=True),
                  dict(id='43', name='Not producing audio', available=False)]
        worker = Mock()
        worker.source_list.return_value = json.dumps(values).encode()
        with patch.object(adapter, '_worker', return_value=worker) as start, \
                patch('core.audio_macos.subprocess.run') as run:
            self.assertEqual(adapter.enumerate_sources(), [dict(id='42', name='Synthetic source', available=True)])
            start.assert_called_once_with(['sources-watch'], startup_timeout=2)
            worker.source_list.return_value = json.dumps(values * 100).encode()
            with self.assertRaises(ValueError):
                adapter.enumerate_sources()
            run.assert_not_called()

    def test_output_enumeration_reports_physical_input_streams_without_capture(self):
        from core.audio_devices import output_list
        outputs = output_list([dict(id='speakers', name='Built-in speakers', available=True,
                                    input_streams=0, default=True)])
        self.assertEqual(outputs[0]['input_streams'], 0)
        self.assertTrue(outputs[0]['default'])

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_capture_reads_exact_timestamped_records_and_end_marker(self):
        read_fd, write_fd = os.pipe()
        process = Mock()
        process.stdout = os.fdopen(read_fd, 'rb', buffering=0)
        process.stdin = None
        process.stderr = None
        process.poll.return_value = None
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.process = process
        worker.closed = False
        worker._pending = bytearray()
        worker._last_stderr_error = None
        os.set_blocking(read_fd, False)
        try:
            os.write(write_fd, struct.pack('<Q', 123) + bytes(1920))
            self.assertEqual(worker.read_frame(.1), (123, bytes(1920)))
            os.write(write_fd, bytes(1928))
            with self.assertRaises(EOFError):
                worker.read_frame(.1)
        finally:
            os.close(write_fd)
            process.stdout.close()

    def test_close_kills_a_stalled_helper_with_bounded_waits(self):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.closed = False
        worker._pending = bytearray(b'queued sound')
        worker.process = Mock()
        worker.process_identity = ('42', '7', 'birth')
        worker.process.poll.return_value = None
        worker.process.wait.side_effect = [subprocess.TimeoutExpired('helper', .5), subprocess.TimeoutExpired('helper', .5), 0]
        with patch('core.audio_macos.child_identity', return_value=worker.process_identity):
            worker.close()
        worker.close()
        worker.process.terminate.assert_called_once()
        worker.process.kill.assert_called_once()
        self.assertEqual(worker.process.wait.call_count, 3)
        self.assertEqual(worker._pending, b'')

    def test_close_requests_eof_and_waits_for_clean_native_cleanup_before_signals(self):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.closed = False
        worker._pending = bytearray(b'queued sound')
        worker.process = Mock()
        worker.process.poll.return_value = None
        def clean_exit(*, timeout):
            worker.process.stdin.close.assert_called_once()
            return 0
        worker.process.wait.side_effect = clean_exit
        worker.close()
        worker.process.terminate.assert_not_called()
        worker.process.kill.assert_not_called()

    def test_failed_ownership_check_closes_pipes_and_allows_cleanup_retry(self):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.closed = False
        worker._pending = bytearray()
        worker.process = Mock()
        worker.process.poll.return_value = None
        worker.process_identity = ('42', '7', 'birth')
        worker.process.wait.side_effect = [subprocess.TimeoutExpired('helper', .5), 0]
        with patch('core.audio_macos.child_identity', return_value=None):
            with self.assertRaisesRegex(OSError, 'no signal sent'):
                worker.close()
        worker.process.stdout.close.assert_called_once_with()
        worker.process.stderr.close.assert_called_once_with()
        worker.process.terminate.assert_not_called()
        worker.close()
        self.assertTrue(worker._cleanup_complete)

    def test_native_capture_starts_only_once_after_explicit_sender_readiness(self):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.capture_gated, worker.capture_started, worker.closed = True, False, False
        worker.process = Mock()
        worker.process.stdin.fileno.return_value = 91
        with patch('core.audio_macos.os.write', return_value=1) as write:
            worker.start_capture()
            worker.start_capture()
        write.assert_called_once_with(91, b'S')

    def test_native_failure_reason_is_bounded_and_available(self):
        read_fd, write_fd = os.pipe()
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.process = Mock()
        worker.process.stderr = os.fdopen(read_fd, 'rb', buffering=0)
        os.set_blocking(read_fd, False)
        try:
            os.write(write_fd, b'{"error":"Selected audio device disconnected"}\n')
            self.assertEqual(worker._error_message('unavailable'), 'Selected audio device disconnected')
            self.assertEqual(worker._error_message('unavailable'), 'unavailable')
        finally:
            os.close(write_fd)
            worker.process.stderr.close()

    def test_unsupported_tap_format_errors_are_recognised(self):
        for message in (
                'Tap format is not stereo float PCM: 6 ch',
                'Capture format is not 48 kHz stereo float PCM',
        ):
            with self.subTest(message=message):
                self.assertTrue(is_unsupported_tap_format_error(message))
                self.assertTrue(is_unsupported_tap_format_error(OSError(message)))
                self.assertTrue(is_unsupported_tap_format_error(UnsupportedTapFormatError(message)))
        self.assertFalse(is_unsupported_tap_format_error('Selected audio device disconnected'))
        self.assertFalse(is_unsupported_tap_format_error(OSError('No default output device')))

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_unsupported_tap_format_startup_and_runtime_raise_typed_error(self):
        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()
        os.close(out_w)
        os.write(err_w, b'{"error":"Tap format is not stereo float PCM: 6 ch"}\n')
        os.close(err_w)
        process = Mock()
        process.stdout = os.fdopen(out_r, 'rb', buffering=0)
        process.stderr = os.fdopen(err_r, 'rb', buffering=0)
        process.stdin = Mock(fileno=Mock(return_value=4))
        process.poll.return_value = 1
        with patch('core.audio_macos.subprocess.Popen', return_value=process), \
                patch('core.audio_macos.child_identity', return_value=('42', '7', 'birth')), \
                patch('core.audio_macos.os.set_blocking'):
            with self.assertRaisesRegex(UnsupportedTapFormatError, 'Tap format is not stereo float PCM: 6 ch'):
                NativeAudioWorker(['/synthetic/beamer-audio', 'tap-all-live', '7'])

        out_r2, out_w2 = os.pipe()
        err_r2, err_w2 = os.pipe()
        os.close(out_w2)
        os.write(err_w2, b'{"error":"Capture format is not 48 kHz stereo float PCM"}\n')
        os.close(err_w2)
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.process = Mock(stdout=os.fdopen(out_r2, 'rb', buffering=0),
                              stderr=os.fdopen(err_r2, 'rb', buffering=0),
                              stdin=None)
        worker.closed = False
        worker._pending = bytearray()
        os.set_blocking(out_r2, False)
        os.set_blocking(err_r2, False)
        try:
            with self.assertRaisesRegex(UnsupportedTapFormatError, 'Capture format is not 48 kHz stereo float PCM'):
                worker.read_frame(.1)
        finally:
            worker.process.stdout.close()
            worker.process.stderr.close()

    def test_unsupported_tap_format_in_capture_preserves_granted_permission(self):
        adapter = self.adapter()
        adapter.set_sources((42,))
        adapter.permission = 'ready'
        with patch.object(adapter, '_worker',
                          side_effect=UnsupportedTapFormatError('Tap format is not stereo float PCM: 6 ch')):
            with self.assertRaises(UnsupportedTapFormatError):
                adapter.capture((42,))
        self.assertEqual(adapter.last_error, 'Tap format is not stereo float PCM: 6 ch')
        self.assertEqual(adapter.permission, 'ready')

    def test_unsupported_tap_format_in_request_permission_does_not_mark_denied(self):
        for initial in ('not_determined', 'ready'):
            with self.subTest(initial=initial):
                adapter = self.adapter()
                adapter.set_sources((42,))
                adapter.permission = initial
                with patch.object(adapter, '_worker',
                                  side_effect=UnsupportedTapFormatError('Tap format is not stereo float PCM: 1 ch')):
                    result = adapter.request_permission()
                self.assertNotEqual(result, 'ready')
                self.assertEqual(adapter.permission, initial)
                self.assertNotEqual(adapter.permission, 'denied')
                self.assertEqual(adapter.last_error, 'Tap format is not stereo float PCM: 1 ch')

    def test_partial_write_recovers_without_closing_or_desynchronising_frames(self):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.closed = False
        worker._pending = bytearray()
        worker.process = Mock()
        worker.process.poll.return_value = None
        worker.process.stdin.fileno.return_value = 91
        worker.process.stderr = None
        pcm_a = bytes([1]) * 1920
        pcm_b = bytes([2]) * 1920
        rec_a = struct.pack('<Q', 1_060_000_000) + pcm_a
        rec_b = struct.pack('<Q', 1_070_000_000) + pcm_b
        written_stream = bytearray()

        calls = iter((
            lambda data: (written_stream.extend(data[:700]), 700)[1],
            BlockingIOError(),
            BlockingIOError(),
            lambda data: (written_stream.extend(data), len(data))[1],
            lambda data: (written_stream.extend(data[:500]), 500)[1],
            lambda data: (written_stream.extend(data), len(data))[1],
        ))

        def fake_write(_fd, data):
            action = next(calls)
            if isinstance(action, BaseException):
                raise action
            return action(data)

        with patch('core.audio_macos.time.monotonic_ns', return_value=1_000_000_000), \
                patch('core.audio_macos.time.monotonic', return_value=10.0), \
                patch('core.audio_macos.os.write', side_effect=fake_write):
            # First frame writes 700 bytes then blocks: recoverable, not fatal.
            self.assertFalse(worker.write_frame(pcm_a, 1_060_000_000))
            self.assertFalse(worker.closed)
            self.assertEqual(len(worker._write_pending), 1928 - 700)
            # Pipe still blocked on next tick: still recoverable.
            self.assertFalse(worker.write_frame(pcm_b, 1_070_000_000))
            self.assertFalse(worker.closed)
            # Pipe clears: remaining tail of rec_a flushes first, then rec_b completes across two short writes.
            self.assertTrue(worker.write_frame(pcm_b, 1_070_000_000))
            self.assertEqual(len(worker._write_pending), 0)
            self.assertEqual(bytes(written_stream), rec_a + rec_b)

    def test_partial_write_stall_past_timeout_closes_and_raises_eof(self):
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.closed = False
        worker._pending = bytearray()
        worker.process = Mock()
        worker.process.poll.return_value = None
        worker.process.stdin.fileno.return_value = 91
        worker.process.stderr = None
        pcm = bytes(1920)

        with patch('core.audio_macos.time.monotonic_ns', return_value=1_000_000_000), \
                patch('core.audio_macos.time.monotonic', side_effect=[10.0, 11.5]), \
                patch('core.audio_macos.os.write', side_effect=[400, BlockingIOError(), BlockingIOError()]):
            self.assertFalse(worker.write_frame(pcm, 1_060_000_000))
            with self.assertRaisesRegex(EOFError, 'Audio output stalled'):
                worker.write_frame(pcm, 1_070_000_000)
        self.assertTrue(worker.closed)
        self.assertEqual(len(worker._write_pending), 0)


if __name__ == '__main__':
    unittest.main()
