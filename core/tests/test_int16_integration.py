import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
import contextlib
import shutil
import subprocess
from unittest import mock

from core import clipboard, display_peer_runtime, feature_flags, protocol


ROOT = Path(__file__).resolve().parents[2]


def function(path, name, globals_):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    node = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == name)
    namespace = dict(globals_)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / path), 'exec'), namespace)
    return namespace[name]


class IntegrationTests(unittest.TestCase):
    def test_identification_preserves_native_capability_budget(self):
        tree = ast.parse((ROOT / 'mac_app/bridge.py').read_text(encoding='utf-8'))
        capabilities = ast.literal_eval(next(item.value for item in tree.body if isinstance(item, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == 'CAPABILITIES' for target in item.targets)))
        base = feature_flags.headless_capabilities(capabilities)
        for platform in ('macos', 'windows', 'linux', 'ios', 'android'):
            for drag in (False, True):
                caps = ['file_drag_v1' if drag and cap == 'ping_rtt' else cap for cap in base]
                for grouped in (False, True):
                    with self.subTest(platform=platform, drag=drag, grouped=grouped):
                        offered = protocol.caps_for_peer(caps + (['group_intro_v1'] if grouped else []), platform)
                        self.assertLessEqual(len(offered), protocol.MAX_CAPS)
                        self.assertIn('media_keys', offered)
                        # Protect native drag by dropping identification first when slots run out.
                        self.assertEqual('identify_screens' in offered,
                                         platform in ('macos', 'windows', 'linux') and not drag)

    @mock.patch.object(feature_flags, 'HEADLESS_ENABLED', False)
    def test_disabled_gate_keeps_headless_unadvertised(self):
        self.assertEqual(feature_flags.headless_capabilities(
            ['displays', 'identify_screens', 'display_peer_v1', 'headless_display_v1']),
            ['displays', 'identify_screens', 'display_peer_v1'])
        with mock.patch.object(feature_flags, 'HEADLESS_ENABLED', True):
            self.assertEqual(feature_flags.headless_capabilities(['display_peer_v1']), ['display_peer_v1'])

    @mock.patch.object(feature_flags, 'HEADLESS_ENABLED', False)
    def test_disabled_native_entrypoints_stop_before_any_backend_work(self):
        for path, name in (
                ('mac_app/bridge.py', 'install_headless_session'),
                ('mac_app/bridge.py', 'install_headless_viewer'),
                ('mac_app/bridge.py', 'create_headless_viewer_runtime'),
                ('win_app/kvm_bridge_win.py', '_configure_headless_session'),
                ('win_app/kvm_bridge_win.py', 'install_headless_session'),
                ('win_app/kvm_bridge_win.py', 'install_headless_service'),
                ('win_app/kvm_bridge_win.py', 'create_headless_viewer_runtime'),
                ('win_app/sender.py', 'install_headless_viewer')):
            tree = ast.parse((ROOT / path).read_text(encoding='utf-8'))
            node = next(item for item in ast.walk(tree) if isinstance(item, ast.FunctionDef) and item.name == name)
            namespace = {'feature_flags': feature_flags}
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / path), 'exec'), namespace)
            arguments = [object()] * len(node.args.args)
            with self.subTest(path=path, name=name):
                self.assertFalse(namespace[name](*arguments))

    @mock.patch.object(feature_flags, 'HEADLESS_ENABLED', False)
    def test_dormant_display_peers_preserve_ordinary_crossing_models(self):
        names = {'zone_models', '_refresh_display_peers', '_display_peer_settings', '_represented_displays',
                 '_modifier_crossing_held'}
        gate = mock.patch.object(feature_flags, 'VM_DISPLAY_ENABLED', False)
        gate.start()
        self.addCleanup(gate.stop)
        tree = ast.parse((ROOT / 'win_app/sender.py').read_text(encoding='utf-8'))
        methods = [item for item in ast.walk(tree) if isinstance(item, ast.FunctionDef) and item.name in names]
        namespace = {'feature_flags': feature_flags}
        exec(compile(ast.Module(body=methods, type_ignores=[]), 'win_app/sender.py', 'exec'), namespace)
        sender_type = type('SyntheticSender', (), {name: namespace[name] for name in names})
        sender = sender_type()
        ordinary = SimpleNamespace(display=0)
        sender._lock = contextlib.nullcontext()
        sender._owner = object()
        sender.push_out = None
        sender._models = [(b'peer', ordinary)]
        sender._config = SimpleNamespace(display_peers={'assignments': {'0': {'peer': 'saved'}}})
        sender.crossing_held = False
        sender._display_peer_models = []
        sender._display_peer_signature = None
        sender._display_peer_source = None
        sender._display_peers = display_peer_runtime.Runtime('windows', mock.Mock())
        sender.display_peer_input_reason = lambda: ''
        sender._resistance = lambda: 24
        sender._local_screens = SimpleNamespace(reset=mock.Mock())
        sender._headless_rebuild_model = mock.Mock()
        sender.crossing_paused = False
        sender.redirecting = False
        sender.edges_held = False
        self.assertEqual(sender.zone_models(), [ordinary])
        self.assertEqual(sender._display_peer_models, [])
        sender._display_peers.live.assert_not_called()

    def test_disabled_mac_source_build_runs_no_newer_target_commands(self):
        script = (ROOT / 'mac_app/build_dmg.sh').read_text(encoding='utf-8')
        start = script.index('if [ "$HEADLESS_BUILD" = 1 ]; then')
        end = script.index('\nfi', start) + len('\nfi')
        bash = shutil.which('bash')
        if bash is None:
            self.skipTest('Bash is unavailable for the macOS build-script guard check')
        result = subprocess.run([bash, '-c', 'HEADLESS_BUILD=0\n' + script[start:end]],
                                env={'PATH': ''}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')

    def test_dead_key_down_stays_on_existing_local_path_when_headless_is_off(self):
        tree = ast.parse((ROOT / 'win_app/sender.py').read_text(encoding='utf-8'))
        node = next(item for item in ast.walk(tree) if isinstance(item, ast.FunctionDef)
                    and item.name == 'on_dead_key')
        namespace = {'Optional': __import__('typing').Optional, 'protocol': protocol}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'win_app/sender.py', 'exec'), namespace)
        sender = SimpleNamespace(_headless_input=mock.Mock(side_effect=AssertionError('unexpected headless call')),
                                 _owner=None)
        self.assertFalse(namespace['on_dead_key'](sender, 0xDE, True))
        sender._headless_input.assert_not_called()

    @mock.patch.object(feature_flags, 'HEADLESS_ENABLED', False)
    def test_composed_text_uses_headless_path_only_after_explicit_enable(self):
        tree = ast.parse((ROOT / 'win_app/sender.py').read_text(encoding='utf-8'))
        node = next(item for item in ast.walk(tree) if isinstance(item, ast.FunctionDef)
                    and item.name == 'on_text')
        namespace = {'Optional': __import__('typing').Optional, 'protocol': protocol,
                     'feature_flags': feature_flags}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'win_app/sender.py', 'exec'), namespace)
        sender = SimpleNamespace(_headless_input=mock.Mock(return_value=True), _owner=None)
        self.assertFalse(namespace['on_text'](sender, 'é', None, True))
        sender._headless_input.assert_not_called()
        with mock.patch.object(feature_flags, 'HEADLESS_ENABLED', True):
            self.assertTrue(namespace['on_text'](sender, 'é', None, True))
        sender._headless_input.assert_called_once_with(protocol.text_msg('é'))

    def test_rich_clipboard_uses_strict_reader_without_dropping_privacy(self):
        read = mock.Mock(return_value={'representations': {}, 'blocked': True,
                                      'reason': 'Excluded', 'files': []})
        adapter = SimpleNamespace(read_bundle=read, get_bundle=mock.Mock(), get_contents=mock.Mock())
        self.assertTrue(clipboard.read_bundle(adapter, {'excluded_apps': ['private-app']})['blocked'])
        read.assert_called_once_with(exclusions=['private-app'])
        adapter.get_bundle.assert_not_called()
        adapter.get_contents.assert_not_called()

    def test_native_read_failure_propagates_to_retry_owner(self):
        adapter = SimpleNamespace(read_bundle=mock.Mock(side_effect=OSError('unavailable')),
                                  get_contents=mock.Mock())
        with self.assertRaises(OSError):
            clipboard.read_bundle(adapter, {})
        adapter.get_contents.assert_not_called()

    def test_legacy_adapter_uses_strict_contents_when_available(self):
        adapter = SimpleNamespace(read_contents=mock.Mock(return_value=('ready', None)),
                                  get_contents=mock.Mock())
        self.assertEqual(clipboard.read_bundle(adapter, {})['representations'], {'text/plain': b'ready'})
        adapter.get_contents.assert_not_called()

    def test_advertised_windows_provider_failure_is_retryable(self):
        reader = function('win_app/clipboard_win.py', '_read_bytes',
                          {'MAX_REPRESENTATION_BYTES': 100})
        win32 = SimpleNamespace(GetClipboardData=lambda fmt: None,
                                IsClipboardFormatAvailable=lambda fmt: True)
        with self.assertRaises(OSError):
            reader(win32, object(), 1)
        win32.IsClipboardFormatAvailable = lambda fmt: False
        self.assertIsNone(reader(win32, object(), 1))

    def test_advertised_mac_provider_failure_is_retryable(self):
        class Lock:
            def __enter__(self):
                pass
            def __exit__(self, *args):
                pass

        board = SimpleNamespace(changeCount=lambda: 1)
        bundle = lambda *args, **kwargs: {'representations': {}, 'files': [], 'blocked': False}
        reader = function('mac_app/clipboard_mac.py', 'get_bundle', {
            'AppKit': SimpleNamespace(NSPasteboard=SimpleNamespace(generalPasteboard=lambda: board)),
            '_LOCK': Lock(), '_snapshot': lambda board, exclusions: (
                1, [(object(), ('public.utf8-plain-text',))], bundle()),
            '_empty_bundle': bundle, 'N_': lambda text: text,
            '_FILE_TYPE': 'public.file-url', '_NATIVE_TYPES': {'text/plain': 'public.utf8-plain-text'},
            '_bounded_data': lambda *args: None, 'MAX_REPRESENTATION_BYTES': 100, 'MAX_BUNDLE_BYTES': 100})
        with self.assertRaises(OSError):
            reader(strict=True)
        self.assertEqual(reader()['representations'], {})
