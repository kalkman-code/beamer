"""Node cleanup precedes AppKit termination, which need not unwind the Python run loop."""
from types import SimpleNamespace
import unittest
from unittest import mock

import AppKit
import node_shell_mac
import node_window


class NodeQuitTests(unittest.TestCase):
    def test_node_shell_ipc_stops_runtime_before_terminating(self):
        calls = []
        runtime = mock.Mock()
        runtime.stop.side_effect = lambda: calls.append('stop')
        app = mock.Mock()
        with mock.patch.object(node_shell_mac.node_mode, 'NodeRuntime', return_value=runtime), \
                mock.patch.object(node_shell_mac, 'NodeWindow') as panel, \
                mock.patch('rumps.App', return_value=app), \
                mock.patch('rumps.quit_application', side_effect=lambda: calls.append('terminate')), \
                mock.patch('app_timer.AppTimer'), \
                mock.patch('threading.Thread'), \
                mock.patch('instance_signal.InstanceSignalServer') as listener, \
                mock.patch('PyObjCTools.AppHelper.callAfter', side_effect=lambda function, *args: function(*args)):
            app.run.side_effect = lambda: listener.call_args.kwargs['quit']()
            node_shell_mac.run('/synthetic/settings.json', app_version='test', restart=lambda: None, hidden=True)
        self.assertLess(calls.index('stop'), calls.index('terminate'))
        panel.return_value.show.assert_not_called()

    def test_legacy_node_quit_closes_input_and_session_before_terminating(self):
        calls = []
        delegate = node_window.BeamerNodeWindowDelegate.alloc().init()
        delegate.close_runtime = lambda: calls.append('runtime')
        delegate.shell = SimpleNamespace(session=SimpleNamespace(close=lambda: calls.append('session')))
        with mock.patch.object(AppKit, 'NSApplication') as application:
            application.sharedApplication.return_value.terminate_.side_effect = lambda _: calls.append('terminate')
            delegate.quit_(None)
        self.assertEqual(calls, ['runtime', 'session', 'terminate'])


if __name__ == '__main__':
    unittest.main()
