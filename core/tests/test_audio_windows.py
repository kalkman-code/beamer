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
from core.tests import waiting


class WindowsAudioTests(unittest.TestCase):
    def setUp(self):
        self.guards = []
        def opened(pid):
            guard = Mock()
            guard.alive.return_value = True
            self.guards.append(guard)
            return guard
        self.open_guard = self.enterContext(patch('core.audio_windows._ProcessGuard', side_effect=opened))
        self.enterContext(patch('core.audio_windows.windows_build_number', return_value=22631))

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

    def test_native_48k_capture_releases_every_complete_frame_without_lookahead(self):
        pcm = array('h', range(-960, 960)).tobytes()
        records = (struct.pack('<QII', 1_000_000_000, 240, 0) + pcm[:960]
                   + struct.pack('<QII', 1_005_000_000, 720, 0) + pcm[960:])
        frames = self._capture_packets(48000, records)
        self.assertEqual([stamp for stamp, _ in frames], [1_000_000_000, 1_010_000_000])
        self.assertEqual(b''.join(block for _, block in frames), pcm)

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
                # A short hole keeps the timeline and becomes exact silence.
                self.assertEqual([stamp for stamp, _ in frames],
                                 [start + index * 10_000_000 for index in range(4)])
                silence = bytes(gap * 48000 // 1_000_000_000 * 4)
                self.assertEqual(b''.join(block for _, block in frames), (tone + silence + tone * 2)[:7680])

    def test_capture_fills_only_short_forward_holes(self):
        from core.audio_windows import MAX_CAPTURE_HOLE_NS
        sound = struct.pack('<hh', 3000, -3000)
        start = 1_000_000_000
        for hole, filled in ((MAX_CAPTURE_HOLE_NS, True), (MAX_CAPTURE_HOLE_NS + 1_000_000, False),
                             (-2_000_000, False), (-500_000, True)):
            with self.subTest(hole=hole):
                # 240 samples leave half a frame pending when the hole arrives.
                resumed = start + 5_000_000 + hole
                records = (struct.pack('<QII', start, 240, 0) + sound * 240
                           + struct.pack('<QII', resumed, 480, 1) + sound * 480)
                frames = self._capture_packets(48000, records)
                if filled:
                    padding = max(hole, 0) * 48000 // 1_000_000_000
                    audio = (sound * 240 + bytes(padding * 4) + sound * 480)
                    self.assertEqual([stamp for stamp, _ in frames],
                                     [start + index * 10_000_000 for index in range(len(audio) // 1920)])
                    self.assertEqual(b''.join(block for _, block in frames), audio[:len(frames) * 1920])
                else:
                    self.assertEqual(frames, [(max(resumed, start), sound * 480)])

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
                frames = [worker.read_frame(1) for _ in range(4)]
                with self.assertRaisesRegex(EOFError, 'session ended'):
                    worker.read_frame(1)
            finally:
                worker.close()
        self.assertEqual([stamp for stamp, _ in frames],
                         [start, loud, loud + 10_000_000, loud + 20_000_000])
        self.assertEqual(frames[0][1], bytes(1920))
        self.assertEqual(frames[1][1], tone)
        self.assertEqual(frames[2][1], tone)
        self.assertEqual(frames[3][1], tone)

    def _chime_loop_records(self, rate, cycles, *, hole_ns=10_000_000, quiet_ns=450_000_000):
        """Native records for sound, a stopped render stream, then sound again.

        Process loopback marks both edges with DATA_DISCONTINUITY. At each edge
        the capture clock skips `hole_ns` that no packet covers, and the quiet
        stretch uses a different packet size from the sound, as the engine does.
        Each record is delivered once its last sample exists."""
        loud, quiet = rate // 100, rate * 448 // 48000
        tone = struct.pack('<hh', 6000, -6000) * loud
        records, stamp = [], 1_000_000_000

        def add(count, flags, pcm):
            nonlocal stamp
            records.append((stamp + count * 1_000_000_000 // rate,
                            struct.pack('<QII', stamp, count, flags) + pcm))
            stamp += count * 1_000_000_000 // rate

        for cycle in range(cycles):
            for index in range(120):
                add(loud, 1 if cycle and not index else 0, tone)
            stamp += hole_ns
            end = stamp + quiet_ns
            add(quiet, 3, bytes(quiet * 4))
            while stamp < end:
                add(quiet, 2, bytes(quiet * 4))
            stamp += hole_ns
        return records

    def _deliver(self, rate, records):
        """Run the real reader over timed records; return (arrival_s, frame) pairs."""
        class Timed(io.RawIOBase):
            def __init__(self):
                self.index, self.offset, self.now = 0, 0, None

            def readable(self):
                return True

            def read(self, size=-1):
                if self.index >= len(records):
                    return b''
                self.now, data = records[self.index]
                block = data[self.offset:self.offset + size]
                self.offset += len(block)
                if self.offset == len(data):
                    self.index, self.offset = self.index + 1, 0
                return block

        stream, delivered = Timed(), []
        worker = WindowsCaptureWorker.__new__(WindowsCaptureWorker)
        worker._initialise_state()
        worker.guard = Mock()
        worker.guard.alive.return_value = True
        worker.process = Mock(stdout=stream)
        worker.records = Mock(put_nowait=lambda item: delivered.append((stream.now / 1e9, item)))
        worker._read(rate)
        self.assertIsInstance(worker._error, EOFError)
        return delivered

    def test_sound_stopping_and_restarting_keeps_the_receiver_clock_whole(self):
        # Live run 8 (15-12-2026): a chime, 450 ms quiet, repeat. The Mac held
        # about two 10 ms slots per cycle. Every capture edge cost the sender
        # its share of the capture clock, so the sequence fell behind real time
        # and the receiver's margin drained until each edge forced a hold.
        from core.audio_engine import AudioMixer

        class Decoder:
            def decode(self, payload):
                return bytes(1920)

        for rate in (48000, 44100):
            with self.subTest(rate=rate):
                delivered = self._deliver(rate, self._chime_loop_records(rate, cycles=10))
                first = delivered[0][0]
                mixer = AudioMixer(decoder_factory=Decoder, spare_frames=4)
                mixer.add_source('pc', delay=.04)
                pending, tick = list(enumerate(delivered)), first
                # Stop with the last frame: a stream that has ended would hold after it.
                while pending or mixer.stats('pc')['played'] < len(delivered):
                    self.assertLess(tick, delivered[-1][0] + 1)
                    while pending and pending[0][1][0] + .002 <= tick:
                        seq, (_, (captured, _)) = pending.pop(0)
                        mixer.push('pc', (seq, seq * 480, captured, b'opus'), tick)
                    mixer.render(tick)
                    tick = round(tick + .001, 6)
                stats = mixer.stats('pc')
                self.assertEqual((stats['buffer_holds'], stats['missing'], stats['late']), (0, 0, 0))
                self.assertEqual(stats['played'], len(delivered))
                # One 10 ms frame per 10 ms of capture clock, holes filled with silence.
                stamps = [frame[0] for _, frame in delivered]
                self.assertEqual(stamps, [stamps[0] + seq * 10_000_000 for seq in range(len(stamps))])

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

    def test_resampler_48k_fast_path_passes_through_and_finishes(self):
        source = array('h', (index % 32767 for index in range(960 * 3)))
        raw = source.tobytes()
        single = PCMResampler(48000)
        self.assertEqual(single.feed(raw), raw)
        self.assertEqual(single.finish(), b'')
        self.assertEqual(single.finish(), b'')

        chunked = PCMResampler(48000)
        parts = [chunked.feed(b'')]
        for size in (4, 12, 400, 1920, len(raw)):
            if not raw:
                break
            parts.append(chunked.feed(raw[:size]))
            raw = raw[size:]
        parts.append(chunked.finish())
        self.assertEqual(b''.join(parts), source.tobytes())
        with self.assertRaises(ValueError):
            PCMResampler(48000).feed(b'odd')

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

    def test_a_capture_helper_reason_read_late_is_still_reported(self):
        awaited = threading.Event()
        reason = iter((b'mic capture Start failed', b''))
        process = Mock()
        process.poll.return_value = 1
        process.stdout = io.BytesIO(b'')
        process.stderr.read = lambda _size: (awaited.wait(), next(reason))[1]
        with patch('core.audio_windows.subprocess.Popen', return_value=process):
            worker = WindowsCaptureWorker('helper.exe', 42, guard=Mock())
        join = worker.stderr_reader.join
        worker.stderr_reader.join = lambda timeout=None: (awaited.set(), join(timeout))
        self.addCleanup(worker.close)
        with patch('core.audio_windows.HELPER_REASON_SECONDS', waiting.HANG_SECONDS), \
                self.assertRaisesRegex(EOFError, 'mic capture Start failed'):
            worker.read_frame(5)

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

    def test_worker_closes_and_reports_mute_helper_stderr_when_local_playback_exits(self):
        from pathlib import Path
        from core.audio_windows import _LocalPlayback

        capture_proc = Mock()
        capture_proc.pid = 420
        capture_proc.poll.return_value = None
        capture_proc.stdout = io.BytesIO(b'')
        capture_proc.stderr = io.BytesIO(b'')

        mute_proc = Mock()
        mute_proc.poll.return_value = 1
        mute_proc.stdin = Mock()
        mute_proc.stderr = io.BytesIO(b'COM session disappeared\n')

        guard = Mock()
        guard.alive.return_value = True

        with patch('core.audio_windows.subprocess.Popen', side_effect=[capture_proc, mute_proc]) as launch:
            worker = WindowsCaptureWorker('helper.exe', 42, guard=guard)
            worker.mute_programme('helper.exe', 42)
            self.assertIsInstance(worker._local_playback, _LocalPlayback)
            self.assertEqual(launch.call_args_list[1].kwargs['stderr'], subprocess.PIPE)
            with self.assertRaisesRegex(EOFError, 'Programme mute helper stopped: COM session disappeared'):
                worker.read_frame(1)
            self.assertTrue(worker.closed.is_set())
            self.assertTrue(guard.close.called)
            mute_proc.stdin.close.assert_called_once()

        # Verify the native local-playback helper skips transient COM session failures instead of throwing.
        cpp = (Path(__file__).resolve().parents[2] / 'tools' / 'audio_follow' / 'windows_audio.cpp').read_text(encoding='utf-8')
        self.assertIn('SessionMute::try_create', cpp)
        self.assertNotIn('std::make_unique<SessionMute>(session.Get())', cpp)


if __name__ == '__main__':
    unittest.main()
