"""Settings reads and writes that fail must not raise out of a Qt slot. Offscreen, no window built."""

import unittest
from unittest import mock

try:
    import kvm_bridge_win as kvm
except ImportError:  # PySide6 is only in the Windows build venv
    kvm = None


@unittest.skipIf(kvm is None, "PySide6 is not installed")
class SettingsFailureTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(kvm.LOGGER, "exception")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _load_fails(self):
        patcher = mock.patch.object(kvm.app_config, "load_settings", side_effect=kvm.ConfigError("damaged"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_own_rename_with_damaged_settings_reports_and_closes_editor(self):
        self._load_fails()
        stub = mock.MagicMock()
        kvm.WindowsApplication._save_own_rename(stub, "Desk")
        self.assertIn("Could not save", stub.footer_note.setText.call_args[0][0])
        stub._cancel_own_rename.assert_called_once()

    def test_peer_rename_with_damaged_settings_reports(self):
        self._load_fails()
        stub = mock.MagicMock()
        kvm.WindowsApplication._rename_peer(stub, "token", "Desk")
        self.assertIn("Could not save", stub.footer_note.setText.call_args[0][0])

    def test_undo_names_with_damaged_settings_returns(self):
        self._load_fails()
        stub = mock.MagicMock()
        kvm.WindowsApplication._undo_same_group(stub, "names")
        stub._refresh_peers.assert_not_called()

    def _receive(self, **patches):
        stub = mock.MagicMock()
        stub.book.peers.return_value = []
        stub._node_parent_state.receive.return_value = False
        stub.same_undo.live.return_value = False
        with mock.patch.object(kvm.app_config.node_mode, "management_active", return_value=False), \
                mock.patch.object(kvm.settings_sync, "arrived", return_value=None), \
                mock.patch.object(kvm.settings_sync, "names_arrived", return_value=({}, "New")), \
                mock.patch.object(kvm.settings_sync, "apply_names", return_value=True):
            try:
                kvm.WindowsApplication._on_settings(stub, b"peer", {})
            except (kvm.ConfigError, OSError) as exc:
                self.fail(f"{type(exc).__name__} escaped the slot")
        return stub

    def test_receive_with_damaged_settings_does_not_raise(self):
        self._load_fails()
        self._receive()

    def test_receive_with_locked_settings_keeps_config_unchanged(self):
        with mock.patch.object(kvm.app_config, "load_settings", return_value={}), \
                mock.patch.object(kvm.app_config, "write_settings", side_effect=OSError("locked")):
            stub = self._receive()
        stub.own_name_label.setText.assert_not_called()
        stub._refresh_peers.assert_not_called()


if __name__ == "__main__":
    unittest.main()
