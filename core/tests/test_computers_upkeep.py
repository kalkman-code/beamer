
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import group_runtime, group_store, pairing, settings_sync
from core.tests.responder_harness import wait_for
from core.tests.test_pairing_paths import MAC_ID, PC_ID, Machine

HERE = "AQEBAQEBAQEBAQEBAQEBAQ"


class FailingOnce:
    def __init__(self, sock):
        self.sock, self.failed = sock, False

    def recvfrom(self, size):
        if not self.failed:
            self.failed = True
            raise OSError(50, "Network is down")
        return self.sock.recvfrom(size)

    def __getattr__(self, name):
        return getattr(self.sock, name)


class AnnouncementTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(pairing, "REOPEN_SECONDS", 0.05)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_network_fault_does_not_end_discovery_until_beamer_restarts(self):
        real, opened = pairing._udp_socket, []

        def open_socket(port):
            sock = real(port)
            opened.append(FailingOnce(sock) if not opened else sock)
            return opened[-1]

        with mock.patch.object(pairing, "_udp_socket", open_socket):
            mac = Machine(self, "Loop Mac", MAC_ID, "macos")
            self.assertTrue(wait_for(lambda: len(opened) == 2 and mac.service._sock is not None, 3.0), mac.service.error)
            pc = Machine(self, "Loop PC", PC_ID, "windows", peer_udp=mac.udp_port)
            self.assertTrue(wait_for(lambda: [item["name"] for item in mac.service.machines()] == ["Loop PC"], 5.0))
            self.assertIsNone(mac.service.error)
            self.assertIsNotNone(pc)

    def test_a_port_that_is_busy_at_the_start_is_tried_again(self):
        real, busy = pairing._udp_socket, [True]

        def open_socket(port):
            if busy[0]:
                raise OSError(48, "Address already in use")
            return real(port)

        with mock.patch.object(pairing, "_udp_socket", open_socket):
            service = pairing.PairingService("Loop Mac", MAC_ID, "macos", lambda: 24820, list, lambda *_: None,
                                             bind_port=0, tcp_port=0, announce_to=("127.0.0.1", 9))
            self.addCleanup(service.stop)
            service.start()
            self.assertTrue(wait_for(lambda: service.error is not None, 2.0))
            busy[0] = False
            self.assertTrue(wait_for(lambda: service.error is None and service._sock is not None, 3.0))

    def test_a_new_name_is_announced_without_a_restart(self):
        name = ["Old name"]
        service = pairing.PairingService(lambda: name[0], MAC_ID, "macos", lambda: 24820, list, lambda *_: None,
                                         bind_port=0, tcp_port=0, announce_to=("127.0.0.1", 9))
        self.assertEqual(pairing.decode(service._beacon())["name"], "Old name")
        name[0] = "New name"
        self.assertEqual(pairing.decode(service._beacon())["name"], "New name")
        service.begin_pairing()
        self.addCleanup(service.cancel_pairing)
        name[0] = "Third name"
        self.assertEqual(pairing.decode(service._beacon())["name"], "New name")


class SavedNameTests(unittest.TestCase):
    def test_enter_without_a_change_does_not_freeze_the_name(self):
        entry = {"name": "DESKTOP-1"}
        entry.update(settings_sync.rename_peer(entry, "DESKTOP-1", HERE, 1000))
        self.assertEqual(entry, {"name": "DESKTOP-1"})

    def test_a_changed_or_cleared_name_is_saved(self):
        self.assertEqual(settings_sync.rename_peer({"name": "DESKTOP-1"}, "Study", HERE, 1000)["label"], "Study")
        self.assertEqual(settings_sync.rename_peer({"name": "DESKTOP-1", "label": "Study"}, "", HERE, 1000)["label"], "")
        self.assertEqual(settings_sync.rename_peer({"name": "DESKTOP-1", "label": "Study"}, "DESKTOP-1", HERE, 1000)["label"],
                         "DESKTOP-1")


class GroupPermissionFileTests(unittest.TestCase):
    def test_a_damaged_group_file_does_not_stop_every_setting_being_saved(self):
        folder = Path(tempfile.mkdtemp(dir="/private/tmp" if Path("/private/tmp").is_dir() else None))
        store = group_store.GroupStore(folder / "group-permissions.json")
        store.path.write_text("", encoding="utf-8")
        entry = {"id": HERE, "group_id": "0" * 32, "group_key": "key", "send": True, "allow_drive": False}
        with mock.patch.dict(group_runtime._permission_stores, {str(folder.resolve()): store}):
            group_runtime.remember_settings(folder / "settings.json", {"peers": [entry]})
            self.assertEqual(json.loads(store.path.read_text())[HERE]["send"], False)
            group_runtime.remember_settings(folder / "settings.json", {"peers": [entry]}, committed=True)
        saved = json.loads(store.path.read_text())[HERE]
        self.assertEqual((saved["send"], saved["allow_drive"]), (True, False))


if __name__ == "__main__":
    unittest.main()
