"""File drag over the real paired link, with only the native drag callback faked."""

import hashlib
from pathlib import Path
import threading
import unittest
from unittest import mock

from core import protocol
from core.file_drag import FileDrag
from core.owner import Owner
from core.tests.responder_harness import B, CAPS, HERE, wait_for
from core.tests import made_up_time, test_file_loopback, waiting


class FakeNativeDrag:
    def __init__(self):
        self.started = []

    def start(self, ident, manifest, cancelled, started, ended, wait_file):
        self.started.append(dict(id=ident, manifest=manifest, cancelled=cancelled,
                                 started=started, ended=ended, wait_file=wait_file))


@made_up_time.each_test
class FileDragLoopbackTests(test_file_loopback.EncryptedFileLoopbackTests):
    def setUp(self):
        patched_caps = (*CAPS, "file_drag_v1")
        caps_patch = mock.patch("core.tests.test_file_loopback.CAPS", patched_caps)
        caps_patch.start()
        self.addCleanup(caps_patch.stop)
        super().setUp()

        self.native = FakeNativeDrag()
        self.drag_messages = []

        def send_source_drag(peer, message):
            self.drag_messages.append(message)
            return self.link.post(message)

        self.source_drag = FileDrag(
            self.first, send_source_drag,
            lambda peer: self.link._caps if peer == B else (),
            lambda: None, FakeNativeDrag(),
            source_ready=lambda peer: peer == B and self.b.responder.owner == HERE,
        )
        self.target_drag = FileDrag(
            self.second, self.send_second,
            lambda peer: self.b.responder.caps_of(peer) or (),
            lambda: self.b.responder.owner, self.native,
        )
        self.b.responder._callbacks["file_drag"] = self.target_drag.receive

        _state, _up, original_message = self.link._callbacks

        def receive_source(link, message):
            kind = message.get("type")
            if kind == protocol.MSG_FILE:
                self.first.receive(B, message)
            elif kind == protocol.MSG_FILE_DRAG:
                self.source_drag.receive(B, message)
            elif original_message is not None:
                original_message(link, message)

        self.link._callbacks = (_state, _up, receive_source)

    def test_file_drag_waits_for_focus_then_its_drop_accepts_and_completes_on_same_link(self):
        source = self.root / "dragged.txt"
        payload = b"verified through the encrypted file-drag loopback" * 2048
        source.write_bytes(payload)

        self.assertTrue(self.source_drag.begin(B, [str(source)]))
        ident = self.source_drag._session["id"]
        self.assertEqual("focusing", self.source_drag._session["phase"])
        self.assertEqual([], self.drag_messages)
        self.assertIsNone(self.target_drag._session)

        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))
        self.source_drag.tick()
        self.assertEqual([protocol.file_drag_msg("begin", ident)], self.drag_messages)
        self.assertTrue(wait_for(lambda: self.target_drag._session is not None
                                 and self.target_drag._session["id"] == ident))
        self.wait_state(self.second, ident, "offered")
        settings_applied = threading.Event()
        self.second.settings_changed()
        self.second._put(settings_applied.set)
        self.assertTrue(waiting.happened(settings_applied))
        self.assertEqual("offered", self.row(self.second, ident)["state"])
        self.target_drag.tick()
        self.assertEqual(1, len(self.native.started))
        self.assertEqual((ident, [{"path": "dragged.txt", "kind": "file", "size": len(payload),
                                   "sha256": hashlib.sha256(payload).hexdigest()}]),
                         (self.native.started[0]["id"], self.native.started[0]["manifest"]))

        self.native.started[0]["started"]()
        self.assertTrue(wait_for(lambda: self.source_drag._session["phase"] == "dragging"))
        self.source_drag.source_input({"type": protocol.MSG_MOUSEUP, "data": {"button": "left"}})
        self.assertEqual("released", self.source_drag._session["phase"])
        self.native.started[0]["ended"](True)
        self.assertTrue(wait_for(lambda: self.source_drag._session["phase"] == "dropped"))
        self.assertEqual("offered", self.row(self.second, ident)["state"],
                         "only the drop reading the promise accepts, not the drag ending")

        promised = self.native.started[0]["wait_file"]("dragged.txt")
        self.wait_state(self.first, ident, "complete")
        self.assertEqual(hashlib.sha256(payload).digest(), hashlib.sha256(promised.read_bytes()).digest())

    def test_directory_only_native_drop_completes_both_transfers_without_reading_a_promise(self):
        source = self.root / "empty-tree"
        (source / "nested").mkdir(parents=True)
        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))

        self.assertTrue(self.source_drag.begin(B, [str(source)]))
        ident = self.source_drag._session["id"]
        self.source_drag.tick()
        self.assertTrue(wait_for(lambda: self.target_drag._session is not None
                                 and self.target_drag._session["id"] == ident))
        self.wait_state(self.second, ident, "offered")
        self.target_drag.tick()
        native = self.native.started[0]
        self.assertTrue(native["manifest"])
        self.assertTrue(all(entry["kind"] == "dir" for entry in native["manifest"]))

        native["started"]()
        self.assertTrue(wait_for(lambda: self.source_drag._session["phase"] == "dragging"))
        self.source_drag.source_input({"type": protocol.MSG_MOUSEUP, "data": {"button": "left"}})
        native["ended"](True)

        self.wait_state(self.second, ident, "complete")
        self.wait_state(self.first, ident, "complete")
        self.assertTrue(self.target_drag._session.get("read", False))
        received = Path(self.row(self.second, ident)["path"]) / source.name
        self.assertTrue((received / "nested").is_dir())

        self.target_drag.tick()
        self.source_drag.tick()
        self.assertIsNone(self.target_drag._session)
        self.assertIsNone(self.source_drag._session)

    def test_rejected_offer_logs_the_reason_and_does_not_strand_the_next_drag(self):
        source = self.root / "drag20.txt"
        source.write_bytes(b"drag20 refusal and retry")
        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))
        self.b_settings["files_receive"] = False
        reason = "Receiving files is switched off"
        with self.assertLogs("Beamer.files", level="INFO") as captured:
            self.assertTrue(self.source_drag.begin(B, [str(source)]))
            rejected = self.source_drag._session["id"]
            self.wait_state(self.first, rejected, "rejected")
            self.assertTrue(wait_for(lambda: any(rejected in line and reason in line
                                                for line in captured.output)), captured.output)
        self.assertEqual(reason, self.row(self.first, rejected)["error"])
        self.assertEqual([], self.native.started)
        self.source_drag.tick()
        self.assertTrue(wait_for(lambda: self.target_drag._session is None))
        self.assertIsNone(self.source_drag._session)

        self.b_settings["files_receive"] = True
        self.assertTrue(self.source_drag.begin(B, [str(source)]))
        ident = self.source_drag._session["id"]
        self.wait_state(self.second, ident, "offered")
        self.assertTrue(wait_for(lambda: self.target_drag._session is not None))
        self.target_drag.tick()
        native = self.native.started[-1]
        native["started"]()
        self.assertTrue(wait_for(lambda: self.source_drag._session["phase"] == "dragging"))
        self.source_drag.source_input({"type": protocol.MSG_MOUSEUP, "data": {"button": "left"}})
        native["ended"](True)
        promised = native["wait_file"]("drag20.txt")
        self.wait_state(self.first, ident, "complete")
        self.assertEqual(source.read_bytes(), promised.read_bytes())

        self.assertTrue(self.link.send_input(protocol.mousemove_msg(9, -3)))
        self.assertTrue(wait_for(lambda: ("move", 9, -3) in self.b.injected()))

    def test_disabled_receiving_prompts_once_after_the_native_drop(self):
        self.b_settings["files_receive"] = False
        incoming = []
        self.second._receive_consent = incoming.append
        source = self.root / "folder"
        source.mkdir()
        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))
        self.assertTrue(self.source_drag.begin(B, [source]))
        ident = self.source_drag._session["id"]
        self.wait_state(self.second, ident, "offered")
        self.assertTrue(wait_for(lambda: self.target_drag._session is not None))
        self.target_drag.tick()
        native = self.native.started[0]
        native["started"]()
        self.assertTrue(wait_for(lambda: self.source_drag._session["phase"] == "dragging"))
        self.assertEqual([], incoming)
        self.source_drag.source_input({"type": protocol.MSG_MOUSEUP, "data": {"button": "left"}})
        native["ended"](True)
        self.assertTrue(wait_for(lambda: len(incoming) == 1))
        self.second.notify_drop(incoming_peer := self.target_drag._session["peer"], ident)
        self.assertTrue(self.second.receive_consent_pending(ident, incoming_peer.hex()))
        self.assertEqual("awaiting_accept", self.row(self.first, ident)["state"])
        self.second.respond_to_offer(ident, True)
        self.wait_state(self.first, ident, "complete")
        self.assertEqual(1, len(incoming))
        self.assertTrue((Path(self.row(self.second, ident)["path"]) / source.name).is_dir())

    def test_enabled_receiving_still_rejects_an_oversized_drag_before_native_start(self):
        self.b_settings["files_max_mib"] = 1
        self.second._receive_consent = mock.Mock()
        source = self.root / "too-large"
        source.write_bytes(b"x" * 1_000_001)
        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))
        self.assertTrue(self.source_drag.begin(B, [source]))
        self.wait_state(self.first, self.source_drag._session["id"], "rejected")
        self.assertEqual([], self.native.started)
        self.second._receive_consent.assert_not_called()


