
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
WIN_APP = ROOT / 'win_app'
packed = runpy.run_path(str(ROOT / 'tools' / 'packed_libraries.py'))
EXECUTABLES = {
    'build.spec': {'kvm_bridge_win.py': 'Beamer', 'drop_helper_main.py': 'BeamerDropHelper'},
    'build_portable.spec': {'portable_entry.py': 'Beamer', 'drop_helper_main.py': 'BeamerDropHelper'},
    'secure_build.spec': {'secure_worker.py': 'BeamerSecure'},
    'node.spec': {'node_entry.py': 'BeamerNode'},
}


class PackedLibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def place(self, *parts):
        path = self.folder.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return str(path)

    def refuse(self, *rows, named=()):
        packed['refuse_strays'](rows, self.folder, 'Beamer.exe', named,
                                [self.folder / root for root in ('python', 'repo', 'windows')])

    def test_libraries_from_the_three_allowed_places_pass(self):
        self.refuse(('a.dll', self.place('python', 'DLLs', 'a.dll'), 'BINARY'),
                    ('b.dll', self.place('repo', 'build', 'b.dll'), 'BINARY'),
                    ('c.dll', self.place('windows', 'System32', 'c.dll'), 'BINARY'))

    def test_any_other_library_is_refused_whatever_its_name(self):
        for name in ('libcrypto-3-x64.dll', 'libssl-3-x64.dll', 'zlib1.dll', 'python313.dll', 'extra.pyd'):
            with self.subTest(name=name):
                source = self.place('Git', 'mingw64', 'bin', name)
                with self.assertRaises(SystemExit) as stopped:
                    self.refuse(('fine.dll', self.place('python', 'fine.dll'), 'BINARY'), (name, source, 'BINARY'))
                message = str(stopped.exception)
                self.assertIn(f'{name} from {source}', message)
                self.assertIn('Beamer.exe would pack 1 file(s)', message)
                self.assertNotIn('fine.dll', message)

    def test_a_file_the_recipe_names_passes_but_not_its_neighbours(self):
        opus, stray = self.place('build', 'opus.dll'), self.place('build', 'libssl-3-x64.dll')
        self.refuse(('opus.dll', opus, 'BINARY'), named=[(opus, '.')])
        with self.assertRaisesRegex(SystemExit, 'would pack 1 file'):
            self.refuse(('opus.dll', opus, 'BINARY'), ('libssl-3-x64.dll', stray, 'BINARY'), named=[(opus, '.')])

    def test_a_folder_that_only_starts_with_an_allowed_name_is_outside(self):
        with self.assertRaises(SystemExit):
            self.refuse(('a.dll', self.place('python-other', 'a.dll'), 'BINARY'))

    def test_a_path_that_climbs_out_is_outside(self):
        self.place('Git', 'a.dll')
        self.place('python', 'b.dll')
        with self.assertRaises(SystemExit):
            self.refuse(('a.dll', str(self.folder / 'python' / '..' / 'Git' / 'a.dll'), 'BINARY'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows paths ignore case')
    def test_case_does_not_matter_on_windows(self):
        self.refuse(('a.dll', self.place('python', 'a.dll').upper(), 'BINARY'))

    def test_real_roots_are_the_environment_its_python_the_repo_and_windows(self):
        with mock.patch.dict(os.environ, {'SystemRoot': str(self.folder)}):
            self.assertEqual(packed['allowed_roots'](ROOT),
                             [Path(sys.prefix), Path(sys.base_prefix), ROOT, self.folder])

    def run_spec(self, name, stray=None):
        built = []
        runtime = self.folder / 'runtime'
        self.place('runtime', 'headless-viewer.dll')
        self.place('runtime', 'Licences', 'GStreamer', 'COPYING')
        environment = {'BEAMER_HEADLESS_RUNTIME_DIR': str(runtime), 'BEAMER_BUILD': '8400',
                       'BEAMER_AUDIO_WINDOWS_HELPER': self.place('runtime', 'windows_audio.exe'),
                       'BEAMER_AUDIO_OPUS_LIBRARY': self.place('runtime', 'opus.dll')}
        own = str(WIN_APP / 'Beamer.ico')
        outside = self.place('Git', 'libcrypto-3-x64.dll')

        def analysis(scripts, binaries, **_options):
            binaries = [('own.dll', own, 'BINARY')] + [(Path(source).name, source, 'BINARY') for source, _ in binaries]
            if Path(scripts[0]).name == stray:
                binaries.append(('libcrypto-3-x64.dll', outside, 'BINARY'))
            return SimpleNamespace(binaries=binaries, pure=[], scripts=[], datas=[])

        with mock.patch.dict(os.environ, environment):
            runpy.run_path(str(WIN_APP / name), init_globals={
                'SPECPATH': str(WIN_APP), 'workpath': str(self.folder / 'work'), 'Analysis': analysis,
                'PYZ': lambda *args, **options: None, 'COLLECT': lambda *args, **options: None,
                'EXE': lambda *args, **options: built.append(options['name'])})
        return built

    def test_every_recipe_stops_before_building_the_executable_with_a_stray(self):
        self.assertEqual(set(EXECUTABLES), {path.name for path in WIN_APP.glob('*.spec')})
        for spec, scripts in EXECUTABLES.items():
            with self.subTest(spec=spec):
                self.assertEqual(self.run_spec(spec), list(scripts.values()))
            for script, executable in scripts.items():
                with self.subTest(spec=spec, script=script), self.assertRaisesRegex(
                        SystemExit, f'^{executable}.exe would pack'):
                    self.run_spec(spec, script)


if __name__ == '__main__':
    unittest.main()
