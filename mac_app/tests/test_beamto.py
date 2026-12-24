"""Import the Mac app in a separate process for Beam To checks."""
import stat
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import feature_flags, pairing, protocol
from core.tests import waiting
from kvm_bridge_app import ControlWindow
import shell_send_mac


PEER = bytes(range(1, 17))
OTHER = bytes(range(17, 33))


class BeamToTests(unittest.TestCase):
    def window(self, *, phone=False):
        window = ControlWindow.__new__(ControlWindow)
        window.controller = SimpleNamespace(
            file_peers=lambda: [(PEER, "Office")], _name_of=lambda peer: "Office",
            file_transfers=SimpleNamespace(offer=Mock(return_value="transfer-id")))
        window.settings_store = SimpleNamespace(current=lambda: {"mobile_ever_paired": phone, "peers": [
            pairing.peer_entry(PEER, "Office", "ios" if phone else "windows", 0 if phone else 9876,
                               pairing._b64(bytes([2]) * 32), "", 1),
            {"id": protocol.id_text(OTHER), "platform": "windows", "port": 9876}]})
        window.files_feedback = Mock()
        return window

    def test_snapshot_uses_live_names_and_hex_ids_and_includes_unavailable_pairs(self):
        window = self.window()
        self.assertEqual(window._shell_peers(), [
            dict(id=PEER.hex(), name="Office", available=True),
            dict(id=OTHER.hex(), name="Office", available=False)])
        window.controller.file_peers = lambda: []
        window.controller._name_of = lambda peer: "Renamed"
        self.assertEqual(window._shell_peers()[0], dict(id=PEER.hex(), name="Renamed", available=False))

    def test_shell_offer_uses_ordinary_transfer_and_never_accepts(self):
        window = self.window()
        response = window.shell_request(dict(version=1, op="send", peer=PEER.hex(), paths=["/synthetic/file"]))
        self.assertEqual(response, dict(ok=True, transfer="transfer-id"))
        window.controller.file_transfers.offer.assert_called_once_with(PEER, ["/synthetic/file"])
        self.assertIn("recipient", window.files_feedback.set.call_args[0][0])

    def test_unavailable_pair_is_rechecked_before_offer(self):
        window = self.window()
        result = window.shell_request(dict(version=1, op="send", peer=OTHER.hex(), paths=["/synthetic/file"]))
        self.assertFalse(result["ok"])
        window.controller.file_transfers.offer.assert_not_called()

    def test_phone_files_still_use_regular_files_only(self):
        window = self.window(phone=True)
        with patch.object(feature_flags, "PHONE_FEATURES", True), \
                patch("kvm_bridge_app.Path.lstat", return_value=SimpleNamespace(st_mode=stat.S_IFREG)):
            self.assertEqual(window._offer_file_paths(["/synthetic/file"], PEER), "transfer-id")
        window.controller.file_transfers.offer.assert_called_once_with(
            PEER, ["/synthetic/file"], regular_files_only=True)

    def test_phone_folder_and_symlink_are_not_offered(self):
        for kind in (stat.S_IFDIR, stat.S_IFLNK):
            window = self.window(phone=True)
            with patch.object(feature_flags, "PHONE_FEATURES", True), \
                    patch("kvm_bridge_app.Path.lstat", return_value=SimpleNamespace(st_mode=kind)):
                result = window.shell_request(dict(version=1, op="send", peer=PEER.hex(), paths=["/synthetic/file"]))
            self.assertFalse(result["ok"])
            window.controller.file_transfers.offer.assert_not_called()

    def test_disabled_phone_files_are_not_offered(self):
        window = self.window(phone=True)
        with patch.object(feature_flags, "PHONE_FEATURES", False):
            result = window.shell_request(dict(version=1, op="send", peer=PEER.hex(), paths=["/synthetic/file"]))
        self.assertFalse(result["ok"])
        window.controller.file_transfers.offer.assert_not_called()

    def test_dispatch_timeout_cancels_a_callback_that_has_not_started(self):
        callbacks, results = [], []
        action = Mock()

        def request():
            try:
                shell_send_mac.on_main_thread(action, callbacks.append, timeout=.01)
            except RuntimeError:
                results.append("timeout")

        worker = threading.Thread(target=request)
        worker.start()
        worker.join(waiting.HANG_SECONDS)
        self.assertEqual(results, ["timeout"])
        callbacks.pop()()
        action.assert_not_called()

    def test_worker_waits_for_callback_on_main_thread_and_propagates_result(self):
        callbacks, results = [], []
        scheduled = threading.Event()

        def schedule(callback):
            callbacks.append(callback)
            scheduled.set()

        worker = threading.Thread(target=lambda: results.append(shell_send_mac.on_main_thread(
            lambda: threading.current_thread() is threading.main_thread(), schedule)))
        worker.start()
        self.assertTrue(waiting.happened(scheduled))
        callbacks.pop()()
        worker.join(waiting.HANG_SECONDS)
        self.assertEqual(results, [True])

    def test_registration_only_runs_packaged_helper_with_no_gui_launch(self):
        with patch("shell_send_mac.Path.is_file", return_value=True), patch("shell_send_mac.subprocess.run") as run:
            run.return_value.returncode = 0
            shell_send_mac.register_service("/Applications/Beamer.app", Mock())
        self.assertEqual(run.call_args.args[0], [
            "/Applications/Beamer.app/Contents/MacOS/BeamerFinder.app/Contents/MacOS/BeamerFinder", "--register-services"])
        self.assertEqual(run.call_args.kwargs["timeout"], 5)


if __name__ == "__main__":
    unittest.main()
