"""Expiry and signed removal receipts across synthetic surviving desktop routes."""

import copy
import unittest

from core import group_crypto as crypto, group_pairing as group
from core.tests import test_group_pairing as fixtures


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.GroupTests()
        self.fixture.setUp()
        self.net = self.fixture.net
        self.a, self.b, self.c = self.fixture.a, self.fixture.b, self.fixture.c
        self.gid = self.fixture.gid

    def add_member(self, n):
        node = self.net.node(n)
        self.net.pair(self.a, node)
        request = self.a.service.offer_group(self.gid, node.id)
        self.net.drain()
        node.service.approve(request)
        self.net.drain()
        return node

    def test_issuer_allows_only_one_pending_introduction_per_joining_identity(self):
        self.a.service.introduce(self.gid, self.c.id, self.b.id)
        with self.assertRaises(group.GroupError):
            self.a.service.introduce(self.gid, self.c.id, self.b.id)

    def test_expired_pending_transactions_are_tombstoned_and_capacity_recovers(self):
        invitation = self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        self.net.now += 181
        for node in (self.a, self.b, self.c):
            node.service.flush()
            self.assertNotIn(invitation, node.saved["transactions"])
            self.assertIn(invitation, node.saved["used"])
        fresh = self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        self.assertNotEqual(invitation, fresh)
        self.assertEqual([fresh], [p["id"] for p in self.b.service.pending()])

    def test_expiry_cleanup_survives_restart_and_cannot_choose_new_entropy(self):
        invitation = self.a.service.introduce(self.gid, self.c.id, self.b.id)
        replay = copy.deepcopy(self.net.queue)
        self.net.drain()
        self.c.service.approve(invitation)
        self.net.drain()
        self.net.now += 181
        self.b.restart()
        self.c.restart()
        self.assertNotIn(invitation, self.b.saved["transactions"])
        self.assertNotIn(invitation, self.c.saved["transactions"])
        self.assertIn(invitation, self.b.saved["used"])
        self.net.queue.extend(replay)
        self.net.drain()
        self.assertEqual([], self.b.service.pending())

    def test_expired_setup_offers_and_accepted_receipts_do_not_accumulate(self):
        d = self.net.node(4)
        self.net.pair(self.a, d)
        request = self.a.service.offer_group(self.gid, d.id)
        self.net.drain()
        self.net.now += 181
        for node in (self.a, self.b, self.c, d):
            node.service.flush()
            self.assertEqual({}, node.saved["offers"])
        self.assertIn(request, self.a.saved["used"])
        self.assertIn(request, d.saved["used"])
        self.assertIn(self.gid, self.b.saved["groups"])

    def test_relay_marks_only_a_verified_stored_receipt_complete(self):
        invitation = self.fixture.introduce()
        relay = self.a.saved["transactions"][invitation]
        self.assertTrue(relay.get("stored"))
        self.assertTrue(crypto.verify(self.b.service.identity["key"], "stored", relay["transcript"], relay["receipt"]["signature"]))
        token = next(p["token"] for p in self.b.peers if p["id"] == self.c.id)
        self.assertNotIn(token, repr(self.a.saved))
        bad = {"type": "group_exchange", "data": {"id": invitation, "from": self.b.id,
            "to": self.c.id, "phase": "stored", "body": {**relay["receipt"], "signature": "A" * 88}}}
        self.assertFalse(self.a.service.handle(self.b.id, bad))

    def test_confirmation_and_stored_receipt_are_retained_past_expiry(self):
        invitation = self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        for node in (self.b, self.c):
            node.service.approve(invitation)
        dropped = None
        for _ in range(100):
            source, target, message = self.net.queue.pop(0)
            if message["type"] == "group_exchange" and message["data"]["phase"] == "stored" and target == self.c.id:
                dropped = (source, target, message)
                break
            self.net.nodes[target].service.handle(source, message)
        self.assertIsNotNone(dropped)
        self.net.now += 181
        for node in (self.a, self.b, self.c):
            node.restart()
            self.assertIn(invitation, node.saved["transactions"])
        for node in (self.b, self.c):
            self.a.service.on_link(node.id)
            node.service.on_link(self.a.id)
        self.net.drain()
        self.assertTrue(self.c.saved["transactions"][invitation].get("stored"))
        self.assertEqual(next(p["token"] for p in self.b.peers if p["id"] == self.c.id),
                         next(p["token"] for p in self.c.peers if p["id"] == self.b.id))

    def test_late_confirmation_finishes_only_the_frozen_answer_after_restart(self):
        invitation = self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        for node in (self.b, self.c):
            node.service.approve(invitation)
        for _ in range(100):
            source, target, message = self.net.queue.pop(0)
            if message["type"] == "group_exchange" and message["data"]["phase"] == "confirm" and target == self.b.id:
                break
            self.net.nodes[target].service.handle(source, message)
        else:
            self.fail("No initiator confirmation reached the relay")
        old_transcript = copy.deepcopy(self.b.saved["transactions"][invitation]["transcript"])
        self.net.now += 181
        for node in (self.a, self.b, self.c):
            node.restart()
            self.assertEqual(old_transcript, node.saved["transactions"][invitation]["transcript"])
        changed_start = {**old_transcript["start"], "nonce": group._b64(bytes([42]) * 32)}
        changed = {"type": "group_exchange", "data": {"id": invitation, "from": self.c.id,
            "to": self.b.id, "phase": "start", "body": {"start": changed_start,
                "signature": crypto.sign(self.c.seed, "start", changed_start)}}}
        for node in (self.b, self.c):
            self.a.service.on_link(node.id)
            node.service.on_link(self.a.id)
        self.net.drain()
        self.assertFalse(self.b.service.handle(self.a.id, changed))
        self.assertEqual(old_transcript, self.b.saved["transactions"][invitation]["transcript"])
        self.assertTrue(self.b.saved["transactions"][invitation].get("stored"))
        self.assertTrue(self.c.saved["transactions"][invitation].get("stored"))

    def test_signed_receipts_return_across_multiple_surviving_desktop_hops(self):
        d, e = self.add_member(4), self.add_member(5)
        self.net.pair(self.b, e)
        self.net.pair(e, d)
        for node in (d, e):
            self.a.forget(node.id)
            node.forget(self.a.id)
        self.assertNotIn(d.id, self.b.saved["pins"])
        self.a.service.remove(self.gid, self.c.id)
        self.net.drain()
        self.assertEqual(0, self.a.service.status()[0]["pending_removals"])
        event_id = next(iter(self.a.saved["revocations"]))
        self.assertIn(d.id, self.a.saved["receipts"][event_id])
        self.assertIn(d.id, self.b.saved["receipts"][event_id])
        self.assertEqual([], self.net.queue)
        self.b.restart()
        self.a.service.on_link(self.b.id)
        self.b.service.on_link(self.a.id)
        self.net.drain()
        self.assertEqual(0, self.a.service.status()[0]["pending_removals"])

    def test_forwarded_receipt_must_match_roster_key_and_event_digest(self):
        self.a.service.remove(self.gid, self.c.id)
        self.net.drain()
        event_id = next(iter(self.a.saved["revocations"]))
        event = self.a.saved["revocations"][event_id]
        body = {"event": event_id, "peer": self.b.id, "digest": crypto.digest(event)}
        forged = {"body": body, "signature": crypto.sign(self.a.seed, "ack", body)}
        self.assertFalse(self.a.service.handle(self.b.id, {"type": "group_ack", "data": forged}))
        wrong = {**body, "digest": "0" * 64}
        stale = {"body": wrong, "signature": crypto.sign(self.b.seed, "ack", wrong)}
        self.assertFalse(self.a.service.handle(self.b.id, {"type": "group_ack", "data": stale}))

    def test_signed_roster_cannot_replace_an_independently_pinned_recipient_key(self):
        d = self.add_member(4)
        self.net.pair(self.b, d)
        self.a.service.remove(self.gid, self.c.id)
        self.net.queue.clear()
        event = copy.deepcopy(next(iter(self.a.saved["revocations"].values())))
        body = event["body"]
        body.setdefault("recipient_keys", {p: self.a.saved["pins"][p]["key"] for p in body["recipients"]})
        body["recipient_keys"][d.id] = crypto.public_key(bytes([42]) * 32)
        event["signature"] = crypto.sign(self.a.seed, "remove", body)
        self.assertFalse(self.b.service.handle(self.a.id, {"type": "group_remove", "data": event}))
        self.assertEqual({}, self.b.saved["revocations"])


if __name__ == "__main__":
    unittest.main()
