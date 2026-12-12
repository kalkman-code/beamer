"""Queued responder frames must still be authorised when the writer dequeues them."""

import unittest
from types import SimpleNamespace
from unittest import mock

from core import clipboard, protocol, receiver
from core.tests.responder_harness import B, Settings, entry


class ReceiverWriterPolicyTests(unittest.TestCase):
    def queued(self, message, **fields):
        settings = Settings([entry(B, "Peer", **fields)])
        book = receiver.PeerBook(settings.load, settings.save)
        ready = [True]
        book.group_runtime = SimpleNamespace(allowed=lambda peer: ready[0])
        responder = receiver.LinkResponder(book, lambda: {}, status_callback=lambda *_: None)
        responder._check_available = mock.Mock(side_effect=[True, True, False])
        session = mock.Mock(spec=["seal", "revoke_media"])
        session.seal.return_value = b"synthetic frame"
        sock = mock.Mock(spec=["send", "shutdown"])
        sock.send.side_effect = lambda frame: len(frame)
        link = receiver._Link(sock, session, B, None, "127.0.0.1", "Peer", [], None, [], True)
        self.addCleanup(link.close)
        self.assertTrue(book.group_payload_allowed(B, message, outgoing=True))
        self.assertTrue(link.post(message))
        return responder, book, ready, link, session

    def test_group_readiness_revoked_after_enqueue_drops_payload_before_sealing(self):
        for message in (
                protocol.clipboard_msg("synthetic clipboard"),
                {"type": clipboard.MESSAGE, "data": {"kind": "offer", "id": "a" * 32}},
                {"type": protocol.MSG_FILE, "data": {}},
                {"type": protocol.MSG_SETTINGS, "data": {}},
                {"type": "audio_offer", "data": {}},
        ):
            with self.subTest(kind=message["type"]):
                responder, book, ready, link, session = self.queued(
                    message, group_id="synthetic", group_existing=True)
                ready[0] = False
                self.assertFalse(book.group_payload_allowed(B, message, outgoing=True))
                responder._writer(link)
                session.seal.assert_not_called()

    def test_revoked_group_still_sends_control_and_ping(self):
        for message in (
                {"type": "group_ready", "data": {"echo": "synthetic"}},
                protocol.ping_msg(),
        ):
            with self.subTest(kind=message["type"]):
                responder, book, ready, link, session = self.queued(
                    message, group_id="synthetic", group_existing=True)
                ready[0] = False
                self.assertTrue(book.group_payload_allowed(B, message, outgoing=True))
                responder._writer(link)
                session.seal.assert_called_once_with(message)

    def test_input_authority_revoked_after_enqueue_drops_input_and_focus(self):
        for message in (
                protocol.mousemove_msg(1, 0, 1),
                {"type": protocol.MSG_FOCUS, "data": {"route": 1}},
        ):
            with self.subTest(kind=message["type"]):
                responder, book, _ready, link, session = self.queued(message)
                self.assertTrue(book.group_input_allowed(B))
                with mock.patch.object(book, "group_input_allowed", return_value=False):
                    responder._writer(link)
                session.seal.assert_not_called()

    def test_authorised_ordinary_payload_still_sends(self):
        message = protocol.clipboard_msg("synthetic clipboard")
        responder, _book, _ready, link, session = self.queued(message)
        responder._writer(link)
        session.seal.assert_called_once_with(message)

    def test_denied_generated_ack_checks_link_lifecycle_without_sealing(self):
        responder, _book, ready, link, session = self.queued(
            protocol.ack_v6(0, 0), group_id="synthetic", group_existing=True)
        link.outbox.clear()
        link.last_ack_at = 0
        ready[0] = False
        responder._home_if_locked = mock.Mock()
        responder._writer(link)
        responder._home_if_locked.assert_called_once_with(link)
        session.seal.assert_not_called()


if __name__ == "__main__":
    unittest.main()
