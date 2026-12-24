"""Regression tests for Windows main() exit cleanup in win_app/kvm_bridge_win.py.

Loads _run_exit_step and main directly from kvm_bridge_win.py via AST so the real exit path
can be verified on any platform without constructing Qt windows or importing PySide6.
"""

import ast
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
KVM_PATH = REPO / "win_app" / "kvm_bridge_win.py"


def _load_main_functions(namespace: dict) -> dict:
    tree = ast.parse(KVM_PATH.read_text(encoding="utf-8"), filename=str(KVM_PATH))
    targets = {"_run_exit_step", "main"}
    nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in targets
    ]
    assert {node.name for node in nodes} == targets
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(module, str(KVM_PATH), "exec"), namespace)
    return namespace


class _FakeQt:
    class HighDpiScaleFactorRoundingPolicy:
        PassThrough = object()


class _FakeQApplication:
    def __init__(self, argv):
        self.argv = argv
        self.session_end = []
        self.aboutToQuit = types.SimpleNamespace(connect=self.session_end.append)
        self.exec_code = 0

    @staticmethod
    def setHighDpiScaleFactorRoundingPolicy(_policy):
        pass

    def setApplicationName(self, _name):
        pass

    def setDesktopFileName(self, _name):
        pass

    def setQuitOnLastWindowClosed(self, _value):
        pass

    def setFont(self, _font):
        pass

    def exec(self):
        return self.exec_code


class _FakeKernel32:
    def GetCurrentProcess(self):
        return -1

    def SetPriorityClass(self, _process, _priority):
        return 1

    def SetProcessShutdownParameters(self, level, flags):
        self.shutdown_order = (level, flags)
        return 1


class _FakeApplication:
    def __init__(self, config_path, *, start_after_first_paint=True, input_controller_available=True):
        self.config_path = config_path
        self.start_after_first_paint = start_after_first_paint
        self.input_controller_available = input_controller_available
        self._input_controller_release = None
        self.local_control_enabled = False
        self.shown = False
        self.started = False
        self.quit_calls = 0
        self.admin_offers = []
        self.quit_error = None

    def tray_shown(self):
        return True

    def show(self):
        self.shown = True

    def show_window(self, *_args):
        self.shown = True

    def start(self):
        self.started = True

    def shell_peers(self):
        return []

    def shell_send(self, *_args):
        return False

    def research_control(self, *_args):
        return {}

    def _offer_admin_on_launch(self, release):
        self.admin_offers.append(release)

    def _on_admin_mode_changed(self, _error):
        pass

    def quit(self):
        self.quit_calls += 1
        if self.quit_error is not None:
            raise self.quit_error


