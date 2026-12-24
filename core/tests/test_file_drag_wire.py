"""Small file-drag signals and their negotiated link gates."""

import unittest

from core import protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, Machine, entry, wait_for
from core.tests.test_link import Side


CAPABILITIES = protocol.FILE_DRAG_REQUIRED


@made_up_time.each_test
class FileDragWireTests(unittest.TestCase):
    def test_message_round_trips_only_the_four_file_drag_kinds(self):
        for kind in protocol.FILE_DRAG_KINDS:
            with self.subTest(kind=kind):
                message = protocol.file_drag_msg(kind, "a" * 32)
                self.assertEqual({"kind": kind, "id": "a" * 32}, protocol.read_file_drag(message))

    def test_builder_rejects_invalid_kind_or_id(self):
        for kind, ident in (("unknown", "a" * 32), ("begin", "A" * 32),
                            ("begin", "a" * 31), ("begin", "a" * 33)):
            with self.subTest(kind=kind, ident=ident), self.assertRaises(ValueError):
                protocol.file_drag_msg(kind, ident)

    def test_reader_rejects_extra_fields_wrong_types_and_other_messages(self):
        valid = protocol.file_drag_msg("begin", "a" * 32)
        invalid = (
            {"type": "file", "data": valid["data"]},
            {**valid, "extra": 1},
            {"type": protocol.MSG_FILE_DRAG, "data": {**valid["data"], "extra": 1}},
            {"type": protocol.MSG_FILE_DRAG, "data": {"kind": "begin"}},
            {"type": protocol.MSG_FILE_DRAG, "data": {"kind": 1, "id": "a" * 32}},
            {"type": protocol.MSG_FILE_DRAG, "data": {"kind": [], "id": "a" * 32}},
            {"type": protocol.MSG_FILE_DRAG, "data": {"kind": "begin", "id": "A" * 32}},
            {"type": protocol.MSG_FILE_DRAG, "data": []},
            None,
        )
        for message in invalid:
            with self.subTest(message=message):
                self.assertIsNone(protocol.read_file_drag(message))

    def pair(self, local_missing=(), remote_missing=()):
        machine_caps = tuple(CAPS) + tuple(cap for cap in CAPABILITIES if cap not in remote_missing)
        machine = Machine([entry(B, "Peer")], caps=machine_caps).start()
        self.addCleanup(machine.stop)
        received = []
        machine.responder._callbacks["file_drag"] = lambda peer, message: received.append((peer, message))
        side = Side(machine)
        identity = side.identity
        side.identity = lambda: identity(caps=tuple(CAPS) + tuple(
            cap for cap in CAPABILITIES if cap not in local_missing
        ))
        outbound = side.link()
        self.addCleanup(outbound.stop)
        outbound.start()
        self.assertTrue(wait_for(lambda: bool(side.ups)))
        return machine, side, outbound, received

    def test_both_senders_require_all_required_capabilities(self):
        message = protocol.file_drag_msg("begin", "b" * 32)
        for missing_side in ("local", "remote"):
            for cap in CAPABILITIES:
                with self.subTest(side=missing_side, capability=cap):
                    local_missing = (cap,) if missing_side == "local" else ()
                    remote_missing = (cap,) if missing_side == "remote" else ()
                    machine, _side, outbound, _received = self.pair(local_missing, remote_missing)
                    self.assertFalse(outbound.post(message))
                    self.assertFalse(machine.responder.send(B, message))

    def test_responder_drops_inbound_signal_without_any_required_capability(self):
        message = protocol.file_drag_msg("begin", "c" * 32)
        for missing_side in ("local", "remote"):
            for cap in CAPABILITIES:
                with self.subTest(side=missing_side, capability=cap):
                    local_missing = (cap,) if missing_side == "local" else ()
                    remote_missing = (cap,) if missing_side == "remote" else ()
                    machine, _side, _outbound, received = self.pair(local_missing, remote_missing)
                    machine.responder._dispatch(machine.responder._links[B], message)
                    self.assertEqual([], received)

    def test_outbound_link_drops_inbound_signal_without_any_required_capability(self):
        message = protocol.file_drag_msg("ready", "d" * 32)
        for missing_side in ("local", "remote"):
            for cap in CAPABILITIES:
                with self.subTest(side=missing_side, capability=cap):
                    local_missing = (cap,) if missing_side == "local" else ()
                    remote_missing = (cap,) if missing_side == "remote" else ()
                    _machine, side, outbound, _received = self.pair(local_missing, remote_missing)
                    before = len(side.messages)
                    outbound._deal(dict(message), 1.0)
                    self.assertEqual(before, len(side.messages))

    def test_negotiated_inbound_signal_reaches_responder_callback(self):
        message = protocol.file_drag_msg("drop", "e" * 32)
        _machine, _side, outbound, received = self.pair()
        self.assertTrue(outbound.post(message))
        self.assertTrue(wait_for(lambda: len(received) == 1))
        self.assertEqual((B, message), received[0])

    def test_negotiated_inbound_signal_reaches_outbound_callback(self):
        message = protocol.file_drag_msg("ready", "f" * 32)
        _machine, side, outbound, _received = self.pair()
        before = len(side.messages)
        outbound._deal(protocol.Message(message), 1.0)
        self.assertEqual(before + 1, len(side.messages))
        self.assertEqual(message, {key: side.messages[-1][key] for key in ("type", "data")})


if __name__ == "__main__":
    unittest.main()
