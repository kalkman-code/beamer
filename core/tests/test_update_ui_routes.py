"""Execute the real update action methods against record-only UI adapters."""

import ast
from pathlib import Path
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[2]


def methods(folder, class_name, names, namespace):
    tree = ast.parse((ROOT / folder / ('kvm_bridge_app.py' if folder == 'mac_app' else 'kvm_bridge_win.py')).read_text(encoding='utf-8'))
    owner = next(item for item in tree.body if isinstance(item, ast.ClassDef) and item.name == class_name)
    selected = [item for item in owner.body if isinstance(item, ast.FunctionDef) and item.name in names]
    if len(selected) != len(names):
        raise AssertionError('Missing update route: ' + str(set(names) - {item.name for item in selected}))
    for item in selected:
        item.decorator_list = []
    exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])), str(ROOT / folder), 'exec'), namespace)
    return namespace


class UpdateRouteTests(unittest.TestCase):
    def mac(self, frozen=True):
        opened, prepare, factory = Mock(), Mock(), Mock()
        appkit = SimpleNamespace(NSBundle=SimpleNamespace(mainBundle=lambda: SimpleNamespace(
            bundlePath=lambda: '/synthetic/Beamer.app')), NSWorkspace=SimpleNamespace(
            sharedWorkspace=lambda: SimpleNamespace(openURL_=opened)),
            NSURL=SimpleNamespace(URLWithString_=lambda value: value))
        # The lazy App page renders the stored update state through this refresh (399ebd0d0).
        names = ('downloadUpdate_', 'openUpdate_', '_show_update_install', '_refresh_app_update')
        namespace = methods('mac_app', 'ControlWindow', names, {
                'sys': SimpleNamespace(frozen=frozen), 'AppKit': appkit,
                'AppHelper': SimpleNamespace(callAfter=Mock()),
                'tr': lambda value: value, 'motion': SimpleNamespace(set_hidden=Mock()),
                'update_runtime': SimpleNamespace(InstallJob=factory, status_text=lambda state: state),
                'update_install_module': SimpleNamespace(prepare_update=prepare)})
        window = SimpleNamespace(_update=('1.6.0', 'https://beamerapp.co.uk/updates'),
            update_url='https://beamerapp.co.uk/updates', quit_handler=Mock(),
            _update_check_state=None, _update_install_state=None,
            update_button=SimpleNamespace(set_enabled=Mock(), set_title=Mock(), view=object()),
            update_action=SimpleNamespace(set_enabled=Mock()), update_page_notes=SimpleNamespace(view=object()),
            check_updates_button=SimpleNamespace(set_enabled=Mock()),
            update_status=SimpleNamespace(set=Mock()))
        for name in names:
            setattr(window, name, MethodType(namespace[name], window))
        return window, opened, prepare, factory

    def win(self, *, frozen=True, portable=False, platform='win32'):
        opened, prepare, factory = Mock(), Mock(), Mock()
        namespace = methods('win_app', 'WindowsApplication', {'download_update', '_show_update_install'}, {
            'sys': SimpleNamespace(frozen=frozen, platform=platform, executable='C:/Synthetic/Beamer.exe'),
            'portable_runtime': SimpleNamespace(enabled=lambda: portable),
            'portal': SimpleNamespace(sandboxed=lambda: False), 'QDesktopServices': SimpleNamespace(openUrl=opened),
            'QUrl': lambda value: value, 'update_install_module': SimpleNamespace(prepare_update=prepare),
            'update_runtime': SimpleNamespace(InstallJob=factory, status_text=lambda state: state),
            'secure_settings': SimpleNamespace(update_ends_approvals=lambda: False), 'VERSION': '1.5.19'})
        window = SimpleNamespace(_update=('1.6.0', 'https://beamerapp.co.uk/updates'),
            update_checker=SimpleNamespace(download_url='https://beamerapp.co.uk/portable.zip'),
            open_update=Mock(), quit=Mock(), _refresh_update_notice=Mock(), bridge=SimpleNamespace(update_install_callback=SimpleNamespace(emit=Mock())),
            update_button=SimpleNamespace(setEnabled=Mock()), update_action=SimpleNamespace(setEnabled=Mock()),
            update_status=SimpleNamespace(setText=Mock()))
        for name in ('download_update', '_show_update_install'):
            setattr(window, name, MethodType(namespace[name], window))
        return window, opened, prepare, factory

    def test_mac_whats_new_never_starts_installation(self):
        window, opened, _prepare, factory = self.mac()
        window.openUpdate_(None)
        opened.assert_called_once_with(window.update_url)
        factory.assert_not_called()

    def test_installed_mac_download_stages_the_exact_running_bundle(self):
        window, opened, prepare, factory = self.mac()
        window.downloadUpdate_(None)
        opened.assert_not_called()
        self.assertEqual(factory.call_args.args, ('1.6.0', 'darwin'))
        asset = SimpleNamespace(path='download.dmg', version='1.6.0', sha256='a' * 64)
        factory.call_args.kwargs['prepare'](asset)
        prepare.assert_called_once_with(asset.path, asset.version, asset.sha256, '/synthetic/Beamer.app')
        self.assertIs(factory.call_args.kwargs['quit'], window.quit_handler)
        factory.return_value.start.assert_called_once()

    def test_source_mac_keeps_manual_download(self):
        window, opened, _prepare, factory = self.mac(frozen=False)
        window.downloadUpdate_(None)
        opened.assert_called_once_with(window.update_url)
        factory.assert_not_called()

    def test_installed_windows_stages_running_exe_and_uses_ui_dispatch(self):
        window, opened, prepare, factory = self.win()
        window.download_update()
        opened.assert_not_called()
        asset = SimpleNamespace(path='download.exe', version='1.6.0', sha256='a' * 64)
        factory.call_args.kwargs['prepare'](asset)
        # The running VERSION; prepare_update checks Beamer.exe's ProductVersion against it.
        prepare.assert_called_once_with(asset.path, asset.version, asset.sha256, 'C:/Synthetic/Beamer.exe',
                                        running_version='1.5.19')
        self.assertIs(factory.call_args.kwargs['quit'], window.quit)
        callback = Mock()
        factory.call_args.kwargs['dispatch'](callback)
        window.bridge.update_install_callback.emit.assert_called_once_with(callback)

    def test_portable_and_linux_keep_their_existing_manual_routes(self):
        window, opened, _prepare, factory = self.win(portable=True)
        window.download_update()
        opened.assert_called_once_with(window.update_checker.download_url)
        factory.assert_not_called()
        window, opened, _prepare, factory = self.win(platform='linux')
        window.download_update()
        window.open_update.assert_called_once()
        factory.assert_not_called()

    def test_a_failure_from_the_last_run_stays_until_the_first_automatic_check_after_it(self):
        window, *_ = self.mac()
        namespace = methods('mac_app', 'ControlWindow', ('show_update', 'show_previous_update_failure'), {
            'sys': SimpleNamespace(frozen=True), 'tr': lambda value: value})
        for name in ('show_update', 'show_previous_update_failure'):
            setattr(window, name, MethodType(namespace[name], window))
        window.controller = SimpleNamespace(cfg=SimpleNamespace(check_updates=True))
        window.update_action.set_title = window._refresh_update_notice = Mock()
        window._previous_update_failed = False
        found = ('1.6.5', 'https://beamerapp.co.uk/updates')
        window.show_previous_update_failure(found)
        self.assertEqual(window.update_status.set.call_args.args, ('failed',))
        window.show_update(found)
        self.assertEqual(window.update_status.set.call_args.args, ('failed',))
        window.show_update(found)
        self.assertIsNone(window._update_install_state)
        window.show_previous_update_failure(found)
        window._show_update_install('downloading')
        window.show_update(found)
        self.assertNotEqual(window._update_install_state, 'failed')

    def test_duplicate_click_and_progress_controls(self):
        for build, action in ((self.mac, 'downloadUpdate_'), (self.win, 'download_update')):
            window, _opened, _prepare, factory = build()
            window._update_install_job = SimpleNamespace(running=True)
            getattr(window, action)(None) if action.endswith('_') else getattr(window, action)()
            factory.assert_not_called()
            window._show_update_install('installing')
            window._show_update_install('failed')
            setter = window.update_button.set_enabled if hasattr(window.update_button, 'set_enabled') else window.update_button.setEnabled
            self.assertEqual(setter.call_args_list[0].args, (False,))
            self.assertEqual(setter.call_args_list[-1].args, (True,))


if __name__ == '__main__':
    unittest.main()
