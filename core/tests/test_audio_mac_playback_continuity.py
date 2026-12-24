"""Native Mac playback continuity (44.1 kHz offline render) and pipe telemetry tests."""

import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core.audio_macos import NativeAudioWorker
from core.audio_runtime import PlaybackHub
from core.audio_service import AudioService, DROP_TRACE_INTERVAL

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'tools' / 'audio_follow'


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs the macOS toolchain')
class MacPlaybackContinuityNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmpdir.cleanup)
        arch = 'arm64' if platform.machine() == 'arm64' else 'x86_64'
        target = f'{arch}-apple-macos14.2'
        opus = os.path.join(cls._tmpdir.name, 'opus.o')
        cls._binary = os.path.join(cls._tmpdir.name, 'mac-playback-continuity-test')
        subprocess.run(['xcrun', 'clang', '-O2', '-target', target, '-c',
                        str(HELPER / 'mac_sender_opus.c'), '-o', opus],
                       check=True, capture_output=True)
        build = subprocess.run(['xcrun', 'swiftc', '-parse-as-library', '-O', '-D', 'BEAMER_AUDIO_QUEUE_TEST',
                                '-target', target, str(HELPER / 'mac_audio.swift'),
                                str(HELPER / 'mac_sender.swift'),
                                str(HELPER / 'test_mac_playback_queue.swift'),
                                opus, '-o', cls._binary],
                               capture_output=True, text=True, timeout=600)
        if build.returncode != 0:
            raise AssertionError(build.stderr[-2000:])

    def test_offline_44100hz_512_render_has_no_block_join_discontinuities(self):
        result = subprocess.run([self._binary], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('Local playback level, ramp, backlog and failure: pass', result.stdout)
        self.assertIn('Offline negative control (44.1kHz per-block hostTime):', result.stdout)
        self.assertIn('Offline 44.1kHz/512 continuous (10s):', result.stdout)
        self.assertIn('clicks=0', result.stdout)
        self.assertIn('Offline 48kHz/512 continuous (5s):', result.stdout)
        self.assertIn('Offline 44.1kHz late-block recovery:', result.stdout)
        self.assertIn('ReadFrame memory growth check (3500 frames):', result.stdout)


class MacPlaybackPipeTelemetryTests(unittest.TestCase):
    @unittest.skipIf(os.name == 'nt', 'non-blocking anonymous pipe test is POSIX-only')
    def test_worker_drains_live_trim_and_resync_counters_and_preserves_error(self):
        read_fd, write_fd = os.pipe()
        worker = NativeAudioWorker.__new__(NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.closed = False
        worker._pending = bytearray()
        worker.process = Mock()
        worker.process.stderr = os.fdopen(read_fd, 'rb', buffering=0)
        os.set_blocking(read_fd, False)
        try:
            os.write(write_fd, (
                '{"playback_qos":33,"playback_realtime":true}\n'
                '{"event":"playback_counters","deadline_trims":2,"trimmed_samples":192,'
                '"resyncs":3,"resync_reasons":{"gap":1,"trimmed":2},"dropped_for_latency":1}\n'
            ).encode())
            counters = worker.playback_counters()
            self.assertEqual(counters['deadline_trims'], 2)
            self.assertEqual(counters['trimmed_frames'], 192)
            self.assertEqual(counters['resyncs'], 3)
            self.assertEqual(counters['dropped_for_latency'], 1)
            self.assertEqual(counters['resync_reasons'], {'gap': 1, 'trimmed': 2})

            # Subsequent error line after telemetry lines is still parsed once.
            os.write(write_fd, b'{"error":"Output device disconnected"}\n')
            self.assertEqual(worker._error_message('fallback'), 'Output device disconnected')
            self.assertEqual(worker._error_message('fallback'), 'fallback')

            # Counters remain monotonic and survive additional lines.
            os.write(write_fd, (
                '{"deadline_trims":3,"trimmed_samples":336,"resyncs":4,'
                '"resync_reasons":{"gap":1,"trimmed":3},"dropped_for_latency":1}\n'
            ).encode())
            counters = worker.playback_counters()
            self.assertEqual(counters['deadline_trims'], 3)
            self.assertEqual(counters['trimmed_frames'], 336)
            self.assertEqual(counters['resyncs'], 4)
            self.assertEqual(counters['resync_reasons'], {'gap': 1, 'trimmed': 3})
        finally:
            os.close(write_fd)
            worker.process.stderr.close()

    def test_playback_hub_and_audio_drop_trace_log_native_trims_and_resyncs(self):
        counters = {
            'deadline_trims': 0,
            'trimmed_frames': 0,
            'resyncs': 0,
            'dropped_for_latency': 0,
            'resync_reasons': {},
        }
        player = SimpleNamespace(
            write_frame=lambda pcm, deadline: True,
            close=lambda: None,
            playback_counters=lambda: dict(counters, resync_reasons=dict(counters['resync_reasons'])),
        )
        hub = PlaybackHub(player, lambda _peer: None, start=False)
        self.addCleanup(hub.close)

        adapter = SimpleNamespace(
            supported=True,
            snapshot=lambda active=True: dict(
                capture_available=True, playback_available=True, permission='ready',
                route=(), outputs=[], mic_capture_available=False, mic_playback_available=False,
                mic_permission='unavailable', mic_outputs=[], mic_inputs=[],
            ),
            set_outputs_changed=lambda _cb: None,
            close=lambda: None,
        )
        self.enterContext(patch('core.audio_service.library_path', return_value='synthetic'))
        service = AudioService(platform='macos', adapter=adapter, feature_enabled=True)
        self.addCleanup(service.close)
        service.stop.set()
        service.thread.join(1)
        service.backend.hub = hub

        # Update counters via PlaybackHub._refresh_native_counters and ensure audio_drop_trace logs them.
        counters.update(deadline_trims=1, trimmed_frames=144, resyncs=2,
                        resync_reasons={'trimmed': 1, 'gap': 1})
        hub._refresh_native_counters()
        obs = hub.observation()
        self.assertEqual(obs['native_deadline_trims'], 1)
        self.assertEqual(obs['native_trimmed_frames'], 144)
        self.assertEqual(obs['native_resyncs'], 2)
        self.assertEqual(obs['native_resync_reasons'], {'trimmed': 1, 'gap': 1})

        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            service.snapshot()
        line = next(item for item in captured.output if 'audio_drop_trace ' in item)
        trace = json.loads(line.split('audio_drop_trace ', 1)[1])
        self.assertEqual(trace['native_deadline_trims'], 1)
        self.assertEqual(trace['native_trimmed_frames'], 144)
        self.assertEqual(trace['native_resyncs'], 2)
        self.assertEqual(trace['native_resync_reasons'], {'trimmed': 1, 'gap': 1})

        # Advancing resyncs alone (with zero other drops) must emit a new audio_drop_trace line.
        service._drop_trace_at = time.monotonic() - DROP_TRACE_INTERVAL - 1
        counters.update(resyncs=3, resync_reasons={'trimmed': 1, 'gap': 2})
        hub._refresh_native_counters()
        with self.assertLogs('core.audio_service', level='WARNING') as captured:
            service.snapshot()
        line = next(item for item in captured.output if 'audio_drop_trace ' in item)
        trace = json.loads(line.split('audio_drop_trace ', 1)[1])
        self.assertEqual(trace['native_resyncs'], 3)
        self.assertEqual(trace['native_resync_reasons'], {'trimmed': 1, 'gap': 2})


if __name__ == '__main__':
    unittest.main()
