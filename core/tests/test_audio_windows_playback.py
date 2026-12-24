"""Playback contracts using isolated pipe children; no real sound or desktop input."""

import json
import os
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import audio_windows as audio
from core.tests import waiting


class WindowsPlaybackTests(unittest.TestCase):
    def test_audio_task_preserves_64_bit_handle_and_releases_only_once(self):
        api = Mock()
        api.AvSetMmThreadCharacteristicsW.return_value = 0x1_0000_0001
        api.AvRevertMmThreadCharacteristics.return_value = True
        with patch.object(audio.sys, 'platform', 'win32'), \
                patch.object(audio.ctypes, 'WinDLL', return_value=api, create=True):
            task = audio.WindowsAudioTask()
            self.assertTrue(task.active)
            self.assertEqual(api.AvSetMmThreadCharacteristicsW.call_args.args[0], 'Pro Audio')
            task.close()
            task.close()
        api.AvRevertMmThreadCharacteristics.assert_called_once_with(0x1_0000_0001)

    def test_refused_audio_task_does_not_release_an_invalid_handle(self):
        api = Mock()
        api.AvSetMmThreadCharacteristicsW.return_value = 0
        with patch.object(audio.sys, 'platform', 'win32'), \
                patch.object(audio.ctypes, 'WinDLL', return_value=api, create=True), \
                self.assertRaisesRegex(OSError, 'scheduling request failed'):
            audio.WindowsAudioTask()
        api.AvRevertMmThreadCharacteristics.assert_not_called()

    def test_writer_registers_audio_scheduling_and_balances_it_on_exit(self):
        worker = audio.WindowsPlaybackWorker.__new__(audio.WindowsPlaybackWorker)
        worker.closed = Mock()
        worker.closed.is_set.side_effect = (False, True)
        worker._check_alive = lambda: None
        worker.expired = worker.written = 0
        worker.records = Mock()
        worker.process = Mock()
        worker.process.stdin.write.return_value = 1928
        worker.records.get.return_value = (time.monotonic_ns() + 30_000_000, bytes(1920))
        with patch.object(audio, 'WindowsAudioTask', create=True) as scheduling:
            worker._write()
        scheduling.assert_called_once_with()
        scheduling.return_value.close.assert_called_once_with()
        self.assertEqual(worker.written, 1)

    def adapter(self):
        adapter = audio.WindowsAudioAdapter('synthetic-helper.exe')
        adapter._available = lambda: True
        self.addCleanup(adapter.close)
        return adapter

    def child(self, programme):
        launch = subprocess.Popen
        commands = []

        def start(command, **kwargs):
            commands.append(command)
            kwargs.pop('creationflags')
            return launch([sys.executable, '-u', '-c',
                "import sys; sys.stdout.reconfigure(newline='\\n'); " + programme], **kwargs)

        self.enterContext(patch.object(audio.subprocess, 'Popen', side_effect=start))
        return commands

    def test_active_endpoints_are_discovered_without_opening_playback(self):
        adapter = self.adapter()
        with patch.object(audio, 'OutputMonitor') as probe:
            outputs = [dict(id='endpoint-1', name='Élodie headphones', available=True)]
            probe.return_value.snapshot.return_value = outputs
            probe.return_value.device_snapshot.return_value = outputs, []
            state = adapter.snapshot()
            adapter.snapshot()
        self.assertTrue(state['playback_available'])
        self.assertEqual(state['outputs'], [dict(id='endpoint-1', name='Élodie headphones', available=True)])
        self.assertNotEqual(state['permission'], 'ready')
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(probe.call_args.args[0], ['synthetic-helper.exe', 'outputs-watch'])
        self.assertEqual(probe.call_args.kwargs['creationflags'], audio.NO_WINDOW)

    def test_bad_or_failed_endpoint_probe_fails_closed(self):
        from core.audio_devices import output_list
        for value in ({}, [dict(id='x\n', name='Bad', available=True)],
                      [dict(id='same', name='One', available=True),
                       dict(id='same', name='Two', available=True)]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                output_list(value)
        self.assertEqual(output_list([]), [])

    def test_unrelated_output_hotplug_or_order_never_changes_the_route(self):
        adapter = self.adapter()
        outputs = [dict(id='pinned', name='Headphones', available=True)]
        with patch.object(adapter, 'enumerate_outputs', side_effect=lambda: list(outputs)):
            before = adapter.snapshot()['route']
            outputs.append(dict(id='unrelated', name='Monitor', available=True))
            self.assertEqual(adapter.snapshot()['route'], before)
            outputs.reverse()
            self.assertEqual(adapter.snapshot()['route'], before)

    def test_missing_output_does_not_launch_or_fall_back(self):
        adapter = self.adapter()
        with patch.object(adapter, 'enumerate_outputs', return_value=[]), patch.object(audio.subprocess, 'Popen') as launch:
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                adapter.playback('previously-connected')
        launch.assert_not_called()

    def test_receive_worker_opens_only_after_peer_consent_and_closes_on_policy_loss(self):
        from core.audio_product import AudioProduct, CAPABILITY
        from core.tests.test_audio_product import A
        commands = self.child("print('ready', flush=True); sys.stdin.buffer.read()")
        adapter = self.adapter()
        outputs = [dict(id='pinned-endpoint', name='Headphones', available=True)]
        adapter.enumerate_outputs = lambda: list(outputs)
        backend = SimpleNamespace(snapshot=adapter.snapshot,
            start_receive=lambda _peer, output: adapter.playback(output))
        product = AudioProduct(backend, platform='windows', feature_enabled=True)
        peers = [dict(id=A, connected=True, caps=[CAPABILITY])]
        product.configure(dict(enabled=True, output='pinned-endpoint', sources=[A]), [])
        self.assertFalse(product.start_receive(A))
        self.assertEqual(commands, [], 'Saved source consent cannot admit an unpaired peer')
        for stop in ('revocation', 'mute', 'disconnect', 'device-loss', 'shutdown'):
            with self.subTest(stop=stop):
                opened = len(commands)
                raw = dict(enabled=True, output='pinned-endpoint', sources=[])
                product.configure(raw, peers)
                product.resume()
                self.assertFalse(product.start_receive(A))
                self.assertEqual(len(commands), opened)
                raw['sources'] = [A]
                product.configure(raw, peers)
                self.assertTrue(product.start_receive(A))
                worker = product.streams[('receive', A)]
                self.assertNotEqual(adapter.snapshot()['permission'], 'ready')
                if stop == 'shutdown':
                    product.close()
                elif stop == 'device-loss':
                    outputs.clear()
                    product.configure(raw, peers)
                    outputs.append(dict(id='pinned-endpoint', name='Headphones', available=True))
                    product.configure(raw, peers)
                    self.assertFalse(product.start_receive(A), 'Route return must wait for Resume')
                else:
                    if stop == 'revocation':
                        raw['sources'] = []
                    elif stop == 'mute':
                        raw['playback_muted'] = True
                    product.configure(raw, [] if stop == 'disconnect' else peers)
                self.assertTrue(worker.closed.is_set())
                self.assertIsNotNone(worker.process.poll())
                self.assertFalse(worker.writer.is_alive())
                self.assertFalse(worker.reader.is_alive())

    def test_worker_sends_timed_pcm_and_adapter_close_releases_it(self):
        # The child verifies the complete wire record, not a mocked write invocation.
        commands = self.child("import sys, struct; print('ready', flush=True); "
            "record=sys.stdin.buffer.read(1928); "
            "sys.exit(0 if len(record)==1928 and struct.unpack('<Q', record[:8])[0]>0 "
            "and record[8:]==bytes([23])*1920 else 7)")
        adapter = self.adapter()
        with patch.object(adapter, 'enumerate_outputs', return_value=[
                dict(id='pinned-endpoint', name='Headphones', available=True)]):
            worker = adapter.playback('pinned-endpoint')
        now = time.monotonic_ns()
        with patch.object(audio.time, 'monotonic_ns', return_value=now):
            self.assertTrue(worker.write_frame(bytes([23]) * 1920, now + 50_000_000))
            self.assertEqual(waiting.ended(worker.process), 0)
        self.assertEqual(commands, [['synthetic-helper.exe', 'playback', 'pinned-endpoint', '--consent']])
        adapter.close()
        self.assertTrue(worker.closed.is_set())
        self.assertFalse(worker.writer.is_alive())
        with self.assertRaises(OSError):
            adapter.playback('pinned-endpoint')

    def test_deadlines_and_partial_frames_never_reach_the_pipe(self):
        self.child("import sys; print('ready', flush=True); sys.stdin.buffer.read()")
        worker = audio.WindowsPlaybackWorker('helper.exe', 'endpoint')
        self.addCleanup(worker.close)
        now = time.monotonic_ns()
        with patch.object(audio.time, 'monotonic_ns', return_value=now):
            self.assertFalse(worker.write_frame(bytes(1920), now))
            for pcm, deadline in ((bytes(1919), now + 1), (bytearray(1920), now + 1),
                                  (bytes(1920), True), (bytes(1920), now + 60_000_001)):
                with self.subTest(deadline=deadline), self.assertRaises(ValueError):
                    worker.write_frame(pcm, deadline)

    def queued_worker(self, expected_deadline, expected_pcm):
        self.child("import sys, struct; print('ready', flush=True); "
            "record=sys.stdin.buffer.read(1928); "
            f"sys.exit(0 if len(record)==1928 and struct.unpack('<Q', record[:8])[0]=={expected_deadline} "
            f"and record[8:]==bytes([{expected_pcm}])*1920 else 7)")
        start = threading.Thread.start

        def start_reader(thread):
            if thread.name != 'beamer-audio-win-playback':
                start(thread)

        # Hold the writer so clock advancement deterministically ages the real queue.
        with patch.object(threading.Thread, 'start', start_reader):
            worker = audio.WindowsPlaybackWorker('helper.exe', 'endpoint')
        self.addCleanup(worker.close)
        return worker

    def test_pipe_deadline_uses_native_clock_when_origins_differ(self):
        worker = self.queued_worker(9_020_000_000, 23)
        with patch.object(audio.time, 'monotonic_ns', return_value=1_000_000_000), \
                patch.object(audio.time, 'perf_counter_ns', return_value=9_000_000_000):
            self.assertTrue(worker.write_frame(bytes([23]) * 1920, 1_020_000_000))
            worker.writer.start()
            self.assertEqual(waiting.ended(worker.process), 0)

    def test_clock_conversion_preserves_budget_after_queue_delay(self):
        worker = self.queued_worker(9_020_000_000, 23)
        with patch.object(audio.time, 'monotonic_ns', return_value=1_000_000_000):
            self.assertTrue(worker.write_frame(bytes([23]) * 1920, 1_020_000_000))
        with patch.object(audio.time, 'monotonic_ns', return_value=1_015_000_000), \
                patch.object(audio.time, 'perf_counter_ns', return_value=9_015_000_000):
            worker.writer.start()
            self.assertEqual(waiting.ended(worker.process), 0)

    def test_expired_queued_record_is_not_revived_by_clock_conversion(self):
        worker = self.queued_worker(9_040_000_000, 42)
        with patch.object(audio.time, 'monotonic_ns', return_value=1_000_000_000):
            self.assertTrue(worker.write_frame(bytes([23]) * 1920, 1_020_000_000))
            self.assertTrue(worker.write_frame(bytes([42]) * 1920, 1_040_000_000))
        with patch.object(audio.time, 'monotonic_ns', return_value=1_025_000_000), \
                patch.object(audio.time, 'perf_counter_ns', return_value=9_025_000_000):
            worker.writer.start()
            self.assertEqual(waiting.ended(worker.process), 0)
        waiting.until(lambda: worker.written)
        self.assertEqual(worker.expired, 1)
        self.assertEqual(worker.written, 1)

    def test_every_record_inside_the_deadline_limit_is_accepted(self):
        worker = self.queued_worker(9_010_000_000, 1)
        with patch.object(audio.time, 'monotonic_ns', return_value=1_000_000_000):
            accepted = [worker.write_frame(bytes([index]) * 1920, 1_000_000_000 + index * 10_000_000)
                        for index in range(1, 7)]
            self.assertEqual(accepted, [True] * 6)
            self.assertFalse(worker.write_frame(bytes(1920), 1_060_000_000))

    def test_newest_record_still_plays_after_the_writer_stalls(self):
        worker = self.queued_worker(9_020_000_000, 6)
        with patch.object(audio.time, 'monotonic_ns', return_value=1_000_000_000):
            for index in range(1, 7):
                worker.write_frame(bytes([index]) * 1920, 1_000_000_000 + index * 10_000_000)
        with patch.object(audio.time, 'monotonic_ns', return_value=1_055_000_000), \
                patch.object(audio.time, 'perf_counter_ns', return_value=9_015_000_000):
            worker.writer.start()
            self.assertEqual(waiting.ended(worker.process), 0)
        waiting.until(lambda: worker.written)
        self.assertEqual((worker.expired, worker.written), (5, 1))

    def test_device_loss_and_startup_refusal_surface_and_release_child(self):
        self.child("import sys, time; print('ready', flush=True); sys.stdin.buffer.read(1); sys.exit(2)")
        worker = audio.WindowsPlaybackWorker('helper.exe', 'endpoint')
        self.addCleanup(worker.close)
        worker.process.stdin.write(b'x')
        waiting.ended(worker.process)
        with self.assertRaises(EOFError):
            worker.write_frame(bytes(1920), time.monotonic_ns() + 20_000_000)
        worker.close()
        self.assertFalse(worker.reader.is_alive())
        self.assertFalse(worker.writer.is_alive())

    def test_unresponsive_helper_startup_is_bounded(self):
        self.child("import time; time.sleep(20)")
        with self.assertRaises(TimeoutError):
            audio.WindowsPlaybackWorker('helper.exe', 'endpoint', startup_timeout=.05)

    def test_refused_startup_reaps_the_child(self):
        children = []
        launch = subprocess.Popen

        def start(command, **kwargs):
            kwargs.pop('creationflags')
            child = launch([sys.executable, '-u', '-c',
                "import time; print('denied', flush=True); time.sleep(20)"], **kwargs)
            children.append(child)
            return child

        with patch.object(audio.subprocess, 'Popen', side_effect=start), self.assertRaises(EOFError):
            audio.WindowsPlaybackWorker('helper.exe', 'endpoint')
        self.assertIsNotNone(children[0].poll())

    def test_pipe_backpressure_is_bounded_and_close_unblocks_writer(self):
        self.child("import time; print('ready', flush=True); time.sleep(20)")
        worker = audio.WindowsPlaybackWorker('helper.exe', 'endpoint')
        self.addCleanup(worker.close)
        now = time.monotonic_ns()
        with patch.object(audio.time, 'monotonic_ns', return_value=now):
            accepted = [worker.write_frame(bytes(1920), now + 60_000_000) for _ in range(500)]
        self.assertIn(False, accepted)
        worker.close()
        self.assertFalse(worker.writer.is_alive())
        self.assertIsNotNone(worker.process.poll())
        self.assertTrue(worker.records.empty())


@unittest.skipUnless(sys.platform == 'win32' and os.environ.get('BEAMER_TEST_AUDIO_HELPER'),
                     'Explicit isolated Windows helper required; only silence is submitted')
class NativeWindowsPlaybackTests(unittest.TestCase):
    def test_enumerate_pin_write_silence_and_close(self):
        adapter = audio.WindowsAudioAdapter(os.environ['BEAMER_TEST_AUDIO_HELPER'])
        self.addCleanup(adapter.close)
        outputs = adapter.enumerate_outputs()
        self.assertTrue(outputs, 'No active output is available in this Windows session')
        worker = adapter.playback(outputs[0]['id'])
        self.addCleanup(worker.close)
        # Native output opens before media negotiation; the first packet can arrive later.
        time.sleep(1.2)
        for _ in range(10):
            self.assertTrue(worker.write_frame(bytes(1920), time.monotonic_ns() + 20_000_000))
            time.sleep(.01)
        self.assertIsNone(worker.process.poll())
        time.sleep(.1)
        worker.process.stdin.close()
        self.assertEqual(waiting.ended(worker.process), 0)
        worker.errors.join(timeout=1)
        summary = json.loads(bytes(worker._stderr).splitlines()[-1])
        print('Native silent playback:', json.dumps(summary, sort_keys=True))
        self.assertEqual(summary['submitted_frames'], 4800)
        self.assertEqual(summary['expired_records'], 0)
        self.assertGreater(summary['silence_frames'], 0)
        worker.close()
        self.assertIsNotNone(worker.process.poll())
        self.assertFalse(worker.writer.is_alive())

    def test_native_playback_requires_consent_and_rejects_missing_endpoint(self):
        helper = os.environ['BEAMER_TEST_AUDIO_HELPER']
        for arguments in (['playback', 'missing-endpoint'], ['playback', 'missing-endpoint', '--consent']):
            result = subprocess.run([helper] + arguments, capture_output=True, timeout=3,
                                    creationflags=audio.NO_WINDOW)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(b'ready', result.stdout)


if __name__ == '__main__':
    unittest.main()
