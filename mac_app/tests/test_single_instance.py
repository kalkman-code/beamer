import threading
import json
import socket
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from instance_signal import InstanceSignalServer, request_running_instance
from instance_signal import request_running_quit
from core.tests import waiting


class SingleInstanceTests(unittest.TestCase):
    def test_quit_requests_use_the_quit_callback_without_activation(self):
        import os
        from unittest.mock import Mock
        path = Path('.startup-quit.sock')
        quit = Mock()
        activate = Mock()
        server = InstanceSignalServer(path, activate, quit=quit)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.assertFalse(request_running_quit(path, pid=os.getpid() + 1))
            quit.assert_not_called()
            self.assertTrue(request_running_quit(path, pid=os.getpid()))
            # The acknowledgement precedes callback dispatch.
            for _ in range(100):
                if quit.called:
                    break
                threading.Event().wait(.01)
            quit.assert_called_once_with()
            activate.assert_not_called()
        finally:
            server.close()
            thread.join(waiting.HANG_SECONDS)
        self.assertTrue(request_running_quit(path))
        # A live PID whose socket is missing or unreachable must NOT report a false success.
        self.assertFalse(request_running_quit(path, pid=os.getpid()))
        self.assertTrue(request_running_quit(path, pid=99999999))

    def test_system_quit_reaches_tray_teardown_before_appkit_checks_sheets(self):
        from unittest.mock import Mock, patch
        import kvm_bridge_app as app
        tray, manager = Mock(), Mock()
        watch = app._LaunchWatch.alloc().initWithTray_(tray)
        self.addCleanup(app.AppKit.NSNotificationCenter.defaultCenter().removeObserver_, watch)
        with patch.object(app, "NSAppleEventManager") as events:
            events.sharedAppleEventManager.return_value = manager
            watch.launched_(Mock(userInfo=lambda: {}))
        registration = manager.setEventHandler_andSelector_forEventClass_andEventID_
        registration.assert_called_once()
        handler, selector, event_class, event_id = registration.call_args.args
        self.assertEqual((event_class.to_bytes(4, "big"), event_id.to_bytes(4, "big")), (b"aevt", b"quit"))
        getattr(handler, selector.replace(":", "_"))(None, None)
        tray.quit_app.assert_called_once_with()

    def test_quit_app_still_terminates_when_teardown_step_raises(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import kvm_bridge_app as app
        broken = Mock(side_effect=RuntimeError("boom"))
        fake = SimpleNamespace(
            logger=Mock(),
            control_window=SimpleNamespace(_update_install_job=None, screen_ink_overlay=SimpleNamespace(hide=broken)),
            research_timer=None,
            research=None,
            app_beam_feature=None,
            portal_feature=SimpleNamespace(close=broken),
            screen_view_feature=SimpleNamespace(close=Mock()),
            local_displays=None,
            tray_menu=SimpleNamespace(stop=broken),
            full_screen_timer=SimpleNamespace(stop=Mock()),
            controller=SimpleNamespace(pinned_portal_target=None, stop=broken),
            tray_response_counter=SimpleNamespace(set_enabled=Mock()),
            settings_store=SimpleNamespace(on_change=Mock()),
            local_action_clock=SimpleNamespace(stop=Mock()),
            display_watch=None,
            screen_observer=None,
            local_action_observers=(),
            settings_session_centre=None,
            desktop_context=None,
            status_timer=SimpleNamespace(stop=Mock()),
            update_checker=SimpleNamespace(stop=Mock()),
            pairing=SimpleNamespace(stop=Mock()),
            windows_input=SimpleNamespace(stop=Mock()),
        )
        nsapp, window, sheet = Mock(), Mock(), Mock()
        nsapp.windows.return_value = [window]
        window.attachedSheet.return_value = sheet
        # A sheet can block Quit without an app-modal run loop.
        nsapp.modalWindow.return_value = None
        with patch.object(app.AppKit, "NSApplication") as application, \
                patch.object(app.rumps, "quit_application") as quit_app, \
                patch.object(app, "_wake_main_loop"):
            application.sharedApplication.return_value = nsapp
            order = []
            window.endSheet_returnCode_.side_effect = lambda *_: order.append("cancel sheet")
            quit_app.side_effect = lambda: order.append("terminate")
            app.TrayApp.quit_app(fake)
            app.TrayApp.quit_app(fake)
        self.assertEqual(order, ["cancel sheet", "terminate"])
        window.endSheet_returnCode_.assert_called_once_with(sheet, app.AppKit.NSModalResponseCancel)
        quit_app.assert_called_once_with()
        # If terminate: returns (a veto), still exit the rumps run loop.
        nsapp.stop_.assert_called_once_with(None)
        self.assertGreaterEqual(fake.logger.exception.call_count, 3)

    def test_quit_cli_never_reads_settings_or_claims_an_instance(self):
        from unittest.mock import patch
        import kvm_bridge_app as app
        for accepted in (False, True):
            with patch.object(app, 'request_running_quit', return_value=accepted), \
                    patch.object(app, 'SettingsStore', side_effect=AssertionError('settings read')), \
                    patch.object(app, 'acquire_instance_lock', side_effect=AssertionError('instance claimed')):
                with self.assertRaises(SystemExit) as stopped:
                    app.main(['--quit'])
                self.assertEqual(stopped.exception.code, 0 if accepted else 1)

    def test_shell_json_requests_get_a_framed_response_without_activating(self):
        # AF_UNIX paths cannot fit this worktree's long path; use a relative name from mac_app.
        path = Path(".beamto-instance-test.sock")
        activated = threading.Event()
        callback = lambda payload: {"ok": True, "peers": []}
        server = InstanceSignalServer(path, activated.set, callback)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.connect(str(path))
                client.sendall(b'{"version":1,"op":"peers"}\n')
                self.assertEqual(json.loads(client.makefile("rb").readline()), {"ok": True, "peers": []})
            self.assertFalse(activated.is_set())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        finally:
            server.close()
            thread.join(waiting.HANG_SECONDS)

    def test_malformed_and_oversize_requests_never_reach_callback(self):
        from core.shell_send import MAX_FRAME
        path = Path(".beamto-invalid-test.sock")
        seen = []
        server = InstanceSignalServer(path, lambda: None, lambda payload: seen.append(payload))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for raw in (b"not json\n", b"{}", b"x" * (MAX_FRAME + 1) + b"\n"):
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.settimeout(4)
                    client.connect(str(path))
                    client.sendall(raw)
                    if not raw.endswith(b"\n"):
                        client.shutdown(socket.SHUT_WR)
                    self.assertFalse(json.loads(client.makefile("rb").readline())["ok"])
            self.assertEqual(seen, [])
        finally:
            server.close()
            thread.join(waiting.HANG_SECONDS)

    def test_second_launch_signals_the_running_instance(self):
        with TemporaryDirectory(dir=Path.cwd()) as directory:
            path = Path(directory).relative_to(Path.cwd()) / "s"
            activated = threading.Event()
            server = InstanceSignalServer(path, activated.set)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertTrue(request_running_instance(path, timeout=1))
                self.assertTrue(waiting.happened(activated))
            finally:
                server.close()
                thread.join(waiting.HANG_SECONDS)


if __name__ == "__main__":
    unittest.main()
