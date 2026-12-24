"""Shell requests must never select an unpaired peer or bypass the file service."""
import json
from pathlib import Path
import tempfile
import time
import unittest

from core import shell_send
from core.file_transfer import FileTransfers
from core.tests import made_up_time


PEER = "1234567890abcdef1234567890abcdef"


@made_up_time.each_test
class ShellSendTests(unittest.TestCase):
    def setUp(self):
        self.offers = []
        self.peers = [{"id": PEER, "name": "Office PC", "available": True}]

    def request(self, payload):
        def offer(peer, paths):
            self.offers.append((peer, paths))
            return "transfer-1"
        return shell_send.handle_request(payload, lambda: self.peers, offer)

    def test_list_comes_from_running_app_and_exposes_no_other_fields(self):
        self.peers[0]["token"] = "synthetic-private-field"
        self.assertEqual(self.request({"version": 1, "op": "peers"}),
                         {"ok": True, "peers": [{"id": PEER, "name": "Office PC", "available": True}]})

    def test_disconnected_pair_is_listed_but_cannot_receive(self):
        self.peers[0]["available"] = False
        self.assertFalse(self.request({"version": 1, "op": "send", "peer": PEER,
                                       "paths": ["/synthetic/file.txt"]})["ok"])
        self.assertEqual(self.offers, [])
        self.assertEqual(self.request({"version": 1, "op": "peers"})["peers"], self.peers)

    def test_send_rechecks_pair_and_delegates_without_accepting(self):
        result = self.request({"version": 1, "op": "send", "peer": PEER,
                               "paths": ["/synthetic/a space.txt", "/synthetic/a space.txt"]})
        self.assertEqual(result, {"ok": True, "transfer": "transfer-1"})
        self.assertEqual(self.offers, [(bytes.fromhex(PEER), ["/synthetic/a space.txt"])])
        self.peers.clear()
        self.assertFalse(self.request({"version": 1, "op": "send", "peer": PEER,
                                       "paths": ["/synthetic/file.txt"]})["ok"])
        self.assertEqual(len(self.offers), 1)

    def test_windows_paths_preserve_unicode_and_metacharacters(self):
        paths = [r"C:\Synthetic\café & $(not a command).txt", r"\\server\share\file.txt"]
        self.assertTrue(self.request({"version": 1, "op": "send", "peer": PEER, "paths": paths})["ok"])
        self.assertEqual(self.offers[0][1], paths)

    def test_rejects_malformed_requests_without_side_effects(self):
        valid = {"version": 1, "op": "send", "peer": PEER, "paths": ["/synthetic/a"]}
        bad = [None, [], {}, {"version": True, "op": "peers"},
               {"version": 2, "op": "peers"}, {"version": 1, "op": "activate"},
               {**valid, "peer": "f" * 32}, {**valid, "peer": "00"},
               {**valid, "paths": []}, {**valid, "paths": "filename"},
               {**valid, "paths": ["relative"]}, {**valid, "paths": ["C:relative"]},
               {**valid, "paths": ["/bad\0path"]}, {**valid, "paths": [None]},
               {**valid, "paths": ["/synthetic/a"] * (shell_send.MAX_PATHS + 1)},
               {**valid, "drag": True}, {"version": 1, "op": "peers", "token": "x"}]
        for payload in bad:
            with self.subTest(payload=payload):
                self.assertFalse(self.request(payload)["ok"])
        self.assertEqual(self.offers, [])

    def test_invalid_snapshot_fails_closed_and_does_not_leak_exception(self):
        self.peers = [{"id": PEER, "name": "Bad\nname", "available": True}]
        self.assertFalse(self.request({"version": 1, "op": "peers"})["ok"])
        def unavailable():
            raise OSError("synthetic-private-diagnostic")
        result = shell_send.handle_request({"version": 1, "op": "peers"}, unavailable, None)
        self.assertFalse(result["ok"])
        self.assertNotIn("private", result["error"])

    def test_file_service_failure_is_reported_without_success_or_details(self):
        def offer(*args):
            raise OSError("synthetic-private-diagnostic")
        result = shell_send.handle_request({"version": 1, "op": "send", "peer": PEER,
                                           "paths": ["/synthetic/a"]}, lambda: self.peers, offer)
        self.assertFalse(result["ok"])
        self.assertNotIn("private", result["error"])

    def test_framing_bounds_and_exactly_one_object(self):
        raw = b'{"version":1,"op":"peers"}\n'
        self.assertEqual(shell_send.read_request(raw), {"version": 1, "op": "peers"})
        for invalid in [b"[]\n", raw + raw, b"\xff\n", b"{" * (shell_send.MAX_FRAME + 1),
                        b'{"version":1,"version":2,"op":"peers"}\n']:
            with self.subTest(raw=invalid[:40]):
                with self.assertRaises(ValueError):
                    shell_send.read_request(invalid)
        response = shell_send.encode_response({"ok": True, "peers": self.peers})
        self.assertTrue(response.endswith(b"\n"))
        self.assertEqual(json.loads(response), {"ok": True, "peers": self.peers})

    def test_shell_offer_waits_for_recipient_then_delivers_through_real_service(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            root = Path(directory)
            source, destination = root / "source.txt", root / "received"
            source.write_bytes(b"synthetic shell transfer")
            sender_id, receiver_id = b"a" * 16, bytes.fromhex(PEER)
            frames = []
            settings = dict(files_receive=True, files_max_mib=1, files_destination=str(destination))
            def to_receiver(peer, message):
                frames.append(message)
                receiver.receive(sender_id, message)
                return True
            def to_sender(peer, message):
                sender.receive(receiver_id, message)
                return True
            sender = FileTransfers(to_receiver, lambda: settings.copy())
            receiver = FileTransfers(to_sender, lambda: settings.copy())
            sender.peer_up(receiver_id, ["files_v1", "files_v2"])
            receiver.peer_up(sender_id, ["files_v1", "files_v2"])
            def wait_for(predicate):
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if predicate():
                        return
                    time.sleep(.01)
                self.fail("Synthetic transfer did not reach the expected state")
            try:
                result = shell_send.handle_request(
                    dict(version=1, op="send", peer=PEER, paths=[str(source)]),
                    lambda: self.peers, sender.offer)
                self.assertTrue(result["ok"])
                ident = result["transfer"]
                wait_for(lambda: any(row["id"] == ident and row["state"] == "offered"
                                     for row in receiver.snapshot()))
                self.assertFalse(any(frame["data"]["kind"] == "chunk" for frame in frames))
                self.assertFalse((destination / source.name).exists())
                receiver.accept(ident)
                wait_for(lambda: any(row["id"] == ident and row["state"] == "complete"
                                     for row in receiver.snapshot()))
                received = next(row for row in receiver.snapshot() if row["id"] == ident)
                copies = list(Path(received["path"]).rglob(source.name))
                self.assertEqual(len(copies), 1)
                self.assertEqual(copies[0].read_bytes(), source.read_bytes())
            finally:
                sender.close()
                receiver.close()


if __name__ == "__main__":
    unittest.main()
