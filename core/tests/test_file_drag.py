"""Native file-drag state transitions and the validated promise handoff."""

import base64
import contextlib
import hashlib
from itertools import count
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from core import file_transfer, protocol
from core.file_drag import CAPABILITIES, FileDrag
from core.file_transfer import FileTransfers
from core.tests.responder_harness import wait_for
from core.tests import made_up_time, waiting


PEER = b"p" * 16
OTHER = b"o" * 16
IDENTS = count(1)


def new_id():
    return f"{next(IDENTS):032x}"


def signal(kind, ident):
    return protocol.file_drag_msg(kind, ident)


class FakeFiles:
    def __init__(self):
        self.offers = []
        self.cancels = []
        self.accepts = []
        self.drop_accepts = []
        self.drop_notices = []
        self.commits = []
        self.rows = {}
        self.manifests = {}

    def offer(self, peer, paths, drag=False):
        ident = new_id()
        self.offers.append((peer, paths, ident, drag))
        self.rows[ident] = {"id": ident, "peer": peer.hex(), "direction": "send", "state": "preparing"}
        return ident

    def cancel_drag(self, peer, ident):
        self.cancels.append((peer, ident))
        row = self.rows.get(ident, {})
        if row.get("peer") == peer.hex():
            row["state"] = "cancelled"

    def accept(self, ident):
        self.accepts.append(ident)

    def accept_drop(self, peer, ident):
        self.drop_accepts.append((peer, ident))

    def notify_drop(self, peer, ident):
        self.drop_notices.append((peer, ident))

    def commit_drag(self, peer, ident):
        self.commits.append((peer, ident))

    def snapshot(self):
        return [dict(row) for row in self.rows.values()]

    def drag_manifest(self, ident):
        return [dict(entry) for entry in self.manifests.get(ident, ())]


class FakeNative:
    def __init__(self):
        self.starts = []

    def start(self, ident, manifest, cancelled, started, ended, wait_file):
        self.starts.append(dict(id=ident, manifest=manifest, cancelled=cancelled,
                                started=started, ended=ended, wait_file=wait_file))


