"""Account preference and helper policy through inert registry and process seams."""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import admin_mode as admin


class AdminPolicyTests(unittest.TestCase):
    def setUp(self):
        self.account = self.enterContext(patch.object(admin, "_administrator_account", return_value=True))

    def test_preference_requires_exact_dword_and_restore_keeps_original_type(self):
        registry = Mock(HKEY_CURRENT_USER=1, REG_DWORD=4, KEY_SET_VALUE=2)
        registry.OpenKey.side_effect = lambda *args: nullcontext("key")
        registry.CreateKeyEx.side_effect = lambda *args: nullcontext("key")
        with patch.dict("sys.modules", {"winreg": registry}), patch.object(admin.sys, "platform", "win32"):
            for value, expected in (((1, 4), True), ((0, 4), False), ((1, 1), False)):
                registry.QueryValueEx.return_value = value
                self.assertEqual(admin.enabled(), expected)
            registry.QueryValueEx.return_value = (1, 4)
            self.account.return_value = False
            self.assertFalse(admin.enabled(), "A former administrator must not prompt automatically")
            admin._write_preference(True)
            registry.SetValueEx.assert_called_with("key", admin.REGISTRY_VALUE, 0, 4, 1)
            admin._restore_preference(("previous", 1))
            registry.SetValueEx.assert_called_with("key", admin.REGISTRY_VALUE, 0, 1, "previous")
            admin._restore_preference(None)
            registry.DeleteValue.assert_called_once_with("key", admin.REGISTRY_VALUE)
            registry.OpenKey.side_effect = FileNotFoundError
            self.assertIsNone(admin._read_preference())
            admin._restore_preference(None)

    def test_startup_request_reports_cancellation_and_preserves_setting(self):
        for error, text in ((OSError(1223, "cancelled"), "cancelled"), (RuntimeError("failed"), "could not be changed")):
            with self.subTest(error=error), patch.object(admin, "unavailable_reason", return_value=""), \
                    patch.object(admin, "_run_elevated_helper", side_effect=error):
                with self.assertRaisesRegex(OSError, text):
                    admin.change_startup(True)
        with patch.object(admin, "unavailable_reason", return_value="unavailable"), \
                patch.object(admin, "_run_elevated_helper") as helper:
            with self.assertRaisesRegex(OSError, "unavailable"):
                admin.change_startup(True)
            helper.assert_not_called()

    def test_relaunch_requires_preference_and_unelevated_eligible_account(self):
        security = SimpleNamespace(TokenElevation=20)
        config = str(Path.cwd() / "synthetic-settings.json")
        with patch.dict("sys.modules", {"win32security": security}), patch.object(admin.sys, "platform", "win32"), \
                patch.object(admin, "enabled", return_value=True), \
                patch.object(admin, "unavailable_reason", return_value=""), \
                patch.object(admin, "_token_information", return_value=0) as token, \
                patch.object(admin, "_start_task", return_value=False), \
                patch.object(admin, "_run_elevated_helper") as helper:
            self.assertTrue(admin.relaunch_if_required(config, hidden=False))
            helper.assert_called_once_with(True, config, hidden=False)
            token.return_value = 1
            self.assertFalse(admin.relaunch_if_required())
            self.assertEqual(helper.call_count, 1)

    def test_helper_validates_arguments_before_any_native_action(self):
        with patch.object(admin, "unavailable_reason") as check:
            for args in ([], ["--set-admin-mode"], ["--set-admin-mode", "yes"],
                         ["--set-admin-startup", "on", "--show"],
                         ["--set-admin-mode", "on", "--config", "relative"]):
                self.assertEqual(admin.run_helper(args), 1)
            check.assert_not_called()

    def test_helper_routes_only_validated_startup_or_mode_change(self):
        security = SimpleNamespace(TokenElevation=20)
        executable = str(Path.cwd() / "synthetic-Beamer.exe")
        config = str(Path.cwd() / "synthetic-settings.json")
        with patch.dict("sys.modules", {"win32security": security}), \
                patch.object(admin, "unavailable_reason", return_value=""), \
                patch.object(admin, "_token_information", return_value=1), \
                patch.object(admin.autostart_win, "installed_exe", return_value=executable), \
                patch.object(admin.autostart_win, "current_user", return_value="owner"), \
                patch.object(admin.autostart_win, "migrate_legacy_task"), \
                patch.object(admin.autostart_win, "set_enabled") as startup, \
                patch.object(admin, "_transition") as transition:
            self.assertEqual(admin.run_helper(["--set-admin-startup", "on"]), 0)
            startup.assert_called_once_with(True, executable, "owner")
            self.assertEqual(admin.run_helper(["--set-admin-mode", "off", "--config", config, "--show"]), 0)
            transition.assert_called_once_with(False, executable, "owner", config_path=config, hidden=False)
            failure = admin.DesktopShellUnavailable("no desktop")
            transition.side_effect = failure
            with self.assertLogs(admin.LOGGER, level="ERROR") as logged:
                self.assertEqual(admin.run_helper(["--set-admin-mode", "on"]), admin.DESKTOP_SHELL_UNAVAILABLE)
            self.assertEqual(len(logged.records), 1)
            self.assertEqual(logged.records[0].getMessage(),
                             "Could not find the desktop shell for the administrator setting change")
            self.assertIs(logged.records[0].exc_info[1], failure)
