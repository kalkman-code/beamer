"""Approval launch boundary with synthetic public IDs; no administrator launch."""
from pathlib import Path
import subprocess
import sys
import types
import unittest
from unittest.mock import Mock, patch

from core import protocol
from core.tests.responder_harness import B
import secure_settings as secure


class ApprovalLaunch(unittest.TestCase):
    def test_unqualified_build_and_invalid_id_cannot_request_elevation(self):
        with patch.object(secure.feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False), \
                patch.object(secure, "manager_path") as manager:
            with self.assertRaises(OSError):
                secure.change("Approve", protocol.id_text(B), Path("synthetic-settings.json"))
            manager.assert_not_called()
        for action, ident in (("RemoveEverything", protocol.id_text(B)), ("Approve", "invalid")):
            with self.assertRaises(ValueError):
                secure.change(action, ident, Path("synthetic-settings.json"))

    def test_only_fixed_manager_and_selected_public_id_are_elevated(self):
        com, api, event, process, shell = (Mock() for _ in range(5))
        api.GetSystemDirectory.return_value = "C:/Windows/System32"
        process.GetExitCodeProcess.return_value = 0
        shell.ShellExecuteEx.return_value = {"hProcess": 123}
        modules = dict(pythoncom=com, win32api=api, win32event=event, win32process=process,
                       win32com=types.ModuleType("win32com"))
        modules["win32com.shell"] = types.SimpleNamespace(shell=shell)
        with patch.dict(sys.modules, modules), patch.object(secure.sys, "platform", "win32"), \
                patch.object(secure.feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", True), \
                patch.object(secure, "manager_path", return_value=Path("C:/Program Files/Beamer Secure Desktop/Manage-SecureDesktop.ps1")), \
                patch.object(secure, "status", side_effect=lambda: state), \
                patch.object(Path, "is_file", return_value=False):
            state = secure.Status(installed=True, outdated=True)
            with self.assertRaises(OSError):
                secure.change("Approve", protocol.id_text(B), Path("synthetic settings.json"))
            shell.ShellExecuteEx.assert_not_called()
            state = secure.Status(installed=True)
            secure.change("Approve", protocol.id_text(B), Path("synthetic settings.json"))
        launch = shell.ShellExecuteEx.call_args.kwargs
        self.assertEqual(launch["lpVerb"], "runas")
        self.assertEqual(Path(launch["lpFile"]), Path("C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"))
        self.assertIn(protocol.id_text(B), launch["lpParameters"])
        self.assertIn("-SettingsPath", launch["lpParameters"])
        self.assertNotIn("-Command", launch["lpParameters"])
        self.assertEqual(launch["nShow"], 0)
        self.assertEqual(Path(launch["lpDirectory"]), Path("C:/Windows/System32"))
        arguments = launch["lpParameters"]
        self.assertIn(f'"{Path("synthetic settings.json").absolute()}"', arguments)
        api.CloseHandle.assert_called_once_with(123)
        com.CoUninitialize.assert_called_once()
