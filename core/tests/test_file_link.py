"""File capability gates on the real encrypted input link, without desktop imports."""

import unittest
from unittest import mock

from core import feature_flags, link as link_module, protocol, receiver
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, HERE, Machine, entry, wait_for
from core.tests.test_link import Side


@made_up_time.each_test
class FileLinkTests(unittest.TestCase):
    def pair(self, local_files=True, remote_files=True, local_v2=False, remote_v2=False,
             phone=None, allow_drive=True):
        if phone:
            gate = mock.patch.object(feature_flags, "PHONE_FEATURES", True)
            gate.start()
            self.addCleanup(gate.stop)
        remote_extra = (("files_v1",) if remote_files else ()) + (("files_v2",) if remote_v2 else ())
        local_extra = (("files_v1",) if local_files else ()) + (("files_v2",) if local_v2 else ())
        caps = tuple(CAPS) + remote_extra
        machine = Machine([entry(B, "Peer", allow_drive=allow_drive,
                                 **({"platform": phone, "port": 0} if phone else {}))], caps=caps).start()
        self.addCleanup(machine.stop)
        seen = []
        machine.responder._callbacks["file"] = lambda peer, message: seen.append((peer, message))
        side = Side(machine)
        base_identity = side.identity
        side.identity = lambda: base_identity(caps=tuple(CAPS) + local_extra,
                                              **({"platform": phone, "port": 0} if phone else {}))
        outbound = side.link()
        self.addCleanup(outbound.stop)
        outbound.start()
        self.assertTrue(wait_for(lambda: side.ups))
        return machine, side, outbound, seen

    def test_port_zero_phone_receives_without_input_permission_or_ownership(self):
        for platform in ("ios", "android"):
            with self.subTest(platform=platform):
                machine, side, outbound, seen = self.pair(phone=platform, allow_drive=False)
                message = {"type": "file", "data": {"kind": "cancel", "id": "c" * 32}}
                self.assertIsNone(machine.responder.owner)
                self.assertTrue(machine.responder.send(B, message))
                self.assertTrue(wait_for(lambda: message in side.messages))
                self.assertEqual(0, machine.settings.data["peers"][0]["port"])
                self.assertIsNone(machine.responder.owner)

    def test_port_zero_old_phone_gets_no_file_traffic(self):
        machine, side, outbound, seen = self.pair(phone="ios", local_files=False)
        self.assertFalse(machine.responder.send(
            B, {"type": "file", "data": {"kind": "cancel", "id": "d" * 32}}))
        self.assertEqual([], side.messages)

    def test_disabling_phone_in_use_revokes_file_channel(self):
        machine, side, outbound, seen = self.pair(phone="android", allow_drive=False)
        machine.settings.data["peers"][0]["in_use"] = False
        message = {"type": "file", "data": {"kind": "cancel", "id": "e" * 32}}
        self.assertFalse(machine.responder.send(B, message))
        self.assertEqual([], side.messages)

    def test_unpaired_phone_cannot_dispatch_file(self):
        machine, side, outbound, seen = self.pair(phone="ios", allow_drive=False)
        incoming = machine.responder._links[B]
        message = {"type": "file", "data": {"kind": "cancel", "id": "f" * 32}}
        machine.settings.data["peers"] = []
        machine.responder._dispatch(incoming, message)
        self.assertFalse(machine.responder.send(B, message))
        self.assertEqual([], seen)

    def test_superseded_phone_generation_cannot_dispatch_file(self):
        machine, side, outbound, seen = self.pair(phone="android", allow_drive=False)
        incoming = machine.responder._links[B]
        with machine.responder._lock:
            del machine.responder._links[B]
        try:
            machine.responder._dispatch(incoming, {
                "type": "file", "data": {"kind": "cancel", "id": "9" * 32}})
            self.assertEqual([], seen)
        finally:
            with machine.responder._lock:
                machine.responder._links[B] = incoming

    def test_constructor_accepts_file_callback(self):
        book = receiver.PeerBook(lambda: {"peers": []}, lambda _: None)
        server = receiver.LinkResponder(book, lambda: {}, status_callback=lambda *args: None,
                                        file_callback=lambda *args: None)
        self.assertIsNotNone(server._callbacks["file"])

    def test_old_receiver_gets_no_file_frames(self):
        machine, side, outbound, seen = self.pair(remote_files=False)
        message = {"type": "file", "data": {"kind": "cancel", "id": "a" * 32}}
        self.assertFalse(outbound.post(message))
        self.assertEqual(seen, [])

    def test_old_initiator_cannot_send_or_receive_file_frames(self):
        machine, side, outbound, seen = self.pair(local_files=False)
        message = {"type": "file", "data": {"kind": "cancel", "id": "a" * 32}}
        self.assertFalse(machine.responder.send(B, message))
        # Bypass the initiator guard to exercise the receiver's independent gate.
        self.assertTrue(outbound._enqueue(message, seq=False))
        outbound.flush()
        self.assertTrue(outbound.post(protocol.focus_v6(1, HERE, reach=[])))
        self.assertTrue(wait_for(lambda: machine.responder.owner == B))
        self.assertEqual(seen, [])

    def test_file_queue_weight_accounts_for_payload(self):
        message = {"type": "file", "data": {"kind": "chunk", "bytes": "a" * 22000}}
        self.assertGreaterEqual(link_module._weight(message), 22000)

    def test_v2_chunk_accepted_only_when_both_sides_advertise_files_v2(self):
        import base64
        chunk_64k = {
            "type": "file",
            "data": {
                "kind": "chunk",
                "id": "a" * 32,
                "offset": 0,
                "bytes": base64.b64encode(b"x" * 65536).decode("ascii"),
            },
        }
        machine_v1, side_v1, outbound_v1, seen_v1 = self.pair(local_v2=True, remote_v2=False)
        self.assertFalse(outbound_v1.post(chunk_64k))
        self.assertFalse(machine_v1.responder.send(B, chunk_64k))
        self.assertEqual(seen_v1, [])

        machine_v2, side_v2, outbound_v2, seen_v2 = self.pair(local_v2=True, remote_v2=True)
        self.assertTrue(outbound_v2.post(chunk_64k))
        self.assertTrue(wait_for(lambda: len(seen_v2) == 1))

    def test_high_priority_input_preempts_queued_bulk_file_frames(self):
        machine, side, outbound, seen = self.pair(local_v2=True, remote_v2=True)
        self.assertTrue(outbound.post(protocol.focus_v6(1, HERE, reach=[])))
        self.assertTrue(wait_for(lambda: machine.responder.owner == B))
        order = []
        machine.responder._callbacks["file"] = lambda peer, msg: order.append(("file", msg["data"]["offset"]))
        original_move = machine.injector.inject_mouse_move
        def record_move(dx, dy):
            order.append(("move", dx, dy))
            original_move(dx, dy)
        machine.injector.inject_mouse_move = record_move
        outbound._stall.set()
        try:
            for offset in (0, 65536, 131072):
                chunk = {"type": "file", "data": {"kind": "chunk", "id": "b" * 32, "offset": offset, "bytes": "YWJj"}}
                self.assertTrue(outbound.post(chunk))
            self.assertTrue(outbound.send_input(protocol.mousemove_msg(7, -3)))
        finally:
            outbound._stall.clear()
            with outbound._cond:
                outbound._cond.notify_all()
        self.assertTrue(wait_for(lambda: len(order) == 4))
        self.assertEqual(("move", 7, -3), order[0])
        self.assertEqual([("file", 0), ("file", 65536), ("file", 131072)], order[1:])


if __name__ == "__main__":
    unittest.main()
