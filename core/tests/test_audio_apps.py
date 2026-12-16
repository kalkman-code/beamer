"""App picker contracts independent of native audio and GUI frameworks."""

import unittest
import types
import ctypes
from unittest.mock import Mock, patch

from core.audio_windows import WindowsAudioAdapter


class AudioAppsTests(unittest.TestCase):
    def test_windows_app_without_version_metadata_keeps_a_readable_name(self):
        from core.audio_windows import _process_app
        class VersionError(Exception):
            pass
        kernel = Mock()
        kernel.OpenProcess.return_value = 100
        def process_path(_handle, _flags, value, _size):
            value.value = 'C:/Apps/Player.exe'
            return True
        kernel.QueryFullProcessImageNameW.side_effect = process_path
        with patch('ctypes.WinDLL', return_value=kernel, create=True), patch.dict('sys.modules', {
                'win32api': types.SimpleNamespace(GetFileVersionInfo=Mock(side_effect=VersionError)),
                'pywintypes': types.SimpleNamespace(error=VersionError)}):
            self.assertEqual(_process_app(42), ('C:/Apps/Player.exe', 'Player'))
        kernel.CloseHandle.assert_called_once_with(100)

    def test_windows_window_discovery_unwraps_store_apps_and_ignores_shell_and_overlays(self):
        from core.audio_windows import _window_pids
        classes = {1: 'ApplicationFrameWindow', 2: 'Chrome_WidgetWin_1',
                   3: 'Overlay', 4: 'Cloaked', 5: 'Progman', 11: 'Windows.UI.Core.CoreWindow'}
        user, dwm = Mock(), Mock()
        user.IsWindowVisible.return_value = True
        user.GetWindowTextLengthW.return_value = 20
        user.GetClassNameW.side_effect = lambda hwnd, value, _size: setattr(value, 'value', classes[hwnd])
        user.GetWindowLongPtrW.side_effect = lambda hwnd, _index: 0x80 if hwnd == 3 else 0
        user.GetWindowLongW = user.GetWindowLongPtrW
        def cloaked(hwnd, _attribute, value, _size):
            value._obj.value = int(hwnd == 4)
            return 0
        dwm.DwmGetWindowAttribute.side_effect = cloaked
        user.GetWindowThreadProcessId.side_effect = lambda hwnd, value: setattr(value._obj, 'value', hwnd + 40)
        user.EnumWindows.side_effect = lambda callback, _data: [callback(hwnd, 0) for hwnd in range(1, 6)]
        user.EnumChildWindows.side_effect = lambda _hwnd, callback, _data: callback(11, 0)
        with patch('ctypes.WinDLL', side_effect=lambda name, **_kw: user if name == 'user32' else dwm,
                   create=True), patch('ctypes.WINFUNCTYPE', ctypes.CFUNCTYPE, create=True):
            self.assertEqual(_window_pids(), {51, 42})

    def test_windows_sessions_include_apps_on_every_active_output(self):
        from core.audio_windows import _audio_pids
        def device(pid, state):
            session = Mock()
            session.GetProcessId.return_value = pid
            session.GetState.return_value = state
            control = Mock()
            control.QueryInterface.return_value = session
            enumerator = Mock()
            enumerator.GetCount.return_value = 1
            enumerator.GetSession.return_value = control
            output = Mock()
            output.AudioSessionManager.GetSessionEnumerator.return_value = enumerator
            return output
        utilities = Mock()
        utilities.GetAllSessions.return_value = []
        utilities.GetAllDevices.return_value = [device(41, 1), device(42, 0), device(43, 2)]
        com = types.SimpleNamespace(CoInitialize=Mock(), CoUninitialize=Mock(), COMError=OSError)
        with patch.dict('sys.modules', {'comtypes': com, 'pycaw': types.ModuleType('pycaw'),
                'pycaw.pycaw': types.SimpleNamespace(AudioUtilities=utilities),
                'pycaw.api': types.ModuleType('pycaw.api'),
                'pycaw.api.audiopolicy': types.SimpleNamespace(IAudioSessionControl2=object())}):
            self.assertEqual(_audio_pids(), {41, 42})
            self.assertEqual(_audio_pids(active_only=True), {41})
        utilities.GetAllDevices.assert_called_with(data_flow=0, device_state=1)
        self.assertEqual(com.CoUninitialize.call_count, 2)

    def test_windows_picker_excludes_system_and_groups_real_apps_audio_first(self):
        rows = [dict(id='4', name='System', app_id='system', audio=True),
                dict(id='80', name='Service Host', app_id='svchost.exe', window=True),
                dict(id='81', name='Application Frame Host', app_id='C:/Windows/System32/ApplicationFrameHost.exe', window=True),
                dict(id='82', name='TextInputHost', app_id='C:/Windows/SystemApps/TextInputHost.exe', window=True),
                dict(id='41', name='Zebra Player', app_id='C:/Apps/Zebra.exe', audio=True),
                dict(id='42', name='Zebra Player', app_id='C:/Apps/Zebra.exe', window=True),
                dict(id='43', name='Alpha Editor', app_id='C:/Apps/Alpha.exe', window=True),
                dict(id='44', name='Background Worker', app_id='C:/Apps/worker.exe')]
        adapter = WindowsAudioAdapter(helper='unused')
        with patch('core.audio_windows.sys.platform', 'win32'), patch.object(
                adapter, '_application_processes', return_value=rows, create=True), patch(
                'core.audio_windows.subprocess.run', return_value=Mock(stdout=(
                    '"System","4"\n"svchost.exe","80"\n"Zebra.exe","41"\n'
                    '"Zebra.exe","42"\n"Alpha.exe","43"\n"worker.exe","44"\n').encode())):
            sources = adapter.enumerate_sources()
        self.assertEqual([row['name'] for row in sources], ['Zebra Player', 'Alpha Editor'])
        self.assertEqual(len({row['app_id'] for row in sources}), 2)
        self.assertEqual(sources[0]['id'], '42', 'window process owns the app process tree')

    def test_shared_choices_keep_identity_across_process_restart(self):
        from core.audio_apps import app_sources
        first = app_sources([dict(id='41', name='Player', app_id='app:player', audio=True)])
        restarted = app_sources([dict(id='99', name='Player', app_id='app:player', audio=True)])
        self.assertEqual(first[0]['id'], restarted[0]['id'])
        self.assertEqual(restarted[0]['targets'], ['99'])

    def test_shared_choices_group_nodes_and_sort_each_priority_group(self):
        from core.audio_apps import app_sources
        rows = [dict(id='1', name='Zebra', app_id='app:z', window=True),
                dict(id='2', name='Music', app_id='app:m', audio=True),
                dict(id='3', name='Music', app_id='app:m', audio=True),
                dict(id='4', name='Alpha', app_id='app:a', audio=True)]
        choices = app_sources(rows)
        self.assertEqual([row['name'] for row in choices], ['Alpha', 'Music', 'Zebra'])
        self.assertEqual(choices[1]['targets'], ['2', '3'])

    def test_multi_process_app_prioritises_active_audio_helpers_and_bounds_selection(self):
        from core.audio_apps import app_sources
        from core.audio_service import AudioService
        rows = [dict(id='10', name='Browser', app_id='macos:browser', audio=False, window=True, capture=True),
                dict(id='11', name='Browser', app_id='macos:browser', audio=False, window=True, capture=True),
                dict(id='12', name='Browser', app_id='macos:browser', audio=True, window=True, capture=True),
                dict(id='13', name='Browser', app_id='macos:browser', audio=False, window=True, capture=True),
                dict(id='14', name='Browser', app_id='macos:browser', audio=False, window=True, capture=True)]
        choices = app_sources(rows)
        self.assertEqual(choices[0]['targets'][:4], ['12', '10', '11', '13'])
        adapter = Mock()
        adapter.enumerate_sources.return_value = rows
        service = AudioService(platform='macos', adapter=adapter, feature_enabled=False)
        with patch.object(service, 'select_sources', return_value=True) as select:
            self.assertTrue(service.select_app('macos:browser'))
        select.assert_called_once_with(pids=(12, 10, 11, 13))
        service.close()

    def test_explicit_app_selection_resolves_fresh_targets_without_inheriting_consent(self):
        from core.audio_service import AudioService
        adapter = Mock()
        service = AudioService(platform='windows', adapter=adapter, feature_enabled=False)
        adapter.enumerate_sources.return_value = [dict(id='99', name='Player',
            app_id='windows:player', audio=True)]
        with patch.object(service, 'select_sources', return_value=True) as select:
            self.assertTrue(service.select_app('windows:player'))
        select.assert_called_once_with(pids=(99,))
        adapter.request_permission.assert_not_called()
        adapter.enumerate_sources.return_value = []
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            service.select_app('windows:player')
        service.close()

    def test_linux_groups_streams_by_app_and_uses_app_name_instead_of_track_name(self):
        from core.audio_apps import app_sources
        from core.audio_linux import PipeWireAdapter
        from core.tests.test_audio_linux import node
        document = [node(1, 'track-one', 11, 'Stream/Output/Audio'),
                    node(2, 'track-two', 12, 'Stream/Output/Audio')]
        for entry in document:
            entry['info']['props'].update({'application.name': 'Music Player',
                'application.id': 'org.example.Music', 'node.description': 'Track title'})
        sources = app_sources(PipeWireAdapter(graph_provider=lambda: document).enumerate_sources())
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]['name'], 'Music Player')
        self.assertEqual(sources[0]['targets'], ['pipewire:11:track-one', 'pipewire:12:track-two'])

    def test_linux_window_without_audio_cannot_be_used_as_a_capture_node(self):
        from core.audio_service import AudioService
        adapter = Mock()
        adapter.enumerate_sources.return_value = [dict(id='window:99', app_id='linux:player',
            name='Player', window=True, capture=False)]
        service = AudioService(platform='linux', adapter=adapter, feature_enabled=False)
        with self.assertRaisesRegex(ValueError, 'Play audio'):
            service.select_app('linux:player')
        adapter.set_sources.assert_not_called()
        service.close()

    def test_linux_source_without_desktop_metadata_keeps_node_name_identity_on_restart(self):
        from core.audio_apps import app_sources
        from core.audio_linux import PipeWireAdapter
        from core.tests.test_audio_linux import node
        first = app_sources(PipeWireAdapter(graph_provider=lambda: [
            node(1, 'music', 11, 'Stream/Output/Audio')]).enumerate_sources())
        second = app_sources(PipeWireAdapter(graph_provider=lambda: [
            node(2, 'music', 22, 'Stream/Output/Audio')]).enumerate_sources())
        self.assertEqual(first[0]['id'], second[0]['id'])
        self.assertEqual(second[0]['targets'], ['pipewire:22:music'])


if __name__ == '__main__':
    unittest.main()
