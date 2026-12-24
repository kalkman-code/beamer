import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget

from core.tests import waiting
import kvm_bridge_win


class SingleInstanceTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'Windows named pipes')
    def test_quit_finds_another_session_and_requires_an_acknowledgement(self):
        import json
        import shell_send_windows
        from PySide6 import QtNetwork
        suffix = '.Portable.test'
        pipes = ['Beamer.Receiver.1', 'Beamer.Receiver.5.Portable.other',
                 'Beamer.Receiver.bad' + suffix, 'Beamer.Receiver.7' + suffix]
        with mock.patch.object(kvm_bridge_win.portable_runtime, 'instance_suffix', return_value=suffix), \
                mock.patch.object(os, 'listdir', return_value=pipes), \
                mock.patch.object(kvm_bridge_win, '_instance_server_name', return_value='Beamer.Receiver.0' + suffix), \
                mock.patch.object(shell_send_windows, 'connection_scope', return_value='quit') as scope, \
                mock.patch.object(shell_send_windows, 'report_quit_failure') as report, \
                mock.patch.object(QtNetwork, 'QLocalSocket') as factory:
            for pid in (None, 42):
                with self.subTest(pid=pid):
                    socket = factory.return_value = mock.Mock()
                    socket.readLine.return_value = b'{"ok":true}\n'
                    socket.write.side_effect = len
                    self.assertTrue(kvm_bridge_win.send_instance_quit(pid=pid))
                    self.assertEqual(socket.connectToServer.call_args.args[0], pipes[-1])
                    scope.assert_called_with(socket.socketDescriptor(), server=True, pid=pid)
                    request = json.loads(socket.write.call_args.args[0])
                    self.assertEqual(request['op'], 'quit')
                    self.assertEqual(request.get('pid'), pid)
            socket.readLine.return_value = b'{"ok":false}\n'
            self.assertFalse(kvm_bridge_win.send_instance_quit(pid=42))
            self.assertIn('refused', report.call_args.args[0])
            socket.canReadLine.return_value = False
            socket.waitForReadyRead.return_value = False
            self.assertFalse(kvm_bridge_win.send_instance_quit(pid=42))
            self.assertIn('acknowledge', report.call_args.args[0])
            socket.reset_mock()
            scope.return_value = None
            self.assertFalse(kvm_bridge_win.send_instance_quit(pid=42))
            socket.write.assert_not_called()
            self.assertIn('PID 42', report.call_args.args[0])

    @unittest.skipUnless(sys.platform == 'win32', 'Windows windowed executable')
    def test_windowed_quit_error_reaches_redirected_stderr_without_python_stream(self):
        code = (
            "import sys, shell_send_windows\n"
            "sys.stderr = None\n"
            "shell_send_windows.report_quit_failure('No listener')\n"
        )
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=waiting.HANG_SECONDS)
        self.assertEqual(result.returncode, 0)
        self.assertIn('No listener', result.stderr)
        self.assertIn('Choose Quit', result.stderr)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows named pipes')
    def test_missing_listener_is_a_visible_cli_failure(self):
        import io
        with mock.patch.object(sys, 'argv', ['Beamer', '--quit']), \
                mock.patch.object(kvm_bridge_win.portable_runtime, 'instance_suffix',
                                  return_value='.Missing.' + str(os.getpid())), \
                mock.patch.object(sys, 'stderr', io.StringIO()) as error, \
                self.assertRaises(SystemExit) as stopped:
            kvm_bridge_win.main()
        self.assertEqual(stopped.exception.code, 1)
        self.assertIn('quit', error.getvalue())
        self.assertIn('listener', error.getvalue())
        self.assertIn('Quit', error.getvalue())

    def test_quit_cli_bypasses_settings_migration_and_instance_claim(self):
        with mock.patch.object(sys, 'argv', ['Beamer', '--quit']), \
                mock.patch.object(kvm_bridge_win, 'send_instance_quit', return_value=True) as quit, \
                mock.patch.object(kvm_bridge_win, 'prepare_windows_startup', side_effect=AssertionError('migration')), \
                mock.patch.object(kvm_bridge_win, '_claim_instance', side_effect=AssertionError('claim')):
            with self.assertRaises(SystemExit) as stopped:
                kvm_bridge_win.main()
        self.assertEqual(stopped.exception.code, 0)
        quit.assert_called_once_with(pid=None)

    def test_quit_protocol_calls_quit_without_raising_the_window(self):
        import json
        received = []
        class Connection:
            bytesWritten = mock.Mock()
            def bytesAvailable(self): return 80
            def canReadLine(self): return True
            def readLine(self): return json.dumps({'op': 'quit', 'pid': os.getpid()}).encode()
            def write(self, raw):
                self.response = json.loads(raw)
                return len(raw)
            def bytesToWrite(self): return 0
            def flush(self): pass
            def disconnectFromServer(self): pass
        server = kvm_bridge_win.InstanceSignal(lambda *_: self.fail('activation'),
            name='beamer-quit-test-' + str(os.getpid()), quit=lambda: received.append(True))
        try:
            connection = Connection()
            server._read(connection)
            self.app.processEvents()
            self.assertEqual(connection.response, {'ok': True})
            self.assertEqual(received, [True])
            received.clear()
            server._read(connection, quit_only=True)
            self.app.processEvents()
            self.assertEqual(connection.response, {'ok': True})
            self.assertEqual(received, [True])
            received.clear()
            connection.readLine = lambda: b'{"op":"quit","pid":0}'
            server._read(connection, quit_only=True)
            self.app.processEvents()
            self.assertEqual(connection.response, {'ok': False})
            self.assertEqual(received, [])
        finally:
            server.close()

    def test_cross_session_requests_cannot_activate_send_or_control(self):
        for raw in (b'{"activation_token":"token"}', b'{"version":1,"op":"peers"}',
                    b'{"version":1,"op":"send"}', b'{"command":"home"}'):
            with self.subTest(raw=raw):
                listener, socket = mock.Mock(), mock.Mock()
                socket.bytesAvailable.return_value = len(raw)
                socket.readLine.return_value = raw
                kvm_bridge_win.InstanceSignal._read(listener, socket, quit_only=True)
                socket.abort.assert_called_once()
                socket.write.assert_not_called()
                self.assertEqual(listener.mock_calls, [])

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_queued_exposure_refresh_is_cancelled_when_the_window_is_deleted(self):
        calls = []

        class Window(kvm_bridge_win.WindowsApplication):
            def __init__(self):
                QWidget.__init__(self)
                self._settings_window_handle = QObject(self)

            def _sync_window_activity(self):
                calls.append(True)

        window = Window()
        window.eventFilter(window._settings_window_handle, QEvent(QEvent.Type.Expose))
        self.app.processEvents()
        self.assertEqual(calls, [True])
        calls.clear()
        window.eventFilter(window._settings_window_handle, QEvent(QEvent.Type.Expose))
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(calls, [])

    def test_hidden_second_launch_does_not_raise_the_existing_window(self):
        with mock.patch.object(kvm_bridge_win, "send_instance_activation") as activate:
            self.assertFalse(kvm_bridge_win.activate_existing_instance(hidden=True))
        activate.assert_not_called()

    def test_relaunched_instance_waits_until_the_holder_releases_the_lock(self):
        now = [0.0]
        holder = [True]

        def claim():
            return None if holder[0] else lambda: None

        def sleep(duration):
            now[0] += duration
            if now[0] >= 0.2:
                holder[0] = False

        release = kvm_bridge_win._claim_instance_waiting(
            1, claim=claim, sleep=sleep, clock=lambda: now[0]
        )
        self.assertIsNotNone(release)

    def test_relaunched_instance_gives_up_after_the_wait_window(self):
        now = [0.0]
        claims = []

        def claim():
            claims.append(now[0])
            return None

        def sleep(duration):
            now[0] += duration

        release = kvm_bridge_win._claim_instance_waiting(
            0.25, claim=claim, sleep=sleep, clock=lambda: now[0]
        )
        self.assertIsNone(release)
        self.assertAlmostEqual(now[0], 0.25)
        self.assertEqual(len(claims), 4)

    def test_relaunch_marks_replacement_and_quits_through_application(self):
        class SettingsPage:
            relaunch = kvm_bridge_win.WindowsApplication.relaunch

            def __init__(self):
                self.quit = mock.Mock()

        page = SettingsPage()
        with mock.patch.object(sys, "argv", ["beamer.exe", "--hidden", "--relaunched"]), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(kvm_bridge_win, "QProcess") as process_type, \
                mock.patch.object(kvm_bridge_win.QApplication, "quit") as app_quit:
            process_type.return_value.startDetached.return_value = True
            page.relaunch()
        process = process_type.return_value
        process.setProgram.assert_called_once_with(sys.executable)
        process.setArguments.assert_called_once_with(["--hidden", "--relaunched"])
        environment = process.setProcessEnvironment.call_args.args[0]
        self.assertEqual(environment.value("PYINSTALLER_RESET_ENVIRONMENT"), "1")
        page.quit.assert_called_once_with()
        app_quit.assert_not_called()
        for hidden, expected in ((False, ["--relaunched"]), (True, ["--relaunched", "--hidden"])):
            with self.subTest(hidden=hidden), \
                    mock.patch.object(sys, "argv", ["beamer", "--hidden", "--relaunched"]), \
                    mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(kvm_bridge_win, "QProcess") as process_type:
                page.relaunch(hidden=hidden)
                process_type.return_value.setArguments.assert_called_once_with(expected)

    def test_a_replaced_program_restarts_only_while_nothing_is_controlled(self):
        idle = dict(sender=dict(redirecting=False, owner=None), server=dict(driven=False),
                    files=mock.Mock(snapshot=lambda: [{"state": "paused"}, {"state": "complete"}]))

        def window(**changes):
            parts = {**idle, **changes}
            return SimpleNamespace(file_drag=None, files=parts["files"], sender=SimpleNamespace(**parts["sender"]),
                                   server=SimpleNamespace(**parts["server"]))

        in_use = kvm_bridge_win.WindowsApplication._in_use
        self.assertFalse(in_use(window()))
        for changes in (dict(sender=dict(redirecting=True, owner=None)),
                        dict(sender=dict(redirecting=False, owner=b"peer")), dict(server=dict(driven=True)),
                        dict(files=mock.Mock(snapshot=lambda: [{"state": "transferring"}]))):
            with self.subTest(changes=list(changes)):
                self.assertTrue(in_use(window(**changes)))

    def test_listener_loads_what_it_needs_to_answer_before_the_program_can_be_replaced(self):
        with mock.patch.dict(sys.modules):
            sys.modules.pop("core.local_control", None)
            server = kvm_bridge_win.InstanceSignal(lambda _token: None, name=f"beamer-load-test-{os.getpid()}")
            try:
                self.assertIn("core.local_control", sys.modules)
            finally:
                server.close()

    def test_a_replaced_program_lets_input_go_when_its_own_close_breaks(self):
        steps = []
        window = SimpleNamespace(_closing=False, isVisible=lambda: True,
                                 server=SimpleNamespace(stop=lambda: steps.append("server")),
                                 _stop_sending=lambda: steps.append("sender"))

        def relaunch(*, hidden):
            steps.append(hidden)
            window._closing = True
            raise ImportError("Error -3 while decompressing data")

        window.relaunch = relaunch
        with mock.patch.object(kvm_bridge_win.QApplication, "quit", side_effect=lambda: steps.append("quit")), \
                self.assertLogs(kvm_bridge_win.LOGGER, "ERROR"):
            kvm_bridge_win.WindowsApplication._restart_replaced_program(window)
        self.assertEqual(steps, [False, "server", "sender", "quit"])

    @unittest.skipUnless(sys.platform == 'win32', 'Windows receiver mutex')
    def test_two_logon_tasks_cannot_claim_two_receivers(self):
        import ctypes
        import uuid

        name = 'Local\\Beamer.Autostart.Test.' + uuid.uuid4().hex
        kernel32 = kvm_bridge_win._windows_kernel32()
        create_mutex = kernel32.CreateMutexW

        def isolated_mutex(attributes, owner, _name):
            return create_mutex(attributes, owner, name)

        with mock.patch.object(kernel32, 'CreateMutexW', side_effect=isolated_mutex), \
             mock.patch.object(kvm_bridge_win, '_windows_kernel32', return_value=kernel32):
            release = kvm_bridge_win._claim_instance()
        self.assertIsNotNone(release)
        self.addCleanup(release)
        code = (
            'import ctypes, sys, kvm_bridge_win\n'
            'kernel32 = kvm_bridge_win._windows_kernel32()\n'
            'create_mutex = kernel32.CreateMutexW\n'
            'kernel32.CreateMutexW = lambda a, o, n: create_mutex(a, o, sys.argv[1])\n'
            'kvm_bridge_win._windows_kernel32 = lambda: kernel32\n'
            'release = kvm_bridge_win._claim_instance()\n'
            'if release is not None: release()\n'
            'sys.exit(0 if release is None else 1)\n'
        )
        result = subprocess.run([sys.executable, '-c', code, name], timeout=waiting.HANG_SECONDS,
                                capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_visible_second_launch_still_raises_the_existing_window(self):
        with mock.patch.object(kvm_bridge_win, "send_instance_activation", return_value=True) as activate:
            self.assertTrue(kvm_bridge_win.activate_existing_instance(hidden=False))
        activate.assert_called_once()

    def test_startup_migrates_the_legacy_task_before_single_instance_handling(self):
        order = []
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-single-instance-"))
        config = Path(directory) / "settings.json"
        config.write_text("{}", encoding="utf-8")
        args = type("Args", (), {"config": config, "hidden": True, "relaunched": False,
                                 "identify_x11": None, "node_qualify": None, "node_relaunch": False})()
        with mock.patch.object(kvm_bridge_win, "parse_args", return_value=args), \
             mock.patch.object(kvm_bridge_win, "prepare_windows_startup", side_effect=lambda: order.append("migrate")), \
             mock.patch.object(kvm_bridge_win, "_claim_instance", side_effect=lambda: order.append("claim") or None), \
             mock.patch.object(kvm_bridge_win, "activate_existing_instance") as activate:
            kvm_bridge_win.main()
        self.assertEqual(order, ["migrate", "claim"])
        activate.assert_called_once_with(True, mock.ANY)

    def test_failed_migration_still_reaches_instance_handling(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-single-instance-"))
        config = Path(directory) / "settings.json"
        config.write_text("{}", encoding="utf-8")
        args = type("Args", (), {"config": config, "hidden": True, "relaunched": False,
                                 "identify_x11": None, "node_qualify": None, "node_relaunch": False})()
        with mock.patch.object(kvm_bridge_win, "parse_args", return_value=args), \
             mock.patch.object(kvm_bridge_win, "prepare_windows_startup", side_effect=OSError("Access is denied")), \
             mock.patch.object(kvm_bridge_win, "_claim_instance", return_value=None) as claim, \
             mock.patch.object(kvm_bridge_win, "activate_existing_instance"), \
             self.assertLogs(kvm_bridge_win.LOGGER, level="ERROR"):
            kvm_bridge_win.main()
        claim.assert_called_once()

    def test_second_launch_signals_the_running_instance_with_activation_token(self):
        name = str(Path(__file__).resolve().parents[1] / f"s{os.getpid()}")
        received = []
        server = kvm_bridge_win.InstanceSignal(lambda token: received.append(token), name=name)
        try:
            self.assertTrue(server.listening)
            # A second launch is another process, and a client in this one cannot finish its write
            # to a Windows named pipe while the server waits on this thread's event loop.
            code = (
                "import sys\n"
                "from PySide6.QtCore import QCoreApplication\n"
                "app = QCoreApplication([])\n"
                "import kvm_bridge_win\n"
                "ok = kvm_bridge_win.send_instance_activation(sys.argv[1], 'gnome-token', timeout_ms=120000)\n"
                "sys.exit(0 if ok else 1)\n"
            )
            client = subprocess.Popen(
                [sys.executable, "-c", code, name], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            )
            try:
                waiting.until(lambda: self.app.processEvents() or client.poll() is not None,
                              "the second launch never ended")
                self.assertEqual(client.poll(), 0)
            finally:
                if client.poll() is None:
                    client.kill()
                client.wait()
            waiting.until(lambda: self.app.processEvents() or received, "the activation never arrived")
            self.assertEqual(received, ["gnome-token"])
        finally:
            server.close()

    def test_closing_without_a_tray_quits_instead_of_hiding(self):
        class Window(QWidget):
            closeEvent = kvm_bridge_win.WindowsApplication.closeEvent

            def __init__(self):
                super().__init__()
                self._closing = False
                self.tray = mock.Mock()
                self.tray.isVisible.return_value = False
                self.quits = 0

            def quit(self):
                self.quits += 1

        window = Window()
        with mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True):
            window.close()
        self.assertEqual(window.quits, 1)

    def test_closing_with_a_tray_hides_instead_of_quitting(self):
        class Window(QWidget):
            closeEvent = kvm_bridge_win.WindowsApplication.closeEvent

            def __init__(self):
                super().__init__()
                self._closing = False
                self.tray = mock.Mock()
                self.tray.isVisible.return_value = True
                self.quits = 0

            def quit(self):
                self.quits += 1

        window = Window()
        window.show()
        with mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True):
            window.close()
        self.assertFalse(window.isVisible())
        self.assertEqual(window.quits, 0)

    def test_closing_after_the_tray_disappears_quits(self):
        class Window(QWidget):
            closeEvent = kvm_bridge_win.WindowsApplication.closeEvent

            def __init__(self):
                super().__init__()
                self._closing = False
                self.tray = mock.Mock()
                self.tray.isVisible.return_value = True
                self.quits = 0

            def quit(self):
                self.quits += 1

        window = Window()
        with mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=False):
            window.close()
        self.assertEqual(window.quits, 1)

    def test_escape_quits_when_no_tray_icon_is_visible(self):
        class Window(QWidget):
            keyPressEvent = kvm_bridge_win.WindowsApplication.keyPressEvent
            _page = "features"

            def __init__(self):
                super().__init__()
                self.tray = mock.Mock()
                self.tray.isVisible.return_value = False
                self.quits = 0

            def quit(self):
                self.quits += 1

        window = Window()
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        with mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True):
            window.keyPressEvent(event)
        self.assertEqual(window.quits, 1)

    def test_wayland_activation_token_is_removed_after_the_activation_request(self):
        class Window:
            show_window = kvm_bridge_win.WindowsApplication.show_window
            _opened_once = True

            def __init__(self):
                self.calls = []
                self._program_restart = mock.Mock()
                self._page = "crossing"
                self._select_page = mock.Mock()
                self._collapse_page_sections = mock.Mock()

            def isVisible(self):
                return True

            def isMinimized(self):
                return False

            def showNormal(self):
                self.calls.append("show")

            def raise_(self):
                self.calls.append("raise")

            def activateWindow(self):
                self.calls.append(("activate", os.environ.get("XDG_ACTIVATION_TOKEN")))

        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", True), \
                mock.patch.dict(os.environ, {}, clear=True):
            window = Window()
            window.show_window("one-shot-token")
            window._program_restart.opened.assert_called_once_with()
            window._select_page.assert_called_once_with("crossing")
            window._collapse_page_sections.assert_called_once_with()
            self.assertEqual(window.calls, ["show", "raise", ("activate", "one-shot-token")])
            self.assertNotIn("XDG_ACTIVATION_TOKEN", os.environ)


if __name__ == "__main__":
    unittest.main()
