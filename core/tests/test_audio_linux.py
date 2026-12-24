import json
import os
import select
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import audio_linux as audio
from core.tests import waiting


def still_clock():
    return patch.object(audio, 'time', SimpleNamespace(
        monotonic=lambda: 1000., monotonic_ns=lambda: 1_000_000_000_000, sleep=time.sleep))


def readable(process):
    return waiting.until(lambda: select.select([process.stdout], [], [], .05)[0])


def node(number, name, serial, media_class):
    return {'id': number, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
        'node.name': name, 'object.serial': serial, 'media.class': media_class}}}


def graph():
    return [node(1, 'music', 101, 'Stream/Output/Audio'),
            node(2, 'headphones', 102, 'Audio/Sink'),
            node(3, 'microphone', 103, 'Audio/Source')]


def physical_defaults():
    document = graph()
    for item in document[1:]:
        item['info']['props']['device.api'] = 'alsa'
    document.append({'type': 'PipeWire:Interface:Metadata', 'metadata': [
        {'key': 'default.audio.sink', 'value': {'name': 'headphones'}},
        {'key': 'default.audio.source', 'value': {'name': 'microphone'}},
    ]})
    return document


class LinuxAudioTests(unittest.TestCase):
    def test_virtual_mic_must_exist_and_feed_only_external_recording_streams(self):
        name = 'beamer.audio.mic.worker'
        virtual = node(7, name, 107, 'Audio/Source/Virtual')
        call = node(8, 'call', 108, 'Stream/Input/Audio')
        link = {'type': 'PipeWire:Interface:Link', 'info': {
            'state': 'active', 'output-node-id': 7, 'input-node-id': 8}}
        self.assertFalse(audio.verify_virtual_mic_graph([call, link], name))
        self.assertTrue(audio.verify_virtual_mic_graph([virtual, call, link], name))
        call['info']['props']['node.name'] = 'beamer.audio.capture'
        with self.assertRaisesRegex(ValueError, 'unsafe endpoint'):
            audio.verify_virtual_mic_graph([virtual, call, link], name)

    def test_automatic_readiness_distinguishes_tools_socket_and_graph(self):
        adapter = audio.PipeWireAdapter(defer_setup=True)
        with patch.object(audio.sys, 'platform', 'linux'), patch.object(audio, 'is_flatpak', return_value=False), \
                patch.object(audio.shutil, 'which') as which, patch.object(audio, 'pipewire_socket_path') as sock, \
                patch.object(adapter, '_document', side_effect=PermissionError) as document:
            for tools, socket, reason in ((False, True, 'tools'), (True, False, 'socket'), (True, True, 'graph')):
                with self.subTest(reason=reason):
                    which.return_value, sock.return_value = tools, socket
                    state = adapter.snapshot_automatic('controlled')
                    self.assertEqual(state['pipewire_problem'], reason)
                    self.assertEqual(state['automatic_blockers'], dict(send='pipewire_access', mic_receive='pipewire_access'))
                    self.assertFalse(state['mic_playback_available'])
            document.assert_called_once()
        with patch.object(audio, 'is_flatpak', return_value=True), \
                patch.object(audio, 'pipewire_socket_path', return_value=None):
            state = adapter.snapshot_automatic('controller')
            self.assertEqual((state['pipewire_package'], state['pipewire_problem']), ('flatpak', 'socket'))

    @unittest.skipIf(os.name == 'nt', 'select.select cannot poll anonymous pipes on Windows')
    def test_single_and_mixed_capture_accept_the_service_startup_timeout(self):
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                process = subprocess.Popen(
                    [sys.executable, '-c', 'import os; os.write(1, bytes([12])*1920)'],
                    stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
                worker = audio.PipeWorker(process, capture=True, validate=lambda: True)
                capture = audio.MixedCapture([worker]) if mixed else worker
                try:
                    with self.assertRaises(ValueError):
                        capture.read_frame(5.01)
                    stamp, pcm = capture.read_frame(5.0)
                    self.assertGreater(stamp, 0)
                    self.assertEqual(pcm, bytes([12]) * 1920)
                finally:
                    capture.close()

    def test_beamer_playback_helpers_cannot_be_capture_sources(self):
        document = graph() + [node(7, 'beamer.audio.player', 107, 'Stream/Output/Audio'),
                              node(8, 'arbitrary', 108, 'Stream/Output/Audio')]
        document[-1]['info']['props']['application.id'] = 'uk.co.kalkman.beamer'
        adapter = audio.PipeWireAdapter(graph_provider=lambda: document)
        self.assertEqual(len(adapter.enumerate_sources()), 1)
        for source in ('pipewire:107:beamer.audio.player', 'pipewire:108:arbitrary'):
            with self.assertRaises(ValueError):
                adapter.capture((source,))

    def test_automatic_defaults_reject_virtual_or_absent_nodes_without_fallback(self):
        document = physical_defaults()
        adapter = audio.PipeWireAdapter(graph_provider=lambda: document)
        with patch.object(adapter, 'request_permission', return_value='ready'):
            state = adapter.snapshot_automatic('controller')
            self.assertEqual(state['default_output'], 'pipewire:102:headphones')
            self.assertEqual(state['default_mic'], 'pipewire:103:microphone')
            self.assertEqual(adapter.snapshot_automatic('controlled')['virtual_mic_output'], audio.VIRTUAL_MIC_ID)
            document[2]['info']['props']['node.virtual'] = True
            document[-1]['metadata'][0]['value']['name'] = 'absent-output'
            state = adapter.snapshot_automatic('controller')
            self.assertEqual(state['default_output'], '')
            self.assertEqual(state['default_mic'], '')
        with patch.object(audio.subprocess, 'Popen') as launch:
            with self.assertRaises(ValueError):
                adapter.capture_automatic_mic('pipewire:103:microphone')
            launch.assert_not_called()

    def test_all_apps_monitor_checks_for_forwarded_playback_at_start_and_after_graph_changes(self):
        document = physical_defaults() + [
            node(4, 'monitor-worker', 104, 'Stream/Input/Audio'),
            node(5, 'beamer.audio.player', 105, 'Stream/Output/Audio'),
            node(6, 'filter', 106, 'Stream/Output/Audio'),
        ]
        document[4]['info']['props']['target.object'] = '102'

        def link(source, destination):
            return {'type': 'PipeWire:Interface:Link', 'info': {
                'state': 'active', 'output-node-id': source, 'input-node-id': destination}}

        document.append(link(2, 4))
        identity = 'pipewire:102:headphones'
        self.assertTrue(audio.verify_graph(document, 'monitor-worker', identity, True,
                                           monitor=True, automatic=True))
        document.extend((link(5, 6), link(6, 2)))
        with self.assertRaisesRegex(ValueError, 'feeds the PipeWire sink monitor'):
            audio.verify_graph(document, 'monitor-worker', identity, True, monitor=True, automatic=True)
        adapter = audio.PipeWireAdapter(graph_provider=lambda: document)
        with patch.object(audio.subprocess, 'Popen') as launch:
            with self.assertRaisesRegex(ValueError, 'feeds the PipeWire sink monitor'):
                adapter.capture_automatic(identity)
            launch.assert_not_called()

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_monitor_applies_incremental_updates_and_latches_transient_foreign_link(self):
        initial = graph() + [node(4, 'capture', 104, 'Stream/Input/Audio')]
        initial[-1]['info']['props']['target.object'] = '101'
        initial.append({'id': 5, 'type': 'PipeWire:Interface:Link', 'info': {
            'state': 'active', 'output-node-id': 1, 'input-node-id': 4}})
        bad = [{'id': 5, 'info': {'output-node-id': 3}}]
        restored = [{'id': 5, 'info': {'output-node-id': 1}}]
        code = ('import os,time; os.write(1, ' + repr(json.dumps(initial).encode()) + '); '
                'os.read(0, 1); os.write(1, ' + repr((json.dumps(bad) + json.dumps(restored)).encode())
                + '); time.sleep(30)')
        process = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE,
                                   stdin=subprocess.PIPE, bufsize=0)
        self.addCleanup(process.stdin.close)
        self.enterContext(still_clock())
        monitor = audio.GraphMonitor(process, lambda document: audio.verify_graph(
            document, 'capture', 'pipewire:101:music', True))
        try:
            readable(process)
            self.assertTrue(monitor.validate())
            process.stdin.write(b'x')
            readable(process)
            with self.assertRaises(ValueError):
                monitor.validate()
            with self.assertRaises(ValueError):
                monitor.validate()
        finally:
            monitor.close()

    def _metadata_monitor(self):
        with patch.object(audio.os, 'set_blocking', create=True):
            monitor = audio.GraphMonitor(Mock(), lambda _document: True)
        sink = dict(subject=0, key='default.audio.sink', type='Spa:String:JSON', value=dict(name='headphones'))
        monitor._apply([node(2, 'headphones', 102, 'Audio/Sink'), node(4, 'music', 104, 'Stream/Output/Audio'),
                        dict(id=39, type='PipeWire:Interface:Metadata', metadata=[sink])])
        return monitor

    @staticmethod
    def _default_output(monitor):
        return audio._default_metadata_node(list(monitor._objects.values()), ('default.audio.sink',))

    def test_sending_one_app_elsewhere_keeps_the_default_output(self):
        monitor = self._metadata_monitor()
        monitor._apply([dict(id=39, type='PipeWire:Interface:Metadata',
                             metadata=[dict(subject=4, key='target.object', type='Spa:Id', value=102)])])
        self.assertEqual(self._default_output(monitor), 'headphones')
        self.assertEqual(audio._explicit_target(list(monitor._objects.values()), 4), ('102', 'Spa:Id'))
        monitor._apply([dict(id=39, type='PipeWire:Interface:Metadata', metadata=[])])
        self.assertEqual(self._default_output(monitor), 'headphones')
        self.assertEqual(audio._explicit_target(list(monitor._objects.values()), 4), (None, ''))

    def test_a_new_default_output_replaces_the_old_one(self):
        monitor = self._metadata_monitor()
        monitor._apply([dict(id=39, metadata=[dict(subject=0, key='default.audio.sink', value=dict(name='speakers'))])])
        self.assertEqual(self._default_output(monitor), 'speakers')
        self.assertEqual(len(monitor._objects[39]['metadata']), 1)

    def test_metadata_for_closed_streams_does_not_pile_up(self):
        monitor = self._metadata_monitor()
        for number in range(50, 90):
            monitor._apply([node(number, 'song', number, 'Stream/Output/Audio')])
            monitor._apply([dict(id=39, metadata=[dict(subject=number, key='target.object', value=102)])])
            monitor._apply([dict(id=number, info=None)])
        self.assertEqual(len(monitor._objects[39]['metadata']), 1)
        self.assertEqual(self._default_output(monitor), 'headphones')

    def test_only_playback_apps_are_selectable_capture_sources(self):
        adapter = audio.PipeWireAdapter(graph_provider=graph)
        self.assertEqual([item['id'] for item in adapter.enumerate_sources()],
                         ['pipewire:101:music'])
        self.assertEqual(adapter.enumerate_outputs(), [
            {'id': 'pipewire:102:headphones', 'name': 'headphones', 'available': True}])
        for source in ('pipewire:102:headphones', 'pipewire:103:microphone', 'music'):
            with self.assertRaises(ValueError):
                adapter.capture((source,))

    def test_selected_identity_cannot_rebind_to_recycled_node_name(self):
        adapter = audio.PipeWireAdapter(graph_provider=graph)
        with self.assertRaises(ValueError):
            adapter.playback('pipewire:999:headphones')

    def test_scope_verification_rejects_foreign_or_missing_links(self):
        document = graph() + [node(4, 'capture', 104, 'Stream/Input/Audio')]
        document[-1]['info']['props']['target.object'] = '101'
        link = {'id': 5, 'type': 'PipeWire:Interface:Link', 'info': {
            'state': 'active', 'output-node-id': 1, 'input-node-id': 4}}
        self.assertFalse(audio.verify_graph(document, 'capture', 'pipewire:101:music', True))
        self.assertTrue(audio.verify_graph(document + [link], 'capture', 'pipewire:101:music', True))
        link['info']['output-node-id'] = 3
        with self.assertRaises(ValueError):
            audio.verify_graph(document + [link], 'capture', 'pipewire:101:music', True)

    def test_playback_graph_rejects_default_speaker_fallback(self):
        document = graph() + [node(4, 'player', 104, 'Stream/Output/Audio')]
        document[-1]['info']['props']['target.object'] = '102'
        link = {'type': 'PipeWire:Interface:Link', 'info': {
            'state': 'active', 'output-node-id': 4, 'input-node-id': 3}}
        with self.assertRaises(ValueError):
            audio.verify_graph(document + [link], 'player', 'pipewire:102:headphones', False)

    def test_flatpak_is_unavailable_without_a_scoped_remote(self):
        # An empty runtime dir keeps a Linux host's own pipewire-0 socket out of the sandbox check.
        with tempfile.TemporaryDirectory() as runtime_dir, patch.dict(os.environ, {
                'FLATPAK_ID': 'uk.co.kalkman.beamer', 'PIPEWIRE_REMOTE': '',
                'PIPEWIRE_RUNTIME_DIR': runtime_dir, 'XDG_RUNTIME_DIR': runtime_dir}):
            with self.assertRaises(RuntimeError):
                audio.PipeWireAdapter(graph_provider=graph)

    def test_snapshot_needs_explicit_sources_and_tracks_the_selected_node(self):
        adapter = audio.PipeWireAdapter(graph_provider=graph)
        self.assertFalse(adapter.snapshot()['capture_available'])
        adapter.set_sources(('pipewire:101:music',))
        self.assertTrue(adapter.snapshot()['capture_available'])
        with self.assertRaises(ValueError):
            adapter.set_sources(('pipewire:101:music',) * 2)
        adapter.set_sources(())
        self.assertFalse(adapter.snapshot()['capture_available'])
        with self.assertRaises(ValueError):
            adapter.capture(())

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_worker_command_pins_serial_and_prevents_reconnection(self):
        popen = subprocess.Popen
        commands = []
        document = graph()

        def start(command, **options):
            commands.append(command)
            props = json.loads(command[command.index('--properties') + 1])
            document.append(node(4, props['node.name'], 104, 'Stream/Input/Audio'))
            document[-1]['info']['props']['target.object'] = '101'
            document.append({'type': 'PipeWire:Interface:Link', 'info': {
                'state': 'active', 'output-node-id': 1, 'input-node-id': 4}})
            return popen([sys.executable, '-c',
                          'import os,time; os.write(1, bytes(1920)); time.sleep(30)'], **options)

        adapter = audio.PipeWireAdapter(graph_provider=lambda: document)
        with patch.object(audio, '_raw_options', return_value=('--raw',)), \
                patch.object(audio.subprocess, 'Popen', side_effect=start):
            worker = adapter.capture(('pipewire:101:music',))
        self.enterContext(still_clock())
        try:
            self.assertEqual(worker.read_frame(.5)[1], bytes(1920))
            self.assertEqual(commands[0][commands[0].index('--target') + 1], '101')
            props = json.loads(commands[0][commands[0].index('--properties') + 1])
            self.assertIs(props['node.dont-fallback'], True)
            self.assertIs(props['node.dont-reconnect'], True)
            self.assertIs(props['stream.capture.sink'], False)
            self.assertIn('--latency=480', commands[0])
        finally:
            worker.close()

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_playback_stops_on_pipe_backpressure(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        worker = audio.PipeWorker(process, capture=False, validate=lambda: True)
        try:
            with patch.object(audio, 'PLAYBACK_STALL_SECONDS', .2), self.assertRaises(TimeoutError):
                waiting.until(lambda: worker.write_frame(bytes(1920), time.monotonic_ns() + 20_000_000) and False)
            self.assertLess(process.poll(), 0)
        finally:
            worker.close()

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_a_late_frame_is_dropped_and_the_next_one_plays(self):
        process = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.buffer.read()'],
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        worker = audio.PipeWorker(process, capture=False, validate=lambda: True)
        self.enterContext(still_clock())
        now = audio.time.monotonic_ns()
        try:
            self.assertIs(worker.write_frame(bytes(1920), now - 1), False)
            self.assertIs(worker.write_frame(bytes(1920), now + 20_000_000), True)
            self.assertIsNone(process.poll())
        finally:
            worker.close()

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_a_player_that_stalls_then_reads_again_keeps_playing_whole_samples(self):
        reading, resume = os.pipe()
        received = tempfile.TemporaryFile()
        self.addCleanup(received.close)
        process = subprocess.Popen([sys.executable, '-c',
            'import os, sys\nos.read(int(sys.argv[1]), 1)\n'
            'while block := os.read(0, 65536):\n    os.write(1, block)', str(reading)],
            stdin=subprocess.PIPE, stdout=received, pass_fds=(reading,))
        os.close(reading)
        worker = audio.PipeWorker(process, capture=False, validate=lambda: True)
        frame = bytes((1, 2, 3, 4)) * 480
        self.enterContext(patch.object(audio, 'PLAYBACK_STALL_SECONDS', float('inf')))
        try:
            results = [True]
            while results[-1]:
                results.append(worker.write_frame(frame, time.monotonic_ns() + 20_000_000))
            os.write(resume, b'x')
            waiting.until(lambda: worker.write_frame(frame, time.monotonic_ns() + 20_000_000))
            self.assertIsNone(process.poll())
            process.stdin.close()
            waiting.ended(process)
        finally:
            os.close(resume)
            worker.close()
        received.seek(0)
        heard = received.read()
        self.assertEqual(heard, bytes((1, 2, 3, 4)) * (len(heard) // 4))

    def test_playback_catches_up_with_live_sound_after_a_stall(self):
        worker = object.__new__(audio.PipeWorker)
        worker.capture, worker.pipe, worker._partial = False, Mock(), bytearray()
        self.enterContext(still_clock())
        worker._stalled_at, worker._backlog = audio.time.monotonic(), 60_000
        worker._least_queued, worker._least_until = 0, 0.
        worker._check, worker._lost = Mock(), Mock()
        writes = []
        queued = iter((40_000, 10_000, 1920, 3840))
        with patch.object(audio, '_queued_bytes', side_effect=lambda _pipe: next(queued)), \
                patch.object(audio.select, 'select', return_value=([], [worker.pipe], [])), \
                patch.object(audio.os, 'write', side_effect=lambda _fd, data: writes.append(len(data)) or len(data)):
            heard = [worker.write_frame(bytes(1920), audio.time.monotonic_ns() + 20_000_000) for _ in range(4)]
        self.assertEqual(heard, [False, False, True, True])
        self.assertEqual(writes, [1920, 1920])
        worker._lost.assert_not_called()

    def _play_beside_a_steady_player(self, queued, seconds, *, uneven=0):
        worker = audio.PipeWorker(Mock(stdin=Mock(**{'fileno.return_value': 99})), capture=False,
                                  validate=lambda: True)
        worker._closed.set()
        worker._closed = Mock(**{'is_set.return_value': False})
        worker._check, worker._lost = Mock(), Mock()
        clock, level, levels, played = [100.], [queued], [], []

        def write(_fd, data):
            level[0] += len(data)
            return len(data)

        with patch.object(audio.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(audio.time, 'monotonic_ns', side_effect=lambda: round(clock[0] * 1e9)), \
                patch.object(audio, '_queued_bytes', side_effect=lambda _pipe: level[0]), \
                patch.object(audio.select, 'select', return_value=([], [worker.pipe], [])), \
                patch.object(audio.os, 'write', side_effect=write):
            for step in range(round(seconds * 100)):
                played.append(worker.write_frame(bytes(1920), round(clock[0] * 1e9) + 20_000_000))
                clock[0] += .01
                if step % (uneven or 1) == (uneven or 1) - 1:
                    level[0] = max(0, level[0] - 1920 * (uneven or 1))
                levels.append(level[0])
        worker._lost.assert_not_called()
        return levels, played

    @patch.object(audio.os, 'set_blocking', Mock())
    def test_a_stall_too_short_to_block_a_write_still_catches_up_within_a_second(self):
        levels, played = self._play_beside_a_steady_player(57_600, 3)
        self.assertLessEqual(max(levels[100:]), audio.PLAYBACK_CATCH_UP_BYTES)
        self.assertTrue(all(played[100:]))

    @patch.object(audio.os, 'set_blocking', Mock())
    def test_a_player_that_reads_in_large_blocks_loses_no_sound(self):
        for uneven in (1, 4, 17):
            with self.subTest(uneven=uneven):
                _levels, played = self._play_beside_a_steady_player(3840, 3, uneven=uneven)
                self.assertTrue(all(played))

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_multiple_application_nodes_mix_with_saturation(self):
        workers = []
        self.enterContext(still_clock())
        try:
            for _ in range(2):
                process = subprocess.Popen([sys.executable, '-c',
                    'import os; os.write(1, bytes([48,117])*960)'],
                    stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
                workers.append(audio.PipeWorker(process, capture=True, validate=lambda: True))
            mixed = audio.MixedCapture(workers)
            self.assertEqual(mixed.read_frame(.5)[1], bytes([255, 127]) * 960)
        finally:
            for worker in workers:
                worker.close()

    def test_relink_between_read_and_return_discards_pcm(self):
        process = subprocess.Popen([sys.executable, '-c',
                                    'import os; os.write(1, bytes(1920))'],
                                   stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        checks = iter((True, False))
        worker = audio.PipeWorker(process, capture=True, validate=lambda: next(checks, False))
        self.enterContext(still_clock())
        readable(process)
        try:
            with self.assertRaises(RuntimeError):
                worker.read_frame(.5)
            self.assertIsNotNone(process.poll())
        finally:
            worker.close()

    def test_idle_device_loss_revokes_without_a_pcm_read(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                   stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        lost = audio.threading.Event()
        worker = audio.PipeWorker(process, capture=True, validate=lambda: False,
                                 on_device_lost=lost.set)
        try:
            waiting.happened(lost)
            self.assertIsNotNone(process.poll())
        finally:
            worker.close()

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_capture_timestamp_precedes_the_post_read_graph_query(self):
        process = subprocess.Popen([sys.executable, '-c',
                                    'import os; os.write(1, bytes(1920))'],
                                   stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        consumed = False
        queries = []
        caller = threading.get_ident()
        real_read = os.read

        def read(descriptor, size):
            nonlocal consumed
            chunk = real_read(descriptor, size)
            if descriptor == process.stdout.fileno() and chunk:
                consumed = True
            return chunk

        def validate():
            if consumed and threading.get_ident() == caller:
                queries.append(time.monotonic_ns())
                time.sleep(.02)
            return True

        worker = audio.PipeWorker(process, capture=True, validate=validate)
        try:
            readable(process)
            with patch.object(audio.os, 'read', side_effect=read):
                stamp, _ = worker.read_frame(.5)
            self.assertEqual(len(queries), 1)
            self.assertLessEqual(stamp, queries[0])
            self.assertGreater(time.monotonic_ns() - stamp, 15_000_000)
        finally:
            worker.close()

    def test_one_lost_capture_closes_the_other_mixed_source(self):
        workers = []
        try:
            for valid in (False, True):
                process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                           stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
                workers.append(audio.PipeWorker(process, capture=True, validate=lambda v=valid: v))
            with self.assertRaises(RuntimeError):
                audio.MixedCapture(workers).read_frame(.5)
            self.assertTrue(all(worker.process.poll() is not None for worker in workers))
        finally:
            for worker in workers:
                worker.close()

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_oversized_graph_is_stopped_before_the_child_finishes(self):
        popen = subprocess.Popen
        processes = []

        def start(command, **options):
            processes.append(popen([sys.executable, '-c',
                'import os,time; os.write(1, bytes(4*1024*1024+1)); time.sleep(30)'], **options))
            readable(processes[0])
            return processes[0]

        adapter = audio.PipeWireAdapter()
        self.addCleanup(adapter.close)
        with patch.object(audio.subprocess, 'Popen', side_effect=start), still_clock():
            with self.assertRaisesRegex(ValueError, 'exceeds the supported size'):
                adapter.enumerate_outputs()
        self.assertLess(processes[0].poll(), 0)

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_nonblocking_pipe_read_timeout_and_close_are_bounded(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                   stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        worker = audio.PipeWorker(process, capture=True, validate=lambda: True)
        try:
            with self.assertRaises(TimeoutError):
                worker.read_frame(.025)
        finally:
            worker.close()
        self.assertLess(process.poll(), 0)

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_capture_reads_one_exact_pcm_frame(self):
        process = subprocess.Popen([sys.executable, '-c',
                                    'import os; os.write(1, bytes([12])*1920)'],
                                   stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        worker = audio.PipeWorker(process, capture=True, validate=lambda: True)
        self.enterContext(still_clock())
        try:
            stamp, pcm = worker.read_frame(.5)
            self.assertGreater(stamp, 0)
            self.assertEqual(pcm, bytes([12]) * 1920)
        finally:
            worker.close()

    def test_graph_loss_closes_child_and_calls_revocation(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                   stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        lost = []
        worker = audio.PipeWorker(process, capture=True, validate=lambda: False,
                                 on_device_lost=lambda: lost.append(True))
        with self.assertRaises(RuntimeError):
            worker.read_frame(.2)
        self.assertEqual(lost, [True])
        self.assertIsNotNone(process.poll())

    def test_raw_pcm_option_matches_the_installed_pipewire(self):
        self.addCleanup(audio._recorder_help.cache_clear)
        for text, expected in (('  --target  Set node target', ()), ('  -a, --raw  RAW mode', ('--raw',))):
            audio._recorder_help.cache_clear()
            with patch.object(audio.subprocess, 'run', return_value=Mock(stdout=text)):
                self.assertEqual(audio._raw_options(), expected)

    def test_one_slow_answer_about_raw_sound_is_not_kept(self):
        audio._recorder_help.cache_clear()
        self.addCleanup(audio._recorder_help.cache_clear)
        with patch.object(audio.subprocess, 'run', side_effect=[
                subprocess.TimeoutExpired('pw-record', 2), Mock(stdout='  --target  Set node target')]) as run:
            self.assertEqual([audio._raw_options() for _ in range(3)], [('--raw',), (), ()])
        self.assertEqual(run.call_count, 2)

    def test_an_app_with_many_streams_is_sent(self):
        adapter = audio.PipeWireAdapter(graph_provider=graph)
        streams = [f'pipewire:{number}:tab' for number in range(20)]
        with patch.object(adapter, '_start', side_effect=lambda identity, *_args, **_options: identity):
            self.assertEqual(adapter.capture_program(streams[:5]).workers, streams[:5])
            self.assertEqual(adapter.capture_program(streams).workers, streams[:audio.MAX_PROGRAMME_STREAMS])
            with self.assertRaises(ValueError):
                adapter.capture_program(())

    def test_the_virtual_microphone_keeps_running_with_nothing_recording(self):
        adapter = audio.PipeWireAdapter(graph_provider=graph)
        with patch.object(audio.subprocess, 'Popen', side_effect=OSError('stop here')) as start, \
                patch.object(audio, '_raw_options', return_value=()), self.assertRaises(OSError):
            adapter.playback_mic(audio.VIRTUAL_MIC_ID)
        command = start.call_args.args[0]
        self.assertIs(json.loads(command[command.index('--properties') + 1])['node.always-process'], True)

    @unittest.skipIf(os.name == "nt", "select.select cannot poll anonymous pipes on Windows")
    def test_pipewire_1_0_omits_raw_flag_for_capture_and_playback(self):
        popen = subprocess.Popen
        commands = []
        document = graph()

        def start(command, **options):
            commands.append(command)
            props = json.loads(command[command.index('--properties') + 1])
            is_capture = command[0] == 'pw-record'
            node_id = 10 + len(commands)
            if props.get('media.class') == 'Audio/Source/Virtual':
                document.append(node(node_id, props['node.name'], 110 + len(commands), 'Audio/Source/Virtual'))
            else:
                document.append(node(node_id, props['node.name'], 110 + len(commands),
                                     'Stream/Input/Audio' if is_capture else 'Stream/Output/Audio'))
                document[-1]['info']['props']['target.object'] = '101' if is_capture else '102'
                document.append({'type': 'PipeWire:Interface:Link', 'info': {
                    'state': 'active',
                    'output-node-id': 1 if is_capture else node_id,
                    'input-node-id': node_id if is_capture else 2}})
            script = ('import os,time; os.write(1, bytes(1920)); time.sleep(30)'
                      if is_capture else 'import time; time.sleep(30)')
            return popen([sys.executable, '-c', script], **options)

        adapter = audio.PipeWireAdapter(graph_provider=lambda: document)
        with patch.object(audio, '_raw_options', return_value=()), \
                patch.object(audio.subprocess, 'Popen', side_effect=start):
            capture_worker = adapter.capture(('pipewire:101:music',))
            playback_worker = adapter.playback('pipewire:102:headphones')
            mic_worker = adapter.playback_mic(audio.VIRTUAL_MIC_ID)
        try:
            self.assertEqual(len(commands), 3)
            for command in commands:
                self.assertNotIn('--raw', command)
        finally:
            capture_worker.close()
            playback_worker.close()
            mic_worker.close()

    def test_a_slow_update_is_tolerated_for_discovery_but_not_for_a_live_stream(self):
        adapter = audio.PipeWireAdapter(defer_setup=True)
        with patch.object(audio, 'flatpak_pipewire_available', return_value=True), \
                patch.object(audio.subprocess, 'Popen'), \
                patch.object(audio, 'GraphMonitor') as monitor:
            monitor.return_value._lock, monitor.return_value._objects = threading.Lock(), {}
            adapter._document()
            self.assertEqual(monitor.call_args.kwargs, dict(update_seconds=.5))
        process = Mock()
        with patch.object(audio.os, 'set_blocking', create=True):
            self.assertEqual(audio.GraphMonitor(process, None)._update_seconds, .05)


if __name__ == '__main__':
    unittest.main()
