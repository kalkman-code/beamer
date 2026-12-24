"""Asymmetric Windows crossing: Winsock error kinds and responder focus diagnostics."""

import errno
import logging
import socket
import unittest

from core import link, protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, Machine, entry, wait_for
from core.tests.test_link import Side


@made_up_time.each_test
class WinsockErrorClassificationTests(unittest.TestCase):
    def test_windows_winsock_codes_classify_unreachable_refused_and_timeout(self):
        cases = [
            (10051, "unreachable"),
            (10064, "unreachable"),
            (10065, "unreachable"),
            (10061, "refused"),
            (10060, "timeout"),
        ]
        for winerror, expected in cases:
            with self.subTest(winerror=winerror):
                exc = OSError()
                exc.winerror = winerror
                exc.errno = None
                ended = link.connection_ended(exc, "Win11")
                self.assertEqual(ended.kind, expected)
                self.assertIn(ended.kind, link.REPORT_KINDS)

    def test_posix_errno_codes_remain_classified(self):
        cases = [
            (errno.EHOSTUNREACH, "unreachable"),
            (errno.ENETUNREACH, "unreachable"),
            (errno.ECONNREFUSED, "refused"),
            (errno.ETIMEDOUT, "timeout"),
        ]
        for code, expected in cases:
            with self.subTest(errno=code):
                ended = link.connection_ended(OSError(code, "synthetic"), "Win11")
                self.assertEqual(ended.kind, expected)


@made_up_time.each_test
class ResponderCrossingDiagnosticsTests(unittest.TestCase):
    def machine(self, peers, own, *, away=False, name="Synthetic-Host"):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        machine = Machine(peers, own=own, listener=listener, away=away, name=name)
        self.addCleanup(machine.stop)
        machine.start()
        return machine

    def _connect_and_focus(self, *, allow_drive=True, away=False):
        target = self.machine(
            [entry(B, "PRIVATE-WIN10", allow_drive=allow_drive)],
            own=HERE,
            away=away,
            name="PRIVATE-WIN11",
        )
        side = Side(target, peer=HERE, own=B)
        side.identity = lambda: {
            "id": B,
            "name": "PRIVATE-WIN10",
            "platform": "windows",
            "app": "1.6.4",
            "caps": [],
            "port": 24820,
        }
        outbound = side.link()
        self.addCleanup(outbound.stop)
        with self.assertLogs("core.receiver", level="INFO") as logs:
            outbound.start()
            self.assertTrue(wait_for(lambda: outbound.live()))
            self.assertTrue(outbound.post(protocol.focus_v6(1, HERE, "left", 0.5, resistance_px=40, reach=[])))
            self.assertTrue(wait_for(lambda: any(
                msg["type"] in (protocol.MSG_ACCEPT, protocol.MSG_REFUSE) for msg in side.messages
            )))
        structured = [
            record.getMessage() for record in logs.records
            if record.levelno == logging.INFO
            and (record.getMessage().startswith("inbound link ") or record.getMessage().startswith("crossing "))
        ]
        joined = "\n".join(structured)
        for secret in ("PRIVATE-WIN10", "PRIVATE-WIN11", protocol.id_text(HERE), protocol.id_text(B), "127.0.0.1"):
            self.assertNotIn(secret, joined)
        return structured, side.messages

    def test_responder_logs_inbound_up_and_focus_accepted_without_pii(self):
        messages, reply = self._connect_and_focus(allow_drive=True, away=False)
        self.assertIn("inbound link state=up allow_drive=true", messages)
        self.assertIn("crossing focus result=accepted edge=left", messages)
        self.assertTrue(any(m["type"] == protocol.MSG_ACCEPT for m in reply))

    def test_responder_logs_focus_refused_when_receive_disabled(self):
        messages, reply = self._connect_and_focus(allow_drive=False, away=False)
        self.assertIn("inbound link state=up allow_drive=false", messages)
        self.assertIn("crossing focus result=refused reason=not_allowed edge=left", messages)
        self.assertTrue(any(m["type"] == protocol.MSG_REFUSE and m["data"]["why"] == "not_allowed" for m in reply))

    def test_responder_logs_focus_refused_when_busy_driving(self):
        messages, reply = self._connect_and_focus(allow_drive=True, away=True)
        self.assertIn("inbound link state=up allow_drive=true", messages)
        self.assertIn("crossing focus result=refused reason=busy edge=left", messages)
        self.assertTrue(any(m["type"] == protocol.MSG_REFUSE and m["data"]["why"] == "busy" for m in reply))


if __name__ == "__main__":
    unittest.main()