class WinExitCleanupTests(unittest.TestCase):
    def _build_env(
        self,
        *,
        config_path: Path,
        instance_release,
        controller_release=None,
        portable_close=None,
        app_quit_error=None,
        role_record=None,
        node_run=None,
    ):
        logger = logging.getLogger(f"test.win_exit_cleanup.{id(self)}")
        self.reasons = []
        logger.handlers.clear()
        logger.propagate = True
        timers = []
        created_apps = []
        events = []

        class _FakeQTimer:
            @staticmethod
            def singleShot(delay, *args):
                callback = args[-1]
                timers.append((delay, callback))

        class _FakeIndicator:
            def __init__(self):
                events.append("indicator.show")

            def close(self):
                events.append("indicator.close")

        class _FakeQuitSignals:
            def __init__(self, _quit, parent=None):
                pass

            def close(self):
                events.append("quit_signals.close")

        class _FakeInstanceSignal:
            listening = True

            def __init__(self, *_args, **_kwargs):
                pass

            def close(self):
                events.append("instance_signal.close")

        def make_application(*args, **kwargs):
            app_obj = _FakeApplication(*args, **kwargs)
            app_obj.quit_error = app_quit_error
            created_apps.append(app_obj)
            return app_obj

        fake_sys = types.SimpleNamespace(
            platform="win32",
            argv=["Beamer", "--config", str(config_path)],
            exit=sys.exit,
        )
        args_obj = types.SimpleNamespace(
            config=config_path,
            hidden=False,
            relaunched=False,
            task_start=False,
            identify_x11=None,
            node_qualify=None,
            update_failed=None,
            node_relaunch=False,
            quit=False,
            quit_pid=None,
        )
        portable_runtime = types.SimpleNamespace(
            enabled=lambda: False,
            initialise=lambda: None,
            close=portable_close or (lambda: events.append("portable_runtime.close")),
        )
        app_config_mod = types.SimpleNamespace(
            load_config=lambda *_a, **_kw: types.SimpleNamespace(language="en"),
        )
        i18n_mod = types.SimpleNamespace(install=lambda _lang: None)
        theme_mod = types.SimpleNamespace(
            init_fonts=lambda: None,
            TYPE={"body": "body"},
            font=lambda _kind: None,
        )
        quit_signals_mod = types.SimpleNamespace(QuitSignals=_FakeQuitSignals)
        namespace = {
            "sys": fake_sys,
            "os": os,
            "logging": logging,
            "LOGGER": logger,
            "VERSION": "1.6.2",
            "RELAUNCH_WAIT_SECONDS": 5,
            "ConfigError": RuntimeError,
            "parse_args": lambda: args_obj,
            "portable_runtime": portable_runtime,
            "prepare_windows_startup": lambda: None,
            "_claim_instance": lambda: instance_release,
            "_claim_instance_waiting": lambda *_a, **_kw: instance_release,
            "activate_existing_instance": lambda *_a, **_kw: None,
            "configure_logging": lambda: None,
            "_windows_kernel32": lambda: _FakeKernel32(),
            "_stay_unthrottled": lambda _k: None,
            "QApplication": _FakeQApplication,
            "Qt": _FakeQt,
            "QTimer": _FakeQTimer,
            "theme": theme_mod,
            "LaunchIndicator": _FakeIndicator,
            "app_config": app_config_mod,
            "i18n": i18n_mod,
            "_claim_input_controller": lambda: controller_release,
            "WindowsApplication": make_application,
            "quit_signals_module": quit_signals_mod,
            "InstanceSignal": _FakeInstanceSignal,
            "_source_receipt": lambda: {"build_count": "12579"},
            "_delete_top_level_widgets": lambda: events.append("delete_top_level_widgets"),
            "send_instance_quit": lambda **_kw: True,
            "log_repeat": types.SimpleNamespace(flush_all=lambda: events.append("log_repeat.flush_all")),
            "unlock_portable": lambda: True,
            "runtime_leftovers": types.SimpleNamespace(start=lambda: events.append("runtime_leftovers.start")),
            "_require_full_portable": lambda *_a: None,
        }
        _load_main_functions(namespace)

        fake_beam = types.ModuleType("app_beam_capture")
        fake_beam.dispatch_native_worker = lambda: False

        fake_node_mode = types.ModuleType("core.node_receiver_runtime")
        fake_node_mode.FULL_RECORD = {"role": "full"}
        fake_node_mode.RecoveryRequired = type("RecoveryRequired", (Exception,), {})
        fake_node_mode.startup_role = lambda _p: role_record or {"role": "full"}
        fake_node_mode.wait_for_claim = lambda claim: claim()
        fake_node_mode.launch_again = lambda _p: None

        fake_node_storage = types.ModuleType("core.node_storage")
        fake_node_storage.startup_role = lambda _p: "full"

        fake_admin_mode = types.ModuleType("admin_mode")
        fake_admin_mode.accept_task_start = lambda args: False
        fake_admin_mode.relaunch_if_required = lambda *_a, **_kw: False

        fake_thread_cpu = types.ModuleType("core.thread_cpu_log")
        fake_thread_cpu.start = lambda _logger: None

        fake_priority = types.ModuleType("core.process_priority")
        fake_priority.restore = lambda: None

        fake_node_runtime = types.ModuleType("core.node_runtime")
        fake_node_runtime.dispatch = lambda *_a, **_kw: False

        fake_node_window = types.ModuleType("node_window")
        fake_node_window.run = lambda *_a, **_kw: None

        fake_node_shell_qt = types.ModuleType("node_shell_qt")
        fake_node_shell_qt.run = node_run or (lambda *_a, **_kw: "node-done")

        fake_quit_reason = types.ModuleType("core.quit_reason")
        fake_quit_reason.record = lambda reason, **options: self.reasons.append((reason, options))
        fake_quit_reason.log_quit = lambda *_a, **_kw: None

        fake_core = types.ModuleType("core")
        fake_core.node_receiver_runtime = fake_node_mode
        fake_core.node_storage = fake_node_storage
        fake_core.thread_cpu_log = fake_thread_cpu
        fake_core.process_priority = fake_priority
        fake_core.node_runtime = fake_node_runtime
        fake_core.quit_reason = fake_quit_reason

        modules = {
            "app_beam_capture": fake_beam,
            "admin_mode": fake_admin_mode,
            "node_window": fake_node_window,
            "node_shell_qt": fake_node_shell_qt,
            "core": fake_core,
            "core.node_receiver_runtime": fake_node_mode,
            "core.node_storage": fake_node_storage,
            "core.thread_cpu_log": fake_thread_cpu,
            "core.process_priority": fake_priority,
            "core.node_runtime": fake_node_runtime,
            "core.quit_reason": fake_quit_reason,
        }
        return namespace, modules, timers, created_apps, events, logger

    def test_win32_normal_exit_releases_instance_lock_and_schedules_admin_offer(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-exit-clean-"))
        config = Path(folder) / "settings.json"
        config.write_text("{}", encoding="utf-8")
        lock_released = []

        ns, modules, timers, created_apps, events, _logger = self._build_env(
            config_path=config,
            instance_release=lambda: lock_released.append("released"),
            controller_release=lambda: events.append("controller_release"),
        )
        with mock.patch.dict(sys.modules, modules):
            with self.assertRaises(SystemExit) as exited:
                ns["main"]()

        self.assertEqual(exited.exception.code, 0)
        self.assertEqual(lock_released, ["released"])
        self.assertIn("portable_runtime.close", events)
        self.assertIn("log_repeat.flush_all", events)
        self.assertEqual(len(created_apps), 1)
        self.assertTrue(created_apps[0].shown)
        self.assertNotIn("indicator.show", events)
        self.assertEqual(created_apps[0].quit_calls, 1)
        # Running the scheduled Windows launch admin-offer callback passes the release string.
        self.assertEqual(len(timers), 1)
        timers[0][1]()
        self.assertEqual(created_apps[0].admin_offers, ["1.6.2/12579"])

    def test_windows_ending_the_session_closes_beamer_before_the_event_loop_returns(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-session-end-"))
        config = Path(folder) / "settings.json"
        config.write_text("{}", encoding="utf-8")
        ns, modules, _timers, created_apps, _events, _logger = self._build_env(
            config_path=config, instance_release=lambda: None)
        seen = []
        kernel = _FakeKernel32()
        ns["_windows_kernel32"] = lambda: kernel
        helper = mock.Mock()
        create = ns["WindowsApplication"]

        def with_helper(*args, **kwargs):
            application = create(*args, **kwargs)
            application.file_drag = types.SimpleNamespace(drop_helper=helper)
            return application
        ns["WindowsApplication"] = with_helper

        class EndingQApplication(_FakeQApplication):
            def exec(self):
                for action in self.session_end:
                    action()
                seen.append(created_apps[0].quit_calls)
                created_apps[0]._closing = True
                for action in self.session_end:
                    action()
                seen.append(created_apps[0].quit_calls)
                return 0

        ns["QApplication"] = EndingQApplication
        with mock.patch.dict(sys.modules, modules), self.assertRaises(SystemExit):
            ns["main"]()
        self.assertEqual(seen, [1, 1])
        helper.finishing.join.assert_called_once_with(5)
        self.assertEqual(kernel.shutdown_order, (0x300, 0))
        self.assertIn(("event-loop-exit", {"overwrite": False}), self.reasons)

    def test_unused_copies_are_looked_for_once_the_log_is_ready(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-leftovers-start-"))
        config = Path(folder) / "settings.json"
        config.write_text("{}", encoding="utf-8")
        for role in ("full", "node"):
            with self.subTest(role=role):
                ns, modules, _timers, _apps, events, _logger = self._build_env(
                    config_path=config, instance_release=lambda: None, controller_release=lambda: None,
                    role_record={"role": role})
                ns["configure_logging"] = lambda: events.append("log")
                with mock.patch.dict(sys.modules, modules):
                    try:
                        ns["main"]()
                    except SystemExit:
                        pass
                self.assertEqual(events.count("runtime_leftovers.start"), 1)
                if role == "full":
                    self.assertLess(events.index("log"), events.index("runtime_leftovers.start"))

    def test_exit_cleanup_exception_is_logged_and_does_not_replace_clean_exit(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-exit-guard-"))
        config = Path(folder) / "settings.json"
        config.write_text("{}", encoding="utf-8")
        portable_closed = []
        flushed = []

        class _FlushingHandler(logging.Handler):
            def emit(self, _record):
                pass

            def flush(self):
                flushed.append(True)

        def broken_release():
            raise TypeError("simulated release failure")

        ns, modules, _timers, _apps, _events, logger = self._build_env(
            config_path=config,
            instance_release=broken_release,
            portable_close=lambda: portable_closed.append(True),
            app_quit_error=RuntimeError("simulated quit failure"),
        )
        handler = _FlushingHandler()
        root_logger = logging.getLogger()
        root_logger.addHandler(handler)
        try:
            with mock.patch.dict(sys.modules, modules), \
                    self.assertLogs(logger, level="ERROR") as logs:
                with self.assertRaises(SystemExit) as exited:
                    ns["main"]()
        finally:
            root_logger.removeHandler(handler)

        self.assertEqual(exited.exception.code, 0)
        self.assertEqual(portable_closed, [True])
        self.assertGreaterEqual(len(flushed), 2)
        combined = "\n".join(logs.output)
        self.assertIn("Exit cleanup step application.quit failed", combined)
        self.assertIn("simulated quit failure", combined)
        self.assertIn("Exit cleanup step instance_release failed", combined)
        self.assertIn("simulated release failure", combined)

    def test_node_role_exit_cleanup_exception_is_logged_and_remaining_steps_run(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-node-exit-"))
        config = Path(folder) / "settings.json"
        config.write_text("{}", encoding="utf-8")
        lock_released = []

        def broken_input_release():
            raise RuntimeError("node input release failed")

        ns, modules, _timers, _apps, _events, logger = self._build_env(
            config_path=config,
            instance_release=lambda: lock_released.append(True),
            controller_release=broken_input_release,
            role_record={"role": "node"},
            node_run=lambda *_a, **_kw: "node-exited",
        )
        with mock.patch.dict(sys.modules, modules), \
                self.assertLogs(logger, level="ERROR") as logs:
            result = ns["main"]()

        self.assertEqual(result, "node-exited")
        self.assertEqual(lock_released, [True])
        self.assertIn("Exit cleanup step node_input_release failed", "\n".join(logs.output))

    def test_run_exit_step_swallows_handler_flush_failure(self):
        logger = logging.getLogger(f"test.win_exit_cleanup.flush.{id(self)}")
        logger.handlers.clear()
        logger.propagate = False

        class _BrokenFlushHandler(logging.Handler):
            def __init__(self):
                super().__init__()
                self.records = []

            def emit(self, record):
                self.records.append(record)

            def flush(self):
                raise OSError("disk full")

        handler = _BrokenFlushHandler()
        logger.addHandler(handler)
        ns = {"LOGGER": logger, "logging": logging}
        _load_main_functions(ns)
        try:
            ns["_run_exit_step"]("broken_step", lambda: (_ for _ in ()).throw(ValueError("bad state")))
        finally:
            logger.removeHandler(handler)

        self.assertEqual(len(handler.records), 1)
        self.assertIn("Exit cleanup step broken_step failed", handler.records[0].getMessage())


if __name__ == "__main__":
    unittest.main()
