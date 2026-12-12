"""Reject an altered cached source archive before extraction or compilation."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest


class WindowsOpusBuildTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'Windows build entry point')
    def test_altered_source_archive_is_rejected(self):
        script = Path(__file__).resolve().parents[1] / 'audio_follow' / 'build_windows_opus.ps1'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'opus-1.6.1.tar.gz').write_bytes(b'altered source')
            env = os.environ.copy()
            env['PSModulePath'] = str(Path(os.environ['SYSTEMROOT']) / 'System32/WindowsPowerShell/v1.0/Modules')
            result = subprocess.run(
                ['powershell.exe', '-NoProfile', '-File', str(script),
                 '-OutputDirectory', folder, '-Python', sys.executable],
                capture_output=True, text=True, timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW,
                env=env,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Opus source checksum differs', result.stderr)
            self.assertEqual([p.name for p in root.iterdir()], ['opus-1.6.1.tar.gz'])


if __name__ == '__main__':
    unittest.main()
