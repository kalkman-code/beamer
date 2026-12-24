"""Device discovery uses one owned notification pipe, with no media or real device access."""

import json
import os
from pathlib import Path
import plistlib
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from core.audio_macos import MacAudioAdapter
from core.audio_windows import WindowsAudioAdapter
from core.tests import waiting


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

    def test_mac_system_audio_preflight_logs_first_and_changed_states_with_app_context(self):
        with tempfile.TemporaryDirectory() as bundle_dir:
            contents = Path(bundle_dir) / 'Beamer.app' / 'Contents'
            resources = contents / 'Resources'
            resources.mkdir(parents=True)
            (contents / 'Info.plist').write_bytes(plistlib.dumps({
                'CFBundleIdentifier': 'uk.co.kalkman.beamer',
                'CFBundleVersion': '12757',
            }))
            with patch.dict(os.environ, {'RESOURCEPATH': str(resources)}):
                adapter = MacAudioAdapter(helper='synthetic-audio', supported=True)
        now = [100.0]
        helper_state = [b'not_determined\n']
        with patch('core.audio_macos.time.monotonic', side_effect=lambda: now[0]), \
                patch('core.audio_macos.subprocess.run',
                      side_effect=lambda *_args, **_kwargs: Mock(stdout=helper_state[0])) as probe, \
                patch.object(adapter, '_worker') as worker, \
                self.assertLogs('core.audio_macos', level='INFO') as captured:
            self.assertEqual(adapter.system_audio_permission(), 'not_determined')
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(len(captured.output), 1)
            self.assertIn('system-audio-preflight', captured.output[0])
            self.assertIn('state=not_determined', captured.output[0])
            self.assertIn('app=Beamer', captured.output[0])
            self.assertIn('build=12757', captured.output[0])
            self.assertIn(f'pid={os.getpid()}', captured.output[0])

            # Within the two-second cache window: cached result returned, no new probe or log.
            now[0] = 100.5
            self.assertEqual(adapter.system_audio_permission(), 'not_determined')
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(len(captured.output), 1)

            # After cache expiry: helper re-runs, but repeated identical state is suppressed.
            now[0] = 103.0
            self.assertEqual(adapter.system_audio_permission(), 'not_determined')
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(len(captured.output), 1)

            # Completing a permission request invalidates the cache even within two seconds.
            now[0] = 103.5
            helper_state[0] = b'ready\n'
            self.assertTrue(adapter.request_automatic_permission('send', ''))
            worker.assert_called_once_with(['system-audio-permission'], startup_timeout=60.0)
            worker.return_value.close.assert_called_once_with()

            now[0] = 103.6
            self.assertEqual(adapter.system_audio_permission(), 'ready')
            self.assertEqual(probe.call_count, 3)
            self.assertEqual(len(captured.output), 2)
            self.assertIn('system-audio-preflight', captured.output[1])
            self.assertIn('state=ready', captured.output[1])
            self.assertIn('app=Beamer', captured.output[1])
            self.assertIn('build=12757', captured.output[1])
            self.assertIn(f'pid={os.getpid()}', captured.output[1])

            # Subsequent cached and post-expiry identical ready observations stay silent.
            now[0] = 104.0
            self.assertEqual(adapter.system_audio_permission(), 'ready')
            self.assertEqual(probe.call_count, 3)
            now[0] = 107.0
            self.assertEqual(adapter.system_audio_permission(), 'ready')
            self.assertEqual(probe.call_count, 4)
            self.assertEqual(len(captured.output), 2)

    def test_mac_system_audio_preflight_validates_state_and_invalidates_cache_on_failed_request(self):
        env_without_resource = {k: v for k, v in os.environ.items() if k != 'RESOURCEPATH'}
        with patch.dict(os.environ, env_without_resource, clear=True):
            adapter = MacAudioAdapter(helper='synthetic-audio', supported=True)
        now = [200.0]
        responses = {
            'system-audio-preflight': b'unexpected-raw-output\n',
            'mic-preflight': b'ready\n',
        }
        with patch('core.audio_macos.time.monotonic', side_effect=lambda: now[0]), \
                patch('core.audio_macos.subprocess.run',
                      side_effect=lambda args, **_kwargs: Mock(stdout=responses[args[1]])) as probe, \
                patch.object(adapter, '_worker', side_effect=OSError('cancelled')), \
                self.assertLogs('core.audio_macos', level='INFO') as captured:
            self.assertEqual(adapter.system_audio_permission(), 'unavailable')
            self.assertEqual(adapter.mic_permission_status(), 'ready')
            self.assertEqual(len(captured.output), 1)
            self.assertIn('state=unavailable', captured.output[0])
            self.assertNotIn('unexpected-raw-output', captured.output[0])
            self.assertIn('app=Beamer', captured.output[0])
            self.assertIn('build=dev', captured.output[0])
            self.assertIn(f'pid={os.getpid()}', captured.output[0])

            # Even a failed request clears the cached preflight entry immediately.
            now[0] = 200.2
            responses['system-audio-preflight'] = b'denied\n'
            self.assertFalse(adapter.request_automatic_permission('send', ''))
            now[0] = 200.3
            self.assertEqual(adapter.system_audio_permission(), 'denied')
            self.assertEqual(probe.call_count, 3)
            self.assertEqual(len(captured.output), 2)
            self.assertIn('state=denied', captured.output[1])

    def test_mac_system_audio_inflight_preflight_does_not_overwrite_request_invalidation(self):
        adapter = MacAudioAdapter(helper='synthetic-audio', supported=True, app_build='12758')
        now = [300.0]
        calls = [0]

        def run_probe(_args, **_kwargs):
            calls[0] += 1
            if calls[0] == 1:
                # A request completes while this earlier preflight is still running.
                self.assertTrue(adapter.request_automatic_permission('send', ''))
                return Mock(stdout=b'not_determined\n')
            return Mock(stdout=b'ready\n')

        with patch('core.audio_macos.time.monotonic', side_effect=lambda: now[0]), \
                patch('core.audio_macos.subprocess.run', side_effect=run_probe), \
                patch.object(adapter, '_worker'), \
                self.assertLogs('core.audio_macos', level='INFO') as captured:
            self.assertEqual(adapter.system_audio_permission(), 'not_determined')
            # Because the request completed mid-probe, the stale value was not cached or logged.
            now[0] = 300.1
            self.assertEqual(adapter.system_audio_permission(), 'ready')
            self.assertEqual(calls[0], 2)
            self.assertEqual(len(captured.output), 1)
            self.assertIn('state=ready', captured.output[0])
            self.assertIn('build=12758', captured.output[0])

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
                    self.assertTrue(waiting.happened(changed))
                    changed.clear()
                    self.publish([])
                    self.assertTrue(waiting.happened(changed), 'device removal wakes the service')
                    self.assertEqual(adapter.snapshot()['outputs'], [])
                    changed.clear()
                    self.publish([phones])
                    self.assertTrue(waiting.happened(changed), 'device addition wakes the service')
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
                    self.assertTrue(waiting.happened(changed))
                    changed.clear()
                    self.publish(dict(outputs=[phones], inputs=[dict(mic, name=rejected), alternate]))
                    self.assertTrue(waiting.happened(changed))
                    self.assertEqual(adapter.snapshot_automatic('controller')['default_mic'], '')
                    self.assertEqual(adapter.snapshot_automatic('controller')['default_output'], 'phones')
                    if platform == 'macos':
                        changed.clear()
                        blackhole = dict(phones, id='blackhole', name='BlackHole 2ch',
                                         virtual=True, default=False, input_streams=1)
                        playback_only = dict(blackhole, id='playback-only', input_streams=0)
                        self.publish(dict(outputs=[phones, blackhole, playback_only], inputs=[mic]))
                        self.assertTrue(waiting.happened(changed))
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
                self.assertTrue(waiting.happened(changed))
                state = adapter.snapshot_automatic('controlled')
                self.assertEqual(state['virtual_mic_output'], expected)
                self.assertEqual(state['virtual_mic_input_name'], 'Cable in call app' if expected else '')
                self.assertEqual(state['mic_playback_available'], bool(expected))
                controller = adapter.snapshot_automatic('controller')
                self.assertEqual(controller['default_mic'], '')
                self.assertEqual(controller['default_output'], '')

    def test_windows_vb_cable_16ch_render_keeps_the_stereo_pair(self):
        # VB-Cable releases ship "CABLE In 16ch" next to "CABLE Input", both feeding "CABLE Output".
        process = self.process()
        adapter = WindowsAudioAdapter(helper='synthetic-audio')
        adapter._available = lambda: True
        self.addCleanup(adapter.close)
        changed = threading.Event()
        adapter.set_outputs_changed(changed.set)
        cable = dict(available=True, interface_name='VB-Audio Virtual Cable',
                     container_id='{0A1B2C3D-0000-0000-0000-000000000001}')
        stereo = dict(cable, id='{0.0.0.00000000}.{stereo}', name='CABLE Input', default=True)
        sixteen = dict(cable, id='{0.0.0.00000000}.{sixteen}', name='CABLE In 16ch', default=False)
        recording = dict(cable, id='{0.0.1.00000000}.{output}', name='CABLE Output', default=False)
        other = dict(available=True, interface_name='VB-Audio Cable A', container_id='container-other')
        with patch('core.audio_devices.subprocess.Popen', return_value=process):
            for outputs, inputs, expected in (
                    ([stereo, sixteen], [recording], stereo['id']),
                    ([sixteen, stereo], [recording], stereo['id']),
                    ([sixteen], [recording], sixteen['id']),
                    # Renamed endpoints carry no layout marker: still ambiguous.
                    ([stereo, dict(sixteen, name='CABLE Input')], [recording], ''),
                    # Two 16ch renders tie as well.
                    ([sixteen, dict(sixteen, id='second', name='CABLE In 16ch #2')], [recording], ''),
                    # Two cable products both paired stay ambiguous.
                    ([stereo, sixteen, dict(other, id='a-in', name='CABLE-A Input')],
                     [recording, dict(other, id='a-out', name='CABLE-A Output')], '')):
                changed.clear()
                self.publish(dict(outputs=outputs, inputs=inputs))
                adapter.enumerate_outputs()
                self.assertTrue(waiting.happened(changed))
                state = adapter.snapshot_automatic('controlled')
                self.assertEqual(state['virtual_mic_output'], expected)
                self.assertEqual(state['virtual_mic_input'], recording['id'] if expected else '')
                self.assertEqual(state['virtual_mic_input_name'], 'CABLE Output' if expected else '')
                self.assertEqual(state['mic_playback_available'], bool(expected))
                # Virtual cables never become the automatic playback or microphone device.
                controller = adapter.snapshot_automatic('controller')
                self.assertEqual(controller['default_output'], '')
                self.assertEqual(controller['default_mic'], '')

    def test_windows_virtual_default_falls_back_to_physical_output_not_virtual_cable(self):
        process = self.process()
        adapter = WindowsAudioAdapter(helper='synthetic-audio')
        adapter._available = lambda: True
        self.addCleanup(adapter.close)
        changed = threading.Event()
        adapter.set_outputs_changed(changed.set)
        cable = dict(available=True, interface_name='VB-Audio Virtual Cable',
                     container_id='{0A1B2C3D-0000-0000-0000-000000000001}')
        cable_in = dict(cable, id='cable-in', name='CABLE Input', default=True)
        cable_16ch = dict(cable, id='cable-16ch', name='CABLE In 16ch', default=False)
        cable_out = dict(cable, id='cable-out', name='CABLE Output', default=True)
        rog = dict(id='rog', name='ROG PG348Q', available=True, default=False,
                   interface_name='NVIDIA High Definition Audio')
        arctis = dict(id='arctis', name='Arctis Nova Pro Wireless', available=True, default=False,
                      interface_name='Arctis Nova Pro Wireless')
        usb_mic = dict(id='usb-mic', name='USB Mic', available=True, default=False)
        with patch('core.audio_devices.subprocess.Popen', return_value=process):
            # When VB-Cable is the Windows default render endpoint, pick a deterministic
            # physical render endpoint (independent of enumeration order) without guessing a mic.
            for outputs in ([rog, arctis, cable_16ch, cable_in], [cable_in, cable_16ch, arctis, rog]):
                changed.clear()
                self.publish(dict(outputs=outputs, inputs=[cable_out, usb_mic]))
                adapter.enumerate_outputs()
                self.assertTrue(waiting.happened(changed))
                self.assertEqual(adapter.snapshot()['default_output'], 'arctis')
                controller = adapter.snapshot_automatic('controller')
                self.assertEqual(controller['default_output'], 'arctis')
                self.assertEqual(controller['default_mic'], '')
                controlled = adapter.snapshot_automatic('controlled')
                self.assertEqual(controlled['virtual_mic_output'], 'cable-in')
            # Once a physical output becomes the Windows default, that default wins.
            changed.clear()
            self.publish(dict(outputs=[dict(rog, default=True), arctis, dict(cable_in, default=False), cable_16ch],
                              inputs=[cable_out, usb_mic]))
            self.assertTrue(waiting.happened(changed))
            self.assertEqual(adapter.snapshot()['default_output'], 'rog')
            self.assertEqual(adapter.snapshot_automatic('controller')['default_output'], 'rog')
            # With no physical outputs left, never fall back to the virtual cable.
            changed.clear()
            self.publish(dict(outputs=[cable_in, cable_16ch], inputs=[cable_out, usb_mic]))
            self.assertTrue(waiting.happened(changed))
            self.assertEqual(adapter.snapshot()['default_output'], '')
            self.assertEqual(adapter.snapshot_automatic('controller')['default_output'], '')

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
                    self.assertTrue(waiting.happened(changed))
                    changed.clear()
                    if ending is None:
                        process.wait()
                    else:
                        os.write(self.write_fd, ending)
                    self.assertTrue(waiting.happened(changed))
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
            clock.return_value = 1000.5
            self.assertEqual(adapter.snapshot()['outputs'], ())
            self.assertEqual(launch.call_count, 1)
            clock.return_value = 1001
            self.assertEqual(adapter.snapshot()['outputs'][0]['id'], 'pipewire:102:headphones')
            self.assertEqual(launch.call_count, 2)

    def test_pipewire_that_stays_away_is_tried_less_and_less_often(self):
        from core.audio_linux import PipeWireAdapter
        adapter = PipeWireAdapter()
        self.addCleanup(adapter.close)
        tries = []
        with patch('core.audio_linux.subprocess.Popen', side_effect=OSError('temporarily missing')) as launch, \
                patch('time.monotonic', return_value=1000) as clock:
            for second in range(0, 125):
                clock.return_value = 1000 + second
                before = launch.call_count
                adapter.snapshot()
                tries += [second] * (launch.call_count - before)
        self.assertEqual(tries, [0, 1, 3, 7, 15, 31, 61, 91, 121])


if __name__ == '__main__':
    unittest.main()
