"""Exercise local sending in a separate Qt process without opening native windows."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from core import feature_flags, local_control, protocol, shell_send
import kvm_bridge_win


class Connection:
    def __init__(self, data):
        self.data = data
        self.response = b""
        self.disconnected = self.aborted = False

    def bytesAvailable(self):
        return len(self.data)

    def canReadLine(self):
        return b"\n" in self.data

    def readLine(self):
        line, _, self.data = self.data.partition(b"\n")
        return line + b"\n"

    def write(self, data):
        self.response += data

    def disconnectFromServer(self):
        self.disconnected = True

    def abort(self):
        self.aborted = True


class LocalRequestsTests(unittest.TestCase):
    def setUp(self):
        self.peer = b"p" * 16
        self.activate = mock.Mock()
        self.send = mock.Mock(return_value="transfer")
        self.listener = SimpleNamespace(activate=self.activate, send=self.send, peers=lambda: [
            {"id": self.peer.hex(), "name": "Office & Desk", "available": True}])

    def read(self, payload):
        connection = Connection(json.dumps(payload).encode() + b"\n")
        kvm_bridge_win.InstanceSignal._read(self.listener, connection)
        self.assertTrue(connection.disconnected)
        return json.loads(connection.response)

    def test_machine_list_and_multiselection_route_through_the_shared_service(self):
        response = self.read({"version": 1, "op": "peers"})
        self.assertEqual(response["peers"][0]["name"], "Office & Desk")
        self.assertTrue(response["ok"])
        response = self.read({"version": 1, "op": "send", "peer": self.peer.hex(),
                              "paths": ["C:\\Files\\one.txt", "C:\\Files\\folder"]})
        self.assertEqual(response, {"ok": True, "transfer": "transfer"})
        self.send.assert_called_once_with(self.peer, ["C:\\Files\\one.txt", "C:\\Files\\folder"])
        self.activate.assert_not_called()

    def test_activation_request_remains_compatible(self):
        self.assertTrue(self.read({"activation_token": "one-shot"})["ok"])
        self.activate.assert_called_once_with("one-shot")
        self.send.assert_not_called()

    def test_local_control_reuses_same_user_listener_without_activating(self):
        backend = SimpleNamespace(home=mock.Mock(return_value=True))
        self.listener.control = backend
        payload = dict(version=1, op='control', command='home')
        with mock.patch.object(feature_flags, 'LOCAL_CONTROL_ENABLED', False):
            self.assertFalse(self.read(payload)['ok'])
        backend.home.assert_not_called()
        self.assertEqual(self.read(payload), dict(ok=True))
        backend.home.assert_called_once_with()
        self.activate.assert_not_called()
        self.send.assert_not_called()

    def test_dev_capture_returns_a_native_size_png_without_activating(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication, QLabel

        app = QApplication.instance() or QApplication([])
        window = QLabel("Synthetic Beamer test window")
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(213, 137)
        window.show()
        self.addCleanup(window.close)
        app.processEvents()
        with mock.patch.dict(os.environ, BEAMER_DEV_SELF_CAPTURE="1"), tempfile.TemporaryDirectory() as folder:
            capture = lambda: kvm_bridge_win.grab_window_png(window)
            self.listener.control = local_control.DesktopBackend(None, None, capture_window=capture)
            response = self.read(dict(version=1, op="control", command="capture_window",
                                      directory=folder, path="window.png"))
            self.assertTrue(response["ok"], response)
            self.assertEqual(response["logical_size"], [213, 137])
            self.assertEqual(response["device_pixel_ratio"], window.devicePixelRatio())
            expected = [round(size * window.devicePixelRatio()) for size in [213, 137]]
            image = QImage(str(Path(folder) / "window.png"))
            self.assertFalse(image.isNull())
            self.assertEqual([image.width(), image.height()], expected)
            self.assertEqual(response["pixel_size"], expected)
        self.activate.assert_not_called()

    def test_malformed_input_does_not_activate_the_app(self):
        for data in (b"[1]\n", b"broken\n", b"\xff\n", b'{"op": "peers", "op": "send"}\n'):
            with self.subTest(data=data):
                connection = Connection(data)
                kvm_bridge_win.InstanceSignal._read(self.listener, connection)
                self.assertFalse(json.loads(connection.response)["ok"])
        self.activate.assert_not_called()

    def test_oversized_request_aborts_before_parsing(self):
        connection = Connection(b"x" * (shell_send.MAX_FRAME + 1))
        kvm_bridge_win.InstanceSignal._read(self.listener, connection)
        self.assertTrue(connection.aborted)
        self.assertFalse(connection.response)
        self.activate.assert_not_called()

    def test_partial_frame_waits_for_newline(self):
        connection = Connection(b'{"version":1')
        kvm_bridge_win.InstanceSignal._read(self.listener, connection)
        self.assertFalse(connection.response)
        self.assertFalse(connection.disconnected)


class AppCallbacksTests(unittest.TestCase):
    def setUp(self):
        self.peer = b"p" * 16
        self.offline = b"o" * 16
        self.app = SimpleNamespace(
            _closing=False,
            book=SimpleNamespace(peers=lambda: [
                {"id": protocol.id_text(self.peer), "name": "Desk"},
                {"id": protocol.id_text(self.offline), "name": "Laptop"},
                {"id": protocol.id_text(b"x" * 16), "name": "Disabled", "in_use": False}]),
            _file_peer_caps=lambda: {self.peer: {"files_v1"}},
            _label_of=lambda peer: {self.peer: "Desk", self.offline: "Laptop", b"x" * 16: "Disabled"}[peer],
            _files_phone_target=lambda peer: False,
            _mobile_unlocked=lambda: True,
            _mobile_file_allowed=lambda peer: kvm_bridge_win.WindowsApplication._mobile_file_allowed(self.app, peer),
            files=SimpleNamespace(offer=mock.Mock(return_value="transfer")))

    def test_ids_are_decoded_and_disabled_pairs_remain_unavailable(self):
        self.assertEqual(kvm_bridge_win.WindowsApplication.shell_peers(self.app), [
            {"id": self.peer.hex(), "name": "Desk", "available": True},
            {"id": self.offline.hex(), "name": "Laptop", "available": False},
            {"id": (b"x" * 16).hex(), "name": "Disabled", "available": False}])

    def test_disconnection_between_menu_and_click_cannot_send(self):
        with self.assertRaises(ValueError):
            kvm_bridge_win.WindowsApplication.shell_send(self.app, self.offline, ["/tmp/file"])
        self.app.files.offer.assert_not_called()

    def test_unpaired_phone_is_blocked_while_desktop_send_stays_available(self):
        self.app._mobile_unlocked = lambda: False
        self.app._files_phone_target = lambda peer: True
        with self.assertRaises(ValueError):
            kvm_bridge_win.WindowsApplication.shell_send(self.app, self.peer, ["C:\\file"])
        self.app.files.offer.assert_not_called()
        self.app._files_phone_target = lambda peer: False
        context = mock.Mock()
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(sys.modules, {
                "shell_send_windows": SimpleNamespace(source_context=context)}):
            result = kvm_bridge_win.WindowsApplication.shell_send(self.app, self.peer, ["C:\\file"])
        self.assertEqual(result, "transfer")
        self.app.files.offer.assert_called_once_with(self.peer, ["C:\\file"],
                                                    regular_files_only=False, source_context=context)

    def test_windows_offer_carries_medium_file_access_and_phone_restriction(self):
        context = mock.Mock()
        self.app._files_phone_target = lambda peer: True
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(sys.modules, {
                "shell_send_windows": SimpleNamespace(source_context=context)}):
            result = kvm_bridge_win.WindowsApplication.shell_send(self.app, self.peer, ["C:\\file"])
        self.assertEqual(result, "transfer")
        self.app.files.offer.assert_called_once_with(self.peer, ["C:\\file"],
                                                    regular_files_only=True, source_context=context)


if __name__ == "__main__":
    unittest.main()
