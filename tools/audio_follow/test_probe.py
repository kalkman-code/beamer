from array import array
import json
import io
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import probe


class ProbeTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'linux' and os.environ.get('AUDLIN_TEST_PIPEWIRE'),
                         'PipeWire hardware capture proof runs on the Fedora host')
    def test_linux_capture_targets_one_synthetic_pipewire_node(self):
        result = subprocess.run([sys.executable, str(Path(__file__).with_name('probe.py')),
                                 '--source', 'linux', '--sink', 'memory', '--seconds', '2'],
                                capture_output=True, text=True, timeout=15)
        self.assertIn(result.returncode, (0, 4), result.stderr + result.stdout)
        data = json.loads(result.stdout)
        self.assertEqual(data['source'], 'linux')
        self.assertGreater(data['sent'], 0)
        self.assertEqual(data['received'], data['sent'])
        self.assertEqual(data['lost'], 0)
        self.assertEqual(data['missing_datagrams'], 0)
        self.assertLessEqual(data['undecoded_frames'], 5)
        self.assertGreaterEqual(data['decoded'], data['sent'] - 5)
        self.assertGreater(data['peak_pcm'], 1000)
        self.assertAlmostEqual(data['tone_hz']['p50'], 997, delta=40)
        self.assertLessEqual(data['sources']['0']['shed'], 5)
        self.assertIn('PipeWire raw-pipe delivery', data['scope'])
        capture = data['linux_capture']
        self.assertEqual(capture['target'], capture['node_name'])
        self.assertEqual(capture['target_mode'], 'explicit-node')
        self.assertTrue(capture['graph_scope_verified'])
        self.assertEqual(capture['linked_node_names'], [capture['node_name']])
        self.assertGreaterEqual(capture['active_links'], 1)
        self.assertTrue(capture['timestamp_origin'].startswith('monotonic immediately after'))
        self.assertFalse(capture['sink_monitor'])

    def test_pipewire_graph_rejects_other_audio_sources(self):
        graph = [
            {'id': 1, 'type': 'PipeWire:Interface:Node', 'info': {'props': {'node.name': 'tone'}}},
            {'id': 2, 'type': 'PipeWire:Interface:Node', 'info': {
                'props': {'node.name': 'capture', 'target.object': 'tone'}}},
            {'id': 3, 'type': 'PipeWire:Interface:Node', 'info': {'props': {'node.name': 'desktop-audio'}}},
            {'id': 4, 'type': 'PipeWire:Interface:Link', 'info': {
                'state': 'active', 'output-node-id': 1, 'input-node-id': 2}},
            {'id': 5, 'type': 'PipeWire:Interface:Link', 'info': {
                'state': 'active', 'output-node-id': 3, 'input-node-id': 2}},
        ]
        with self.assertRaisesRegex(RuntimeError, 'non-synthetic source'):
            probe.inspect_pipewire_capture_graph(graph, 'tone', 'capture')

    def test_pipewire_graph_requires_explicit_synthetic_target(self):
        graph = [
            {'id': 1, 'type': 'PipeWire:Interface:Node', 'info': {'props': {'node.name': 'tone'}}},
            {'id': 2, 'type': 'PipeWire:Interface:Node', 'info': {
                'props': {'node.name': 'capture', 'target.object': 'sink.monitor'}}},
            {'id': 4, 'type': 'PipeWire:Interface:Link', 'info': {
                'state': 'active', 'output-node-id': 1, 'input-node-id': 2}},
        ]
        with self.assertRaisesRegex(RuntimeError, 'does not target the synthetic tone'):
            probe.inspect_pipewire_capture_graph(graph, 'tone', 'capture')

    def test_synthetic_probe_negotiates_revocable_peer_bound_channels(self):
        self.assertTrue(hasattr(probe, 'synthetic_channels'), 'probe has no pairing-session channels')
        sessions, tx, rx = probe.synthetic_channels(('127.0.0.1', 24823), ('127.0.0.1', 24822))
        packet = tx.seal(0, 0, 123, b'opus')
        with self.assertRaises(ValueError):
            rx.open(packet, ('127.0.0.1', 9999))
        self.assertEqual(rx.open(packet, ('127.0.0.1', 24823)), (0, 0, 123, b'opus'))
        sessions[0].revoke_media()
        with self.assertRaises(ValueError):
            tx.seal(1, 480, 123, b'opus')

    def test_drift_gate_detects_mid_run_growth_even_when_endpoint_medians_match(self):
        values = [40.] * 100 + [55.] * 100 + [40.] * 100
        self.assertEqual(probe.drift(values), 0)
        self.assertEqual(probe.window_span(values), 15)
        self.assertIsNone(probe.window_span(values[:100]))

    def test_playback_record_keeps_the_render_deadline_and_pcm(self):
        pcm = bytes(probe.FRAME_BYTES)
        record = probe.playback_record(pcm, 1.25)
        self.assertEqual(len(record), 1928)
        self.assertEqual(int.from_bytes(record[:8], 'little'), 1_270_000_000)
        self.assertEqual(record[8:], pcm)

    def test_playback_record_refuses_invalid_pcm_and_deadline(self):
        for pcm, deadline in ((b'', 1), (bytes(1920), float('nan')),
                              (bytes(1920), -1)):
            with self.assertRaises(ValueError):
                probe.playback_record(pcm, deadline)

    @unittest.skipUnless(os.environ.get('AUD1_OPUS_LIBRARY'), 'real Opus library required')
    def test_capture_age_uses_source_clock_without_changing_mixer_clock(self):
        pcm = array('h', [int(3000 * math.sin(2 * math.pi * 997 * n / 48000))
                          for n in range(480) for _ in range(2)]).tobytes()
        for source, captured in (('windows', 9_000_000_000), ('synthetic', 1_000_000_000)):
            with self.subTest(source=source):
                args = SimpleNamespace(source=source, sink='memory', seconds=1, jitter_ms=20)
                output = io.StringIO()
                with patch.object(probe, 'source_frames', return_value=iter([(captured, pcm)])), \
                        patch.object(probe.time, 'monotonic_ns', return_value=1_030_000_000), \
                        patch.object(probe.time, 'perf_counter_ns', return_value=9_030_000_000), \
                        redirect_stdout(output):
                    self.assertEqual(probe.run(args), 0)
                result = json.loads(output.getvalue())
                self.assertEqual(result['frame_ready_to_udp_receive_ms']['p50'], 30.)
                self.assertEqual(result['frame_ready_to_decode_ms']['p50'], 30.)
                self.assertEqual(result['decoded'], 1)

    @unittest.skipUnless(os.environ.get('AUD1_OPUS_LIBRARY'), 'real Opus library required')
    def test_two_sources_share_one_output_clock_and_decode_independently(self):
        result = subprocess.run([sys.executable, str(Path(__file__).with_name('probe.py')),
                                 '--seconds', '1', '--sources', '2'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        data = json.loads(result.stdout)
        self.assertEqual(data['sent'], 200)
        self.assertEqual(data['decoded'], 200)
        self.assertLessEqual(data['mixed_frames'], 105)
        self.assertEqual(len(data['sources']), 2)
        for source in data['sources'].values():
            self.assertEqual(source['played'], 100)

    @unittest.skipUnless(os.environ.get('AUD1_OPUS_LIBRARY'), 'real Opus library required')
    def test_localhost_pipeline_delivers_nonzero_audio_without_devices(self):
        result = subprocess.run([sys.executable, str(Path(__file__).with_name('probe.py')),
                                 '--seconds', '1'], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['source'], 'synthetic')
        self.assertEqual(data['security'], 'pairing-session-audio-v1')
        self.assertEqual(data['sink'], 'memory')
        self.assertEqual(data['sent'], 100)
        self.assertEqual(data['decoded'], 100)
        self.assertGreater(data['peak_pcm'], 1000)
        self.assertEqual(data['rejected'], 0)
        self.assertGreater(data['frame_ready_to_decode_ms']['p50'], 10)
        self.assertLess(data['frame_ready_to_decode_ms']['p95'], 250)
        self.assertAlmostEqual(data['tone_hz']['p50'], 1000, delta=60)

    @unittest.skipUnless(os.name == 'posix', 'Mac tap helper uses POSIX FIFOs and launchers')
    def test_tap_stream_ends_on_marker_while_launcher_holds_fifo_open(self):
        self.assertEqual(self._fake_tap(reported=2), 2)

    @unittest.skipUnless(os.name == 'posix', 'Mac tap helper uses POSIX FIFOs and launchers')
    def test_tap_stream_reports_frames_lost_in_the_pipe(self):
        with self.assertRaisesRegex(RuntimeError, 'lost frames'):
            self._fake_tap(reported=3)

    def _fake_tap(self, reported):
        # A fake `open` writes two records and the end marker, then holds the FIFO open as LaunchServices did.
        folder = tempfile.mkdtemp()
        helper = Path(folder, 'helper')
        helper.write_text('#!/bin/sh\necho ready\nsleep 10\n')
        launcher = Path(folder, 'open')
        launcher.write_text(f'''#!{sys.executable}
import json, os, struct, sys, time
argv = sys.argv
fifo, log = argv[argv.index('--stdout') + 1], argv[argv.index('--stderr') + 1]
with open(log, 'w') as handle:
    handle.write(json.dumps({{"tapped_frames": {reported}}}) + "\\n")
out = open(fifo, 'wb', buffering=0)
for n in (1, 2):
    out.write(struct.pack('<Q', n * 10_000_000) + bytes({probe.FRAME_BYTES}))
out.write(bytes({probe.FRAME_BYTES} + 8))
if os.fork() == 0:
    time.sleep(5)
''')
        for path in (helper, launcher):
            path.chmod(0o755)
        args = SimpleNamespace(seconds=1, mac_helper=str(helper), mac_tap_app='unused.app', tap_start_seconds=3)
        children = []
        start = time.monotonic()
        try:
            with patch.dict(os.environ, {'PATH': f'{folder}:{os.environ["PATH"]}'}):
                frames = list(probe.tap_frames(args, children, threading.Event()))
        finally:
            for child in children:
                child.kill()
                child.wait()
                for pipe in (child.stdout, child.stderr):
                    if pipe:
                        pipe.close()
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertEqual(args.native_tap['tapped_frames'], reported)
        return len(frames)

    def test_dominant_frequency_of_a_stereo_tone(self):
        pcm = array('h', [int(3000 * math.sin(2 * math.pi * 997 * n / 48000))
                          for n in range(480) for _ in range(2)]).tobytes()
        self.assertAlmostEqual(probe.dominant_hz(pcm), 997, delta=60)

    def test_invalid_duration_fails_without_native_access(self):
        result = subprocess.run([sys.executable, str(Path(__file__).with_name('probe.py')),
                                 '--seconds', '0'], capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('duration must be', result.stderr)

    @unittest.skipUnless(os.name == 'posix', 'Mac helper selector requires POSIX pipe descriptors')
    def test_native_readiness_has_a_deadline(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'], stdout=subprocess.PIPE)
        try:
            with self.assertRaises(TimeoutError):
                probe.read_pipe(child.stdout, 6, .03)
        finally:
            child.terminate()
            child.wait()
            child.stdout.close()

    @unittest.skipUnless(os.name == 'posix', 'Mac helper selector requires POSIX pipe descriptors')
    def test_stalled_playback_pipe_has_a_deadline(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'], stdin=subprocess.PIPE)
        try:
            with self.assertRaises(TimeoutError):
                probe.write_pipe(child.stdin, b'x' * (2 * 1024 * 1024), .03)
        finally:
            child.terminate()
            child.wait()
            child.stdin.close()

    @unittest.skipUnless(os.environ.get('AUD1_OPUS_LIBRARY'), 'real Opus library required')
    def test_lost_final_udp_packet_reports_degraded_instead_of_timing_out(self):
        real_socket = probe.socket.socket
        sockets = []

        class DropLast:
            def __init__(self, inner):
                self.inner = inner
                self.sent = 0

            def connect(self, address):
                self.inner.connect(address)

            def getsockname(self):
                return self.inner.getsockname()

            def getsockname(self):
                return self.inner.getsockname()

            def send(self, packet):
                self.sent += 1
                return len(packet) if self.sent == 100 else self.inner.send(packet)

            def close(self):
                self.inner.close()

        def socket_factory(*args):
            sock = real_socket(*args)
            sockets.append(sock)
            return DropLast(sock) if len(sockets) == 2 else sock

        args = SimpleNamespace(source='synthetic', sink='memory', seconds=1, jitter_ms=20)
        result = io.StringIO()
        with patch.object(probe.socket, 'socket', socket_factory), redirect_stdout(result):
            self.assertEqual(probe.run(args), 4)
        data = json.loads(result.getvalue())
        self.assertEqual(data['status'], 'degraded')
        self.assertEqual(data['received'], 99)
        self.assertEqual(data['missing_datagrams'], 1)
        # A single missing tail can be concealed without incrementing the mixer's long-loss
        # counter. Check the probe's exact sent/received and undecoded accounting instead.
        self.assertEqual(data['sent'], 100)
        self.assertGreater(data['decoded'], 0)
        self.assertLessEqual(data['decoded'], data['received'])
        self.assertGreaterEqual(data['undecoded_frames'], 1)
        self.assertLess(data['seconds'], 2)


if __name__ == '__main__':
    unittest.main()
