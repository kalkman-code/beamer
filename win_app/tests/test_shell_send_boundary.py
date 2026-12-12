"""Shell file authority with inert token handles, never real impersonation."""
import importlib
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch


api, security = Mock(), Mock()
seam = NS(medium_token=Mock(), pipe_pid=Mock(return_value=42), token_identity=Mock())
with patch.dict("sys.modules", {"pywintypes": NS(error=OSError), "win32api": api,
                                "win32con": NS(TOKEN_QUERY=8), "win32security": security,
                                "drop_helper_ipc": seam}):
    shell = importlib.import_module("shell_send_windows")


class ShellSendBoundaryTests(unittest.TestCase):
    def setUp(self):
        api.reset_mock()
        security.reset_mock()
        security.OpenProcessToken.side_effect = None
        security.ImpersonateLoggedOnUser.side_effect = None
        security.RevertToSelf.side_effect = None

    def test_connection_requires_same_account_session_and_at_least_medium_integrity(self):
        for client, own, allowed in ((("user", 1, 0x2000), ("user", 1, 0x3000), True),
                                     (("user", 1, 0x1000), ("user", 1, 0x2000), False),
                                     (("other", 1, 0x2000), ("user", 1, 0x2000), False),
                                     (("user", 2, 0x2000), ("user", 1, 0x2000), False)):
            with self.subTest(client=client, own=own):
                process, client_token, own_token = Mock(), Mock(), Mock()
                api.OpenProcess.return_value = process
                security.OpenProcessToken.side_effect = [client_token, own_token]
                seam.token_identity.side_effect = [client, own]
                self.assertEqual(shell.connection_allowed("synthetic-pipe"), allowed)
                process.Close.assert_called_once()
                client_token.Close.assert_called_once()
                own_token.Close.assert_called_once()

    def test_failed_client_token_read_closes_process_and_denies_connection(self):
        process = api.OpenProcess.return_value
        security.OpenProcessToken.side_effect = OSError("token unavailable")
        self.assertFalse(shell.connection_allowed("synthetic-pipe"))
        process.Close.assert_called_once()

    def test_source_exception_always_reverts_identity_and_closes_token(self):
        token = Mock()
        seam.medium_token.return_value = token
        with self.assertRaisesRegex(ValueError, "source failed"):
            with shell.source_context():
                raise ValueError("source failed")
        security.ImpersonateLoggedOnUser.assert_called_once_with(token)
        security.RevertToSelf.assert_called_once()
        token.Close.assert_called_once()

    def test_failed_impersonation_never_yields_and_closes_token(self):
        token, body = Mock(), Mock()
        seam.medium_token.return_value = token
        security.ImpersonateLoggedOnUser.side_effect = OSError("refused")
        with self.assertRaises(OSError):
            with shell.source_context():
                body()
        body.assert_not_called()
        token.Close.assert_called_once()

    def test_failed_revert_requires_process_exit_instead_of_retaining_identity(self):
        token = Mock()
        seam.medium_token.return_value = token
        security.RevertToSelf.side_effect = OSError("cannot revert")
        with patch.object(shell.os, "_exit", side_effect=RuntimeError("inert exit")) as exit_process:
            with self.assertRaisesRegex(RuntimeError, "inert exit"):
                with shell.source_context():
                    pass
        exit_process.assert_called_once_with(1)
        token.Close.assert_called_once()
