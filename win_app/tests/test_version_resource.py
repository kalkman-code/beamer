"""Every Windows executable carries VERSION and the build number in its version resource.

Without one, Windows reports an empty ProductVersion for Beamer.exe, and the update helper's check
that it replaces the Beamer which offered the update compares nothing."""

import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
WIN_APP = ROOT / 'win_app'
resource = runpy.run_path(str(ROOT / 'tools' / 'windows_version_resource.py'))


def project(version):
    folder = Path(tempfile.mkdtemp())
    (folder / 'VERSION').write_text(version + '\n', encoding='utf-8')
    return folder


class VersionTextTests(unittest.TestCase):
    def text(self, version, build='8400'):
        folder = project(version)
        try:
            with mock.patch.dict(os.environ, {'BEAMER_BUILD': build}):
                return resource['version_text'](folder, 'Beamer', 'Beamer')
        finally:
            shutil.rmtree(folder)

    def test_release_carries_version_and_build(self):
        text = self.text('1.6.0')
        self.assertIn("StringStruct('ProductVersion', '1.6.0')", text)
        self.assertIn("StringStruct('FileVersion', '1.6.0.8400')", text)
        self.assertIn("StringStruct('OriginalFilename', 'Beamer.exe')", text)
        self.assertIn('filevers=(1, 6, 0, 8400), prodvers=(1, 6, 0, 8400)', text)
        self.assertIn('flags=0x0,', text)

    def test_prerelease_keeps_its_label_and_is_flagged(self):
        text = self.text('1.6.1-rc.2')
        self.assertIn("StringStruct('ProductVersion', '1.6.1-rc.2')", text)
        self.assertIn('filevers=(1, 6, 1, 8400)', text)
        self.assertIn('flags=0x2,', text)

    def test_unusable_numbers_refuse_to_build(self):
        for build in ('0', '65536', '12a', '١'):
            with self.subTest(build=build), self.assertRaisesRegex(ValueError, 'build number'):
                self.text('1.6.0', build)
        for version in ('dev', '1.6', '1.6.0-nightly.1', '1.6.0.1'):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'VERSION'):
                self.text(version)

    def test_build_number_defaults_to_the_commit_count(self):
        if shutil.which('git') is None:
            self.skipTest('git is required')
        count = subprocess.run(['git', '-C', str(ROOT), 'rev-list', '--count', 'HEAD'],
                               capture_output=True, text=True)
        if count.returncode:
            # A source snapshot without .git has no commit count; release builds set BEAMER_BUILD.
            self.skipTest('needs a git checkout')
        expected = count.stdout.strip()
        environment = {key: value for key, value in os.environ.items() if key != 'BEAMER_BUILD'}
        with mock.patch.dict(os.environ, environment, clear=True):
            self.assertEqual(resource['build_number'](ROOT), int(expected))


