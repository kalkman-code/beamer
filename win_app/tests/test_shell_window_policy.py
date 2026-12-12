"""Existing terminal activation and enumeration policy with inert window APIs."""
from contextlib import nullcontext
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import shell_windows as shell
from core import shell_targets


class ShellWindowPolicyTests(unittest.TestCase):
    def test_minimised_existing_terminal_restores_before_activation(self):
        order = []
        user = Mock()
        user.IsIconic.return_value = True
        user.ShowWindow.side_effect = lambda *args: order.append("restore")
        user.SetForegroundWindow.side_effect = lambda *args: order.append("activate") or 1
        target = dict(platform="windows", app="pwsh.exe", pid=42, started="1", window="123:synthetic",
                      session=shell_targets.SESSION, title="Synthetic terminal")
        kernel = Mock()
        with patch.object(shell.sys, "platform", "win32"), \
                patch.object(shell, "_win_api", return_value=(user, kernel)), \
                patch.object(shell, "_win_record", return_value=dict(target)) as record:
            self.assertTrue(shell._request(target))
        record.assert_called_once_with(123, user, kernel)
        self.assertEqual(order, ["restore", "activate"])
        user.ShowWindow.assert_called_once_with(123, 9)
        user.SetForegroundWindow.assert_called_once_with(123)
        for current in (None, {**target, "started": "2"}, {**target, "window": "123:reused"},
                        {**target, "session": "another-session"}):
            with self.subTest(current=current):
                user.reset_mock()
                with patch.object(shell.sys, "platform", "win32"), \
                        patch.object(shell, "_win_api", return_value=(user, kernel)), \
                        patch.object(shell, "_win_record", return_value=current):
                    self.assertFalse(shell._request(target))
                user.ShowWindow.assert_not_called()
                user.SetForegroundWindow.assert_not_called()

    def test_rejected_window_record_closes_process_and_never_offers_nonterminal(self):
        user, kernel = Mock(), Mock()
        user.IsWindowVisible.return_value = True
        kernel.OpenProcess.return_value = 100
        def image(process, flags, value, length):
            value.value = r"C:\synthetic\editor.exe"
            return True
        kernel.QueryFullProcessImageNameW.side_effect = image
        self.assertIsNone(shell._win_record(123, user, kernel))
        kernel.CloseHandle.assert_called_once_with(100)
        user.IsWindowVisible.return_value = False
        kernel.OpenProcess.reset_mock()
        self.assertIsNone(shell._win_record(123, user, kernel))
        kernel.OpenProcess.assert_not_called()

    def test_unreadable_x11_window_does_not_hide_other_eligible_terminals(self):
        conn, target = Mock(), {"platform": "x11", "window": "3"}
        desktop = NS(_session=lambda: nullcontext(conn), _property=lambda *args: [1, 2, 3])
        with patch.dict("sys.modules", {"desktop_x11": desktop}), patch.object(shell.sys, "platform", "linux"), \
                patch.object(shell, "_x11_record", side_effect=[OSError("closed"), None, target]):
            self.assertEqual(shell.windows(), [target])
