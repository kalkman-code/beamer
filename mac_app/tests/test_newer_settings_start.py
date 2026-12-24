import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

from core import node_runtime, thread_cpu_log
from core.tests.test_node_startup import main_function
from settings_store import SettingsStore


class NewerSettingsStart(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-newer-"))
        self.path = Path(folder) / "settings.json"
        SettingsStore(self.path).current()
        self.whole = json.loads(self.path.read_text())

    def start(self, run):
        self.lock = mock.Mock()
        self.controller = mock.Mock(side_effect=RuntimeError("Full Beamer starts"))
        namespace = dict(
            Path=Path, sys=SimpleNamespace(platform="darwin"), acquire_instance_lock=lambda: self.lock,
            parse_args=lambda argv: SimpleNamespace(config=self.path, hidden=True, node_qualify=None, quit=False,
                                                    node_relaunch=False, quit_pid=None, response_diagnostics=False),
            AppKit=mock.Mock(), theme=mock.Mock(), configure_logging=mock.Mock, crash_log=mock.Mock(),
            LOG_DIRECTORY=self.path.parent, SettingsStore=SettingsStore, node_runtime=node_runtime,
            SettingsError=Exception, install=mock.Mock(), LaunchIndicator=mock.Mock(),
            startup_controller=self.controller, TrayApp=mock.Mock())
        with mock.patch.dict("sys.modules", {"node_window": SimpleNamespace(run=run)}), \
                mock.patch.object(thread_cpu_log, "start"):
            main_function("mac_app/kvm_bridge_app.py", namespace)([])

    def test_newer_and_unknown_values_open_recovery_and_leave_the_file_alone(self):
        for change in ({"schema": 7}, {"shake_animation": "from-the-future"}):
            with self.subTest(change=change):
                text = json.dumps({**self.whole, **change})
                self.path.write_text(text)
                run = mock.Mock(side_effect=lambda session, hidden: self.assertEqual(
                    session.view()["role"], "recovery"))
                self.start(run)
                run.assert_called_once()
                self.controller.assert_not_called()
                self.lock.close.assert_called_once_with()
                self.assertEqual(self.path.read_text(), text)

    def test_choosing_defaults_keeps_a_copy_and_the_next_start_is_full(self):
        text = json.dumps({**self.whole, "schema": 7, "future": [1]})
        self.path.write_text(text)
        roles = []

        def run(session, hidden):
            session.leave(choice="defaults")
            roles.append(session.view()["role"])

        self.start(run)
        self.assertEqual(roles, ["full"])
        self.assertEqual([copy.read_text() for copy in self.path.parent.glob("settings.node-recovery-*.json")], [text])
        with self.assertRaisesRegex(RuntimeError, "Full Beamer starts"):
            self.start(mock.Mock(side_effect=AssertionError("recovery again")))

    def test_usable_settings_and_a_first_start_go_straight_to_full(self):
        for remove in (False, True):
            if remove:
                self.path.unlink()
            with self.assertRaisesRegex(RuntimeError, "Full Beamer starts"):
                self.start(mock.Mock(side_effect=AssertionError("recovery")))


if __name__ == "__main__":
    unittest.main()