class SpecTests(unittest.TestCase):
    """Run each Windows spec with stand-in PyInstaller classes and read the version file it passes."""

    def run_spec(self, name):
        executables = []

        def analysis(*args, **kwargs):
            if name == 'secure_build.spec':
                self.assertIn((str(ROOT / 'VERSION'), '.'), kwargs.get('datas', []))
            return SimpleNamespace(binaries=[], pure=[], scripts=[], datas=[])

        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / 'runtime'
            licences = runtime / 'Licences' / 'GStreamer'
            licences.mkdir(parents=True)
            (licences / 'COPYING').write_text('Synthetic licence fixture', encoding='utf-8')
            (runtime / 'headless-viewer.dll').touch()
            helper, opus = runtime / 'windows_audio.exe', runtime / 'opus.dll'
            helper.touch()
            opus.touch()
            environment = {'BEAMER_HEADLESS_RUNTIME_DIR': str(runtime), 'BEAMER_BUILD': '8400',
                           'BEAMER_AUDIO_WINDOWS_HELPER': str(helper), 'BEAMER_AUDIO_OPUS_LIBRARY': str(opus)}
            with mock.patch.dict(os.environ, environment):
                runpy.run_path(str(WIN_APP / name), init_globals={
                    'SPECPATH': str(WIN_APP), 'workpath': str(Path(directory) / 'work'),
                    'Analysis': analysis, 'PYZ': lambda *args, **kwargs: None,
                    'EXE': lambda *args, **kwargs: executables.append(kwargs),
                    'COLLECT': lambda *args, **kwargs: None,
                })
            return {options['name']: Path(options['version']).read_text(encoding='utf-8')
                    for options in executables if options.get('version')}, len(executables)

    def test_every_windows_executable_has_a_version_resource(self):
        version = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
        for spec, names in (('build.spec', {'Beamer', 'BeamerDropHelper'}),
                            ('build_portable.spec', {'Beamer', 'BeamerDropHelper'}),
                            ('secure_build.spec', {'BeamerSecure'})):
            with self.subTest(spec=spec):
                files, count = self.run_spec(spec)
                self.assertEqual(set(files), names)
                self.assertEqual(count, len(names))
                for name, text in files.items():
                    self.assertIn(f"StringStruct('ProductVersion', {version!r})", text)
                    self.assertIn(f"StringStruct('OriginalFilename', '{name}.exe')", text)
                    self.assertIn(".8400')", text)

    def test_every_build_script_checks_each_executable_before_signing_or_packaging(self):
        for name, checks in (
                ('build_win_app.ps1', ('$Output', "$DistDir 'BeamerDropHelper.exe')", "$DistDir 'BeamerSecure\\BeamerSecure.exe')")),
                ('build_portable.ps1', ('$Executable', '$DropHelper'))):
            with self.subTest(script=name):
                script = (WIN_APP / name).read_text(encoding='utf-8')
                self.assertLess(script.index('Set-BeamerBuildNumber $ProjectDir'), script.index('PyInstaller --clean'))
                for check in checks:
                    line = next(line for line in script.splitlines()
                                if line.strip().startswith('Assert-BeamerVersionResource') and check in line)
                    self.assertTrue(line.rstrip().endswith('$Version'), line)
        script = (WIN_APP / 'build_win_app.ps1').read_text(encoding='utf-8')
        self.assertLess(script.index("Assert-BeamerVersionResource $Output $Version"), script.index('Sign-BeamerArtifact $Output'))


@unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell')
class NativeBuildGateTests(unittest.TestCase):
    """The build gate itself, on an executable with no version resource and on one with a stale one."""

    def gate(self, path, version, build):
        script = ('$ErrorActionPreference = "Stop"; . "' + str(WIN_APP / 'build_signing.ps1') + '"; '
                  '$env:BEAMER_BUILD = "' + build + '"; Assert-BeamerVersionResource "' + str(path) + '" "' + version + '"; "PASSED"')
        return subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script],
                              capture_output=True, text=True, timeout=60)

    def test_gate_refuses_missing_or_stale_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            plain = Path(directory) / 'Beamer.exe'
            plain.write_bytes(b'no version resource')
            self.assertNotIn('PASSED', self.gate(plain, '1.6.0', '8400').stdout)
            self.assertNotIn('PASSED', self.gate(Path(directory) / 'missing.exe', '1.6.0', '8400').stdout)
            self.assertNotIn('PASSED', self.gate(Path(sys.executable), '1.6.0', '8400').stdout)


@unittest.skipUnless(sys.platform == 'win32', 'Windows version resources')
class NativeVersionResourceTests(unittest.TestCase):
    """PyInstaller's own parser and writer, then Windows' own reader, on a copied executable."""

    def test_windows_reads_the_written_resource(self):
        try:
            from PyInstaller.utils.win32 import versioninfo
        except ImportError:
            self.skipTest('PyInstaller is installed only in the Windows build environment')
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / 'VERSION').write_text('1.6.0\n', encoding='utf-8')
            with mock.patch.dict(os.environ, {'BEAMER_BUILD': '8400'}):
                path = resource['write_version_file'](folder, folder / 'work', 'Beamer', 'Beamer')
            executable = folder / 'Beamer.exe'
            shutil.copyfile(sys.executable, executable)
            versioninfo.write_version_info_to_executable(
                str(executable), versioninfo.load_version_info_from_text_file(path))
            result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command',
                "$i = (Get-Item -LiteralPath '" + str(executable) + "').VersionInfo; "
                "$i.ProductVersion + '|' + $i.FileVersion + '|' + $i.FilePrivatePart + '|' + $i.CompanyName"],
                capture_output=True, text=True, timeout=60)
            gate = NativeBuildGateTests.gate(None, executable, '1.6.0', '8400')
            stale = NativeBuildGateTests.gate(None, executable, '1.6.0', '8401')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '1.6.0|1.6.0.8400|8400|Kalkman Code')
        self.assertEqual(gate.stdout.strip(), 'PASSED', gate.stderr)
        self.assertNotIn('PASSED', stale.stdout)


if __name__ == '__main__':
    unittest.main()
