import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'run_folder.sh'
WINDOWS_SCRIPT = SCRIPT.with_suffix('.ps1')


@unittest.skipIf(sys.platform == 'win32', 'requires a POSIX shell')
class RunFolderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='run folder ')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def run_script(self, *arguments, **env):
        return subprocess.run(['bash', str(SCRIPT), *arguments], capture_output=True, text=True,
                              env=dict({'PATH': os.environ['PATH'], 'HOME': str(self.root)}, **env))

    def test_every_run_gets_a_new_dated_folder(self):
        folders = []
        for _ in range(2):
            result = self.run_script('build', BEAMER_RUN_ROOT=str(self.root))
            self.assertEqual(result.returncode, 0, result.stderr)
            folders.append(Path(result.stdout.strip()))
        self.assertNotEqual(*folders)
        for folder in folders:
            self.assertTrue(folder.is_dir())
            self.assertEqual(folder.parent, self.root)
            self.assertRegex(folder.name, r'^\d{2}-\d{2}-\d{4}-beamer-build-\w{6}$')

    def test_finish_records_the_result(self):
        for status, expected in (('0', 'DONE\n'), ('7', 'FAILED exit 7\n')):
            self.assertEqual(self.run_script('--finish', str(self.root), status).returncode, 0)
            self.assertEqual((self.root / 'job-status.md').read_text(), expected)

    def test_fallback_root_is_used_when_no_other_is_known(self):
        script = self.root / 'tools/run_folder.sh'
        script.parent.mkdir()
        script.write_text(SCRIPT.read_text())
        result = subprocess.run(['bash', str(script), 'build', str(self.root / 'dist')], capture_output=True,
                                text=True, env={'PATH': os.environ['PATH'], 'HOME': str(self.root)})
        self.assertEqual(Path(result.stdout.strip()).parent, self.root / 'dist')

    @unittest.skipUnless(sys.platform == 'darwin', 'uses the BSD stat of the Mac installer')
    def test_beside_refuses_another_volume(self):
        self.assertEqual(self.run_script('--beside', str(self.root), 'x',
                                         BEAMER_RUN_ROOT=str(self.root)).returncode, 0)
        result = self.run_script('--beside', '/dev', 'x', BEAMER_RUN_ROOT=str(self.root))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not on the same volume', result.stderr)

    def test_bad_labels_are_refused(self):
        for label in ('', '../x', 'a b', 'A'):
            self.assertEqual(self.run_script(label, BEAMER_RUN_ROOT=str(self.root)).returncode, 2, label)


@unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell')
class WindowsRunFolderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='run folder ')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def run_script(self, body, shell='powershell', **env):
        environment = {key: value for key, value in os.environ.items() if key not in ('PSModulePath', 'BEAMER_RUN_ROOT')}
        script = self.root / 'probe.ps1'
        script.write_text("$ErrorActionPreference = 'Stop'\n. '" + str(WINDOWS_SCRIPT) + "'\n" + body, encoding='utf-8-sig')
        return subprocess.run([shell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                              capture_output=True, text=True, timeout=60, env=dict(environment, **env))

    def make_build(self, name, status='DONE', executable='dist/Beamer.exe'):
        build = self.root / 'builds' / name
        (build / executable).parent.mkdir(parents=True)
        (build / executable).touch()
        (build / 'job-status.md').write_text(status + '\n')
        return build

    def resolve(self, path, kind='app'):
        return self.run_script(f"Resolve-BeamerBuildFolder -Path '{path}' -Kind {kind}")

    def test_every_run_gets_a_new_dated_folder_and_a_status(self):
        for shell in filter(shutil.which, ('powershell', 'pwsh')):
            with self.subTest(shell=shell):
                result = self.run_script("$a = New-BeamerRunFolder 'build'; $b = New-BeamerRunFolder 'build'\n"
                                         'Get-Content "$a\\job-status.md"; Complete-BeamerRunFolder $a; Complete-BeamerRunFolder $b -Failed\n$a; $b',
                                         shell, BEAMER_RUN_ROOT=str(self.root / 'runs'))
                self.assertEqual(result.returncode, 0, result.stderr)
                first, *folders = result.stdout.split('\n')[:3]
                self.assertEqual(first.strip(), 'WORKING')
                folders = [Path(folder.strip()) for folder in folders]
                self.assertNotEqual(*folders)
                for folder, status in zip(folders, ('DONE\n', 'FAILED\n')):
                    self.assertEqual(folder.parent, self.root / 'runs')
                    self.assertRegex(folder.name, r'^\d{2}-\d{2}-\d{4}-beamer-build-[0-9a-f]{8}$')
                    self.assertEqual((folder / 'job-status.md').read_text(), status)

    def test_bad_labels_are_refused(self):
        for label in ('../x', 'a b', 'A'):
            self.assertNotEqual(self.run_script(f"New-BeamerRunFolder '{label}'", BEAMER_RUN_ROOT=str(self.root)).returncode, 0, label)

    def test_a_step_takes_the_one_printed_folder_and_stops_on_two(self):
        one = self.run_script("Get-BeamerPrintedBuildFolder @('', 'x', 'Build folder: E:\\a b\\c')")
        self.assertEqual(one.stdout.strip(), 'E:\\a b\\c', one.stderr)
        for lines in ("@('x')", "@('Build folder: a', 'Build folder: b')"):
            self.assertNotEqual(self.run_script(f'Get-BeamerPrintedBuildFolder {lines}').returncode, 0, lines)

    def test_a_build_folder_is_the_one_given_or_the_only_one_inside(self):
        build = self.make_build('first')
        for path in (build, build.parent):
            result = self.resolve(path)
            self.assertEqual(result.stdout.strip(), str(build), result.stderr)
        self.make_build('second')
        self.assertIn('More than one Beamer app build', ' '.join(self.resolve(build.parent).stderr.split()))
        self.assertEqual(self.resolve(build).stdout.strip(), str(build))
        self.assertIn('No Beamer portable build', ' '.join(self.resolve(build, 'portable').stderr.split()))

    def test_an_unfinished_build_is_refused(self):
        for status in ('WORKING', 'FAILED'):
            build = self.make_build(status, status)
            self.assertIn('did not finish', ' '.join(self.resolve(build).stderr.split()))


if __name__ == '__main__':
    unittest.main()
