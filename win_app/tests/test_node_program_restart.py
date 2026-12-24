from types import SimpleNamespace
import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication

import node_input
import node_shell_qt
import node_window


class NodeProgramRestartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def run_node(self, module, call):
        opened = {}

        def signal_factory(activate, _quit):
            opened["activate"] = activate
            return None

        waiter = mock.Mock()
        window = mock.Mock()
        with mock.patch.object(module, "NodeWindow", return_value=window), \
                mock.patch.object(module, "QApplication"), mock.patch.object(module, "QMenu"), \
                mock.patch.object(module, "QSystemTrayIcon"), mock.patch.object(module, "QTimer"), \
                mock.patch.object(module.program_restart, "RestartWhenFree", return_value=waiter) as made:
            call(signal_factory)
            window.reset_mock()
            opened["activate"]("token")
        waiter.opened.assert_called_once_with()
        window.show.assert_called_once_with()
        return made.call_args.kwargs

    def test_receiver_node_waits_while_it_is_driven(self):
        runtime = mock.Mock(server=SimpleNamespace(driven=True))
        restart = mock.Mock()
        with mock.patch.object(node_shell_qt.node_mode, "NodeRuntime", return_value=runtime), \
                mock.patch.dict("sys.modules", {"node_parts": mock.Mock()}), \
                mock.patch("core.process_priority.restore"):
            options = self.run_node(node_shell_qt, lambda factory: node_shell_qt.run(
                "settings.json", app_version="test", restart=restart, signal_factory=factory))
        self.assertIs(options["restart"], restart)
        self.assertTrue(options["busy"]())
        runtime.server.driven = False
        self.assertFalse(options["busy"]())
        runtime.server = None
        self.assertFalse(options["busy"]())

    def test_managed_node_waits_while_it_controls_or_is_controlled(self):
        backend = SimpleNamespace(server=SimpleNamespace(driven=False), sender=SimpleNamespace(redirecting=False))
        runtime = mock.Mock(backend=backend)
        session = mock.Mock()
        session.view.return_value = {"role": "node"}
        with mock.patch.object(node_input, "configure", return_value=runtime), \
                mock.patch.object(node_window, "QAction"):
            options = self.run_node(node_window, lambda factory: node_window.run(session, signal_factory=factory))
        self.assertFalse(options["busy"]())
        backend.server.driven = True
        self.assertTrue(options["busy"]())
        backend.server.driven, backend.sender.redirecting = False, True
        self.assertTrue(options["busy"]())
        runtime.backend = None
        self.assertFalse(options["busy"]())


if __name__ == "__main__":
    unittest.main()
