"""Unsolicited offers cannot exhaust group enrolment or bypass expiry."""

import copy
import unittest

from core import group_crypto as crypto
from core.tests import test_group_pairing as fixtures


class OfferFloodTests(unittest.TestCase):
    def test_unsolicited_offers_leave_group_enrolment_available(self):
        net = fixtures.Network()
        victim, attacker, owner = [net.node(n) for n in (1, 2, 3)]
        net.pair(victim, attacker)
        net.pair(victim, owner)
        gid = attacker.service.create_group("x")
        prompts = 0
        for minute in range(4096 // 32 + 1):
            for attempt in range(32):
                body = {"id": "%032x" % (minute * 32 + attempt), "group": gid, "name": "x",
                        "owner": attacker.service.identity, "member": victim.service.identity,
                        "issued": net.now, "expires": net.now + 60}
                victim.service.handle(attacker.id, {"type": "group_setup", "data": {
                    "phase": "offer", "body": body, "signature": crypto.sign(attacker.seed, "setup", body)}})
                prompts = max(prompts, len(victim.service.pending()))
            net.now += 61
        victim.restart()
        victim.service.on_link(owner.id)
        owner.service.on_link(victim.id)
        net.drain()
        gid = owner.service.create_group("Home")
        request = owner.service.offer_group(gid, victim.id)
        net.drain()
        with self.subTest("legitimate offer"):
            self.assertIn(request, [p["id"] for p in victim.service.pending()])
        with self.subTest("one prompt per owner"):
            self.assertLessEqual(prompts, 1)

    def test_expired_offer_replay_is_rejected_after_pruning_and_restart(self):
        net = fixtures.Network()
        victim, owner = [net.node(n) for n in (1, 2)]
        net.pair(victim, owner)
        gid = owner.service.create_group("Home")
        request = owner.service.offer_group(gid, victim.id)
        replay = copy.deepcopy(net.queue[0][2])
        net.drain()
        net.now += 181
        victim.service.flush()
        victim.service.flush()
        self.assertNotIn(request, victim.saved["used"])
        self.assertNotIn(request, victim.saved["setup_history"])
        victim.restart()
        victim.service.on_link(owner.id)
        owner.service.on_link(victim.id)
        net.drain()
        self.assertFalse(victim.service.handle(owner.id, replay))
        self.assertEqual([], victim.service.pending())

    def test_pruning_preserves_legacy_replay_markers(self):
        net = fixtures.Network()
        victim = net.node(1)
        markers = {"a" * 32: "refused", "b" * 32: "forgotten", "c" * 32: "d" * 64}
        victim.saved["used"] = dict(markers, **{
            "e" * 32: {"digest": "f" * 64, "expires": net.now - 121},
            "0" * 32: {"digest": "1" * 64, "expires": net.now - 120}})
        victim.restart()
        self.assertEqual(dict(markers, **{
            "0" * 32: {"digest": "1" * 64, "expires": net.now - 120}}), victim.service.state["used"])
        net.now += 1
        victim.service.flush()
        self.assertEqual(markers, victim.saved["used"])

    def test_extra_offer_from_same_owner_does_not_rewrite_journal(self):
        net = fixtures.Network()
        victim, owner = [net.node(n) for n in (1, 2)]
        net.pair(victim, owner)
        first = owner.service.offer_group(owner.service.create_group("Home"), victim.id)
        net.drain()
        owner.service.offer_group(owner.service.create_group("Other"), victim.id)
        victim.fail_save = True
        try:
            net.drain()
        except OSError:
            self.fail("An extra offer rewrote the journal")
        self.assertEqual([first], [p["id"] for p in victim.service.pending()])

    def test_expired_grant_replay_is_rejected_after_pruning(self):
        fixture = fixtures.GroupTests()
        fixture.setUp()
        net, owner, member, target = fixture.net, fixture.a, fixture.c, fixture.b
        request = owner.service.introduce(fixture.gid, member.id, target.id)
        replay = copy.deepcopy(net.queue)
        net.drain()
        net.now += 181
        for node in (owner, member, target):
            node.service.flush()
            node.service.flush()
            self.assertNotIn(request, node.saved["transactions"])
            self.assertNotIn(request, node.saved["used"])
        for source, destination, message in replay:
            self.assertFalse(net.nodes[destination].service.handle(source, message))
        self.assertEqual([], member.service.pending())
        self.assertEqual([], target.service.pending())


if __name__ == "__main__":
    unittest.main()
