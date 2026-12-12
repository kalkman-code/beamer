"""Repeated desktop health traffic keeps one fresh authority decision per dispatch."""

import copy
import unittest
from unittest import mock

from core import node_mode as node, protocol, receiver
from core.tests.test_node_mode import HERE, OTHER, PARENT, active, policy, settings


class AuthorityRig:
    def __init__(self):
        self.document = settings()
        self.book = receiver.PeerBook(lambda: self.document, self.save)
        self.responder = receiver.LinkResponder(self.book, lambda: {}, status_callback=lambda *_: None)
        self.link = receiver._Link(
            mock.Mock(spec=["shutdown"]), mock.Mock(spec=["revoke_media"]),
            protocol.read_id(PARENT), None, "127.0.0.1", "Synthetic parent", [],
            protocol.read_id(HERE), [], True, platform="macos", ping_rtt=True,
        )

    def save(self, document):
        self.document = document

    def ping(self, probe=7):
        self.link.outbox.clear()
        self.responder._dispatch(self.link, protocol.ping_msg(probe=probe))
        return list(self.link.outbox)


class IdleAuthorityBudgetTests(unittest.TestCase):
    def rig(self):
        rig = AuthorityRig()
        self.addCleanup(rig.link.close)
        return rig

    def test_full_peerbook_decision_validates_role_once_without_changing_permissions(self):
        rig = self.rig()
        parent = node.begin_parent(settings(), PARENT, 1, policy(),
                                   local_consent=True, supported=[node.CAPABILITY])
        for document in (settings(), {**settings(), "node_mode": copy.deepcopy(node.FULL_RECORD)}, parent):
            for kind in (protocol.MSG_PING, protocol.MSG_ACK, protocol.MSG_SETTINGS, "group_offer"):
                with self.subTest(parent=bool(document.get("node_children")), kind=kind):
                    rig.document = document
                    expected = not (document.get("node_children")
                                    and (kind == protocol.MSG_SETTINGS or kind.startswith("group_")))
                    with mock.patch.object(node, "_checked", wraps=node._checked) as validate:
                        allowed = rig.book.group_payload_allowed(PARENT, {"type": kind})
                    self.assertEqual(allowed, expected)
                    self.assertEqual(validate.call_count, 1)

    def test_ping_dispatch_checks_peerbook_once_and_keeps_the_exact_echo(self):
        rig = self.rig()
        with mock.patch.object(rig.book, "group_payload_allowed",
                               wraps=rig.book.group_payload_allowed) as decide:
            replies = rig.ping()
        self.assertEqual(replies, [protocol.ping_msg(echo=7)])
        self.assertEqual(decide.call_count, 1)

    def test_corrupt_role_and_child_records_block_before_ping_dispatch(self):
        rig = self.rig()
        corrupt = (None, {}, {"schema": 99, "role": "full"},
                   {"schema": 1, "role": "recovery", "reason": "synthetic"})
        for record in corrupt:
            with self.subTest(record=record):
                rig.document = {**settings(), "node_mode": record}
                self.assertEqual(rig.ping(), [])
        rig.document = {**settings(), "node_children": {PARENT: {"schema": 99}}}
        self.assertEqual(rig.ping(), [])

    def test_new_role_parent_and_revocation_are_checked_on_the_next_ping(self):
        rig = self.rig()
        self.assertEqual(rig.ping(1), [protocol.ping_msg(echo=1)])
        rig.document = active()
        self.assertEqual(rig.ping(2), [protocol.ping_msg(echo=2)])
        rig.document["node_mode"]["parent_id"] = OTHER
        self.assertEqual(rig.ping(3), [])
        rig.document["node_mode"]["parent_id"] = PARENT
        self.assertEqual(rig.ping(4), [protocol.ping_msg(echo=4)])
        rig.document["node_revocations"] = {PARENT: rig.document["node_mode"]["generation"]}
        self.assertEqual(rig.ping(5), [])
        rig.document = settings()
        self.assertEqual(rig.ping(6), [protocol.ping_msg(echo=6)])

    def test_child_membership_changes_apply_to_the_next_peerbook_decision(self):
        rig = self.rig()
        message = {"type": protocol.MSG_SETTINGS}
        self.assertTrue(rig.book.group_payload_allowed(PARENT, message))
        rig.document = node.begin_parent(rig.document, PARENT, 1, policy(),
                                         local_consent=True, supported=[node.CAPABILITY])
        self.assertFalse(rig.book.group_payload_allowed(PARENT, message))
        self.assertEqual(rig.ping(), [protocol.ping_msg(echo=7)])
        rig.document["node_children"][PARENT]["schema"] = 99
        self.assertEqual(rig.ping(), [])
        rig.document["node_children"] = {}
        self.assertTrue(rig.book.group_payload_allowed(PARENT, message))

    def test_permission_revocation_and_pause_apply_without_caching_an_allowed_role(self):
        rig = self.rig()
        rig.document = active()
        record = rig.document["node_mode"]
        record["policy"]["permissions"] = ["input"]
        record["digest"] = node.policy_digest(record["policy"])
        focus = {"type": protocol.MSG_FOCUS}
        self.assertTrue(rig.book.group_payload_allowed(PARENT, focus))
        rig.document["node_revoked_permissions"] = ["input"]
        self.assertFalse(rig.book.group_payload_allowed(PARENT, focus))
        self.assertEqual(rig.ping(), [protocol.ping_msg(echo=7)])
        rig.document["node_revoked_permissions"] = []
        self.assertTrue(rig.book.group_payload_allowed(PARENT, focus))
        record["paused"] = True
        self.assertFalse(rig.book.group_payload_allowed(PARENT, focus))
        self.assertEqual(rig.ping(), [protocol.ping_msg(echo=7)])

    def test_group_blocking_is_checked_again_for_each_ordinary_payload(self):
        rig = self.rig()
        blocked = [False]
        runtime = mock.Mock()
        runtime.blocked.side_effect = lambda _peer: blocked[0]
        rig.book.group_runtime = runtime
        message = {"type": protocol.MSG_SETTINGS}
        self.assertTrue(rig.book.group_payload_allowed(PARENT, message))
        blocked[0] = True
        self.assertFalse(rig.book.group_payload_allowed(PARENT, message))
        self.assertEqual(rig.ping(), [protocol.ping_msg(echo=7)])
        blocked[0] = False
        self.assertTrue(rig.book.group_payload_allowed(PARENT, message))


if __name__ == "__main__":
    unittest.main()
