"""Direct diagnostic callers must release persistent discovery without running media."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

# The probe scripts import their siblings by bare name (`from service_probe import ...`), as they do
# when run from tools/audio_follow. Appended, not prepended, so it can only satisfy imports that
# would otherwise fail and never shadow an app module.
_AUDIO_FOLLOW = str(Path(__file__).resolve().parents[2] / 'tools' / 'audio_follow')
if _AUDIO_FOLLOW not in sys.path:
    sys.path.append(_AUDIO_FOLLOW)


class DiscoveryCleanupTests(unittest.TestCase):
    def test_mac_probe_accepts_the_service_activity_snapshot_contract(self):
        import service_probe
        from core.audio_macos import MacAudioAdapter
        adapter = service_probe.MacProbeAdapter('synthetic-only', 'phones')
        self.addCleanup(adapter.close)
        with patch.object(MacAudioAdapter, 'snapshot', return_value=dict(route=(), permission='unavailable')) as snapshot:
            self.assertEqual(adapter.snapshot(active=False)['route'], ())
        snapshot.assert_called_once_with(active=False)

    def test_windows_probe_closes_discovery_when_output_selection_fails(self):
        from tools.audio_follow import windows_playback_probe as probe
        adapter = Mock()
        adapter.enumerate_outputs.return_value = []
        with patch.object(probe, 'Opus'), \
                patch('core.audio_windows.WindowsAudioAdapter', return_value=adapter), \
                self.assertRaisesRegex(RuntimeError, 'No active native output'):
            probe.run(0, helper='synthetic-only')
        adapter.close.assert_called_once()

    def test_windows_probe_closes_discovery_after_success_or_hub_start_failure(self):
        from tools.audio_follow import windows_playback_probe as probe
        for failure in (None, OSError('synthetic hub failure')):
            with self.subTest(failure=failure):
                adapter = Mock()
                adapter.enumerate_outputs.return_value = [dict(id='phones')]
                player = adapter.playback.return_value
                player._stderr = b'{"submitted_frames":0}\n'
                hub = MagicMock()
                hub.start.side_effect = failure
                hub.submission_count = 0
                with patch.object(probe, 'Opus'), patch.object(probe, 'PlaybackHub', return_value=hub), \
                        patch('core.audio_windows.WindowsAudioAdapter', return_value=adapter), \
                        patch.object(probe.time, 'sleep'), \
                        patch.object(probe.time, 'monotonic', side_effect=[1000, 1001]):
                    if failure:
                        with self.assertRaisesRegex(OSError, 'synthetic hub failure'):
                            probe.run(0, helper='synthetic-only')
                    else:
                        probe.run(0, helper='synthetic-only')
                hub.close.assert_called_once()
                adapter.close.assert_called_once()

    @unittest.skipIf(os.name == 'nt', 'Linux diagnostics use the Unix resource module')
    def test_linux_tone_closes_its_temporary_discovery_adapter(self):
        from tools.audio_follow import linux_adapter_probe as probe
        adapter = Mock()
        adapter.enumerate_sources.return_value = [dict(id='pipewire:1:beamer.audwire.synthetic.fixture')]
        process = Mock()
        process.poll.return_value = None
        with patch.object(probe.sys, 'platform', 'linux'), \
                patch.object(probe.uuid, 'uuid4', return_value=Mock(hex='fixture')), \
                patch.object(probe, 'PipeWireAdapter', return_value=adapter), \
                patch.object(probe.subprocess, 'Popen', return_value=process), \
                patch.object(probe.threading, 'Thread'), patch.object(probe, '_stop_process'):
            tone = probe.OwnedTone(1)
            adapter.close.assert_called_once()
            tone.close()

    @unittest.skipIf(os.name == 'nt', 'Linux diagnostics use the Unix resource module')
    def test_linux_probe_closes_discovery_when_capture_setup_fails(self):
        from tools.audio_follow import linux_adapter_probe as probe
        adapter = Mock()
        adapter.capture.side_effect = OSError('synthetic capture failure')
        with patch.object(probe.sys, 'platform', 'linux'), \
                patch.object(probe, 'PipeWireAdapter', return_value=adapter), \
                patch.object(probe, 'OwnedTone') as tone, \
                self.assertRaisesRegex(OSError, 'synthetic capture failure'):
            probe.run(1)
        tone.return_value.close.assert_called_once()
        adapter.close.assert_called_once()

    def test_picker_cli_closes_discovery_on_success_and_query_failure(self):
        from tools.audio_follow import list_apps
        for failure in (None, OSError('synthetic query failure')):
            with self.subTest(failure=failure):
                adapter = Mock()
                adapter.enumerate_sources.return_value = []
                adapter.enumerate_sources.side_effect = failure
                with patch.object(list_apps.sys, 'platform', 'linux'), \
                        patch('core.audio_linux.PipeWireAdapter', return_value=adapter), \
                        redirect_stdout(io.StringIO()):
                    if failure:
                        with self.assertRaisesRegex(OSError, 'synthetic query failure'):
                            list_apps.main()
                    else:
                        list_apps.main()
                adapter.close.assert_called_once()

    @unittest.skipIf(os.name == 'nt', 'Linux diagnostics use the Unix resource module')
    def test_network_probe_closes_discovery_when_selection_is_cancelled(self):
        import service_probe
        adapter = Mock()
        service = Mock()
        service.select_sources.return_value = False
        connection = Mock()
        args = SimpleNamespace(mode='send-linux', host='127.0.0.1', port=12345, seconds=1)
        with patch.object(service_probe.socket, 'create_connection', return_value=connection), \
                patch('linux_adapter_probe.OwnedTone') as tone, \
                patch('core.audio_linux.PipeWireAdapter', return_value=adapter), \
                patch.object(service_probe, 'AudioService', return_value=service), \
                self.assertRaisesRegex(RuntimeError, 'selection was cancelled'):
            service_probe.network(args)
        service.close.assert_called_once()
        adapter.close.assert_called_once()
        tone.return_value.close.assert_called_once()
        connection.close.assert_called_once()

    def test_silent_receiver_closes_discovery_when_no_output_exists(self):
        import silent_service_probe
        adapter = Mock()
        adapter.enumerate_outputs.return_value = []
        args = SimpleNamespace(mode='receive', helper='synthetic-only', trace=False)
        with patch('core.audio_windows.WindowsAudioAdapter', return_value=adapter), \
                self.assertRaisesRegex(RuntimeError, 'No active Windows output'):
            silent_service_probe.run(args)
        adapter.close.assert_called_once()

    def test_silent_receiver_closes_discovery_when_peer_admission_times_out(self):
        import silent_service_probe
        adapter = Mock()
        adapter.enumerate_outputs.return_value = [dict(id='phones')]
        service = Mock()
        listener = Mock()
        listener.accept.side_effect = TimeoutError('synthetic peer timeout')
        args = SimpleNamespace(mode='receive', helper='synthetic-only', trace=False,
                               output='', host='127.0.0.1', port=12345)
        with patch('core.audio_windows.WindowsAudioAdapter', return_value=adapter), \
                patch.object(silent_service_probe, 'AudioService', return_value=service), \
                patch.object(silent_service_probe.socket, 'socket', return_value=listener), \
                redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(TimeoutError, 'synthetic peer timeout'):
            silent_service_probe.run(args)
        service.close.assert_called_once()
        adapter.close.assert_called_once()
        listener.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
