"""Group authority, credentials and removal exercised through real service messages."""

import base64
import copy
import json
import unittest

from core import group_pairing as group
from core import protocol


def ident(n):
    return base64.urlsafe_b64encode(bytes([n]) * 16).decode().rstrip("=")


class Network:
    def __init__(self, wire=False):
        self.nodes = {}
        self.queue = []
        self.offline = set()
        self.now = 1000
        self.pair_generation = 0
        self.wire = wire

    def node(self, n, platform="linux"):
        peer_id = ident(n)
        node = Node(self, n, platform)
        self.nodes[peer_id] = node
        return node

    def pair(self, a, b):
        self.pair_generation += 1
        token = "initial-%s-%s-%s" % (a.n, b.n, self.pair_generation)
        for one, other in ((a, b), (b, a)):
            one.peers.append(dict(other.service.identity, token=token, send=True, allow_drive=True))
        a.service.on_link(b.id)
        b.service.on_link(a.id)
        self.drain()

    def drain(self):
        for _ in range(1000):
            if not self.queue:
                return
            source, target, message = self.queue.pop(0)
            if source not in self.offline and target not in self.offline:
                if self.wire:
                    message = protocol.parse_message(json.dumps(message).encode())
                self.nodes[target].service.handle(source, message)
        self.fail_loop()

    def fail_loop(self):
        raise AssertionError("group messages failed to settle")


class Node:
    def __init__(self, net, n, platform):
        self.net, self.n, self.id = net, n, ident(n)
        self.saved, self.peers = {}, []
        self.fail_save = False
        self.descriptor = dict(id=self.id, name="Device %s" % n, platform=platform,
                               port=0 if platform in ("ios", "android") else 24820)
        self.seed = bytes([n]) * 32
        self.restart()

    def restart(self):
        self.service = group.GroupService(self.descriptor, self.seed, lambda: copy.deepcopy(self.saved),
            self.save, lambda: copy.deepcopy(self.peers), self.install, self.forget,
            self.send, clock=lambda: self.net.now)

    def save(self, state):
        if self.fail_save:
            raise OSError("synthetic disk failure")
        self.saved = copy.deepcopy(state)

    def install(self, entry):
        entry = copy.deepcopy(entry)
        recovery = entry.pop('group_recovery_consent', None)
        if recovery is not None:
            previous = next((peer for peer in self.peers if peer['id'] == recovery['previous']), None)
            saved = self.service.recovery_permissions().get(recovery['previous'], {})
            for right in ('send', 'allow_drive'):
                entry[right] = (entry.get(right) is True and saved.get('group') == entry['group_id']
                    and saved.get('key') == entry['group_key'] and saved.get(right) is True
                    and (previous is None or previous.get(right) is True))
            if previous is not None and previous['token'] != entry['token']:
                expected = recovery.get('old_token')
                if expected is not None and group.crypto.digest(previous['token']) != expected:
                    raise ValueError('The pairing changed during recovery')
                self.forget(previous['id'])
            if entry.get('group_existing'):
                entry['group_restore_permissions'] = {right: entry.get(right) is True for right in ('send', 'allow_drive')}
        existing = next((p for p in self.peers if p["id"] == entry["id"]), None)
        if existing and existing["token"] == entry["token"] and entry.get("group_existing"):
            existing.update({k: v for k, v in entry.items() if k.startswith("group_") and k != 'group_restore_permissions'})
            if 'group_restore_permissions' in entry:
                for right in ('send', 'allow_drive'):
                    existing[right] = existing.get(right) is True and entry['group_restore_permissions'].get(right) is True
            return
        if len(self.peers) >= 32:
            raise ValueError("full")
        self.peers.append(copy.deepcopy(entry))

    def forget(self, peer_id):
        self.peers = [p for p in self.peers if p["id"] != peer_id]

    def send(self, target, message):
        if target in self.net.offline:
            return False
        self.net.queue.append((self.id, target, copy.deepcopy(message)))
        return True


