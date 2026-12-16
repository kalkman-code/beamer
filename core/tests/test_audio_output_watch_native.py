"""Build the Mac audio helper's Core Audio watches and prove removed listeners stay removed."""
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'tools' / 'audio_follow'


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs the macOS toolchain')
class OutputWatchNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmpdir.cleanup)
        arch = 'arm64' if platform.machine() == 'arm64' else 'x86_64'
        target = f'{arch}-apple-macos14.2'
        opus = os.path.join(cls._tmpdir.name, 'opus.o')
        cls._binary = os.path.join(cls._tmpdir.name, 'output-watch-test')
        subprocess.run(['xcrun', 'clang', '-O2', '-target', target, '-c',
                        str(HELPER / 'mac_sender_opus.c'), '-o', opus], check=True, capture_output=True)
        build = subprocess.run(['xcrun', 'swiftc', '-parse-as-library', '-O', '-D', 'BEAMER_AUDIO_QUEUE_TEST',
                                '-target', target, str(HELPER / 'mac_audio.swift'),
                                str(HELPER / 'mac_sender.swift'), str(HELPER / 'test_mac_output_watch.swift'),
                                opus, '-o', cls._binary], capture_output=True, text=True, timeout=600)
        if build.returncode != 0:
            raise AssertionError(build.stderr[-2000:])

    def _run_mode(self, mode):
        result = subprocess.run([self._binary, mode], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=120)
        if result.returncode == 77:
            self.skipTest('this host cannot create a private aggregate device')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_removed_device_listeners_do_not_refresh_again(self):
        self._run_mode('output-watch')

    def test_repeated_watch_device_add_remove_cleans_up_listeners_and_context(self):
        self._run_mode('device-watch')

    def test_repeated_microphone_watch_add_remove_cleans_up_listeners_and_context(self):
        self._run_mode('mic-watch')


if __name__ == '__main__':
    unittest.main()