@made_up_time.each_test
class FileDragTests(unittest.TestCase):
    def setUp(self):
        self.files = FakeFiles()
        self.sent = []
        self.now = [10.0]
        self.owners = [PEER]
        self.native = FakeNative()
        self.drag = FileDrag(self.files, self._send, lambda _peer: CAPABILITIES,
                             lambda: self.owners[0], self.native, clock=lambda: self.now[0])

    def _send(self, peer, message):
        self.sent.append((peer, message))
        return True

    def _incoming_begin(self, peer=PEER, ident=None):
        ident = ident or new_id()
        self.drag.receive(peer, signal("begin", ident))
        return ident

    def _receive_row(self, ident, *, peer=PEER, direction="receive", state="offered", manifest=None):
        self.files.rows[ident] = {"id": ident, "peer": peer.hex(), "direction": direction, "state": state}
        if manifest is not None:
            self.files.manifests[ident] = manifest

    def test_begin_requires_all_capabilities_and_never_sends_to_old_peer(self):
        drag = FileDrag(self.files, self._send, lambda _peer: CAPABILITIES - {"file_drag_v1"},
                        lambda: PEER, self.native)
        self.assertFalse(drag.begin(PEER, ["/source.txt"]))
        self.assertEqual([], self.files.offers)
        self.assertEqual([], self.sent)

    def test_drag_does_not_need_files_v2(self):
        # The 16-cap budget can drop files_v2 (a transport speed); the drag must survive that.
        self.assertNotIn("files_v2", CAPABILITIES)
        drag = FileDrag(self.files, self._send, lambda _peer: {"files_v1", "file_drag_v1"}, lambda: PEER, self.native)
        self.assertTrue(drag.capable(PEER))

    def test_outgoing_begin_records_offer_and_notifies_capable_peer(self):
        self.assertTrue(self.drag.begin(PEER, ["/source.txt"]))
        peer, paths, ident, drag = self.files.offers[0]
        self.assertEqual((PEER, ["/source.txt"], True), (peer, paths, drag))
        self.assertEqual((PEER, signal("begin", ident)), self.sent[0])

    def test_source_context_is_forwarded_only_when_supplied(self):
        context = contextlib.nullcontext
        files = mock.Mock()
        files.offer.return_value = new_id()
        drag = FileDrag(files, self._send, lambda _peer: CAPABILITIES,
                        lambda: PEER, self.native, source_context=context)
        self.assertTrue(drag.begin(PEER, ["/source.txt"]))
        files.offer.assert_called_once_with(PEER, ["/source.txt"], drag=True, source_context=context)

    def test_home_begin_is_taken_only_when_input_just_came_home_from_that_peer(self):
        homes = []
        self.drag.came_home = lambda peer: homes.append(peer) or peer == OTHER
        self.owners[0] = None
        refused = self._incoming_begin(PEER)
        self.assertIsNone(self.drag._session)
        self.assertEqual((PEER, signal("cancel", refused)), self.sent[-1])
        taken = self._incoming_begin(OTHER)
        self.assertEqual((taken, True), (self.drag._session["id"], self.drag._session["home"]))
        self.assertEqual([PEER, OTHER], homes)

    def test_a_busy_receiver_never_spends_the_home_press(self):
        homes = []
        self.drag.came_home = lambda peer: homes.append(peer) or True
        self._incoming_begin(PEER)
        self.owners[0] = None
        self._incoming_begin(OTHER)
        self.assertEqual([], homes)

    def test_home_receive_survives_not_being_driven_and_drops_on_its_own_release(self):
        entry = {"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        self.drag.came_home = lambda peer: True
        self.owners[0] = None
        ident = self._incoming_begin()
        self._receive_row(ident, manifest=[entry])
        self.drag.tick()
        self.native.starts[-1]["started"]()
        self.drag.tick()
        self.assertEqual("dragging", self.drag._session["phase"])
        self.native.starts[-1]["ended"](True)
        self.assertEqual((PEER, signal("drop", ident)), self.sent[-1])

    def test_home_send_waits_for_the_let_go_and_takes_the_drop_without_a_release(self):
        self.drag.source_ready = lambda peer: self.fail("a home carry has no input to wait for")
        self.assertTrue(self.drag.begin(PEER, ["/source.txt"], home=True))
        ident = self.files.offers[-1][2]
        self.assertEqual(("focusing", []), (self.drag._session["phase"], self.sent))
        self.owners[0] = None
        self.drag.tick()
        self.assertEqual((PEER, signal("begin", ident)), self.sent[-1])
        self.drag.receive(PEER, signal("ready", ident))
        self.drag.receive(PEER, signal("drop", ident))
        self.assertEqual("dropped", self.drag._session["phase"])

    def test_a_carried_send_still_needs_its_own_release_before_a_drop(self):
        self.assertTrue(self.drag.begin(PEER, ["/source.txt"]))
        ident = self.files.offers[-1][2]
        self.drag.receive(PEER, signal("ready", ident))
        self.drag.receive(PEER, signal("drop", ident))
        self.assertEqual("dragging", self.drag._session["phase"])

    def test_own_drop_reading_the_promise_accepts_only_this_drag_from_its_peer(self):
        entry = {"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        ident = self._incoming_begin()
        self._receive_row(ident, manifest=[entry])
        self.drag.tick()
        self.native.starts[-1]["started"]()
        session = self.drag._session
        worker = threading.Thread(target=self.drag.wait_file, args=(ident, "item.txt", session))
        worker.start()
        session["cancelled"].wait(.2)
        self.assertEqual([], self.files.drop_accepts, "a read while hovering is not a drop")
        self.native.starts[-1]["ended"](True)
        self.assertTrue(wait_for(lambda: self.files.drop_accepts == [(PEER, ident)]))
        self.files.rows[ident].update(state="complete", path="/received")
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertEqual([(PEER, ident)], self.files.drop_accepts)

    def test_promise_read_before_native_start_grants_nothing(self):
        entry = {"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        ident = self._incoming_begin()
        self._receive_row(ident, state="complete", manifest=[entry])
        self.files.rows[ident]["path"] = "/received"
        self.drag.wait_file(ident, "item.txt", self.drag._session)
        self.assertEqual([], self.files.drop_accepts)

    def test_foreign_peer_begin_never_reaches_a_drop_accept(self):
        self.owners[0] = PEER
        ident = self._incoming_begin(peer=OTHER)
        self.assertIsNone(self.drag._session)
        self._receive_row(ident, peer=OTHER, state="complete",
                          manifest=[{"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}])
        self.files.rows[ident]["path"] = "/received"
        self.drag.wait_file(ident, "item.txt", {"cancelled": threading.Event()})
        self.assertEqual([], self.files.drop_accepts)

    def test_drag_diagnostics_report_begin_refusals_without_source_paths(self):
        incapable = FileDrag(self.files, self._send, lambda _peer: (),
                             lambda: PEER, self.native, clock=lambda: self.now[0])
        with self.assertLogs("Beamer.file_drag", level="INFO") as logs:
            incapable.begin(PEER, ["/private/source.txt"])
            incapable.receive(PEER, signal("begin", new_id()))
            self.owners[0] = OTHER
            self._incoming_begin()
            self.owners[0] = PEER
            self.drag.begin(PEER, ["/private/source.txt"])
            self._incoming_begin()
            self.drag.begin(PEER, ["/private/second.txt"])

        output = "\n".join(logs.output)
        self.assertIn("source begin", output)
        self.assertIn("incoming begin refused", output)
        self.assertIn("reason=capability", output)
        self.assertIn("reason=owner_mismatch", output)
        self.assertIn("reason=busy", output)
        self.assertNotIn("private", output)
        self.assertNotIn("source.txt", output)
        self.assertNotIn("second.txt", output)

    def test_outgoing_begin_waits_for_owner_ack_and_tick_sends_exactly_once(self):
        ready = [False]
        drag = FileDrag(self.files, self._send, lambda _peer: CAPABILITIES,
                        lambda: PEER, self.native, source_ready=lambda peer: ready[0] if peer == PEER else False)

        self.assertTrue(drag.begin(PEER, ["/source.txt"]))
        ident = self.files.offers[-1][2]
        self.assertEqual("focusing", drag._session["phase"])
        self.assertEqual([], self.sent)

        ready[0] = True
        drag.tick()
        self.assertEqual("preparing", drag._session["phase"])
        self.assertEqual([(PEER, signal("begin", ident))], self.sent)
        drag.tick()
        self.assertEqual([(PEER, signal("begin", ident))], self.sent)

    def test_release_while_waiting_for_owner_ack_cancels_without_begin(self):
        drag = FileDrag(self.files, self._send, lambda _peer: CAPABILITIES,
                        lambda: PEER, self.native, source_ready=lambda _peer: False)

        self.assertTrue(drag.begin(PEER, ["/source.txt"]))
        ident = self.files.offers[-1][2]
        drag.source_input({"type": "mouseup", "data": {"button": "left"}})

        self.assertIsNone(drag._session)
        self.assertEqual([], [message for _peer, message in self.sent if message["data"]["kind"] == "begin"])
        self.assertEqual([(PEER, ident)], self.files.cancels)
        self.assertEqual((PEER, signal("cancel", ident)), self.sent[-1])

    def test_incoming_begin_requires_current_owner(self):
        self.owners[0] = OTHER
        ident = self._incoming_begin()
        self.assertIsNone(self.drag._session)
        self.assertEqual([(PEER, signal("cancel", ident))], self.sent)

    def test_incoming_begin_for_owner_waits_for_transfer_manifest(self):
        ident = self._incoming_begin()
        self.assertEqual((ident, PEER, "receive", "preparing"),
                         (self.drag._session["id"], self.drag._session["peer"],
                          self.drag._session["direction"], self.drag._session["phase"]))
        self.drag.tick()
        self.assertEqual([], self.native.starts)
        self.assertEqual([], self.files.accepts)

    def test_sender_ready_and_drop_are_peer_id_direction_and_phase_gated(self):
        self.assertTrue(self.drag.begin(PEER, ["/source.txt"]))
        ident = self.files.offers[-1][2]
        self.drag.receive(OTHER, signal("ready", ident))
        self.drag.receive(PEER, signal("drop", ident))
        self.assertEqual("preparing", self.drag._session["phase"])
        self.drag.receive(PEER, signal("ready", ident))
        self.assertEqual("dragging", self.drag._session["phase"])
        self.drag.receive(PEER, signal("drop", ident))
        self.assertEqual("dragging", self.drag._session["phase"])
        self.drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        self.assertEqual("released", self.drag._session["phase"])
        self.drag.receive(PEER, signal("drop", ident))
        self.assertEqual("dropped", self.drag._session["phase"])

    def test_ready_and_drop_do_not_advance_receiver_direction(self):
        ident = self._incoming_begin()
        self.drag.receive(PEER, signal("ready", ident))
        self.drag.receive(PEER, signal("drop", ident))
        self.assertEqual(("receive", "preparing"),
                         (self.drag._session["direction"], self.drag._session["phase"]))

    def test_escape_and_release_before_ready_cancel_source_offer(self):
        for event in ({"type": "keydown", "data": {"key": "esc"}},
                      {"type": "mouseup", "data": {"button": "left"}}):
            with self.subTest(event=event):
                self.assertTrue(self.drag.begin(PEER, ["/source.txt"]))
                ident = self.files.offers[-1][2]
                self.drag.source_input(event)
                self.assertIsNone(self.drag._session)
                self.assertIn((PEER, ident), self.files.cancels)
                self.assertEqual((PEER, signal("cancel", ident)), self.sent[-1])

    def test_returning_home_after_release_waits_for_drop_acknowledgement(self):
        self.drag.begin(PEER, ["/source.txt"])
        ident = self.files.offers[-1][2]
        self.drag.receive(PEER, signal("ready", ident))
        self.drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        session = self.drag._session
        self.assertEqual("released", session["phase"])
        sent_count = len(self.sent)
        self.drag.source_home()
        self.assertIs(session, self.drag._session)
        self.assertEqual(sent_count, len(self.sent))
        self.assertEqual([], self.files.cancels)
        self.drag.receive(PEER, signal("drop", ident))
        self.assertEqual("dropped", self.drag._session["phase"])

    def test_released_source_session_times_out_and_sends_cancel(self):
        self.drag.begin(PEER, ["/source.txt"])
        ident = self.files.offers[-1][2]
        self.drag.receive(PEER, signal("ready", ident))
        self.drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        self.assertEqual("released", self.drag._session["phase"])
        self.now[0] += 5.1

        self.drag.tick()

        self.assertIsNone(self.drag._session)
        self.assertEqual([(PEER, ident)], self.files.cancels)
        self.assertEqual((PEER, signal("cancel", ident)), self.sent[-1])

    def test_remote_cancel_ends_a_released_source_session_without_reply(self):
        self.drag.begin(PEER, ["/source.txt"])
        ident = self.files.offers[-1][2]
        self.drag.receive(PEER, signal("ready", ident))
        self.drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        session = self.drag._session
        sent_count = len(self.sent)

        self.drag.receive(PEER, signal("cancel", ident))

        self.assertIsNone(self.drag._session)
        self.assertTrue(session["cancelled"].is_set())
        self.assertEqual([(PEER, ident)], self.files.cancels)
        self.assertEqual(sent_count, len(self.sent))

    def test_home_cancels_source_drag_and_peer_down_cancels_without_signal(self):
        self.drag.begin(PEER, ["/source.txt"])
        home_id = self.files.offers[-1][2]
        self.drag.source_home()
        self.assertIsNone(self.drag._session)
        self.assertEqual((PEER, signal("cancel", home_id)), self.sent[-1])

        self.drag.begin(PEER, ["/source.txt"])
        down_id = self.files.offers[-1][2]
        sent_count = len(self.sent)
        self.drag.peer_down(PEER)
        self.assertIsNone(self.drag._session)
        self.assertEqual(sent_count, len(self.sent))
        self.assertIn((PEER, down_id), self.files.cancels)

    def test_native_start_requires_receive_row_for_same_peer_and_validated_manifest(self):
        entry = {"path": "folder/item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        wrong_peer = self._incoming_begin()
        self._receive_row(wrong_peer, peer=OTHER, manifest=[entry])
        self.drag.tick()
        self.assertEqual([], self.native.starts)
        self.assertIsNone(self.drag._session)

        wrong_direction = self._incoming_begin()
        self._receive_row(wrong_direction, direction="send", manifest=[entry])
        self.drag.tick()
        self.assertEqual([], self.native.starts)
        self.assertIsNone(self.drag._session)

        incomplete = self._incoming_begin()
        self._receive_row(incomplete, state="offered", manifest=[])
        self.drag.tick()
        self.assertEqual([], self.native.starts)
        self.assertEqual([], self.files.accepts)
        self.drag.peer_down(PEER)

        awaiting_accept = self._incoming_begin()
        self._receive_row(awaiting_accept, state="awaiting_accept", manifest=[entry])
        self.drag.tick()
        self.assertEqual([], self.native.starts)
        self.assertEqual([], self.files.accepts)
        self.drag.peer_down(PEER)

        valid = self._incoming_begin()
        self._receive_row(valid, state="offered", manifest=[entry])
        self.drag.tick()
        self.assertEqual(1, len(self.native.starts))
        self.assertEqual((valid, [entry]), (self.native.starts[0]["id"], self.native.starts[0]["manifest"]))
        self.assertEqual([], self.files.accepts)

    def test_native_start_then_started_and_ended_signal_ready_and_drop(self):
        ident = self._incoming_begin()
        entry = {"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        self._receive_row(ident, manifest=[entry])
        with self.assertLogs("Beamer.file_drag", level="INFO") as logs:
            self.drag.tick()
            callbacks = self.native.starts[0]
            callbacks["started"]()
            self.assertEqual("dragging", self.drag._session["phase"])
            self.assertEqual((PEER, signal("ready", ident)), self.sent[-1])
            self.assertEqual([], self.files.drop_notices)
            callbacks["ended"](True)
            callbacks["ended"](True)
            self.assertEqual([(PEER, ident)], self.files.drop_notices)
            self.assertEqual([], self.files.accepts)
            self.assertEqual([], self.files.drop_accepts)
            self.assertEqual("dropped", self.drag._session["phase"])
            self.assertEqual((PEER, signal("drop", ident)), self.sent[-1])
            source = FileDrag(self.files, self._send, lambda _peer: CAPABILITIES,
                              lambda: PEER, self.native, clock=lambda: self.now[0])
            self.assertTrue(source.begin(PEER, ["/private/source.txt"]))
            source_ident = self.files.offers[-1][2]
            source.receive(PEER, signal("ready", source_ident))
            source.source_input({"type": "mouseup", "data": {"button": "left"}})

        output = "\n".join(logs.output)
        self.assertIn("native start requested", output)
        self.assertIn("native ready", output)
        self.assertIn("source released", output)
        self.assertIn("native drop", output)

    def test_successful_directory_only_drop_accepts_without_a_promise_read(self):
        ident = self._incoming_begin()
        manifest = [{"path": "empty-folder", "kind": "dir"},
                    {"path": "empty-folder/nested", "kind": "dir"}]
        self._receive_row(ident, manifest=manifest)
        self.drag.tick()
        callbacks = self.native.starts[-1]
        callbacks["started"]()
        callbacks["ended"](True)

        self.assertEqual("dropped", self.drag._session["phase"])
        self.assertTrue(self.drag._session.get("read", False))
        self.assertEqual([(PEER, ident)], self.files.drop_accepts)

    def test_file_manifests_wait_for_a_read_before_accepting_a_successful_drop(self):
        manifests = (
            ("zero_byte_file", [{"path": "empty.txt", "kind": "file", "size": 0,
                                 "sha256": hashlib.sha256(b"").hexdigest()}], "empty.txt"),
            ("mixed", [{"path": "folder", "kind": "dir"},
                       {"path": "folder/item.txt", "kind": "file", "size": 1,
                        "sha256": "a" * 64}], "folder/item.txt"),
        )
        for name, manifest, promised_path in manifests:
            with self.subTest(manifest=name):
                ident = self._incoming_begin()
                self._receive_row(ident, manifest=manifest)
                self.drag.tick()
                callbacks = self.native.starts[-1]
                callbacks["started"]()
                callbacks["ended"](True)
                session = self.drag._session
                self.assertFalse(session.get("read", False))
                self.assertNotIn((PEER, ident), self.files.drop_accepts)

                self.files.rows[ident].update(state="complete", path="/received/Files")
                self.assertEqual(Path("/received/Files").joinpath(*promised_path.split("/")),
                                 self.drag.wait_file(ident, promised_path, session))
                self.assertTrue(session["read"])
                self.assertEqual((PEER, ident), self.files.drop_accepts[-1])
                self.drag.tick()
                self.assertIsNone(self.drag._session)

    def test_cancelled_native_drop_and_empty_manifest_never_auto_accept(self):
        ident = self._incoming_begin()
        entry = {"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        self._receive_row(ident, manifest=[entry])
        self.drag.tick()
        callbacks = self.native.starts[-1]
        callbacks["started"]()
        callbacks["ended"](False)
        self.assertIsNone(self.drag._session)
        self.assertEqual([], self.files.drop_accepts)

        empty = self._incoming_begin()
        self._receive_row(empty, manifest=[])
        starts_before = len(self.native.starts)
        self.drag.tick()
        self.assertEqual(starts_before, len(self.native.starts))
        self.assertEqual([], self.files.drop_accepts)

    def test_drop_notice_uses_receiving_peer_for_both_crossing_directions(self):
        for home in (False, True):
            with self.subTest(home=home):
                self.owners[0] = None if home else PEER
                self.drag.came_home = lambda _peer: home
                ident = self._incoming_begin()
                self._receive_row(ident, manifest=[{"path": "item.txt", "kind": "file", "size": 1,
                                                  "sha256": "a" * 64}])
                self.drag.tick()
                self.native.starts[-1]["started"]()
                self.native.starts[-1]["ended"](True)
                self.assertEqual((PEER, ident), self.files.drop_notices[-1])
                self.assertEqual([], self.files.accepts)
                self.drag.peer_down(PEER)

    def test_native_cancel_and_stale_callbacks_cannot_change_new_session(self):
        first = self._incoming_begin()
        entry = {"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        self._receive_row(first, manifest=[entry])
        self.drag.tick()
        old_callbacks = self.native.starts[-1]
        old_callbacks["ended"](False)
        self.assertIsNone(self.drag._session)
        self.assertTrue(old_callbacks["cancelled"].is_set())

        second = self._incoming_begin()
        self._receive_row(second, manifest=[entry])
        self.drag.tick()
        new_session = self.drag._session
        sent_count = len(self.sent)
        old_callbacks["started"]()
        old_callbacks["ended"](True)
        self.assertIs(new_session, self.drag._session)
        self.assertEqual("starting", self.drag._session["phase"])
        self.assertEqual(sent_count, len(self.sent))

    def test_prepare_timeout_cancels_session(self):
        ident = self._incoming_begin()
        self.now[0] = 40.1
        with self.assertLogs("Beamer.file_drag", level="INFO") as logs:
            self.drag.tick()
        self.assertIsNone(self.drag._session)
        self.assertEqual([(PEER, ident)], self.files.cancels)
        self.assertEqual((PEER, signal("cancel", ident)), self.sent[-1])
        self.assertIn("reason=timeout", "\n".join(logs.output))

    def test_a_drop_nobody_reads_frees_both_sessions_and_a_read_drop_waits(self):
        entry = {"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        for read in (False, True):
            ident = self._incoming_begin()
            self._receive_row(ident, manifest=[entry])
            self.drag.tick()
            self.native.starts[-1]["started"]()
            self.now[0] += 60
            self.native.starts[-1]["ended"](True)
            session = self.drag._session
            if read:
                # A real read whose acceptance is still queued: the row stays offered.
                worker = threading.Thread(target=lambda: self.assertRaises(
                    OSError, self.drag.wait_file, ident, "item.txt", session))
                worker.start()
                self.assertTrue(wait_for(lambda: session.get("read")))
                self.files.rows[ident]["state"] = "offered"
            self.now[0] += 15
            self.drag.tick()
            self.assertEqual("dropped", self.drag._session["phase"], "the timeout counts from the drop")
            self.now[0] += .1
            with self.assertLogs("Beamer.file_drag", level="INFO") if not read else contextlib.nullcontext() as logs:
                self.drag.tick()
            if read:
                self.assertEqual("dropped", self.drag._session["phase"])
                self.assertNotIn((PEER, ident), self.files.cancels)
                session["cancelled"].set()
                worker.join(2)
                self.drag._session = None
            else:
                self.assertIsNone(self.drag._session)
                self.assertEqual((PEER, signal("cancel", ident)), self.sent[-1])
                self.assertIn("reason=drop_unread", "\n".join(logs.output))

    def test_native_start_exception_logs_traceback_and_cancellation_reason(self):
        class BrokenNative:
            def start(self, *_args):
                raise RuntimeError("native drag setup failed")

        self.drag.native = BrokenNative()
        ident = self._incoming_begin()
        entry = {"path": "item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        self._receive_row(ident, manifest=[entry])
        with self.assertLogs("Beamer.file_drag", level="INFO") as logs:
            self.drag.tick()

        output = "\n".join(logs.output)
        self.assertIn("native start failed", output)
        self.assertIn("Traceback", output)
        self.assertIn("reason=native_start_failed", output)

    def test_promise_waits_for_verified_completion_before_returning_path(self):
        ident = self._incoming_begin()
        entry = {"path": "folder/item.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        self._receive_row(ident, state="transferring", manifest=[entry])
        session = self.drag._session
        entered, done = threading.Event(), threading.Event()
        result = []
        original_snapshot = self.files.snapshot

        def snapshot():
            entered.set()
            return original_snapshot()

        self.files.snapshot = snapshot

        def wait():
            try:
                result.append(self.drag.wait_file(ident, "folder/item.txt", session))
            except Exception as exc:
                result.append(exc)
            finally:
                done.set()

        worker = threading.Thread(target=wait)
        worker.start()
        self.assertTrue(waiting.happened(entered))
        self.assertFalse(done.is_set())
        self.files.rows[ident].update(state="complete", path="/received/Files")
        self.assertTrue(waiting.happened(done))
        worker.join(1)
        self.assertEqual(Path("/received/Files/folder/item.txt"), result[0])

    def test_promise_rejects_paths_outside_the_validated_manifest(self):
        ident = self._incoming_begin()
        entry = {"path": "allowed.txt", "kind": "file", "size": 1, "sha256": "a" * 64}
        self._receive_row(ident, manifest=[entry])
        with self.assertRaisesRegex(ValueError, "not in the validated manifest"):
            self.drag.wait_file(ident, "other.txt", self.drag._session)

    def test_promise_still_times_out_when_no_more_bytes_arrive(self):
        ident = self._incoming_begin()
        self._receive_row(ident, state="transferring", manifest=[{
            "path": "item.txt", "kind": "file", "size": 100, "sha256": "a" * 64}])
        self.files.rows[ident]["done"] = 50
        snapshot = self.files.snapshot

        def stalled_snapshot():
            self.now[0] += 301
            return snapshot()

        self.files.snapshot = stalled_snapshot
        with self.assertRaisesRegex(OSError, "timed out"):
            self.drag.wait_file(ident, "item.txt", self.drag._session)


@made_up_time.each_test
class FileDragSourceConsentTests(unittest.TestCase):
    def setUp(self):
        self.destination = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.destination.cleanup)
        self.frames = []
        self.files = FileTransfers(lambda peer, message: self.frames.append((peer, message)) or True,
                                   lambda: {"files_receive": True, "files_max_mib": 2,
                                            "files_destination": self.destination.name})
        self.addCleanup(self.files.close)
        # v2: the fake collector never acknowledges, and v1 would retry the unacked chunk.
        self.files.peer_up(PEER, CAPABILITIES | {"files_v2"})
        self.files.peer_up(OTHER, CAPABILITIES | {"files_v2"})
        self.focused = False
        self.owner = PEER
        self.drag = FileDrag(self.files, lambda *_args: True, lambda _peer: CAPABILITIES,
                             lambda: self.owner, FakeNative(), source_ready=lambda _peer: self.focused)
        self.addCleanup(self.drag.close)
        self.path = Path(self.destination.name) / "private.txt"
        self.payload = b"private contents" * 8192
        self.path.write_bytes(self.payload)

    def work(self, action, *args):
        done = threading.Event()
        def run():
            try:
                action(*args)
            finally:
                done.set()
        self.files._put(run)
        self.assertTrue(waiting.happened(done))

    def begin(self, home=False, peer=PEER):
        self.assertTrue(self.drag.begin(peer, [str(self.path)], home=home))
        ident = self.drag._session["id"]
        self.assertTrue(wait_for(lambda: bool(self.files.drag_manifest(ident))))
        return ident

    def ready(self, ident, peer=PEER):
        digest = hashlib.sha256(file_transfer._json(self.files.drag_manifest(ident))).hexdigest()
        self.work(self.files._receive, peer, {"kind": "ready", "id": ident,
                                            "manifest": digest, "offset": 0})

    def chunks(self):
        return [(peer, message["data"]) for peer, message in self.frames if message["data"]["kind"] == "chunk"]

    def test_peer_ready_while_focusing_sends_no_bytes_until_local_release(self):
        ident = self.begin()
        self.assertEqual("focusing", self.drag._session["phase"])
        self.ready(ident)
        self.assertEqual(0, len(self.chunks()))
        self.focused = True
        self.drag.tick()
        self.drag.receive(PEER, signal("ready", ident))
        self.drag.receive(PEER, signal("drop", ident))
        self.ready(ident)
        self.assertEqual(0, len(self.chunks()))
        self.drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        self.drag.receive(PEER, signal("drop", ident))
        self.ready(ident)
        self.assertEqual(self.payload, b"".join(base64.b64decode(data["bytes"]) for _peer, data in self.chunks()))

    def test_resume_reconnect_and_retry_cannot_bypass_unreleased_drag(self):
        ident = self.begin()
        self.ready(ident)
        self.work(self.files._resume, ident)
        self.ready(ident)
        self.work(self.files._down, PEER)
        self.work(self.files._up, PEER, "v2")
        self.ready(ident)
        self.work(lambda: self.files._states[ident].update(last_sent=0))
        self.work(self.files._tick)
        self.ready(ident)
        self.assertEqual(0, len(self.chunks()))

    def test_cancel_home_and_another_peer_never_send_hovered_file_bytes(self):
        for cancel in (lambda: self.drag.source_input({"type": "keydown", "data": {"key": "esc"}}),
                       self.drag.source_home,
                       lambda: self.drag.receive(PEER, signal("cancel", self.drag._session["id"]))):
            with self.subTest(cancel=cancel):
                ident = self.begin()
                self.ready(ident)
                self.ready(ident, OTHER)
                cancel()
                self.ready(ident)
                self.work(self.files._resume, ident)
                self.assertEqual(0, len(self.chunks()))

        ident = self.begin()
        self.ready(ident)
        self.drag.source_home()
        next_ident = self.begin(peer=OTHER)
        self.ready(next_ident, OTHER)
        self.ready(ident)
        self.assertEqual(0, len(self.chunks()))
        self.focused = True
        self.drag.tick()
        self.drag.receive(OTHER, signal("ready", next_ident))
        self.drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        self.ready(next_ident, OTHER)
        self.assertEqual({(OTHER, next_ident)}, {(peer, data["id"]) for peer, data in self.chunks()})
        self.assertEqual(self.payload, b"".join(base64.b64decode(data["bytes"]) for _peer, data in self.chunks()))

    def test_carry_home_waits_for_drop_then_sends_without_source_release(self):
        self.owner = None
        ident = self.begin(home=True)
        self.drag.receive(PEER, signal("ready", ident))
        self.ready(ident)
        self.assertEqual(0, len(self.chunks()))
        self.drag.receive(PEER, signal("drop", ident))
        self.ready(ident)
        self.assertEqual(self.payload, b"".join(base64.b64decode(data["bytes"]) for _peer, data in self.chunks()))


@made_up_time.each_test
class FileTransferDragManifestTests(unittest.TestCase):
    def setUp(self):
        self.destination = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.destination.cleanup)
        self.service = FileTransfers(lambda _peer, _message: True,
                                     lambda: {"files_receive": True, "files_max_mib": 2,
                                              "files_destination": self.destination.name})
        self.addCleanup(self.service.close)
        self.service._emit = lambda *_args, **_kwargs: True

    @staticmethod
    def entries():
        return [
            {"path": "one.txt", "kind": "file", "size": 1,
             "sha256": hashlib.sha256(b"1").hexdigest()},
            {"path": "two.txt", "kind": "file", "size": 1,
             "sha256": hashlib.sha256(b"2").hexdigest()},
        ]

    def make_receive(self, entries):
        ident = new_id()
        transfer = self.service._new(ident, PEER, "receive")
        transfer.update(manifest=[], count=len(entries), total=sum(entry.get("size", 0) for entry in entries),
                        digest=hashlib.sha256(file_transfer._json(entries)).hexdigest(),
                        name="items", state="awaiting_accept", manifest_bytes=0)
        self.service._publish(transfer)
        return ident, transfer

    def test_manifest_is_exposed_only_after_complete_validation(self):
        entries = self.entries()
        ident, transfer = self.make_receive(entries)
        self.assertEqual([], self.service.drag_manifest(ident))
        self.service._receive_data(transfer, "manifest", {"manifest": transfer["digest"],
                                                            "start": 0, "entries": entries[:1]})
        self.assertEqual([], self.service.drag_manifest(ident))
        self.service._receive_data(transfer, "manifest", {"manifest": transfer["digest"],
                                                            "start": 1, "entries": entries[1:]})
        self.assertEqual("offered", transfer["state"])
        manifest = self.service.drag_manifest(ident)
        self.assertEqual(entries, manifest)
        manifest[0]["path"] = "mutated.txt"
        self.assertEqual(entries, self.service.drag_manifest(ident))

    def test_manifest_hash_mismatch_never_becomes_promise_metadata(self):
        entries = self.entries()
        ident, transfer = self.make_receive(entries)
        tampered = [dict(entries[0], path="changed.txt"), entries[1]]
        with self.assertRaisesRegex(ValueError, "Manifest hash or total differs"):
            self.service._receive_data(transfer, "manifest", {"manifest": transfer["digest"],
                                                                "start": 0, "entries": tampered})
        self.assertEqual([], self.service.drag_manifest(ident))

    def test_cancel_that_overtakes_offer_tombstones_that_peer_and_id(self):
        entries = self.entries()
        ident = new_id()
        digest = hashlib.sha256(file_transfer._json(entries)).hexdigest()
        self.service.cancel_drag(PEER, ident)
        self.service._incoming_offer(PEER, {"id": ident, "manifest": digest,
                                             "count": len(entries), "total": 2,
                                             "name": "items"}, None)
        self.assertEqual([], self.service.snapshot())

    def offered(self, peer, drag):
        self.service._known_peers.add(peer)
        self.service._up(peer, "v2")
        entries = self.entries()
        ident = new_id()
        digest = hashlib.sha256(file_transfer._json(entries)).hexdigest()
        offer = {"id": ident, "manifest": digest, "count": len(entries), "total": 2, "name": "items"}
        if drag is not None:
            offer["drag"] = drag
        self.service._incoming_offer(peer, offer, None)
        transfer = self.service._states[ident]
        self.service._receive_data(transfer, "manifest", {"manifest": digest, "start": 0, "entries": entries})
        self.assertEqual("offered", transfer["state"])
        return ident, transfer

    def test_drag_originated_offer_is_accepted_by_its_peers_drop(self):
        ident, transfer = self.offered(PEER, True)
        self.service._accept_drop(ident, PEER)
        self.assertTrue(transfer["accepted"])
        self.assertEqual("transferring", transfer["state"])

    def test_offer_without_the_drag_flag_still_needs_accept(self):
        for drag in (None, False, "true", 1):
            ident, transfer = self.offered(PEER, drag)
            self.service._accept_drop(ident, PEER)
            self.assertFalse(transfer["accepted"], drag)
            self.assertEqual("offered", transfer["state"])
            self.service._cancel(ident)

    def test_drop_never_accepts_another_peers_drag_flag(self):
        ident, transfer = self.offered(OTHER, True)
        self.service._accept_drop(ident, PEER)
        self.assertFalse(transfer["accepted"])

    def test_forged_drag_flag_without_a_local_drag_session_is_refused(self):
        ident, transfer = self.offered(OTHER, True)
        drag = FileDrag(self.service, lambda *_args: True, lambda _peer: CAPABILITIES,
                        lambda: PEER, FakeNative())
        drag.receive(OTHER, signal("begin", ident))
        self.assertIsNone(drag._session)
        given_up = threading.Event()
        given_up.set()
        with self.assertRaises(OSError):
            drag.wait_file(ident, "one.txt", {"cancelled": given_up})
        self.assertFalse(transfer["accepted"])

    def test_only_offers_needing_accept_are_announced(self):
        announced = []
        self.service._offered = announced.append
        self.offered(PEER, True)
        self.assertEqual([], announced)
        ident, transfer = self.offered(PEER, None)
        self.service._receive_data(transfer, "manifest", {"manifest": transfer["digest"], "start": 0,
                                                            "entries": self.entries()})
        self.assertEqual([(ident, "receive", "offered")],
                         [(row["id"], row["direction"], row["state"]) for row in announced])

    def test_native_drop_announces_pending_offer_once_without_accepting(self):
        announced = []
        self.service._offered = announced.append
        ident, transfer = self.offered(PEER, True)
        self.service.notify_drop(PEER, ident)
        self.assertTrue(wait_for(lambda: len(announced) == 1))
        self.service._notify_drop(ident, PEER, 0)
        self.assertEqual([ident], [row["id"] for row in announced])
        self.assertTrue(announced[0]["dropped"])
        self.assertFalse(transfer["accepted"])
        self.assertEqual("offered", transfer["state"])

        self.service._accept_drop(ident, PEER)
        self.assertTrue(transfer["accepted"])
        self.service._notify_drop(ident, PEER, 0)
        self.assertEqual(1, len(announced))

    def test_drop_notification_rejects_wrong_peer_non_drag_and_finished_transfer(self):
        announced = []
        self.service._offered = announced.append
        for peer, drag, state in ((OTHER, True, "offered"), (PEER, False, "offered"),
                                  (PEER, True, "transferring"), (PEER, True, "cancelled")):
            ident, transfer = self.offered(peer, drag)
            announced.clear()
            transfer["state"] = state
            self.service._notify_drop(ident, PEER, 0)
            self.assertEqual([], announced)
            self.service._cancel(ident)

    def test_drag_cancel_from_another_peer_cannot_cancel_their_transfer(self):
        entries = self.entries()
        ident, transfer = self.make_receive(entries)
        self.service.cancel_drag(OTHER, ident)
        self.assertEqual("awaiting_accept", transfer["state"])

    def test_promise_gets_only_the_verified_file_after_transfer_completes(self):
        payload = b"verified payload"
        entry = {"path": "item.txt", "kind": "file", "size": len(payload),
                 "sha256": hashlib.sha256(payload).hexdigest()}
        ident, transfer = self.make_receive([entry])
        self.service._receive_data(transfer, "manifest", {"manifest": transfer["digest"],
                                                            "start": 0, "entries": [entry]})
        self.assertEqual("offered", transfer["state"])
        self.assertEqual([entry], self.service.drag_manifest(ident))

        self.service._accept(ident)
        self.assertEqual("transferring", transfer["state"])
        session = {"cancelled": threading.Event()}
        entered, done = threading.Event(), threading.Event()
        result = []
        original_snapshot = self.service.snapshot

        def snapshot():
            entered.set()
            return original_snapshot()

        self.service.snapshot = snapshot

        def promise():
            try:
                result.append(FileDrag(self.service, lambda *_args: True, lambda _peer: CAPABILITIES,
                                       lambda: PEER, FakeNative()).wait_file(ident, "item.txt", session))
            except Exception as exc:
                result.append(exc)
            finally:
                done.set()

        worker = threading.Thread(target=promise)
        worker.start()
        self.assertTrue(waiting.happened(entered))
        self.assertFalse(done.is_set())
        self.service._receive_data(transfer, "chunk", {
            "offset": 0, "bytes": base64.b64encode(payload).decode("ascii"),
        })
        self.assertEqual(len(payload), transfer["done"])
        self.assertFalse(done.is_set())
        self.service._receive_data(transfer, "finish", {"manifest": transfer["digest"]})
        self.assertTrue(waiting.happened(done))
        worker.join(1)
        self.assertEqual("complete", transfer["state"])
        self.assertEqual(payload, result[0].read_bytes())

    def test_drag_disconnect_midstream_removes_partial_and_reports_cancellation(self):
        payload = b"interrupted drag" * 8192
        entry = {"path": "item.txt", "kind": "file", "size": len(payload),
                 "sha256": hashlib.sha256(payload).hexdigest()}
        ident, transfer = self.make_receive([entry])
        self.service._receive_data(transfer, "manifest", {
            "manifest": transfer["digest"], "start": 0, "entries": [entry]})
        drag = FileDrag(self.service, lambda *_args: True, lambda _peer: CAPABILITIES,
                        lambda: PEER, FakeNative())
        drag.receive(PEER, signal("begin", ident))
        session = drag._session
        self.service._accept(ident)
        self.service._receive_data(transfer, "chunk", {
            "offset": 0, "bytes": base64.b64encode(payload[:16384]).decode("ascii")})
        stage = Path(transfer["stage"])
        self.assertEqual(16384, (stage / "payload/item.txt").stat().st_size)
        self.assertEqual("", self.service.snapshot()[0]["path"])

        with self.assertLogs("Beamer.files", level="INFO") as logs:
            drag.peer_down(PEER)
            cancelled = threading.Event()
            self.service._put(cancelled.set)
            self.assertTrue(waiting.happened(cancelled))
        row = self.service.snapshot()[0]
        self.assertEqual(("cancelled", "Cancelled", ""), (row["state"], row["error"], row["path"]))
        self.assertFalse(stage.exists())
        self.assertTrue(any("transferring -> cancelled" in message for message in logs.output))
        with self.assertRaises(OSError):
            drag.wait_file(ident, "item.txt", session)

    def test_slow_drag_keeps_its_promise_while_bytes_are_arriving(self):
        payload = b"slow drag" * 8192
        entry = {"path": "slow.txt", "kind": "file", "size": len(payload),
                 "sha256": hashlib.sha256(payload).hexdigest()}
        ident, transfer = self.make_receive([entry])
        self.service._receive_data(transfer, "manifest", {
            "manifest": transfer["digest"], "start": 0, "entries": [entry]})
        self.service._accept(ident)
        now = [0.0]
        snapshot = self.service.snapshot

        def arriving_snapshot():
            now[0] += 300
            offset = transfer["done"]
            self.service._receive_data(transfer, "chunk", {
                "offset": offset, "bytes": base64.b64encode(payload[offset:offset + 16384]).decode("ascii")})
            if transfer["done"] == len(payload):
                self.service._receive_data(transfer, "finish", {"manifest": transfer["digest"]})
            return snapshot()

        self.service.snapshot = arriving_snapshot
        drag = FileDrag(self.service, lambda *_args: True, lambda _peer: CAPABILITIES,
                        lambda: PEER, FakeNative(), clock=lambda: now[0])
        result = drag.wait_file(ident, "slow.txt", {"cancelled": threading.Event()})
        self.assertGreater(now[0], 600)
        self.assertEqual(payload, result.read_bytes())


if __name__ == "__main__":
    unittest.main()
