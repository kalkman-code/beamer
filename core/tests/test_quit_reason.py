"""Tests for quit reason recording, formatting, and Windows/macOS caller mapping."""

import ast
from functools import partial
import logging
import os
from pathlib import Path
import signal
import socket
import sys
import tempfile
import threading
from types import MethodType, SimpleNamespace
from typing import Optional
import unittest
from unittest.mock import Mock

from core import quit_reason
from core.update_runtime import InstallJob
from core.tests import waiting


ROOT = Path(__file__).resolve().parents[2]
WIN_APP = ROOT / "win_app" / "kvm_bridge_win.py"
WIN_SIGNALS = ROOT / "win_app" / "quit_signals.py"
MAC_APP = ROOT / "mac_app" / "kvm_bridge_app.py"
MAC_TRAY = ROOT / "mac_app" / "tray_menu.py"


def _exec_ast_defs(path: Path, *, functions=(), classes=(), methods=(), namespace=None):
    """Compile selected top-level functions, classes, or class methods without GUI imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    selected = []
    want_funcs = set(functions)
    want_classes = set(classes)
    want_methods = {}
    for cls_name, method_names in methods:
        want_methods.setdefault(cls_name, set()).update(method_names)

    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in want_funcs:
            node.decorator_list = []
            selected.append(node)
        elif isinstance(node, ast.ClassDef) and node.name in want_classes:
            selected.append(node)
        elif isinstance(node, ast.ClassDef) and node.name in want_methods:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name in want_methods[node.name]:
                    item.decorator_list = []
                    selected.append(item)

    ns = dict(namespace or {})
    exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])), str(path), "exec"), ns)
    return ns


class _ListLogger:
    def __init__(self, events=None):
        self.info_lines = []
        self.exceptions = []
        self._events = events

    def info(self, msg, *args):
        text = msg % args if args else str(msg)
        self.info_lines.append(text)
        if self._events is not None:
            self._events.append(("log", text))

    def exception(self, msg, *args):
        text = msg % args if args else str(msg)
        self.exceptions.append(text)


class QuitReasonCoreTests(unittest.TestCase):
    def setUp(self):
        quit_reason.clear()
        self.addCleanup(quit_reason.clear)

    def test_format_quit_log_handles_reason_source_and_sanitisation(self):
        self.assertEqual(quit_reason.format_quit_log("tray"), "quit requested: reason=tray")
        self.assertEqual(
            quit_reason.format_quit_log("instance-pipe", "pid=4321"),
            "quit requested: reason=instance-pipe source=pid=4321",
        )
        self.assertEqual(quit_reason.format_quit_log(None), "quit requested: reason=unknown")
        self.assertEqual(quit_reason.format_quit_log("   "), "quit requested: reason=unknown")
        self.assertEqual(
            quit_reason.format_quit_log("window-close\nline2", "close-event\r\nextra"),
            "quit requested: reason=window-close line2 source=close-event extra",
        )

    def test_record_consume_and_overwrite_semantics(self):
        self.assertIsNone(quit_reason.peek())
        quit_reason.record("session-end", source="commit-data")
        self.assertEqual(quit_reason.peek(), ("session-end", "commit-data"))
        # overwrite=False preserves the more specific earlier reason.
        quit_reason.record("event-loop-exit", overwrite=False)
        self.assertEqual(quit_reason.peek(), ("session-end", "commit-data"))
        self.assertEqual(quit_reason.consume(), ("session-end", "commit-data"))
        self.assertIsNone(quit_reason.peek())
        self.assertEqual(quit_reason.consume(), ("unknown", None))

    def test_log_quit_emits_single_info_line_and_clears_state(self):
        logger = _ListLogger()
        quit_reason.record("shortcut")
        line = quit_reason.log_quit(logger)
        self.assertEqual(line, "quit requested: reason=shortcut")
        self.assertEqual(logger.info_lines, ["quit requested: reason=shortcut"])
        # Explicit reason overrides any stale recorded reason.
        quit_reason.record("tray")
        line2 = quit_reason.log_quit(logger, reason="instance-pipe", source="pid=99")
        self.assertEqual(line2, "quit requested: reason=instance-pipe source=pid=99")
        self.assertIsNone(quit_reason.peek())

    def test_signal_reason_and_peer_pid_source(self):
        self.assertEqual(quit_reason.signal_reason(signal.SIGTERM), "signal:SIGTERM")
        self.assertEqual(quit_reason.signal_reason(signal.SIGINT), "signal:SIGINT")
        self.assertEqual(quit_reason.signal_reason(99999), "signal:99999")
        self.assertEqual(quit_reason.peer_pid_source(1234), "pid=1234")
        self.assertEqual(quit_reason.peer_pid_source(1234, detail="cross-session"), "pid=1234,cross-session")
        self.assertEqual(quit_reason.peer_pid_source(None, detail="cross-session"), "cross-session")
        self.assertIsNone(quit_reason.peer_pid_source(0))
        self.assertIsNone(quit_reason.peer_pid_source(-5))
        self.assertIsNone(quit_reason.peer_pid_source(True))

    @unittest.skipIf(sys.platform == "win32", "AF_UNIX peer PID is Unix-only")
    def test_unix_peer_pid_returns_own_pid_for_socket_and_fd(self):
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.assertEqual(quit_reason.unix_peer_pid(a), os.getpid())
            self.assertEqual(quit_reason.unix_peer_pid(a.fileno()), os.getpid())
            self.assertIsNone(quit_reason.unix_peer_pid(None))
            self.assertIsNone(quit_reason.unix_peer_pid(-1))
        finally:
            a.close()
            b.close()

    def test_update_install_job_records_update_reason_before_quitting(self):
        seen = []
        asset = SimpleNamespace(path="a", version="1.6.4", sha256="b", cleanup=Mock())
        prepared = SimpleNamespace(launch=Mock(return_value=True), cleanup=Mock())
        job = InstallJob(
            "1.6.4",
            "win32",
            prepare=lambda _a: prepared,
            download=lambda *_a, **_kw: asset,
            dispatch=lambda fn: fn(),
            changed=lambda _s: None,
            quit=lambda: seen.append(quit_reason.consume()),
        )
        job.start()
        job._worker.join(timeout=5)
        self.assertEqual(seen, [("update", "version=1.6.4")])


@unittest.skipIf(sys.platform == "win32", "macOS Unix socket server")
class MacInstanceSignalQuitReasonTests(unittest.TestCase):
    def setUp(self):
        quit_reason.clear()
        self.addCleanup(quit_reason.clear)

    def test_instance_socket_quit_records_peer_pid_without_changing_callback_signature(self):
        sys.path.insert(0, str(ROOT / "mac_app"))
        try:
            import instance_signal
        finally:
            if sys.path and sys.path[0] == str(ROOT / "mac_app"):
                sys.path.pop(0)

        seen = []
        done = threading.Event()
        with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="bm-qr-") as tmpdir:
            sock_path = Path(tmpdir) / "s"
            server = instance_signal.InstanceSignalServer(
                sock_path,
                lambda: None,
                quit=lambda: (seen.append(quit_reason.consume()), done.set()),
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                # Wrong PID is rejected and records nothing.
                self.assertFalse(instance_signal.request_running_quit(sock_path, pid=os.getpid() + 1))
                self.assertIsNone(quit_reason.peek())
                # Matching PID succeeds and records kernel peer PID.
                self.assertTrue(instance_signal.request_running_quit(sock_path, pid=os.getpid()))
                self.assertTrue(waiting.happened(done))
                self.assertEqual(seen, [("instance-pipe", f"pid={os.getpid()}")])
            finally:
                server.close()
                thread.join(timeout=1.0)


class WindowsQuitReasonMappingTests(unittest.TestCase):
    def setUp(self):
        quit_reason.clear()
        self.addCleanup(quit_reason.clear)

    def _make_win_quit_stub(self, events):
        noop = SimpleNamespace(stop=lambda: events.append("stop"), close=lambda: events.append("close"),
                               hide=lambda: None, cancel=lambda: None, shutdown=lambda: None,
                               set_enabled=lambda _v: None, cancel_nearby=lambda: None, code=None)
        return SimpleNamespace(
            _closing=False,
            _update_install_job=SimpleNamespace(
                cancel=lambda: events.append("update_job.cancel"),
                defer_quit=lambda _cb: False,
            ),
            research_timer=None,
            research=None,
            portal_feature=SimpleNamespace(close=lambda: events.append("portal_feature.close")),
            screen_ink_overlay=None,
            screen_view_feature=SimpleNamespace(close=lambda: None),
            tray_response_counter=noop,
            _receive_awake=noop,
            home_pill=noop,
            app_beam_feature=None,
            _app_beam_session_safety=None,
            beam_endpoint=None,
            audio_service=None,
            identify_screens=noop,
            refresh_timer=noop,
            headless_timer=noop,
            same_undo_timer=noop,
            _headless_coordinator=None,
            input_controller_timer=noop,
            file_drag=None,
            files=noop,
            update_checker=noop,
            pairing=None,
            server=noop,
            _stop_sending=lambda: None,
            _hide_crossing=lambda: None,
        )

    def test_windows_quit_logs_once_before_teardown(self):
        events = []
        logger = _ListLogger(events)
        qapp_quits = []
        ns = _exec_ast_defs(
            WIN_APP,
            methods=[("WindowsApplication", ("quit",))],
            namespace={
                "LOGGER": logger,
                "quit_reason": quit_reason,
                "platform_parts": SimpleNamespace(injector=SimpleNamespace()),
                "desktop_win": SimpleNamespace(restore_pointer=lambda: None),
                "QApplication": SimpleNamespace(quit=lambda: qapp_quits.append(True)),
            },
        )
        stub = self._make_win_quit_stub(events)
        quit_reason.record("tray")
        ns["quit"](stub)
        # Second call (e.g. from main() finally) must not log again.
        quit_reason.record("event-loop-exit")
        ns["quit"](stub)

        self.assertEqual(logger.info_lines, ["quit requested: reason=tray"])
        self.assertEqual(events[0], ("log", "quit requested: reason=tray"))
        self.assertLess(events.index(("log", "quit requested: reason=tray")), events.index("update_job.cancel"))
        self.assertEqual(qapp_quits, [True])

    def test_windows_callers_record_expected_reasons(self):
        # 1. admin-switch, node-restart, relaunch, closeEvent, keyPressEvent (Escape)
        recorded = []

        def fake_quit():
            recorded.append(quit_reason.consume())

        launched = []
        class _FakeProcess:
            def setProgram(self, _p): pass
            def setArguments(self, _a): pass
            def setProcessEnvironment(self, _e): pass
            def startDetached(self): return True

        class _FakeEnv:
            def insert(self, _k, _v): pass

        ns = _exec_ast_defs(
            WIN_APP,
            methods=[("WindowsApplication", (
                "_on_admin_mode_changed",
                "_restart_for_node_mode",
                "relaunch",
                "closeEvent",
                "keyPressEvent",
            ))],
            namespace={
                "Optional": Optional,
                "quit_reason": quit_reason,
                "sys": SimpleNamespace(executable="Beamer.exe", argv=["Beamer.exe"], frozen=False),
                "QProcess": _FakeProcess,
                "QProcessEnvironment": SimpleNamespace(systemEnvironment=lambda: _FakeEnv()),
                "QApplication": SimpleNamespace(instance=lambda: SimpleNamespace(quit=lambda: None)),
                "_keeps_running_on_close": lambda _tray: False,
                "QSystemTrayIcon": SimpleNamespace(isSystemTrayAvailable=lambda: False),
                "Qt": SimpleNamespace(Key=SimpleNamespace(Key_Escape=0x01000000)),
            },
        )
        obj = SimpleNamespace(quit=fake_quit, config_path=Path("/tmp/settings.json"), _closing=False,
                              tray=SimpleNamespace(isVisible=lambda: False), _page="overview",
                              crossing_tool_buttons={})

        # admin-switch
        ns["_on_admin_mode_changed"](obj, None)
        # node-restart
        from core import node_receiver_runtime
        orig_launch = node_receiver_runtime.launch_again
        node_receiver_runtime.launch_again = lambda p: launched.append(p)
        try:
            ns["_restart_for_node_mode"](obj)
        finally:
            node_receiver_runtime.launch_again = orig_launch
        # relaunch
        ns["relaunch"](obj)
        # closeEvent
        close_ev = SimpleNamespace(accept=Mock(), ignore=Mock())
        ns["closeEvent"](obj, close_ev)
        # Escape keyPressEvent
        esc_ev = SimpleNamespace(key=lambda: 0x01000000, accept=Mock())
        ns["keyPressEvent"](obj, esc_ev)

        self.assertEqual(recorded, [
            ("admin-switch", None),
            ("node-restart", None),
            ("relaunch", None),
            ("window-close", "close-event"),
            ("window-close", "escape"),
        ])
        self.assertEqual(len(launched), 1)

    def test_windows_tray_and_shortcut_callbacks_record_reasons(self):
        # Verify the real AST wiring for tray Quit and quit shortcut in kvm_bridge_win.py.
        source = WIN_APP.read_text(encoding="utf-8")
        self.assertIn('bind("quit", lambda: (quit_reason.record("shortcut"), self.quit()))', source)
        self.assertIn('add_tray_action(menu, tr("Quit Beamer"), lambda _checked=False: (quit_reason.record("tray"), self.quit()))', source)

    def test_windows_instance_pipe_records_peer_pid_and_cross_session_detail(self):
        from core import shell_send
        scheduled = []

        class _FakeTimer:
            @staticmethod
            def singleShot(_delay, _parent, fn):
                scheduled.append(fn)

        ns = _exec_ast_defs(
            WIN_APP,
            functions=("_connection_peer_pid",),
            methods=[("InstanceSignal", ("_read",))],
            namespace={
                "Optional": Optional,
                "os": os,
                "sys": SimpleNamespace(platform="linux"),
                "quit_reason": quit_reason,
                "shell_send": shell_send,
                "QTimer": _FakeTimer,
                "tr": lambda s: s,
            },
        )
        seen = []
        listener = SimpleNamespace(quit=lambda: seen.append(quit_reason.consume()))

        class _FakeConn:
            def __init__(self, payload):
                self._payload = payload
                self.bytesWritten = SimpleNamespace(connect=lambda _fn: None)
                self.response = None

            def bytesAvailable(self): return len(self._payload)
            def canReadLine(self): return True
            def readLine(self): return self._payload
            def write(self, raw):
                self.response = raw
                return len(raw)
            def bytesToWrite(self): return 0
            def flush(self): pass
            def disconnectFromServer(self): pass

        # Same-session with kernel peer_pid passed from _accept.
        conn = _FakeConn(f'{{"op":"quit","pid":{os.getpid()}}}\n'.encode())
        ns["_read"](listener, conn, quit_only=False, peer_pid=7777)
        for fn in scheduled:
            fn()
        scheduled.clear()
        self.assertEqual(seen, [("instance-pipe", "pid=7777")])

        # Cross-session (quit_only=True) with caller_pid fallback.
        seen.clear()
        conn2 = _FakeConn(f'{{"op":"quit","pid":{os.getpid()},"caller_pid":8888}}\n'.encode())
        ns["_read"](listener, conn2, quit_only=True, peer_pid=None)
        for fn in scheduled:
            fn()
        self.assertEqual(seen, [("instance-pipe", "pid=8888,cross-session")])

    def test_windows_quit_signals_records_signal_name_without_extra_info_log(self):
        scheduled = []

        class _FakeTimer:
            @staticmethod
            def singleShot(_delay, fn):
                scheduled.append(fn)

        ns = _exec_ast_defs(
            WIN_SIGNALS,
            methods=[("QuitSignals", ("_handle", "_dispatch"))],
            namespace={
                "quit_reason": quit_reason,
                "QTimer": _FakeTimer,
            },
        )
        for sig, expected in ((signal.SIGTERM, "signal:SIGTERM"), (signal.SIGINT, "signal:SIGINT")):
            scheduled.clear()
            seen = []
            stub = SimpleNamespace(_quitting=False, _on_quit=lambda: seen.append(quit_reason.consume()))
            stub._dispatch = MethodType(ns["_dispatch"], stub)
            ns["_handle"](stub, sig, None)
            self.assertEqual(len(scheduled), 1)
            # Duplicate signal is ignored.
            ns["_handle"](stub, sig, None)
            self.assertEqual(len(scheduled), 1)
            scheduled[0]()
            self.assertEqual(seen, [(expected, None)])


class MacQuitReasonMappingTests(unittest.TestCase):
    def setUp(self):
        quit_reason.clear()
        self.addCleanup(quit_reason.clear)

    def _make_mac_tray_stub(self, events):
        logger = _ListLogger(events)
        noop = SimpleNamespace(stop=lambda: None, close=lambda: None, set_enabled=lambda _v: None)
        return SimpleNamespace(
            logger=logger,
            control_window=SimpleNamespace(_update_install_job=SimpleNamespace(
                cancel=lambda: events.append("update_job.cancel"),
                defer_quit=lambda _cb: False,
            ), screen_ink_overlay=None),
            research_timer=None,
            research=None,
            pointer_style_overlay=None,
            app_beam_feature=None,
            portal_feature=None,
            _paired_setup_timer=None,
            screen_view_feature=None,
            local_displays=None,
            tray_menu=None,
            full_screen_timer=None,
            controller=SimpleNamespace(pinned_portal_target=None, stop=lambda: events.append("controller.stop")),
            tray_response_counter=noop,
            settings_store=SimpleNamespace(on_change=None),
            local_action_clock=None,
            display_watch=None,
            screen_observer=None,
            local_action_observers=(),
            settings_session_centre=None,
            desktop_context=None,
            status_timer=None,
            update_checker=None,
            pairing=None,
            windows_input=None,
        ), logger

    def test_mac_quit_app_logs_once_before_teardown_and_supports_from_terminate(self):
        events = []
        finish_calls = []
        appkit = SimpleNamespace(
            NSTerminateNow=1,
            NSTerminateLater=2,
            NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: SimpleNamespace(notificationCenter=lambda: Mock())),
            NSApplication=SimpleNamespace(sharedApplication=lambda: Mock()),
        )
        ns = _exec_ast_defs(
            MAC_APP,
            methods=[("TrayApp", ("quit_app",))],
            namespace={
                "AppKit": appkit,
                "quit_reason": quit_reason,
                "log_repeat": SimpleNamespace(flush_all=lambda: events.append("log_repeat.flush_all")),
                "_finish_quit": lambda _safe: finish_calls.append(True),
            },
        )
        tray, logger = self._make_mac_tray_stub(events)
        quit_reason.record("tray")
        ns["quit_app"](tray)
        # Re-entry must be a silent no-op.
        quit_reason.record("application-terminate")
        ns["quit_app"](tray)

        self.assertEqual(logger.info_lines, ["quit requested: reason=tray"])
        self.assertEqual(events[0], ("log", "quit requested: reason=tray"))
        self.assertLess(events.index(("log", "quit requested: reason=tray")), events.index("update_job.cancel"))
        self.assertEqual(finish_calls, [True])
        self.assertLess(events.index("controller.stop"), events.index("log_repeat.flush_all"))

        # Direct applicationShouldTerminate path skips recursive _finish_quit and returns NSTerminateNow.
        events2 = []
        finish_calls.clear()
        tray2, logger2 = self._make_mac_tray_stub(events2)
        quit_reason.record("application-terminate")
        reply = ns["quit_app"](tray2, _from_terminate=True)
        self.assertEqual(reply, 1)
        self.assertEqual(logger2.info_lines, ["quit requested: reason=application-terminate"])
        self.assertEqual(finish_calls, [])

        # Deferred update during applicationShouldTerminate returns NSTerminateLater and wires reply.
        deferred_callbacks = []
        reply_calls = []
        appkit.NSApplication = SimpleNamespace(
            sharedApplication=lambda: SimpleNamespace(
                replyToApplicationShouldTerminate_=lambda ok: reply_calls.append(ok)
            )
        )
        events3 = []
        tray3, logger3 = self._make_mac_tray_stub(events3)
        tray3.control_window._update_install_job = SimpleNamespace(
            cancel=lambda: None,
            defer_quit=lambda cb: (deferred_callbacks.append(cb), True)[1],
        )
        quit_reason.record("application-terminate")
        reply_later = ns["quit_app"](tray3, _from_terminate=True)
        self.assertEqual(reply_later, 2)
        self.assertEqual(logger3.info_lines, ["quit requested: reason=application-terminate"])
        self.assertEqual(len(deferred_callbacks), 1)
        deferred_callbacks[0]()
        self.assertEqual(reply_calls, [True])

    def test_no_duplicate_legacy_quit_info_logs_remain(self):
        mac_source = MAC_APP.read_text(encoding="utf-8")
        win_sig_source = WIN_SIGNALS.read_text(encoding="utf-8")
        self.assertNotIn('self.logger.info("quitting Beamer")', mac_source)
        self.assertNotIn('logger.info("quit requested via instance socket")', mac_source)
        self.assertNotIn("received; quitting", win_sig_source)

    def test_mac_menu_cmd_q_apple_event_application_should_terminate_and_other_callers(self):
        fake_appkit = SimpleNamespace(
            NSEventTypeKeyDown=10,
            NSTerminateNow=1,
            NSTerminateLater=2,
            NSApp=SimpleNamespace(currentEvent=lambda: None),
            NSBundle=SimpleNamespace(mainBundle=lambda: SimpleNamespace(bundlePath=lambda: "/Applications/Beamer.app")),
            NSApplication=SimpleNamespace(sharedApplication=lambda: SimpleNamespace(currentEvent=lambda: None)),
        )
        ns = _exec_ast_defs(
            MAC_APP,
            functions=("_mac_quit_menu_reason", "_apple_event_quit_source", "applicationShouldTerminate_"),
            methods=[
                ("ControlWindow", ("quitApp_", "_restart_for_node_mode", "relaunch_")),
                ("_LaunchWatch", ("handleQuit_reply_",)),
            ],
            namespace={
                "AppKit": fake_appkit,
                "quit_reason": quit_reason,
                "os": os,
                "subprocess": SimpleNamespace(Popen=lambda *_a, **_kw: None),
                "tr": lambda s: s,
                "_active_tray": None,
            },
        )

        # 1. Cmd+Q vs App Menu click in ControlWindow.quitApp_
        seen = []
        win = SimpleNamespace(
            quit_handler=lambda: seen.append(quit_reason.consume()),
            settings_store=SimpleNamespace(path=Path("/tmp/settings.json")),
        )
        fake_appkit.NSApp = SimpleNamespace(currentEvent=lambda: SimpleNamespace(type=lambda: 10))
        ns["quitApp_"](win, Mock())
        fake_appkit.NSApp = SimpleNamespace(currentEvent=lambda: SimpleNamespace(type=lambda: 2))
        ns["quitApp_"](win, Mock())

        # 2. node-restart and relaunch
        from core import node_receiver_runtime
        orig_launch = node_receiver_runtime.launch_again
        node_receiver_runtime.launch_again = lambda _p: None
        try:
            ns["_restart_for_node_mode"](win)
        finally:
            node_receiver_runtime.launch_again = orig_launch
        ns["relaunch_"](win, None)

        self.assertEqual(seen, [
            ("shortcut", "app-menu"),
            ("app-menu", None),
            ("node-restart", None),
            ("relaunch", None),
        ])

        # 3. Apple Event with sender PID and with None event
        ae_seen = []
        watch = SimpleNamespace(tray=SimpleNamespace(quit_app=lambda: ae_seen.append(quit_reason.consume())))
        spid_key = int.from_bytes(b"spid", "big")
        ae_event = SimpleNamespace(
            attributeDescriptorForKeyword_=lambda key: SimpleNamespace(int32Value=lambda: 4567) if key == spid_key else None
        )
        ns["handleQuit_reply_"](watch, ae_event, None)
        ns["handleQuit_reply_"](watch, None, None)
        self.assertEqual(ae_seen, [
            ("apple-event", "pid=4567"),
            ("apple-event", "aevt/quit"),
        ])

        # 4. applicationShouldTerminate_ invokes quit_app(_from_terminate=True) once, never when already quitting
        term_seen = []

        class _FakeTray:
            _quitting = False

            def quit_app(self, *, _from_terminate=False):
                self._quitting = True
                term_seen.append((_from_terminate, quit_reason.consume()))
                return fake_appkit.NSTerminateNow

        tray = _FakeTray()
        ns["_active_tray"] = tray
        self.assertEqual(ns["applicationShouldTerminate_"](None, None), fake_appkit.NSTerminateNow)
        # Second call after _quitting=True must do nothing and record nothing.
        self.assertEqual(ns["applicationShouldTerminate_"](None, None), fake_appkit.NSTerminateNow)
        self.assertEqual(term_seen, [(True, ("application-terminate", None))])

        # 5. Tray menu Quit helper in mac_app/tray_menu.py
        tray_ns = _exec_ast_defs(MAC_TRAY, functions=("_quit_from_tray",), namespace={"quit_reason": quit_reason})
        tray_calls = []
        owner = SimpleNamespace(quit_app=lambda arg: tray_calls.append((arg, quit_reason.consume())))
        tray_ns["_quit_from_tray"](owner)
        self.assertEqual(tray_calls, [(None, ("tray", None))])


if __name__ == "__main__":
    unittest.main()