class GroupWireTests(unittest.TestCase):
    def test_socket_parsed_messages_complete_signed_identity_exchange(self):
        net = Network(wire=True)
        a, b = net.node(1), net.node(2)
        net.pair(a, b)
        for node, other in ((a, b), (b, a)):
            self.assertIn(other.id, node.service.state['pins'])
            self.assertIn(other.id, node.service._ready)
        gid = a.service.create_group('Wire group')
        a.service.offer_group(gid, b.id)
        net.drain()
        b.service.approve(b.service.pending()[0]['id'])
        net.drain()
        self.assertEqual({a.id, b.id}, set(a.service.state['groups'][gid]['members']))
        self.assertEqual({a.id, b.id}, set(b.service.state['groups'][gid]['members']))

    def test_duplicate_wire_keys_do_not_reach_group_identity(self):
        net = Network()
        a, b = net.node(1), net.node(2)
        net.pair(a, b)
        challenge = json.dumps({'phase': 'challenge', 'nonce': group._b64(bytes(32))})
        message = protocol.parse_message(('{"type":"group_identity","type":"group_identity","data":'
                                          + challenge + '}').encode())
        self.assertTrue(message.malformed)
        before = copy.deepcopy(a.service.state)
        self.assertFalse(a.service.handle(b.id, message))
        self.assertEqual(before, a.service.state)
        self.assertEqual([], net.queue)


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.net = Network()
        self.a, self.b, self.c = [self.net.node(n) for n in (1, 2, 3)]
        self.net.pair(self.a, self.b)
        self.net.pair(self.a, self.c)
        self.gid = self.a.service.create_group("Desk")
        for node in (self.b, self.c):
            self.a.service.offer_group(self.gid, node.id)
            self.net.drain()
            node.service.approve(node.service.pending()[0]["id"])
            self.net.drain()

    def introduce(self, forward=True, reverse=False):
        invitation = self.a.service.introduce(self.gid, self.c.id, self.b.id,
                                              forward=forward, reverse=reverse)
        self.net.drain()
        for node in (self.b, self.c):
            node.service.approve(node.service.pending()[0]["id"])
            self.net.drain()
        return invitation

    def test_the_journal_stops_holding_what_re_derives_the_token_once_it_is_stored(self):
        # The ephemeral secret plus the transcript re-derived the pair token from group-state.json
        # alone, for ever: a second plaintext copy outside the portable encrypted store.
        self.introduce()
        for node in (self.b, self.c):
            transactions = node.saved["transactions"]
            self.assertTrue(transactions, node.n)
            for tx in transactions.values():
                self.assertTrue(tx.get("stored"), node.n)
                self.assertNotIn("secret", tx, node.n)
        self.net.now += 181
        for node in (self.b, self.c):
            node.restart()
            for tx in node.saved["transactions"].values():
                self.assertNotIn("secret", tx, node.n)
        cb = next(p for p in self.c.peers if p["id"] == self.b.id)
        bc = next(p for p in self.b.peers if p["id"] == self.c.id)
        self.assertEqual(cb["token"], bc["token"])

    def test_pair_once_creates_a_separate_confirmed_token(self):
        self.introduce()
        cb = next(p for p in self.c.peers if p["id"] == self.b.id)
        bc = next(p for p in self.b.peers if p["id"] == self.c.id)
        self.assertEqual(cb["token"], bc["token"])
        self.assertNotEqual(cb["token"], self.a.peers[0]["token"])
        self.assertNotIn(cb["token"], repr(self.a.saved))
        self.assertTrue(cb["send"])
        self.assertFalse(cb["allow_drive"])
        self.assertTrue(bc["allow_drive"])
        self.assertFalse(bc["send"])
        self.assertFalse(bc["clipboard_receive"])
        self.assertFalse(cb["clipboard_send"])
        self.assertEqual("", bc["side"])

    def test_legacy_stored_secrets_are_removed_without_losing_the_receipt(self):
        secrets = {}
        for node in (self.b, self.c):
            def save(state, node=node):
                for iid, tx in state["transactions"].items():
                    if tx.get("committed") and "secret" in tx:
                        secrets[node.id, iid] = tx["secret"]
                node.save(state)
            node.service._save = save
        self.introduce()
        self.net.now += 181
        for node in (self.b, self.c):
            receipts = {}
            for iid, tx in node.saved["transactions"].items():
                tx["secret"] = secrets[node.id, iid]
                receipts[iid] = tx.pop("receipt", None)
            node.restart()
            self.assertEqual(set(node.saved["transactions"]), set(receipts))
            for iid, tx in node.saved["transactions"].items():
                self.assertFalse("secret" in tx, "Stored transaction still carries an ephemeral secret")
                if receipts[iid] is not None:
                    self.assertEqual(tx.get("receipt"), receipts[iid])

    def test_local_forget_burns_completed_receipts_across_restart_and_fresh_approval(self):
        invitation = self.introduce()
        relay = copy.deepcopy(self.a.service.state["transactions"][invitation])
        previous = copy.deepcopy(next(p for p in self.c.peers if p["id"] == self.b.id))
        duplicate = {"type": "group_exchange", "data": {"id": invitation, "from": self.b.id,
            "to": self.c.id, "phase": "stored", "body": relay["receipt"]}}
        self.c.service.forget_pair(self.b.id)
        self.c.forget(self.b.id)
        self.c.restart()
        self.c.service.on_link(self.a.id)
        self.a.service.on_link(self.c.id)
        self.net.drain()
        self.assertFalse(self.c.service.handle(self.a.id, duplicate))
        self.assertFalse(any(p["id"] == self.b.id for p in self.c.peers))
        self.c.peers.append(previous)
        self.c.restart()
        self.assertFalse(any(p["id"] == self.b.id for p in self.c.peers))
        self.b.service.forget_pair(self.c.id)
        self.b.forget(self.c.id)
        for node in (self.b, self.c):
            node.service.on_link(self.a.id)
            self.a.service.on_link(node.id)
        self.net.drain()
        fresh = self.introduce()
        self.assertNotEqual(invitation, fresh)
        current = next(p for p in self.c.peers if p["id"] == self.b.id)
        self.assertNotEqual(previous["token"], current["token"])
        self.assertFalse(self.c.service.handle(self.a.id, duplicate))
        self.assertEqual(current["token"], next(p for p in self.c.peers if p["id"] == self.b.id)["token"])

    def test_local_forget_invalidates_pending_setup_and_requires_a_fresh_offer(self):
        d = self.net.node(4)
        self.net.pair(self.a, d)
        old = self.a.service.offer_group(self.gid, d.id)
        self.net.drain()
        d.service.forget_pair(self.a.id)
        d.forget(self.a.id)
        d.restart()
        self.net.pair(self.a, d)
        self.a.service.flush(d.id)
        self.net.drain()
        self.assertEqual([], d.service.pending())
        with self.assertRaises(ValueError):
            d.service.approve(old)
        fresh = self.a.service.offer_group(self.gid, d.id)
        self.net.drain()
        d.service.approve(fresh)
        self.net.drain()
        self.assertIn(self.gid, d.service.state["groups"])

    def test_failed_local_forget_journal_write_preserves_existing_consent(self):
        invitation = self.introduce()
        self.c.fail_save = True
        with self.assertRaises(OSError):
            self.c.service.forget_pair(self.b.id)
        self.assertIn(invitation, self.c.service.state["transactions"])
        self.assertTrue(any(p["id"] == self.b.id for p in self.c.peers))

    def test_local_forget_rejects_restored_untagged_token_but_preserves_fresh_ordinary_pair(self):
        self.introduce()
        previous = copy.deepcopy(next(p for p in self.c.peers if p["id"] == self.b.id))
        self.c.service.forget_pair(self.b.id)
        self.c.forget(self.b.id)
        previous = {key: value for key, value in previous.items() if not key.startswith("group_")}
        self.c.peers.append(previous)
        self.assertFalse(self.c.service.allowed(self.b.id))
        self.c.restart()
        self.assertFalse(any(p["id"] == self.b.id for p in self.c.peers))
        self.c.peers.append(dict(previous, token="fresh-ordinary-pair-token"))
        self.c.restart()
        fresh = next(p for p in self.c.peers if p["id"] == self.b.id)
        self.assertNotIn("group_id", fresh)
        self.assertTrue(self.c.service.allowed(self.b.id))

    def test_forgotten_owner_needs_fresh_setup_approval_even_for_existing_group(self):
        self.introduce()
        receipt = copy.deepcopy(next(iter(self.c.service.state["setup_receipts"].values()))["event"])
        for one, other in ((self.a, self.c), (self.c, self.a)):
            one.service.forget_pair(other.id)
            one.forget(other.id)
            one.restart()
        self.net.pair(self.a, self.c)
        self.assertFalse(self.a.service.handle(self.c.id, {"type": "group_setup", "data": receipt}))
        fresh = self.a.service.offer_group(self.gid, self.c.id)
        self.net.drain()
        self.c.service.approve(fresh)
        self.net.drain()
        self.assertNotIn(self.a.id, self.c.service.state["forgotten"])
        self.assertNotIn(self.c.id, self.a.service.state["forgotten"])
        self.assertIn(self.b.id, self.c.service.state["groups"][self.gid]["members"])
        self.assertEqual(self.b.service._inventory(self.c.id), self.c.service._inventory(self.b.id))
        self.assertFalse(self.a.service.handle(self.c.id, {"type": "group_setup", "data": receipt}))

    def test_introduction_requires_approval_on_both_endpoints(self):
        self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        self.c.service.approve(self.c.service.pending()[0]["id"])
        self.net.drain()
        self.assertEqual(1, len(self.c.peers))
        self.assertEqual(1, len(self.b.peers))

    def test_approved_waiting_exchange_remains_visible_and_can_be_retried_or_cancelled(self):
        invitation = self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        self.c.service.approve(invitation)
        self.net.drain()
        pending = self.c.service.pending()
        self.assertEqual("progress", pending[0]["kind"])
        self.assertEqual(1, self.a.service.status()[0]["pending_introductions"])
        self.c.service.retry(invitation)
        self.net.drain()
        self.c.service.reject(invitation)
        self.assertEqual([], self.c.service.pending())
        self.assertEqual("refused", self.c.saved["used"][invitation])

    def test_replayed_grant_cannot_create_a_second_pair_after_restart(self):
        self.a.service.introduce(self.gid, self.c.id, self.b.id)
        replay = copy.deepcopy(self.net.queue)
        self.net.drain()
        for node in (self.b, self.c):
            node.service.approve(node.service.pending()[0]["id"])
            self.net.drain()
        self.b.restart()
        self.net.queue.extend(replay)
        self.net.drain()
        self.assertEqual(2, len(self.b.peers))
        self.assertEqual([], self.b.service.pending())

    def test_forged_and_wrong_destination_grants_are_refused(self):
        self.a.service.introduce(self.gid, self.c.id, self.b.id)
        original = copy.deepcopy(self.net.queue)
        self.net.queue.clear()
        for source, target, message in original:
            changed = copy.deepcopy(message)
            changed["data"]["grant"]["forward"] = False
            self.net.queue.append((source, target, changed))
            self.net.queue.append((self.c.id, target, message))
        self.net.drain()
        self.assertEqual([], self.b.service.pending())
        self.assertEqual([], self.c.service.pending())

    def test_phone_cannot_introduce_or_manage(self):
        phone = self.net.node(4, "android")
        self.net.pair(self.a, phone)
        with self.assertRaises(group.GroupError):
            phone.service.create_group("Phone group")
        with self.assertRaises(group.GroupError):
            phone.service.offer_group(self.gid, self.b.id)
        with self.assertRaises(group.GroupError):
            phone.service.remove(self.gid, self.c.id)

    def test_phone_introduction_never_grants_receiving(self):
        phone = self.net.node(4, "android")
        self.net.pair(self.a, phone)
        self.a.service.offer_group(self.gid, phone.id)
        self.net.drain()
        phone.service.approve(phone.service.pending()[0]["id"])
        self.net.drain()
        with self.assertRaises(group.GroupError):
            self.a.service.introduce(self.gid, phone.id, self.b.id, reverse=True)

    def test_removal_is_durable_and_reaches_offline_peer_on_reconnect(self):
        self.introduce()
        self.net.offline.add(self.b.id)
        self.a.service.remove(self.gid, self.c.id)
        self.net.drain()
        self.assertFalse(any(p["id"] == self.c.id for p in self.a.peers))
        self.assertTrue(any(p["id"] == self.c.id for p in self.b.peers))
        self.assertGreater(self.a.service.status()[0]["pending_removals"], 0)
        self.b.restart()
        self.assertFalse(self.b.service.allowed(self.c.id))
        self.net.offline.clear()
        self.a.service.on_link(self.b.id)
        self.b.service.on_link(self.a.id)
        self.net.drain()
        self.assertFalse(any(p["id"] == self.c.id for p in self.b.peers))
        self.assertEqual(0, self.a.service.status()[0]["pending_removals"])

    def test_revocation_wins_over_later_grant_and_restart(self):
        self.introduce()
        self.a.service.remove(self.gid, self.c.id)
        self.net.drain()
        self.a.restart()
        with self.assertRaises(group.GroupError):
            self.a.service.introduce(self.gid, self.c.id, self.b.id)

    def test_disk_failure_cannot_remove_before_durable_revocation(self):
        self.introduce()
        self.a.fail_save = True
        with self.assertRaises(OSError):
            self.a.service.remove(self.gid, self.c.id)
        self.assertTrue(any(p["id"] == self.c.id for p in self.a.peers))

    def test_changed_pinned_key_cannot_join_after_reconnect(self):
        self.c.seed = bytes([42]) * 32
        self.c.restart()
        self.net.pair(self.a, self.c)
        with self.assertRaises(group.GroupError):
            self.a.service.introduce(self.gid, self.c.id, self.b.id)

    def test_expired_grant_is_not_approved(self):
        self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        self.net.now += 181
        with self.assertRaises(group.GroupError):
            self.b.service.approve(self.b.service.pending()[0]["id"])

    def test_unpaired_peer_and_oversized_frames_do_not_pin_keys(self):
        outsider = self.net.node(9)
        outsider.service.on_link(self.b.id)
        self.net.drain()
        self.assertNotIn(outsider.id, self.b.saved.get("pins", {}))
        self.assertFalse(self.b.service.handle(self.a.id, {"type": "group_intro", "data": {"x": "x" * 17000}}))

    def test_restored_member_must_reconcile_with_a_surviving_manager(self):
        self.introduce()
        self.net.offline.add(self.b.id)
        self.a.service.remove(self.gid, self.c.id)
        self.net.drain()
        self.net.offline.clear()
        self.b.restart()
        self.b.service.on_link(self.c.id)
        self.c.service.on_link(self.b.id)
        self.net.drain()
        self.assertFalse(self.b.service.allowed(self.c.id))

    def test_original_group_pair_is_gated_after_restart_and_retags_settings_restore(self):
        self.assertTrue(self.b.peers[0]["group_existing"])
        for key in tuple(self.b.peers[0]):
            if key.startswith("group_"):
                self.b.peers[0].pop(key)
        self.b.restart()
        self.assertTrue(self.b.peers[0]["group_existing"])
        self.assertFalse(self.b.service.allowed(self.a.id))
        self.a.service.on_link(self.b.id)
        self.b.service.on_link(self.a.id)
        self.net.drain()
        self.assertTrue(self.b.service.allowed(self.a.id))

    def test_failed_revocation_persistence_cannot_pass_manager_checkpoint(self):
        self.introduce()
        self.net.offline.add(self.b.id)
        self.a.service.remove(self.gid, self.c.id)
        self.net.drain()
        self.net.offline.clear()
        self.b.restart()
        self.b.service.on_link(self.c.id)
        self.c.service.on_link(self.b.id)
        self.net.drain()
        save = self.b.service._save
        def refuse_revocation(state):
            if state["revocations"]:
                raise OSError("Synthetic journal failure")
            save(state)
        self.b.service._save = refuse_revocation
        self.a.service.on_link(self.b.id)
        self.b.service.on_link(self.a.id)
        for _ in range(100):
            if not self.net.queue:
                break
            source, target, msg = self.net.queue.pop(0)
            try:
                self.net.nodes[target].service.handle(source, msg)
            except OSError:
                pass
        self.assertFalse(self.b.service.allowed(self.c.id))

    def test_group_manager_cannot_remove_an_unrelated_legacy_pair(self):
        from core import group_crypto as crypto
        outsider = self.net.node(9)
        self.net.pair(self.b, outsider)
        body = {"v": 1, "id": "ab" * 16, "group": self.gid, "issuer": self.a.service.identity,
                "member": outsider.id, "key": outsider.service.identity["key"], "generation": 1,
                "recipients": [self.b.id], "recipient_keys": {self.b.id: self.b.service.identity["key"]}}
        self.b.service.handle(self.a.id, {"type": "group_remove", "data": {
            "body": body, "signature": crypto.sign(self.a.seed, "remove", body)}})
        self.assertTrue(any(p["id"] == outsider.id for p in self.b.peers))

    def test_surviving_phone_reconciles_removals_without_becoming_a_delivery_hop(self):
        phone = self.net.node(4, "android")
        self.net.pair(self.a, phone)
        self.a.service.offer_group(self.gid, phone.id)
        self.net.drain()
        phone.service.approve(phone.service.pending()[0]["id"])
        self.net.drain()
        self.a.service.remove(self.gid, self.c.id)
        self.net.drain()
        self.assertTrue(phone.saved["revocations"])
        phone.restart()
        self.a.service.on_link(phone.id)
        phone.service.on_link(self.a.id)
        self.net.drain()
        self.assertTrue(phone.service.allowed(self.a.id))
        self.assertTrue(phone.saved["revocations"])

    def test_lost_setup_receipt_survives_restart_and_offer_expiry(self):
        device = self.net.node(8, "ios")
        self.net.pair(self.a, device)
        self.a.service.offer_group(self.gid, device.id)
        self.net.drain()
        device.service.approve(device.service.pending()[0]["id"])
        self.net.queue.clear()
        self.net.now += 181
        self.a.service.flush()
        self.net.queue.clear()
        device.restart()
        self.a.service.on_link(device.id)
        device.service.on_link(self.a.id)
        self.net.drain()
        self.assertIn(device.id, self.a.saved["groups"][self.gid]["members"])
        self.assertTrue(device.service.allowed(self.a.id))

    def test_lost_stored_receipt_completes_identically_after_expiry(self):
        self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        for node in (self.b, self.c):
            node.service.approve(node.service.pending()[0]["id"])
        receipt = None
        for _ in range(100):
            source, target, msg = self.net.queue.pop(0)
            if msg["type"] == "group_exchange" and msg["data"]["phase"] == "stored" and target == self.c.id:
                receipt = (source, target, msg)
                break
            self.net.nodes[target].service.handle(source, msg)
        self.assertIsNotNone(receipt)
        self.assertFalse(any(p["id"] == self.b.id for p in self.c.peers))
        self.net.now += 181
        self.c.restart()
        self.a.service.on_link(self.c.id)
        self.c.service.on_link(self.a.id)
        self.net.drain()
        self.net.queue.append(receipt)
        self.net.drain()
        self.assertTrue(any(p["id"] == self.b.id for p in self.c.peers))

    def test_lost_stored_receipt_is_retried_after_all_nodes_restart_and_expiry(self):
        self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        for node in (self.b, self.c):
            node.service.approve(node.service.pending()[0]["id"])
        while self.net.queue:
            source, target, message = self.net.queue.pop(0)
            if message["type"] == "group_exchange" and message["data"]["phase"] == "stored":
                break
            self.net.nodes[target].service.handle(source, message)
        self.assertTrue(any(p["id"] == self.c.id for p in self.b.peers))
        self.assertFalse(any(p["id"] == self.b.id for p in self.c.peers))
        self.net.queue.clear()
        self.net.now += 181
        for node in (self.a, self.b, self.c):
            node.restart()
        for node in (self.b, self.c):
            self.a.service.on_link(node.id)
            node.service.on_link(self.a.id)
        self.net.drain()
        cb = next((p for p in self.c.peers if p["id"] == self.b.id), None)
        self.assertIsNotNone(cb)
        bc = next(p for p in self.b.peers if p["id"] == self.c.id)
        self.assertEqual(cb["token"], bc["token"])

    def test_sponsor_cannot_replace_an_independently_pinned_identity(self):
        self.net.pair(self.b, self.c)
        old_key = self.b.saved["pins"][self.c.id]["key"]
        self.b.forget(self.c.id)
        self.c.forget(self.b.id)
        self.c.seed = bytes([42]) * 32
        self.c.restart()
        # A is compromised and discards its own pin; B retains its independent pin.
        self.a.service.state["pins"].pop(self.c.id)
        self.a.service.on_link(self.c.id)
        self.c.service.on_link(self.a.id)
        self.net.drain()
        self.a.service.introduce(self.gid, self.c.id, self.b.id)
        self.net.drain()
        self.assertFalse(any(p["kind"] == "intro" for p in self.b.service.pending()))
        self.assertEqual(old_key, self.b.saved["pins"][self.c.id]["key"])


if __name__ == "__main__":
    unittest.main()
