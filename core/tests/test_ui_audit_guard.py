"""Test profiles remain writable while installed settings stay unreadable."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class SettingsGuardTests(unittest.TestCase):
    def test_redirecting_profiles_does_not_redirect_installed_settings_protection(self):
        script = '''
import os
import ctypes
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch
from scripts.ui_audit.guarded_tests import protect_settings

home, profile = map(Path, sys.argv[1:])
roots = [home / "Library/Application Support/Beamer",
         home / "relocated-local/Beamer", home / "relocated-roaming/Beamer"]
for root in roots:
    root.mkdir(parents=True)
    (root / "settings.json").write_text("{}", encoding="utf-8")
os.environ["LOCALAPPDATA"] = str(profile / "local")
os.environ["APPDATA"] = str(profile / "roaming")
def folder(_owner, identifier, _token, _flags, output):
    output.value = str(roots[2 if identifier == 26 else 1].parent)
    return 0
shell = SimpleNamespace(SHGetFolderPathW=folder)
with patch.object(Path, "home", return_value=home), patch.object(sys, "platform", "win32"), \
        patch.object(ctypes, "WinDLL", return_value=shell, create=True):
    protect_settings()
for root in roots:
    try:
        (root / "settings.json").read_bytes()
    except RuntimeError:
        pass
    else:
        raise AssertionError("Installed settings were readable")
for key in ("LOCALAPPDATA", "APPDATA"):
    root = Path(os.environ[key]) / "Beamer"
    root.mkdir(parents=True)
    (root / "settings.json").write_text("{}", encoding="utf-8")
'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            root = Path(directory)
            result = subprocess.run(
                [sys.executable, "-B", "-c", script, str(root / "home"), str(root / "profile")],
                cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