@made_up_time.each_test
class FileDragHomeLoopbackTests(test_file_loopback.EncryptedFileLoopbackTests):
    """The driven machine carries a file dragged under its owner's press back when the
    owner goes home holding the button, over the same encrypted link, with no Accept."""

    def setUp(self):
        caps_patch = mock.patch("core.tests.test_file_loopback.CAPS", (*CAPS, "file_drag_v1"))
        caps_patch.start()
        self.addCleanup(caps_patch.stop)
        super().setUp()
        self.native = FakeNativeDrag()
        self.owner = Owner(protocol.id_text(HERE), lambda: 0.0)
        self.owner.carries_home = lambda peer: True
        self.home_source = FileDrag(
            self.second, self.send_second,
            lambda peer: self.b.responder.caps_of(peer) or (),
            lambda: self.b.responder.owner, FakeNativeDrag(),
        )
        self.home_target = FileDrag(
            self.first, lambda peer, message: self.link.post(message),
            lambda peer: self.link._caps if peer == B else (),
            lambda: None, self.native,
            came_home=lambda peer: self.owner.home_drag(protocol.id_text(peer)),
        )
        self.b.responder._callbacks["file_drag"] = self.home_source.receive
        _state, _up, original_message = self.link._callbacks

        def receive_target(link, message):
            kind = message.get("type")
            if kind == protocol.MSG_FILE:
                self.first.receive(B, message)
            elif kind == protocol.MSG_FILE_DRAG:
                self.home_target.receive(B, message)
            elif original_message is not None:
                original_message(link, message)

        self.link._callbacks = (_state, _up, receive_target)

    def drive_then_come_home(self, held):
        peer = protocol.id_text(B)
        self.owner.link_up(peer, True)
        self.owner.go(peer)
        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))
        if held:
            self.owner.input({"type": "mousedown", "data": {"button": "left"}})
        self.owner.go(None)
        self.assertTrue(self.link.post(protocol.focus_v6(2, HERE)))
        self.assertTrue(wait_for(lambda: self.b.responder.owner is None))

    def test_a_file_comes_home_with_input_and_lands_without_accept(self):
        source = self.root / "homeward.txt"
        payload = b"carried home across the return crossing" * 4096
        source.write_bytes(payload)
        self.drive_then_come_home(held=True)

        self.assertTrue(self.home_source.begin(HERE, [str(source)], home=True))
        ident = self.home_source._session["id"]
        self.assertEqual("preparing", self.home_source._session["phase"])
        self.assertTrue(wait_for(lambda: self.home_target._session is not None
                                 and self.home_target._session["id"] == ident))
        self.assertTrue(self.home_target._session["home"])
        self.wait_state(self.first, ident, "offered")
        self.home_target.tick()
        self.assertEqual(1, len(self.native.started))
        self.native.started[0]["started"]()
        self.assertTrue(wait_for(lambda: self.home_source._session["phase"] == "dragging"))
        self.home_target.tick()
        self.assertIsNotNone(self.home_target._session, "not being driven never cancels a home drag")
        self.native.started[0]["ended"](True)
        self.assertTrue(wait_for(lambda: self.home_source._session["phase"] == "dropped"))
        promised = self.native.started[0]["wait_file"]("homeward.txt")
        self.wait_state(self.second, ident, "complete")
        self.assertEqual(payload, promised.read_bytes())

    def test_a_begin_from_a_peer_not_left_holding_the_button_is_refused(self):
        source = self.root / "unasked.txt"
        source.write_bytes(b"nobody carried this")
        self.drive_then_come_home(held=False)
        self.assertTrue(self.home_source.begin(HERE, [str(source)], home=True))
        self.assertTrue(wait_for(lambda: self.home_source._session is None))
        self.assertIsNone(self.home_target._session)
        self.assertEqual([], self.native.started)


if __name__ == "__main__":
    unittest.main()
