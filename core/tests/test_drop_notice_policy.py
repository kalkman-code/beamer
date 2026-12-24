"""A queued native-drop notice must retain its authorised file-channel generation."""

import hashlib
import threading
import unittest

from core.file_drag import CAPABILITIES
from core.file_transfer import FileTransfers, _json
from core.tests.responder_harness import wait_for
from core.tests import waiting


PEER = b"p" * 16
IDENT = "d" * 32


class DropNoticePolicyTests(unittest.TestCase):
    def setUp(self):
        self.settings = {"files_receive": True, "files_max_mib": 2}
        self.announced = []
        self.files = FileTransfers(lambda *_: True, lambda: dict(self.settings), self.announced.append)
        self.addCleanup(self.files.close)
        self.files.peer_up(PEER, CAPABILITIES)
        entries = [{"path": "synthetic.txt", "kind": "file", "size": 1,
                    "sha256": hashlib.sha256(b"1").hexdigest()}]
        digest = hashlib.sha256(_json(entries)).hexdigest()
        self.files.receive(PEER, {"kind": "offer", "id": IDENT, "manifest": digest,
                                  "count": 1, "total": 1, "name": "synthetic.txt", "drag": True})
        self.files.receive(PEER, {"kind": "manifest", "id": IDENT, "manifest": digest,
                                  "start": 0, "entries": entries})
        self.assertTrue(wait_for(lambda: any(row["state"] == "offered" for row in self.files.snapshot())))
        self.assertEqual([], self.announced)

    def queue_notice(self, revoke):
        entered, release, drained = threading.Event(), threading.Event(), threading.Event()
        self.files._put(lambda: (entered.set(), release.wait(3)))
        self.assertTrue(waiting.happened(entered))
        try:
            self.files.notify_drop(PEER, IDENT)
            revoke()
            self.files._put(drained.set)
        finally:
            release.set()
        self.assertTrue(waiting.happened(drained))

    def test_notice_is_suppressed_between_channel_revocation_and_drag_cancellation(self):
        # GROUP reconciliation revokes the file channel before cancelling the native drag.
        self.queue_notice(lambda: self.files.peer_down(PEER))
        self.assertEqual([], self.announced)
        self.assertFalse(self.files._states[IDENT]["accepted"])

    def test_reconnected_channel_cannot_deliver_old_queued_notice(self):
        def replace_channel():
            self.files.peer_down(PEER)
            self.files.peer_up(PEER, CAPABILITIES)
        self.queue_notice(replace_channel)
        self.assertEqual([], self.announced)

    def test_notice_rechecks_receive_permission_when_dequeued(self):
        self.queue_notice(lambda: self.settings.update(files_receive=False))
        self.assertEqual([], self.announced)

    def test_notice_rechecks_receive_size_limit_when_dequeued(self):
        self.queue_notice(lambda: self.settings.update(files_max_mib=1 / (2 * 1024 * 1024)))
        self.assertEqual([], self.announced)

    def test_cancelled_offer_cannot_announce_while_cancellation_is_pending(self):
        self.queue_notice(lambda: self.files.cancel(IDENT))
        self.assertEqual([], self.announced)

    def test_wire_drop_cannot_announce_or_accept_a_native_offer(self):
        drained = threading.Event()
        self.files.receive(PEER, {"kind": "drop", "id": IDENT})
        self.files._queue.put_nowait((drained.set, ()))
        self.files._wake.set()
        self.assertTrue(waiting.happened(drained))
        self.assertEqual([], self.announced)
        self.assertFalse(self.files._states[IDENT]["accepted"])
        self.assertIsNone(self.files._states[IDENT]["stage"])

    def test_live_notice_does_not_accept_or_write_the_transfer(self):
        self.queue_notice(lambda: None)
        self.assertEqual([IDENT], [row["id"] for row in self.announced])
        self.assertTrue(self.announced[0]["dropped"])
        transfer = self.files._states[IDENT]
        self.assertFalse(transfer["accepted"])
        self.assertIsNone(transfer["stage"])
