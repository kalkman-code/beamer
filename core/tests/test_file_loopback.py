"""Two local Beamer core instances exchange files over the real paired encrypted link."""

import hashlib
import base64
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from core import feature_flags, protocol
from core.file_transfer import FileTransfers
from core.link import OutboundLink
from core.tests.responder_harness import B, CAPS, HERE, TOKENS, Machine, entry, wait_for
from core.tests.test_link import Side
from core.tests import waiting


class EncryptedFileLoopbackTests(unittest.TestCase):
    file_capabilities = ("files_v1", "files_v2")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="file-loopback-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.caps = (*CAPS, *self.file_capabilities)
        self.a = Machine([entry(B, "Second", token=TOKENS[B])], own=HERE, caps=self.caps).start()
        self.b = Machine([entry(HERE, "First", token=TOKENS[B])], own=B, caps=self.caps).start()
        self.addCleanup(self.a.stop)
        self.addCleanup(self.b.stop)
        self.a.settings.data["peers"][0].update(host="127.0.0.1", port=self.b.port)
        self.a_settings = {"files_receive": True, "files_max_mib": 4, "files_destination": str(self.root / "a")}
        self.b_settings = {"files_receive": True, "files_max_mib": 4, "files_destination": str(self.root / "b")}
        self.reconnections = 0
        self.incoming_ready = threading.Event()
        self.drop_after = None
        self.dropped_at = None
        self.offsets = []
        self.first = FileTransfers(self.send_first, lambda: self.a_settings.copy())
        self.second = FileTransfers(self.send_second, lambda: self.b_settings.copy())
        self.addCleanup(self.first.close)
        self.addCleanup(self.second.close)
        self.b.responder._callbacks["file"] = self.second.receive
        self.b.responder._callbacks["link"] = self.incoming_changed
        self.link = OutboundLink(
            TOKENS[B], self.a.book,
            lambda: {"id": HERE, "name": "First", "platform": "macos", "app": "1.5.0",
                     "caps": self.caps, "port": self.a.port},
            state=self.outgoing_changed, up=self.connected,
            message=lambda link, message: self.first.receive(B, message) if message.get("type") == "file" else None,
            reconnect_seconds=.05,
        )
        self.addCleanup(self.link.stop)
        self.link.start()
        self.assertTrue(wait_for(lambda: self.reconnections >= 1))
        self.assertTrue(waiting.happened(self.incoming_ready), "responder file capability was not registered")

    def incoming_changed(self, peer, up):
        if up:
            self.second.peer_up(peer, self.b.responder.caps_of(peer) or ())
            self.incoming_ready.set()
        else:
            self.incoming_ready.clear()
            self.second.peer_down(peer)

    def outgoing_changed(self, link, up, text):
        if not up:
            self.first.peer_down(B)

    def connected(self, link, fields):
        self.first.peer_up(B, fields["caps"])
        self.reconnections += 1

    def send_first(self, peer, message):
        if message["data"]["kind"] == "chunk":
            self.offsets.append(message["data"]["offset"])
        return self.link.post(message)

    def send_second(self, peer, message):
        data = message["data"]
        if self.drop_after is not None and data["kind"] == "ack" and data["offset"] >= self.drop_after:
            self.dropped_at = data["offset"]
            self.drop_after = None
            self.link.drop("W4 synthetic cable loss after a received chunk")
            return True
        return self.b.responder.send(peer, message)

    def row(self, endpoint, ident):
        return next((row for row in endpoint.snapshot() if row["id"] == ident), {})

    def wait_state(self, endpoint, ident, state):
        self.assertTrue(wait_for(lambda: self.row(endpoint, ident).get("state") == state, 15),
                        (self.first.snapshot(), self.second.snapshot()))

    def test_encrypted_folder_transfer_resumes_after_socket_loss_and_keeps_input_working(self):
        source = self.root / "source"
        (source / "empty").mkdir(parents=True)
        payload = bytes(range(256)) * 4096
        (source / "한글.txt").write_bytes(payload)
        (source / "zero").touch()
        self.drop_after = 128 * 1024
        ident = self.first.offer(B, [str(source)])
        self.wait_state(self.second, ident, "offered")
        self.assertEqual([], self.offsets)
        self.second.accept(ident)
        self.wait_state(self.first, ident, "complete")
        self.assertGreaterEqual(self.reconnections, 2)
        self.assertEqual(128 * 1024, self.dropped_at)
        self.assertEqual(1, self.offsets.count(0), "reconnect must not restart the file")
        received = Path(self.row(self.second, ident)["path"]) / "source"
        self.assertEqual(hashlib.sha256(payload).digest(), hashlib.sha256((received / "한글.txt").read_bytes()).digest())
        self.assertTrue((received / "empty").is_dir())
        self.assertEqual(0, (received / "zero").stat().st_size)
        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))
        self.assertTrue(self.link.send_input(protocol.key_msg("keydown", "a")))
        self.assertTrue(self.link.send_input(protocol.key_msg("keyup", "a")))
        self.assertTrue(wait_for(lambda: ("key", "a", False) in self.b.injected()))

    def test_responder_sends_back_on_same_paired_link(self):
        source = self.root / "return.txt"
        source.write_bytes(b"Deliberate return transfer\n")
        ident = self.second.offer(HERE, [str(source)])
        self.wait_state(self.first, ident, "offered")
        self.first.accept(ident)
        self.wait_state(self.second, ident, "complete")
        self.assertEqual(source.read_bytes(), (Path(self.row(self.first, ident)["path"]) / source.name).read_bytes())


