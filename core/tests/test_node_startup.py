"""Execute the real startup functions with OS entry points replaced, without creating a GUI."""

import ast
from contextlib import ExitStack
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import node_mode, node_receiver_runtime, node_runtime, node_storage, thread_cpu_log
from core.tests.test_node_mode import active


ROOT = Path(__file__).resolve().parents[2]


def main_function(relative, namespace):
    tree = ast.parse((ROOT / relative).read_text(encoding='utf-8'))
    node = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == 'main')
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / relative), 'exec'), namespace)
    return namespace['main']


class NodeStartupTests(unittest.TestCase):
    def setUp(self):
        self.qt_patches = ExitStack()
        self.addCleanup(self.qt_patches.close)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'settings.json'

    def records(self):
        for value in (active(), {'node_mode': {'schema': 999, 'role': 'node'}}):
            node_storage.write_document(self.path, value)
            yield value

    # Both main()s can reach core.thread_cpu_log.start(), a process-wide 600 s daemon sampler that
    # would outlive the test and capture every later start() in the process, so each test patches it.
    def test_mac_node_and_corrupt_role_return_before_full_configuration_controller_or_shell(self):
        for record in self.records():
            with self.subTest(record=record['node_mode']['schema']):
                lock = Mock()
                store = Mock(path=self.path)
                store.load.side_effect = AssertionError('Full configuration must not load')
                run = Mock()
                controller = Mock(side_effect=AssertionError('Full controller must not start'))
                namespace = dict(Path=Path, parse_args=lambda argv: SimpleNamespace(config=self.path, hidden=True,
                                     node_qualify=None, node_relaunch=False, quit=False, quit_pid=None,
                                     response_diagnostics=False),
                                 sys=SimpleNamespace(platform='darwin'), acquire_instance_lock=lambda: lock,
                                 AppKit=SimpleNamespace(NSApplication=Mock()), theme=Mock(),
                                 configure_logging=lambda: Mock(), crash_log=Mock(), LOG_DIRECTORY=self.path.parent,
                                 SettingsStore=lambda path: store, node_runtime=node_runtime,
                                 WakingController=controller)
                with patch.dict('sys.modules', {
                        'node_window': SimpleNamespace(run=run),
                        'app_beam_capture': SimpleNamespace(dispatch_native_worker=lambda: False)}), \
                        patch.object(thread_cpu_log, 'start'):
                    main_function('mac_app/kvm_bridge_app.py', namespace)([])
                run.assert_called_once()
                store.load.assert_not_called()
                controller.assert_not_called()
                lock.close.assert_called_once()

    def qt_startup(self, **flags):
        self.qt_patches.close()
        arguments = SimpleNamespace(identify_x11=None, config=self.path, relaunched=False, hidden=True,
                                    node_qualify=None, node_relaunch=False, quit=False, quit_pid=None,
                                    task_start=False)
        vars(arguments).update(flags)
        forbidden = lambda name: Mock(side_effect=AssertionError(name + ' must not run'))
        self.release = Mock()
        self.run_node = Mock()
        self.receiver_run = Mock()
        self.migrate = forbidden('Full startup migration')
        self.admin = SimpleNamespace(accept_task_start=Mock(return_value=False),
                                     relaunch_if_required=forbidden('Full administrator relaunch'))
        self.portable = SimpleNamespace(initialise=Mock(), enabled=lambda: False, close=Mock())
        self.namespace = dict(log_repeat=Mock(), runtime_leftovers=Mock(),
            sys=SimpleNamespace(argv=['Beamer'], platform='win32', exit=Mock()),
            portable_runtime=self.portable, parse_args=lambda: arguments,
            _claim_instance=Mock(return_value=self.release),
            _claim_instance_waiting=forbidden('Instance wait'), RELAUNCH_WAIT_SECONDS=15,
            activate_existing_instance=forbidden('Instance activation'),
            send_instance_quit=Mock(return_value=True),
            configure_logging=lambda: None, LOGGER=Mock(), _windows_kernel32=lambda: Mock(),
            _stay_unthrottled=Mock(), QApplication=Mock(return_value=Mock()),
            Qt=SimpleNamespace(HighDpiScaleFactorRoundingPolicy=SimpleNamespace(PassThrough=1)),
            theme=Mock(TYPE={'body': 13}), WindowsApplication=forbidden('Full shell'),
            _claim_input_controller=forbidden('Input controller'),
            app_config=SimpleNamespace(load_config=forbidden('Full configuration')),
            InstanceSignal=Mock(), VERSION='test',
            autostart_win=SimpleNamespace(can_run_for_current_user=lambda: True, migrate_legacy_task=self.migrate),
            ConfigError=ValueError)
        # Exercise the real startup migration guard, stopping at the native task boundary.
        tree = ast.parse((ROOT / 'win_app/kvm_bridge_win.py').read_text(encoding='utf-8'))
        helpers = [item for item in tree.body if isinstance(item, ast.FunctionDef)
                   and item.name in ('prepare_windows_startup', '_require_full_portable',
                                     '_delete_top_level_widgets', '_run_exit_step')]
        exec(compile(ast.Module(body=helpers, type_ignores=[]), '<startup-helpers>', 'exec'), self.namespace)
        self.qt_patches.enter_context(patch.dict('sys.modules', {
            'node_window': SimpleNamespace(run=self.run_node),
            'node_shell_qt': SimpleNamespace(run=self.receiver_run),
            'admin_mode': self.admin,
            'app_beam_capture': SimpleNamespace(dispatch_native_worker=lambda: False)}))
        self.sampler = self.qt_patches.enter_context(patch.object(thread_cpu_log, 'start'))
        self.session_close = self.qt_patches.enter_context(patch.object(
            node_runtime.NodeSession, 'close', autospec=True, side_effect=node_runtime.NodeSession.close))
        return main_function('win_app/kvm_bridge_win.py', self.namespace)

    def assert_managed_startup(self, main, expected_role):
        main()
        self.sampler.assert_called_once_with(self.namespace['LOGGER'])
        self.run_node.assert_called_once()
        session = self.run_node.call_args.args[0]
        self.assertIsInstance(session, node_runtime.NodeSession)
        self.assertEqual(session.view()['role'], expected_role)
        self.session_close.assert_called_once_with(session)
        # Full and managed Node intentionally share one instance lease.
        self.namespace['_claim_instance'].assert_called_once_with()
        self.release.assert_called_once_with()
        self.portable.close.assert_called_once_with()
        self.migrate.assert_not_called()
        self.admin.relaunch_if_required.assert_not_called()
        self.namespace['app_config'].load_config.assert_not_called()
        self.namespace['WindowsApplication'].assert_not_called()
        self.namespace['_claim_input_controller'].assert_not_called()
        self.namespace['InstanceSignal'].assert_not_called()
        factory = self.run_node.call_args.kwargs['signal_factory']
        activate, quit = Mock(), Mock()
        factory(activate, quit)
        self.namespace['InstanceSignal'].assert_called_once_with(activate, quit=quit)

    def test_qt_node_and_corrupt_role_return_before_full_effects(self):
        for record in self.records():
            with self.subTest(record=record['node_mode']['schema']):
                expected = 'node' if record['node_mode']['schema'] == 1 else 'recovery'
                self.assert_managed_startup(self.qt_startup(), expected)

    def test_qt_unreadable_authority_uses_real_recovery_without_full_effects(self):
        node_storage.write_document(self.path, active())
        marker = node_storage.authority_path(self.path)
        authority = marker.read_text()
        for damaged in ('invalid JSON', 'directory', 'permission denied'):
            with self.subTest(authority=damaged):
                if marker.is_dir():
                    marker.rmdir()
                elif marker.exists():
                    marker.unlink()
                if damaged == 'directory':
                    marker.mkdir()
                else:
                    marker.write_text(authority if damaged == 'permission denied' else '{')
                main = self.qt_startup()
                if damaged == 'permission denied':
                    original = Path.read_text
                    denied = Mock(side_effect=PermissionError('synthetic unreadable authority'))
                    def read_text(path, *args, **kwargs):
                        if path.resolve() == marker.resolve():
                            return denied()
                        return original(path, *args, **kwargs)
                    self.qt_patches.enter_context(patch.object(Path, 'read_text', read_text))
                self.assert_managed_startup(main, 'recovery')
                if damaged == 'permission denied':
                    self.assertGreaterEqual(denied.call_count, 2)

    def test_qt_damaged_settings_open_the_recovery_window(self):
        for text in ('{"schema": 6, "mach', '', '[]', '\ufeff{"schema": 6}'):
            with self.subTest(text=text):
                self.path.write_text(text, encoding='utf-8')
                self.assert_managed_startup(self.qt_startup(), 'recovery')

    def test_qt_config_alias_dispatches_managed_settings(self):
        node_storage.write_document(self.path, active())
        self.assert_managed_startup(self.qt_startup(config=self.path.with_name('config.json')), 'node')

    def test_qt_confirmed_full_runs_migration_and_elevation_before_full_configuration(self):
        for saved in ({}, {'node_mode': node_mode.FULL_RECORD}):
            with self.subTest(saved=saved):
                node_storage.write_document(self.path, saved)
                main = self.qt_startup()
                order = []
                self.migrate.side_effect = lambda: order.append('migration')
                self.admin.relaunch_if_required.side_effect = lambda *a, **k: order.append('admin') or False
                self.namespace['app_config'].load_config.side_effect = AssertionError('reached Full configuration')
                with self.assertRaisesRegex(AssertionError, 'reached Full configuration'):
                    main()
                self.assertEqual(order, ['migration', 'admin'])
                self.migrate.assert_called_once_with()
                self.admin.relaunch_if_required.assert_called_once_with(self.path.resolve(), hidden=True, task_start=False)
                self.namespace['_claim_instance'].assert_called_once_with()
                self.release.assert_called_once_with()
                self.portable.close.assert_called_once_with()
                self.run_node.assert_not_called()

    def test_qt_full_administrator_relaunch_releases_lease_without_constructing_app(self):
        node_storage.write_document(self.path, {})
        main = self.qt_startup()
        self.migrate.side_effect = None
        self.admin.relaunch_if_required.side_effect = None
        self.admin.relaunch_if_required.return_value = True
        main()
        self.migrate.assert_called_once_with()
        self.admin.relaunch_if_required.assert_called_once_with(self.path.resolve(), hidden=True, task_start=False)
        self.release.assert_called_once_with()
        self.namespace['QApplication'].assert_not_called()
        self.run_node.assert_not_called()

    def test_qt_managed_relaunch_wait_retains_shared_lease(self):
        node_storage.write_document(self.path, active())
        main = self.qt_startup(node_relaunch=True)
        claim = self.namespace['_claim_instance']
        claim.return_value = None
        waiting = self.namespace['_claim_instance_waiting']
        waiting.side_effect = None
        waiting.return_value = self.release
        self.assert_managed_startup(main, 'node')
        waiting.assert_called_once_with(15, claim=claim)

    def test_qt_node_window_failure_closes_session_and_lease(self):
        node_storage.write_document(self.path, active())
        main = self.qt_startup()
        self.run_node.side_effect = RuntimeError('synthetic Node window failure')
        with self.assertRaisesRegex(RuntimeError, 'synthetic Node window failure'):
            main()
        self.session_close.assert_called_once_with(self.run_node.call_args.args[0])
        self.release.assert_called_once_with()
        self.portable.close.assert_called_once_with()

    def test_qt_receiver_only_node_keeps_its_early_branch_and_both_leases(self):
        from core.tests.test_node_receiver_runtime import NodeRuntimeTests
        fixture = NodeRuntimeTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.enrol()
        self.assertEqual(node_receiver_runtime.startup_role(fixture.path)['role'], 'node')
        for failure in (False, True):
            with self.subTest(window_failure=failure):
                main = self.qt_startup(config=fixture.path)
                input_release = Mock()
                self.namespace['_claim_input_controller'].side_effect = None
                self.namespace['_claim_input_controller'].return_value = input_release
                if failure:
                    self.receiver_run.side_effect = RuntimeError('synthetic receiver window failure')
                    with self.assertRaisesRegex(RuntimeError, 'synthetic receiver window failure'):
                        main()
                else:
                    main()
                self.receiver_run.assert_called_once()
                self.namespace['_claim_instance'].assert_called_once_with()
                self.namespace['_claim_input_controller'].assert_called_once_with()
                input_release.assert_called_once_with()
                self.release.assert_called_once_with()
                self.migrate.assert_not_called()
                self.admin.relaunch_if_required.assert_not_called()
                self.namespace['QApplication'].assert_not_called()
                self.run_node.assert_not_called()

    def test_qt_quit_pid_returns_before_role_reads_or_startup_effects(self):
        for result in (True, False):
            with self.subTest(quit_sent=result):
                main = self.qt_startup(quit=True, quit_pid=12345)
                self.namespace['send_instance_quit'].return_value = result
                with patch.object(node_receiver_runtime, 'startup_role', side_effect=AssertionError('role read')), \
                        patch.object(node_storage, 'startup_role', side_effect=AssertionError('role read')):
                    with self.assertRaises(SystemExit) as raised:
                        main()
                self.assertEqual(raised.exception.code, 0 if result else 1)
                self.namespace['send_instance_quit'].assert_called_once_with(pid=12345)
                self.namespace['_claim_instance'].assert_not_called()
                self.portable.initialise.assert_not_called()
                self.migrate.assert_not_called()
                self.admin.relaunch_if_required.assert_not_called()
                self.namespace['QApplication'].assert_not_called()

    def test_qt_portable_validates_only_decrypted_role_and_skips_full_startup_effects(self):
        # The on-disk blob cannot be interpreted as plain settings.
        self.path.write_bytes(b'not plain JSON: encrypted portable settings')
        for saved in ({}, active(), {'node_mode': {'schema': 999, 'role': 'node'}}):
            with self.subTest(role=saved.get('node_mode', {}).get('role', 'full')):
                main = self.qt_startup()
                self.portable.enabled = lambda: True
                self.portable.settings_path = lambda: self.path
                self.portable.store = SimpleNamespace(read=Mock(return_value=saved))
                self.namespace['unlock_portable'] = Mock(return_value=True)
                with patch.object(node_storage, 'startup_role', side_effect=AssertionError('encrypted role read')):
                    if saved == {}:
                        with self.assertRaisesRegex(AssertionError, 'Full configuration'):
                            main()
                    else:
                        with self.assertRaises(SystemExit):
                            main()
                self.portable.store.read.assert_called_once_with()
                self.migrate.assert_not_called()
                self.admin.relaunch_if_required.assert_not_called()
                self.release.assert_called_once_with()
                self.portable.close.assert_called_once_with()
                self.run_node.assert_not_called()
