"""Pure Windows audio adapter contracts; no WASAPI or GUI module is loaded."""

from array import array
import io
import math
import os
import struct
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch

from core.audio_windows import PCMResampler, WindowsAudioAdapter, WindowsCaptureWorker, _MixedCapture, _read_record


class WindowsAudioTests(unittest.TestCase):
    def setUp(self):
        self.guards = []
        def opened(pid):
            guard = Mock()
            guard.alive.return_value = True
            self.guards.append(guard)
            return guard
        self.open_guard = self.enterContext(patch('core.audio_windows._ProcessGuard', side_effect=opened))

    def adapter(self):
        adapter = WindowsAudioAdapter(helper='synthetic-windows-audio.exe')
        adapter._available = lambda: True
        adapter.enumerate_sources = lambda: [dict(id='42', name='tone.exe', available=True),
                                             dict(id='43', name='other.exe', available=True)]
        adapter.enumerate_outputs = lambda: []
        return adapter

    def test_automatic_mic_worker_distinguishes_access_denial_and_open_failure(self):
        for report, expected in (
                (b'{"stage":"mic capture Initialize","hresult":"0x80070005"}\n', PermissionError),
                (b'{"stage":"mic capture Initialize","hresult":"0x88890004"}\n', OSError),
                (b'{"activation":"mic-capture"}\n', None)):
            with self.subTest(report=report):
                worker = WindowsCaptureWorker.__new__(WindowsCaptureWorker)
                worker._initialise_state()
                worker._mic_start = threading.Event()
                worker.process = Mock(stderr=io.BytesIO(report))
                worker.process.poll.return_value = None if expected is None else 2
                worker.close = Mock()
                worker._drain_stderr()
                if expected is None:
                    worker.wait_mic_ready()
                    worker.close.assert_not_called()
                else:
                    with self.assertRaises(expected) as failure:
                        worker.wait_mic_ready()
                    self.assertIs(type(failure.exception), expected)
                    worker.close.assert_called_once()

    def test_missing_outputs_and_selection_require_explicit_consent(self):
        adapter = self.adapter()
        self.assertFalse(adapter.snapshot()['playback_available'])
        self.assertEqual(adapter.snapshot()['outputs'], [])
        adapter.set_sources((42,))
        self.assertNotEqual(adapter.snapshot()['permission'], 'ready')
        with self.assertRaises(PermissionError):
            adapter.capture((42,))
        self.assertEqual(adapter.request_permission(), 'ready')
        self.assertEqual(adapter.snapshot()['permission'], 'ready')
        adapter.set_sources((43,))
        self.assertNotEqual(adapter.snapshot()['permission'], 'ready')

    def test_capture_consent_never_substitutes_for_an_available_output(self):
        adapter = self.adapter()
        self.addCleanup(adapter.close)
        adapter.set_sources((42,))
        self.assertEqual(adapter.request_permission(), 'ready')
        state = adapter.snapshot()
        self.assertTrue(state['capture_available'])
        self.assertFalse(state['playback_available'])
        self.assertEqual(state['outputs'], [])
        with patch('core.audio_windows.subprocess.Popen') as start:
            with self.assertRaisesRegex(ValueError, 'output device is unavailable'):
                adapter.playback('phones')
            start.assert_not_called()

    def test_pid_set_is_bounded_local_and_excludes_self(self):
        adapter = self.adapter()
        for values in ((), (0,), (-1,), (True,), (42, 42), (1, 2, 3, 4, 5), (os.getpid(),), (44,)):
            with self.assertRaises(ValueError):
                adapter.set_sources(values)

    def test_lost_selected_process_revokes_readiness(self):
        adapter = self.adapter()
        adapter.set_sources((42,))
        adapter.request_permission()
        self.guards[-1].alive.return_value = False
        adapter.enumerate_sources = lambda: []
        self.assertNotEqual(adapter.snapshot()['permission'], 'ready')
        with self.assertRaises(PermissionError):
            adapter.capture((42,))

    def test_closing_a_window_does_not_revoke_a_live_process_approval(self):
        adapter = self.adapter()
        self.addCleanup(adapter.close)
        adapter.set_sources((42,))
        adapter.request_permission()
        adapter.enumerate_sources = lambda: []
        self.assertEqual(adapter.snapshot()['permission'], 'ready')

    def test_same_pid_and_image_replacement_never_inherits_original_approval(self):
        adapter = self.adapter()
        adapter.set_sources((42,))
        original = self.guards[-1]
        self.assertEqual(adapter.request_permission(), 'ready')
        original.alive.return_value = False
        # tasklist still returns tone.exe/PID42, representing a replacement generation.
        with patch('core.audio_windows.WindowsCaptureWorker') as start:
            with self.assertRaises(PermissionError):
                adapter.capture((42,))
            start.assert_not_called()
        self.assertNotEqual(adapter.snapshot()['permission'], 'ready')
        self.assertNotEqual(adapter.request_permission(), 'ready')
        self.assertEqual(self.open_guard.call_count, 1)
        adapter.close()
        original.close.assert_called_once()

    def test_selected_handles_survive_stream_stop_and_close_on_reselection(self):
        adapter = self.adapter()
        adapter.set_sources((42,))
        original = self.guards[-1]
        adapter.request_permission()
        with patch('core.audio_windows.WindowsCaptureWorker') as start:
            worker = adapter.capture((42,))
            self.assertIs(start.call_args.kwargs['guard'], original)
            self.assertFalse(start.call_args.kwargs['owns_guard'])
            worker.close()
            original.close.assert_not_called()
            adapter.set_sources((43,))
            original.close.assert_called_once()
            worker.close.assert_called()
        current = self.guards[-1]
        adapter.close()
        adapter.close()
        current.close.assert_called_once()

    def test_failed_selection_closes_partly_opened_handles_and_revokes_approval(self):
        adapter = self.adapter()
        adapter.set_sources((42,))
        original = self.guards[-1]
        adapter.request_permission()
        opened = Mock()
        opened.alive.return_value = True
        self.open_guard.side_effect = [opened, OSError('Process exited')]
        with self.assertRaises(OSError):
            adapter.set_sources((42, 43))
        original.close.assert_called_once()
        opened.close.assert_called_once()
        self.assertNotEqual(adapter.snapshot()['permission'], 'ready')

    def test_discovery_uses_audio_sessions_and_windows_without_starting_a_command(self):
        adapter = WindowsAudioAdapter(helper='synthetic-helper.exe')
        with patch('core.audio_windows._window_pids', return_value={42, 43}), patch(
                'core.audio_windows._audio_pids', return_value={42}), patch(
                'core.audio_windows._process_app', side_effect=[('C:/Apps/tone.exe', 'Tone Player'),
                    ('C:/Apps/Beamer-Preview.exe', 'Beamer')]), patch(
                'core.audio_windows.sys.platform', 'win32'), patch('core.audio_windows.subprocess.run') as run:
            sources = adapter.enumerate_sources()
        self.assertEqual([source['name'] for source in sources], ['Tone Player'])
        self.assertTrue(sources[0]['audio'])
        run.assert_not_called()

    def test_discovery_preserves_an_accented_display_name(self):
        adapter = WindowsAudioAdapter(helper='synthetic-helper.exe')
        with patch('core.audio_windows.sys.platform', 'win32'), patch.object(adapter,
                '_application_processes', return_value=[dict(id='42', app_id='C:/Apps/Elodie.exe',
                    name='Élodie', audio=True)]):
            self.assertEqual(adapter.enumerate_sources()[0]['name'], 'Élodie')

    def test_native_records_bound_allocations_and_reject_timestamp_errors(self):
        with self.assertRaisesRegex(ValueError, 'record'):
            _read_record(io.BytesIO(struct.pack('<QII', 1, 48001, 0)), 48000, None)
        for stamp, flags, expected in ((0, 0, None), (1, 4, None), (1, 8, None)):
            with self.assertRaises(ValueError):
                _read_record(io.BytesIO(struct.pack('<QII', stamp, 480, flags) + bytes(1920)), 48000, expected)
        for stamp, flags, expected, jump in ((10_000_001, 0, 10_000_001, False), (10_000_001, 1, 10_000_001, True),
                                             (30_000_001, 0, 10_000_001, True), (5, 1, None, False)):
            self.assertEqual(_read_record(io.BytesIO(struct.pack('<QII', stamp, 480, flags) + bytes(1920)),
                                          48000, expected)[3], jump)

    def _capture_packets(self, rate, records):
        worker = WindowsCaptureWorker.__new__(WindowsCaptureWorker)
        worker._initialise_state()
        worker.guard = Mock()
        worker.guard.alive.return_value = True
        worker.process = Mock(stdout=io.BytesIO(records))
        worker._read(rate)
        self.assertIsInstance(worker._error, EOFError)
        return list(worker.records.queue)

    def test_capture_keeps_complete_audio_before_a_discontinuity(self):
        # A 50 Hz cycle lasts two 10 ms frames. Losing the second half makes
        # the next cycle start with a sharp step instead of a smooth join.
        tone = b''.join(struct.pack('<hh', sample, -sample) for sample in (
            round(12000 * math.cos(2 * math.pi * n / 960)) for n in range(960)))
        start = 1_000_000_000
        for gap, flags in ((0, 1), (2_000_000, 0), (2_000_000, 1)):
            resumed = start + 20_000_000 + gap
            with self.subTest(gap=gap, flags=flags):
                records = (struct.pack('<QII', start, 960, 0) + tone
                           + struct.pack('<QII', resumed, 960, flags) + tone
                           + struct.pack('<QII', resumed + 20_000_000, 240, 0) + tone[:960])
                frames = self._capture_packets(48000, records)
                self.assertEqual([stamp for stamp, _ in frames],
                                 [start, start + 10_000_000, resumed, resumed + 10_000_000])
                self.assertEqual(b''.join(block for _, block in frames), tone * 2)

    def test_capture_discards_only_partial_frames_and_never_blends_across_a_reset(self):
        before, after = struct.pack('<hh', -9000, 123), struct.pack('<hh', 9000, -123)
        start, resumed = 1_000_000_000, 2_000_000_000
        for rate in (44100, 48000):
            block = rate // 100
            for count in (block - 1, block, block + 1):
                with self.subTest(rate=rate, samples=count):
                    records = (struct.pack('<QII', start, count, 0) + before * count
                               + struct.pack('<QII', resumed, block + 1, 1) + after * (block + 1))
                    expected = [(start, before * 480)] if count >= block else []
                    expected.append((resumed, after * 480))
                    self.assertEqual(self._capture_packets(rate, records), expected)

    def test_worker_survives_discontinuity_when_quiet_source_starts_playing(self):
        # windows-23-30-69: silent packets, then the first loud packet arrives flagged
        # AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY with its clock 6 s ahead.
        tone = array('h', [2621, -2621] * 480).tobytes()
        start, loud = 1_000_000_000, 7_000_000_000
        stream = (struct.pack('<QII', start, 480, 2) + bytes(1920)
                  + struct.pack('<QII', start + 10_000_000, 240, 2) + bytes(960)
                  + struct.pack('<QII', loud, 480, 1) + tone
                  + struct.pack('<QII', loud + 10_000_000, 480, 0) + tone
                  + struct.pack('<QII', loud + 20_000_000, 480, 0) + tone)
        process = Mock()
        process.poll.return_value = None
        process.stdout = io.BytesIO(stream)
        process.stderr = io.BytesIO(b'')
        guard = Mock()
        guard.alive.return_value = True
        with patch('core.audio_windows.subprocess.Popen', return_value=process):
            worker = WindowsCaptureWorker('helper.exe', 42, guard=guard)
            try:
                frames = [worker.read_frame(1) for _ in range(3)]
                with self.assertRaisesRegex(EOFError, 'session ended'):
                    worker.read_frame(1)
            finally:
                worker.close()
        self.assertEqual([stamp for stamp, _ in frames], [start, loud, loud + 10_000_000])
        self.assertEqual(frames[0][1], bytes(1920))
        self.assertEqual(frames[1][1], tone)
        self.assertEqual(frames[2][1], tone)

    def test_resampler_preserves_non_48k_tone_across_chunks(self):
        source = array('h', (round(4000 * math.sin(2 * math.pi * 997 * sample / 44100))
                             for sample in range(44101) for _ in range(2)))
        resampler = PCMResampler(44100)
        result = b''.join(resampler.feed(source[offset:offset + 274].tobytes())
                          for offset in range(0, len(source), 274))
        self.assertEqual(len(result), 192000)
        values = array('h', result)[::2]
        amplitude = 2 * abs(sum(value * complex(math.cos(2 * math.pi * 997 * sample / 48000),
                                               math.sin(2 * math.pi * 997 * sample / 48000))
                                for sample, value in enumerate(values))) / len(values)
        self.assertGreater(amplitude, 3900)

    def test_worker_uses_process_capture_only_and_returns_fixed_frames(self):
        process = Mock()
        process.poll.return_value = None
        process.stdout = io.BytesIO(struct.pack('<QII', 1_000_000_000, 481, 0) + bytes(1924))
        process.stderr = io.BytesIO(b'')
        guard = Mock()
        guard.alive.return_value = True
        with patch('core.audio_windows.subprocess.Popen', return_value=process) as launch:
            worker = WindowsCaptureWorker('helper.exe', 42, guard=guard)
            self.assertEqual(worker.read_frame(1), (1_000_000_000, bytes(1920)))
            worker.close()
        self.assertEqual(launch.call_args.args[0],
                         ['helper.exe', 'capture-live', '42', '48000', str(os.getpid())])
        self.assertTrue(guard.close.called)

    def test_worker_close_kills_stall_with_bounded_waits(self):
        worker = WindowsCaptureWorker.__new__(WindowsCaptureWorker)
        worker._initialise_state()
        worker.process = Mock()
        worker.process.poll.return_value = None
        worker.process.wait.side_effect = [subprocess.TimeoutExpired('helper', .25), 0]
        worker.guard = Mock()
        worker.reader = worker.stderr_reader = None
        worker.close()
        worker.process.terminate.assert_called_once()
        worker.process.kill.assert_called_once()
        self.assertEqual(worker.process.wait.call_count, 2)

    def test_multi_pid_mix_aligns_timestamps_and_clips_summed_samples(self):
        one = Mock()
        two = Mock()
        loud = array('h', [30000] * 960).tobytes()
        one.read_frame.side_effect = [(1_000_000_000, loud), (1_010_000_000, loud)]
        two.read_frame.return_value = (1_010_000_000, loud)
        stamp, result = _MixedCapture([one, two]).read_frame(1)
        self.assertEqual(stamp, 1_010_000_000)
        self.assertEqual(array('h', result), array('h', [32767] * 960))

    def test_worker_does_not_publish_audio_after_original_process_dies(self):
        process = Mock()
        process.poll.return_value = None
        process.stdout = io.BytesIO(struct.pack('<QII', 1_000_000_000, 481, 0) + bytes(1924))
        process.stderr = io.BytesIO(b'')
        guard = Mock()
        guard.alive.side_effect = [True, False]
        with patch('core.audio_windows.subprocess.Popen', return_value=process):
            worker = WindowsCaptureWorker('helper.exe', 42, guard=guard)
            with self.assertRaisesRegex(EOFError, 'process exited'):
                worker.read_frame(1)
            self.assertTrue(worker.records.empty())


if __name__ == '__main__':
    unittest.main()
