import os
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtWidgets import QApplication
import shell_windows
import theme
from virtual_desktop_controls import LocalActionsModule
from core import return_edge, shell_targets

TARGET = dict(platform='windows', app='WindowsTerminal.exe', pid=42, started='123',
              window='7', session='synthetic-session', title='Work shell')


class ShellWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def test_existing_menu_saves_and_reopens_exact_window_without_focus(self):
        backend = NS(parts=NS(WAYLAND=False, desktop=NS()), machine_zones=lambda _: [],
                     displays=lambda: {'screen': return_edge.Rect(0, 0, 1000, 1000)})
        app = NS(local_action_backend=backend, sender=NS(jump_recording=False, _entries=[]),
                 _save_local_actions=mock.Mock())
        with mock.patch.object(shell_windows, 'windows', return_value=[TARGET]), \
                mock.patch.object(shell_windows, 'activate') as activation:
            editor = LocalActionsModule(app, None)
            self.addCleanup(editor.deleteLater)
            editor.action.setCurrentIndex(editor.action.findData(shell_targets.option(TARGET)))
            editor.enabled.setChecked(True)
            editor.apply.click()
            saved = app._save_local_actions.call_args.args[0]
            self.assertEqual(saved['actions'][0]['shell'], TARGET)
            editor.refresh_assignments(saved['actions'][0]['id'])
            self.assertEqual(editor.action.currentData(), shell_targets.option(TARGET))
            self.assertIn('No command runs', editor.preview.text())
            activation.assert_not_called()
            with mock.patch.object(shell_windows, 'windows', return_value=[]):
                editor.refresh_shell_choices()
                editor.reflect()
                self.assertIn('unavailable', editor.action.currentText())
                self.assertIn('unavailable', editor.status.text())

    def test_wayland_never_enumerates_or_activates_foreign_windows(self):
        with mock.patch.object(shell_windows, '_windows') as enumeration, \
                mock.patch.object(shell_windows, '_request') as request:
            self.assertEqual(shell_windows.windows(wayland=True), [])
            self.assertEqual(shell_windows.activate(TARGET, wayland=True), 'unsupported')
            enumeration.assert_not_called()
            request.assert_not_called()

    def test_activation_validates_current_identity_before_request(self):
        with mock.patch.object(shell_windows, 'windows', return_value=[TARGET]), \
                mock.patch.object(shell_windows, '_request', return_value=True) as request, \
                mock.patch.object(shell_windows, 'observed', return_value=True):
            self.assertEqual(shell_windows.activate(TARGET), 'observed')
            self.assertEqual(shell_windows.activate({**TARGET, 'started': 'stale'}), 'failed_unknown')
            request.assert_called_once_with(TARGET)

    def test_windows_record_binds_process_creation_time_and_exact_hwnd(self):
        user, kernel = mock.Mock(), mock.Mock()
        properties = {}
        user.GetPropW.side_effect = lambda hwnd, key: properties.get((hwnd, key), 0)
        user.SetPropW.side_effect = lambda hwnd, key, value: properties.__setitem__((hwnd, key), value) is None
        user.IsWindowVisible.return_value = True
        def pid(_hwnd, pointer):
            pointer._obj.value = 42
        def image(_process, _flags, buffer, _length):
            buffer.value = r'C:\Windows\System32\WindowsTerminal.exe'
            return True
        def times(_process, created, *_args):
            created._obj.dwHighDateTime = 1
            created._obj.dwLowDateTime = 23
            return True
        user.GetWindowThreadProcessId.side_effect = pid
        user.GetWindowTextW.side_effect = lambda _hwnd, buffer, _length: setattr(buffer, 'value', 'Work shell')
        kernel.OpenProcess.return_value = 99
        kernel.QueryFullProcessImageNameW.side_effect = image
        kernel.GetProcessTimes.side_effect = times
        row = shell_windows._win_record(7, user, kernel)
        self.assertEqual((row['pid'], row['started']), (42, str((1 << 32) | 23)))
        self.assertEqual(row['window'].split(':')[0], '7')
        kernel.CloseHandle.assert_called_once_with(99)
        user.GetForegroundWindow.return_value = 8
        with mock.patch.object(shell_windows.sys, 'platform', 'win32'), \
                mock.patch.object(shell_windows, '_win_api', return_value=(user, kernel)):
            self.assertFalse(shell_windows.observed(row))
            user.GetForegroundWindow.return_value = 7
            self.assertTrue(shell_windows.observed(row))
            self.assertTrue(shell_windows._request(row))
            user.SetForegroundWindow.assert_called_once_with(7)
            user.SetForegroundWindow.reset_mock()
            properties.clear()
            self.assertFalse(shell_windows.observed(row))
            replacement = shell_windows._win_record(7, user, kernel)
            self.assertFalse(shell_targets.matches(row, replacement))
            self.assertFalse(shell_windows._request(row))
            user.SetForegroundWindow.assert_not_called()
            properties.clear()
            user.SetPropW.return_value = False
            user.SetPropW.side_effect = None
            self.assertIsNone(shell_windows._win_record(7, user, kernel))

    def test_x11_record_binds_start_ticks_and_window_id(self):
        properties = {}
        window = NS(get_wm_class=lambda: ('terminal', 'XTerm'), get_wm_name=lambda: 'Work shell')
        window.get_full_property = lambda key, _type: NS(
            value=properties[key], format=8, property_type='STRING') if key in properties else None
        window.change_property = lambda key, _type, _bits, value: properties.__setitem__(key, value)
        conn = NS(display=NS(create_resource_object=lambda _kind, _xid: window,
                             intern_atom=lambda name: name, sync=lambda: None))
        desktop = NS(_property=lambda _conn, _window, _key: [42])
        stat = '42 (shell terminal) ' + ' '.join(['S'] + ['0'] * 18 + ['123'])
        with mock.patch.dict(sys.modules, {'desktop_x11': desktop}), \
                mock.patch.object(shell_windows.Path, 'read_text', return_value=stat):
            row = shell_windows._x11_record(conn, 7)
            self.assertEqual((row['platform'], row['pid'], row['started']), ('x11', 42, '123'))
            self.assertEqual(row['window'].split(':')[0], '7')
            self.assertTrue(shell_targets.matches(row, shell_windows._x11_record(conn, 7)))
            properties.clear()
            replacement = shell_windows._x11_record(conn, 7)
            self.assertFalse(shell_targets.matches(row, replacement))
            with mock.patch.object(shell_windows, 'windows', return_value=[replacement]), \
                    mock.patch.object(shell_windows, '_request') as request:
                self.assertEqual(shell_windows.activate(row), 'failed_unknown')
                request.assert_not_called()
            conn.root = mock.Mock()
            desktop._session = lambda: nullcontext(conn)
            with mock.patch.dict(sys.modules, {'Xlib': NS(X=NS(), protocol=NS())}), \
                    mock.patch.object(shell_windows.sys, 'platform', 'linux'):
                self.assertFalse(shell_windows._request(row))
            conn.root.send_event.assert_not_called()
            properties.clear()
            window.change_property = lambda *_args: None
            self.assertIsNone(shell_windows._x11_record(conn, 7))


if __name__ == '__main__':
    unittest.main()
