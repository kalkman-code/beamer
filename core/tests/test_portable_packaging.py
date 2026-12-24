"""Exercise the portable spec without importing Windows or GUI libraries."""
from pathlib import Path
from types import SimpleNamespace
import ast
import os
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]


class PortablePackagingTests(unittest.TestCase):
    def setUp(self):
        self.calls = {}
        temporary = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temporary.cleanup)
        self.audio_helpers = {
            'BEAMER_AUDIO_WINDOWS_HELPER': str(Path(temporary.name) / 'windows_audio.exe'),
            'BEAMER_AUDIO_OPUS_LIBRARY': str(Path(temporary.name) / 'opus.dll'),
        }
        for path in self.audio_helpers.values():
            Path(path).touch()
        self.native_runtime = Path(temporary.name) / 'native'
        self.native_files = {
            'headless-viewer.dll': '.', 'gst-bin/runtime.dll': 'gst-bin',
            'gst-bin/gst-plugin-scanner.exe': 'gst-bin', 'gst-plugins/gstapp.dll': 'gst-plugins',
        }
        for name in self.native_files:
            path = self.native_runtime / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.native_licence = self.native_runtime / 'Licences/GStreamer/COPYING'
        self.native_licence.parent.mkdir(parents=True)
        self.native_licence.write_text('Synthetic GStreamer licence fixture', encoding='utf-8')
        environment = mock.patch.dict(os.environ, dict(self.audio_helpers,
            BEAMER_HEADLESS_RUNTIME_DIR=str(self.native_runtime)))
        environment.start()
        self.addCleanup(environment.stop)

        def analysis(scripts, **options):
            self.calls.setdefault('analyses', []).append((scripts, options))
            if not scripts[0].endswith('drop_helper_main.py'):
                self.calls['analysis'] = (scripts, options)
            return SimpleNamespace(
                pure=['module'], scripts=scripts, datas=['assets'],
                binaries=[('ucrtbase.dll', 'system', 'BINARY'),
                          ('api-ms-win-core.dll', 'system', 'BINARY'),
                          ('Qt6Core.dll', 'qt', 'BINARY')],
            )

        def capture(name):
            def call(*args, **options):
                self.calls.setdefault(name + 's', []).append((args, options))
                if options.get('name') != 'BeamerDropHelper':
                    self.calls[name] = (args, options)
                return name
            return call

        self.spec = ROOT / 'win_app' / 'build_portable.spec'
        self.namespace = {
            'SPECPATH': str(self.spec.parent), 'workpath': str(Path(temporary.name) / 'work'), 'Analysis': analysis,
            'PYZ': capture('pyz'), 'EXE': capture('exe'), 'COLLECT': capture('collect'),
        }
        self.read_spec()

    def read_spec(self):
        exec(compile(self.spec.read_text(), self.spec.name, 'exec'), dict(self.namespace))

    def test_one_folder_build_runs_without_admin_or_extraction(self):
        scripts, analysis = self.calls['analysis']
        self.assertEqual(scripts, [str(ROOT / 'win_app' / 'portable_entry.py')])
        self.assertIn('kvm_bridge_win', analysis['hiddenimports'])
        self.assertEqual(analysis['runtime_hooks'], [str(ROOT / 'win_app' / 'hooks' / 'portable_storage.py')])
        args, options = self.calls['exe']
        self.assertIs(options['exclude_binaries'], True)
        self.assertIs(options['uac_admin'], False)
        self.assertIs(options['uac_uiaccess'], False)
        self.assertEqual(options['contents_directory'], '_internal')
        self.assertEqual(args[-1], [])
        self.assertNotIn('runtime_tmpdir', options)
        self.assertEqual(self.calls['collect'][1]['name'], 'Beamer-portable')

    def test_portable_contains_the_file_drag_helper_beside_beamer(self):
        # rc-win-private #36: without BeamerDropHelper.exe the portable disabled file drag.
        helper = [options for _, options in self.calls['exes'] if options.get('name') == 'BeamerDropHelper']
        self.assertEqual(len(helper), 1)
        self.assertIs(helper[0]['uac_admin'], False)
        self.assertFalse(helper[0].get('exclude_binaries', False), 'one file, like the Setup copy')
        self.assertIn([str(ROOT / 'win_app' / 'drop_helper_main.py')], [scripts for scripts, _ in self.calls['analyses']])
        script = (ROOT / 'win_app' / 'build_portable.ps1').read_text(encoding='utf-8')
        self.assertIn("$DropHelper = Join-Path $Payload 'BeamerDropHelper.exe'", script)
        self.assertIn('Move-Item $BuiltDropHelper $DropHelper', script)
        allowed = next(line for line in script.splitlines() if '$Unexpected = ' in line)
        self.assertIn("'BeamerDropHelper.exe'", allowed)
        self.assertIn('foreach ($Signed in @($Executable, $DropHelper))', script)
        # Beamer starts it from beside its own executable, which is the payload root.
        ipc = (ROOT / 'win_app' / 'drop_helper_ipc.py').read_text(encoding='utf-8')
        self.assertIn("Path(sys.executable).with_name('BeamerDropHelper.exe')", ipc)

    def test_qt_dlls_stay_beside_exe_and_system_stubs_stay_out(self):
        args, _ = self.calls['collect']
        self.assertEqual(args[0], 'exe')
        self.assertEqual(args[1], [('Qt6Core.dll', 'qt', 'BINARY')])
        self.assertEqual(args[2], ['assets'])

    def test_dynamic_core_modules_and_locales_are_included(self):
        _, options = self.calls['analysis']
        self.assertIn('core.effects', options['hiddenimports'])
        self.assertTrue(any(destination == 'locales' for _, destination in options['datas']))

    def test_enabled_audio_helpers_and_their_licence_are_included(self):
        _, options = self.calls['analysis']
        for path in self.audio_helpers.values():
            self.assertIn((path, '.'), options['binaries'])
        self.assertIn((str(ROOT / 'tools' / 'audio_follow' / 'opus-COPYING.txt'), 'Licences'),
                      options['datas'])

    def test_native_viewer_runtime_preserves_binary_paths_and_licence_text(self):
        _, options = self.calls['analysis']
        expected = {(path, '.') for path in self.audio_helpers.values()}
        expected.update((str(self.native_runtime / path), destination)
                        for path, destination in self.native_files.items())
        self.assertEqual(set(options['binaries']), expected)
        self.assertIn((str(self.native_licence), str(Path('Licences') / 'GStreamer')), options['datas'])

    def test_packaging_refuses_absent_native_runtime_or_viewer_library(self):
        with mock.patch.dict(os.environ, {'BEAMER_HEADLESS_RUNTIME_DIR': ''}):
            with self.assertRaisesRegex(ValueError, 'native headless viewer runtime'):
                self.read_spec()
        (self.native_runtime / 'headless-viewer.dll').unlink()
        with self.assertRaisesRegex(ValueError, 'native headless viewer library'):
            self.read_spec()

    def test_packaging_requires_native_licence_files_not_only_a_directory(self):
        self.native_licence.unlink()
        (self.native_licence.parent / 'empty').mkdir()
        with self.assertRaisesRegex(ValueError, 'GStreamer licence files'):
            self.read_spec()

    def test_each_windows_package_spec_ships_every_runtime_data_file(self):
        runtime_files = {Path('VERSION'), Path('core/design_preset.schema.json'),
                         Path('Beamer.ico'), Path('identify_layer_shell.py')}
        runtime_files.update(Path('locales') / path.name for path in (ROOT / 'locales').glob('*.po'))
        runtime_files.update(Path('assets') / path.relative_to(ROOT / 'win_app' / 'assets')
                             for path in (ROOT / 'win_app' / 'assets').rglob('*') if path.is_file())
        for spec in (ROOT / 'win_app' / 'build.spec', ROOT / 'win_app' / 'build_portable.spec'):
            with self.subTest(spec=spec.name):
                tree = ast.parse(spec.read_text(encoding='utf-8'), filename=str(spec))
                analysis = next(node for node in ast.walk(tree)
                                if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'Analysis')
                expression = next(keyword.value for keyword in analysis.keywords if keyword.arg == 'datas')
                datas = eval(compile(ast.Expression(expression), str(spec), 'eval'),
                             {'Path': Path, 'source_dir': spec.parent, 'audio_licences': [],
                              'headless_licences': [], 'source_data': []})
                packaged = set()
                for source, destination in datas:
                    source = Path(source)
                    if source.is_dir():
                        packaged.update(Path(destination) / path.relative_to(source)
                                        for path in source.rglob('*') if path.is_file())
                    elif source.is_file():
                        packaged.add(Path(destination) / source.name)
                self.assertFalse(runtime_files - packaged,
                                 f'{spec.name} omits {sorted(map(str, runtime_files - packaged))}')

    def test_neither_desktop_build_packs_the_test_sitecustomize(self):
        for name in ('build.spec', 'build_portable.spec'):
            with self.subTest(spec=name):
                tree = ast.parse((ROOT / 'win_app' / name).read_text(encoding='utf-8'))
                analysis = next(node for node in ast.walk(tree)
                                if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'Analysis')
                excludes = next(keyword.value for keyword in analysis.keywords if keyword.arg == 'excludes')
                self.assertIn('sitecustomize', ast.literal_eval(excludes))

    def test_runtime_only_hook_is_not_an_installed_module_probe(self):
        from tools.import_probe import module_names
        self.assertNotIn('portable_storage', module_names('win'))
        self.assertNotIn('hooks.portable_storage', module_names('win'))
        _, options = self.calls['analysis']
        self.assertNotIn('portable_storage', options['hiddenimports'])


if __name__ == '__main__':
    unittest.main()
