
import socket
import time
import unittest
from types import SimpleNamespace

from core import protocol, receiver, secure_desktop
from core.tests import responder_harness as harness


class UnavailableTests(unittest.TestCase):
    def answer(self, token, kind=receiver.LinkResponder):
        machine = harness.entry(harness.B, "Mac")
        book = receiver.PeerBook(lambda: {"peers": [machine]}, lambda _settings: None)
        responder = SimpleNamespace(_book=book, _shows_pairing_kept=kind._shows_pairing_kept)
        responder._answer = lambda connection, _host, data: connection.sendall(data)
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        session = protocol.LinkSession(token or machine["token"], protocol.ROLE_INITIATOR)
        ours.sendall(session.preamble())
        try:
            receiver.LinkResponder._show_pairing_kept(responder, theirs, "192.0.2.1", time.monotonic())
        finally:
            theirs.close()
        try:
            session.accept_preamble(protocol.recv_link_preamble(ours, time.monotonic() + 2))
            return True
        except (protocol.ConnectionClosed, ConnectionError):
            return False

    def test_a_known_pairing_is_answered_and_an_unknown_one_is_not(self):
        self.assertTrue(self.answer(None))
        self.assertFalse(self.answer(harness.entry(harness.C, "Other")["token"]))

    def test_the_lock_screen_service_answers_nobody_while_it_is_not_ready(self):
        self.assertFalse(self.answer(None, secure_desktop._SecureReceiver))


if __name__ == "__main__":
    unittest.main()
