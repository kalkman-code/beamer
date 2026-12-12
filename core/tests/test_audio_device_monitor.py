"""Device discovery uses one owned notification pipe, with no media or real device access."""

import json
import os
import threading
import unittest
from unittest.mock import Mock, patch

from core.audio_macos import MacAudioAdapter
from core.audio_windows import WindowsAudioAdapter


class DeviceMonitorTests(unittest.TestCase):
    def process(self):
        read_fd, write_fd = os.pipe()
        writer = os.fdopen(write_fd, 'wb', buffering=0)
        self._writer, self.write_fd = writer, write_fd
        process = Mock()
        process.stdout = os.fdopen(read_fd, 'rb', buffering=0)
        process.stdin = Mock()
        process.poll.return_value = None
        def finish(*_args, **_kwargs):
            writer.close()
            if self._writer is writer:
                self.write_fd = None
            process.poll.return_value = 0
            return 0
        process.wait.side_effect = finish
        process.terminate.side_effect = finish
        self.addCleanup(finish)
        return process

    def publish(self, values):
        os.write(self.write_fd, json.dumps(values).encode() + b'\n')

    def test_mac_permission_preflight_is_silent_and_independent_of_manual_sources(self):
        from core.audio_macos import MacAudioAdapter
        adapter = MacAudioAdapter(helper='synthetic-audio', supported=True)
        outputs = [dict(id='phones', name='Headphones', available=True, default=True, input_streams=0)]
        with patch.object(adapter, 'enumerate_outputs', return_value=outputs), \
                patch('core.audio_macos.subprocess.run') as probe, \
                patch.object(adapter, '_worker') as worker:
            probe.side_effect = lambda args, **_: Mock(stdout={
                'mic-preflight': b'ready\n', 'system-audio-preflight': b'denied\n',
            }[args[1]])
            self.assertEqual(adapter.snapshot()['mic_permission'], 'not_determined')
            probe.assert_not_called()
            self.assertEqual(adapter.snapshot_automatic('controller')['mic_permission'], 'ready')
            state = adapter.snapshot_automatic('controlled')
            self.assertEqual(state['permission'], 'not_determined')
            self.assertEqual(state['automatic_permission'], 'denied')
            worker.assert_not_called()
            self.assertEqual(adapter.sources, ())

    def test_mac_automatic_permission_does_not_change_manual_capture_selection(self):
        from core.audio_macos import MacAudioAdapter
        adapter = MacAudioAdapter(helper='synthetic-audio', supported=True)
        adapter.set_sources((42,))
        with patch.object(adapter, '_worker') as worker:
            self.assertTrue(adapter.request_automatic_permission('send', 'phones'))
            worker.assert_called_once_with(['system-audio-permission'], startup_timeout=60.0)
            worker.return_value.close.assert_called_once_with()
        self.assertEqual(adapter.sources, (42,))
        self.assertEqual(adapter.permission, 'not_determined')

    def test_add_remove_and_sixty_seconds_of_snapshots_launch_one_monitor(self):
        for platform in ('windows', 'macos'):
            with self.subTest(platform=platform):
                process = self.process()
                changed = threading.Event()
                adapter = (WindowsAudioAdapter(helper='synthetic-audio') if platform == 'windows'
                           else MacAudioAdapter(helper='synthetic-audio', supported=True))
                if platform == 'windows':
                    adapter._available = lambda: True
                self.addCleanup(adapter.close)
                phones = dict(id='phones', name='Headphones', available=True)
                with patch('core.audio_devices.subprocess.Popen', return_value=process) as launch, \
                        patch('core.audio_devices.subprocess.run') as one_shot:
                    self.publish([phones])
                    adapter.set_outputs_changed(changed.set)
                    self.assertEqual(adapter.snapshot()['outputs'][0]['id'], 'phones')
                    self.assertTrue(changed.wait(1))
                    changed.clear()
                    self.publish([])
                    self.assertTrue(changed.wait(1), 'device removal wakes the service')
                    self.assertEqual(adapter.snapshot()['outputs'], [])
                    changed.clear()
                    self.publish([phones])
                    self.assertTrue(changed.wait(1), 'device addition wakes the service')
                    self.assertEqual(adapter.snapshot()['outputs'][0]['id'], 'phones')
                    with patch('time.monotonic') as clock:
                        for tick in range(121):
                            clock.return_value = 1000 + tick * .5
                            self.assertEqual(adapter.snapshot()['outputs'][0]['id'], 'phones')
                    launch.assert_called_once()
                    self.assertEqual(launch.call_args.args[0], ['synthetic-audio', 'outputs-watch'])
                    one_shot.assert_not_called()
                    adapter.close()
                    adapter.close()
                    self.assertEqual(adapter.snapshot()['outputs'], [])

    def test_failed_monitor_does_not_respawn_on_every_snapshot(self):
        adapter = MacAudioAdapter(helper='missing-audio', supported=True)
        self.addCleanup(adapter.close)
        with patch('core.audio_devices.subprocess.Popen', side_effect=OSError('missing')) as launch, \
                patch('time.monotonic', return_value=1000):
            for _ in range(121):
                self.assertEqual(adapter.snapshot()['outputs'], [])
            launch.assert_called_once()

    def test_automatic_defaults_follow_input_only_notifications_and_reject_loopback(self):
        phones = dict(id='phones', name='Headphones', available=True, input_streams=0, default=True)
        alternate = dict(id='alternate', name='Other mic', available=True, default=False)
        for platform, rejected in (('windows', 'Stereo Mix (Realtek)'), ('macos', 'BlackHole 2ch')):
            with self.subTest(platform=platform):
                process = self.process()
                changed = threading.Event()
                adapter = (WindowsAudioAdapter(helper='synthetic-audio') if platform == 'windows'
                           else MacAudioAdapter(helper='synthetic-audio', supported=True))
                if platform == 'windows':
                    adapter._available = lambda: True
                self.addCleanup(adapter.close)
                adapter.set_outputs_changed(changed.set)
                mic = dict(id='mic', name='Microphone', available=True, default=True)
                with patch('core.audio_devices.subprocess.Popen', return_value=process) as launch, \
                        patch('core.audio_macos.subprocess.run', return_value=Mock(stdout=b'ready')):
                    self.publish(dict(outputs=[phones], inputs=[mic, alternate]))
                    state = adapter.snapshot_automatic('controller')
                    self.assertEqual(state['default_mic'], 'mic')
                    self.assertEqual(state['default_output'], 'phones')
                    self.assertTrue(changed.wait(1))
                    changed.clear()
                    self.publish(dict(outputs=[phones], inputs=[dict(mic, name=rejected), alternate]))
                    self.assertTrue(changed.wait(1))
                    self.assertEqual(adapter.snapshot_automatic('controller')['default_mic'], '')
                    self.assertEqual(adapter.snapshot_automatic('controller')['default_output'], 'phones')
                    if platform == 'macos':
                        changed.clear()
                        blackhole = dict(phones, id='blackhole', name='BlackHole 2ch',
                                         virtual=True, default=False, input_streams=1)
                        playback_only = dict(blackhole, id='playback-only', input_streams=0)
                        self.publish(dict(outputs=[phones, blackhole, playback_only], inputs=[mic]))
                        self.assertTrue(changed.wait(1))
                        state = adapter.snapshot_automatic('controlled')
                        self.assertEqual(state['virtual_mic_output'], 'blackhole')
                        self.assertEqual(state['sound_capture_endpoint'], 'phones')
                    launch.assert_called_once()
                    adapter.close()

    def test_windows_requires_one_paired_cable_and_uses_the_recording_name(self):
        process = self.process()
        adapter = WindowsAudioAdapter(helper='synthetic-audio')
        adapter._available = lambda: True
        self.addCleanup(adapter.close)
        changed = threading.Event()
        adapter.set_outputs_changed(changed.set)
        render = dict(id='render', name='Cable sent from Beamer', available=True, default=True,
                      interface_name='VB-Audio Virtual Cable', container_id='container-a')
        recording = dict(render, id='recording', name='Cable in call app')
        with patch('core.audio_devices.subprocess.Popen', return_value=process):
            for outputs, inputs, expected in (
                    ([render], [], ''),
                    ([render], [dict(recording, interface_name='VB-Audio Cable A')], ''),
                    ([render], [dict(recording, container_id='container-b')], ''),
                    ([render, dict(render, id='second')], [recording], ''),
                    ([render], [recording], 'render')):
                changed.clear()
                self.publish(dict(outputs=outputs, inputs=inputs))
                adapter.enumerate_outputs()
                self.assertTrue(changed.wait(1))
                state = adapter.snapshot_automatic('controlled')
                self.assertEqual(state['virtual_mic_output'], expected)
                self.assertEqual(state['virtual_mic_input_name'], 'Cable in call app' if expected else '')
                self.assertEqual(state['mic_playback_available'], bool(expected))
                controller = adapter.snapshot_automatic('controller')
                self.assertEqual(controller['default_mic'], '')
                self.assertEqual(controller['default_output'], '')

    def test_reader_start_failure_reaps_child_and_obeys_retry_backoff(self):
        process = self.process()
        adapter = MacAudioAdapter(helper='synthetic-audio', supported=True)
        self.addCleanup(adapter.close)
        with patch('core.audio_devices.subprocess.Popen', return_value=process) as launch, \
                patch('core.audio_devices.threading.Thread.start', side_effect=RuntimeError('synthetic thread failure')), \
                patch('time.monotonic', return_value=1000):
            for _ in range(121):
                self.assertEqual(adapter.snapshot()['outputs'], [])
            launch.assert_called_once()
            process.wait.assert_called_once()
            self.assertTrue(process.stdout.closed)
            self.assertIn('synthetic thread failure', adapter._output_monitor.error)

    @unittest.skipIf(os.name == 'nt', 'select.select cannot poll anonymous pipes on Windows')
    def test_pipewire_add_remove_and_sixty_seconds_launch_one_monitor(self):
        from core.audio_linux import PipeWireAdapter
        from core.tests.test_audio_linux import graph, node
        process = self.process()
        adapter = PipeWireAdapter()
        self.addCleanup(adapter.close)
        with patch('core.audio_linux.subprocess.Popen', return_value=process) as launch, \
                patch('core.audio_linux.shutil.which', return_value='/synthetic/tool'):
            os.write(self.write_fd, json.dumps(graph()).encode())
            self.assertEqual(adapter.snapshot()['outputs'][0]['id'], 'pipewire:102:headphones')
            os.write(self.write_fd, b'[{"id":2,"info":null}]')
            self.assertEqual(adapter.snapshot()['outputs'], [])
            os.write(self.write_fd, json.dumps([node(2, 'speakers', 202, 'Audio/Sink')]).encode())
            self.assertEqual(adapter.snapshot()['outputs'][0]['id'], 'pipewire:202:speakers')
            for tick in range(121):
                with patch('time.monotonic', return_value=1000 + tick * .5):
                    self.assertEqual(adapter.snapshot()['outputs'][0]['id'], 'pipewire:202:speakers')
            os.write(self.write_fd, b'[{"id":2,"info":{"props":{"media.class":"Audio/Sink"}}}]')
            self.assertEqual(adapter.snapshot()['outputs'], [],
                             'a replacement property dictionary must drop removed identities')
            launch.assert_called_once_with(['pw-dump', '--monitor', '--no-colors'],
                stdin=-3, stdout=-1, stderr=-3)

    def test_malformed_or_closed_notification_pipe_invalidates_cached_outputs(self):
        from core.audio_devices import OutputMonitor
        for ending in (b'not json\n', b'[{"id":"duplicate","name":"One","available":true},'
                       b'{"id":"duplicate","name":"Two","available":true}]\n', None):
            with self.subTest(ending=ending):
                process = self.process()
                changed = threading.Event()
                with patch('core.audio_devices.subprocess.Popen', return_value=process) as launch:
                    self.publish([dict(id='phones', name='Headphones', available=True)])
                    monitor = OutputMonitor(['synthetic-audio'], on_change=changed.set)
                    self.addCleanup(monitor.close)
                    self.assertEqual(monitor.snapshot()[0]['id'], 'phones')
                    self.assertTrue(changed.wait(1))
                    changed.clear()
                    if ending is None:
                        process.wait()
                    else:
                        os.write(self.write_fd, ending)
                    self.assertTrue(changed.wait(1))
                    self.assertEqual(monitor.snapshot(), [])
                    self.assertTrue(monitor.error)
                    self.assertEqual(launch.call_count, 1)
                    monitor.close()

    def test_startup_timeout_reaps_monitor_and_later_snapshots_do_not_wait_again(self):
        from core.audio_devices import OutputMonitor
        process = self.process()
        with patch('core.audio_devices.subprocess.Popen', return_value=process):
            monitor = OutputMonitor(['synthetic-audio'])
            self.addCleanup(monitor.close)
            with patch.object(monitor._ready, 'wait', return_value=False):
                self.assertEqual(monitor.snapshot(), [])
            self.assertTrue(monitor.failed)
            self.assertTrue(monitor._ready.is_set())
            process.wait.assert_called_once()
            self.assertTrue(process.stdout.closed)
            self.assertEqual(monitor.snapshot(), [])

    def test_failed_monitor_retries_after_backoff_and_recovers_devices(self):
        for platform in ('windows', 'macos'):
            with self.subTest(platform=platform):
                process = self.process()
                phones = dict(id='phones', name='Headphones', available=True)
                self.publish([phones])
                adapter = (WindowsAudioAdapter(helper='synthetic-audio') if platform == 'windows'
                           else MacAudioAdapter(helper='synthetic-audio', supported=True))
                if platform == 'windows':
                    adapter._available = lambda: True
                self.addCleanup(adapter.close)
                with patch('core.audio_devices.subprocess.Popen', side_effect=[OSError('temporarily missing'), process]) as launch, \
                        patch('time.monotonic', return_value=1000) as clock:
                    self.assertEqual(adapter.snapshot()['outputs'], [])
                    clock.return_value = 1029
                    self.assertEqual(adapter.snapshot()['outputs'], [])
                    self.assertEqual(launch.call_count, 1)
                    clock.return_value = 1030
                    self.assertEqual(adapter.snapshot()['outputs'], [phones])
                    self.assertEqual(launch.call_count, 2)
                    adapter.close()

    @unittest.skipIf(os.name == 'nt', 'select.select cannot poll anonymous pipes on Windows')
    def test_pipewire_failure_retries_after_backoff_and_recovers_devices(self):
        from core.audio_linux import PipeWireAdapter
        from core.tests.test_audio_linux import graph
        process = self.process()
        self.publish(graph())
        adapter = PipeWireAdapter()
        self.addCleanup(adapter.close)
        with patch('core.audio_linux.subprocess.Popen', side_effect=[OSError('temporarily missing'), process]) as launch, \
                patch('time.monotonic', return_value=1000) as clock:
            self.assertEqual(adapter.snapshot()['outputs'], ())
            clock.return_value = 1029
            self.assertEqual(adapter.snapshot()['outputs'], ())
            self.assertEqual(launch.call_count, 1)
            clock.return_value = 1030
            self.assertEqual(adapter.snapshot()['outputs'][0]['id'], 'pipewire:102:headphones')
            self.assertEqual(launch.call_count, 2)


if __name__ == '__main__':
    unittest.main()