@mock.patch.object(feature_flags, "PHONE_FEATURES", True)
class PhoneInitiatedFileTests(unittest.TestCase):
    """Synthetic phone uses core storage; native phone publication is a separate gate."""

    def pair(self, platform="ios", v2=True, receiving=True):
        temporary = tempfile.TemporaryDirectory(prefix="phone-loopback-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        caps = (*CAPS, "files_v1", *(("files_v2",) if v2 else ()))
        self.desktop = Machine([entry(B, "Pocket", platform=platform, port=0,
                                      allow_drive=False)], caps=caps).start()
        self.addCleanup(self.desktop.stop)
        self.frames, self.completions = [], []
        self.delay_complete = False
        self.settings = {"files_receive": receiving, "files_max_mib": 4,
                         "files_destination": str(self.root / "downloads")}
        self.sender = FileTransfers(self.send_desktop, lambda: {})
        self.phone = FileTransfers(self.send_phone, lambda: self.settings.copy())
        self.addCleanup(self.sender.close)
        self.addCleanup(self.phone.close)
        self.desktop.responder._callbacks["file"] = self.sender.receive
        def link_changed(peer, up):
            if up:
                self.sender.peer_up(peer, self.desktop.responder.caps_of(peer) or ())
            else:
                self.sender.peer_down(peer)
        self.desktop.responder._callbacks["link"] = link_changed
        side = Side(self.desktop)
        self.link = OutboundLink(
            TOKENS[B], side.book,
            lambda: side.identity(platform=platform, port=0, caps=caps),
            state=lambda link, up, text: None if up else self.phone.peer_down(HERE),
            up=lambda link, fields: self.phone.peer_up(HERE, fields["caps"]),
            message=lambda link, message: self.phone.receive(HERE, message),
            reconnect_seconds=.05)
        self.addCleanup(self.link.stop)
        self.link.start()
        self.assertTrue(wait_for(lambda: B in self.sender._peers and HERE in self.phone._peers))
        self.assertIsNone(self.desktop.responder.owner)

    def send_desktop(self, peer, message):
        self.frames.append(message)
        return self.desktop.responder.send(peer, message)

    def send_phone(self, peer, message):
        if self.delay_complete and message["data"]["kind"] == "complete":
            self.completions.append(message)
            return True
        return self.link.post(message)

    def row(self, engine, ident):
        return next((row for row in engine.snapshot() if row["id"] == ident), {})

    def state(self, engine, ident, expected):
        self.assertTrue(wait_for(lambda: self.row(engine, ident).get("state") == expected, 12),
                        (self.sender.snapshot(), self.phone.snapshot()))

    def offer(self, name="a.txt", content=b"abc"):
        path = self.root / name
        path.write_bytes(content)
        return self.sender.offer(B, [str(path)])

    def test_frozen_abc_vector_waits_for_accept_and_complete(self):
        self.pair()
        self.delay_complete = True
        ident = self.offer()
        self.state(self.phone, ident, "offered")
        offer = next(frame["data"] for frame in self.frames if frame["data"]["kind"] == "offer")
        self.assertEqual("89ca87e23148633ed9397473cf50e8d4d19c517ec3931108af90615cee6fc543", offer["manifest"])
        self.assertFalse((self.root / "downloads").exists())
        self.assertFalse(any(frame["data"]["kind"] == "chunk" for frame in self.frames))
        self.phone.accept(ident)
        self.state(self.phone, ident, "complete")
        self.assertTrue(wait_for(lambda: bool(self.completions)))
        self.assertNotEqual("complete", self.row(self.sender, ident)["state"])
        self.assertTrue(self.link.post(self.completions.pop()))
        self.state(self.sender, ident, "complete")
        saved = Path(self.row(self.phone, ident)["path"]) / "a.txt"
        self.assertEqual(b"abc", saved.read_bytes())
        self.assertIsNone(self.desktop.responder.owner)
        self.assertTrue(all(frame["type"] == "file" for frame in self.frames))

    def test_disabled_phone_receipt_rejects_before_any_payload(self):
        self.pair(platform="android", receiving=False)
        ident = self.offer()
        self.state(self.sender, ident, "rejected")
        self.assertFalse(any(frame["data"]["kind"] == "chunk" for frame in self.frames))
        self.assertFalse((self.root / "downloads").exists())

    def test_v1_phone_gets_bounded_chunks_and_short_final_chunk(self):
        self.pair(platform="android", v2=False)
        content = bytes(range(256)) * 4096 + b"end"
        ident = self.offer(content=content)
        self.state(self.phone, ident, "offered")
        self.phone.accept(ident)
        self.state(self.sender, ident, "complete")
        chunks = [base64.b64decode(frame["data"]["bytes"]) for frame in self.frames
                  if frame["data"]["kind"] == "chunk"]
        self.assertTrue(all(0 < len(chunk) <= 16384 for chunk in chunks))
        self.assertEqual(b"end", chunks[-1])
        self.assertEqual(content, (Path(self.row(self.phone, ident)["path"]) / "a.txt").read_bytes())

    def test_unicode_empty_file_is_still_accepted_and_completed(self):
        self.pair()
        ident = self.offer(name="café-\U0001f40e.txt", content=b"")
        self.state(self.phone, ident, "offered")
        self.assertEqual(0, self.row(self.phone, ident)["total"])
        self.phone.accept(ident)
        self.state(self.sender, ident, "complete")
        self.assertEqual(0, (Path(self.row(self.phone, ident)["path"]) / "café-\U0001f40e.txt").stat().st_size)

    def test_v2_port_zero_phone_gets_large_multi_file_batch(self):
        self.pair(platform="android")
        content = bytes(range(256)) * 4096 + b"end"
        sources = {"large.bin": content, "café.txt": b"abc", "empty.txt": b""}
        for name, payload in sources.items():
            (self.root / name).write_bytes(payload)
        ident = self.sender.offer(B, [str(self.root / name) for name in sources], regular_files_only=True)
        self.state(self.phone, ident, "offered")
        self.phone.accept(ident)
        self.state(self.sender, ident, "complete")
        destination = Path(self.row(self.phone, ident)["path"])
        for name, expected in sources.items():
            self.assertEqual(hashlib.sha256(expected).digest(), hashlib.sha256((destination / name).read_bytes()).digest())
        lengths = [len(base64.b64decode(frame["data"]["bytes"])) for frame in self.frames
                   if frame["data"]["kind"] == "chunk"]
        self.assertIn(65536, lengths)
        self.assertTrue(all(size <= 65536 for size in lengths))
        self.assertIn(3, lengths)

    def test_unpair_cancels_offer_without_input_ownership(self):
        self.pair()
        ident = self.offer()
        self.state(self.phone, ident, "offered")
        self.sender.forget_peer(B)
        self.state(self.sender, ident, "cancelled")
        self.phone.accept(ident)
        self.assertFalse((self.root / "downloads").exists())

    def test_temp_root_uses_system_temp_directory(self):
        self.pair()
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.assertNotEqual(self.root.resolve().parent, Path(__file__).resolve().parent)

    def test_two_pending_offers_from_one_peer_refuse_the_third(self):
        self.pair()
        ids = [self.offer(name=f"item-{index}.txt") for index in range(2)]
        for ident in ids:
            self.state(self.phone, ident, "offered")
        third = self.offer(name="third.txt")
        self.state(self.sender, third, "rejected")
        self.assertEqual("Too many offers are waiting from this computer", self.row(self.sender, third)["error"])
        self.assertFalse(any(row["id"] == third for row in self.phone.snapshot()))


if __name__ == "__main__":
    unittest.main()
