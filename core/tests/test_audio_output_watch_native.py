"""Build the Mac audio helper's output watch and prove a device event refreshes it once."""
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
    def test_removed_device_listeners_do_not_refresh_again(self):
        arch = 'arm64' if platform.machine() == 'arm64' else 'x86_64'
        target = f'{arch}-apple-macos14.2'
        with tempfile.TemporaryDirectory() as folder:
            opus = os.path.join(folder, 'opus.o')
            binary = os.path.join(folder, 'output-watch-test')
            subprocess.run(['xcrun', 'clang', '-O2', '-target', target, '-c',
                            str(HELPER / 'mac_sender_opus.c'), '-o', opus], check=True, capture_output=True)
            build = subprocess.run(['xcrun', 'swiftc', '-parse-as-library', '-O', '-D', 'BEAMER_AUDIO_QUEUE_TEST',
                                    '-target', target, str(HELPER / 'mac_audio.swift'),
                                    str(HELPER / 'mac_sender.swift'), str(HELPER / 'test_mac_output_watch.swift'),
                                    opus, '-o', binary], capture_output=True, text=True, timeout=600)
            self.assertEqual(build.returncode, 0, build.stderr[-2000:])
            result = subprocess.run([binary], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        if result.returncode == 77:
            self.skipTest('this host cannot create a private aggregate device')
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
