import copy
import threading
import time
import unittest
from unittest import mock

from core import group_runtime
from core.group_store import ProtectedIdentityError
from core.tests.group_net import Net, three


def locked(*_):
    raise ProtectedIdentityError('read', -25308)


class LockedStoreTests(unittest.TestCase):
    def test_pairs_made_by_hand_go_on_working_with_the_same_rights(self):
        net, owner, bee, cee, group = three(self, by_hand=True)
        before = copy.deepcopy(bee.settings)
        bee.restart(locked)
        self.assertFalse(bee.runtime.enabled)
        self.assertFalse(bee.runtime.capability_available)
        for other in (owner, cee):
            self.assertTrue(bee.can(other))
            self.assertTrue(bee.shares(other))
        self.assertEqual(before, bee.settings)

    def test_a_pair_made_by_the_group_stays_blocked(self):
        net, owner, bee, cee, group = three(self)
        bee.restart(locked)
        self.assertTrue(bee.can(owner))
        self.assertFalse(bee.can(cee))
        self.assertFalse(bee.shares(cee))

    def test_removed_forgotten_and_changed_pairs_are_not_trusted(self):
        for change in ('removed', 'self', 'forgotten', 'sponsor', 'key', 'token', 'unknown'):
            with self.subTest(change=change):
                net, owner, bee, cee, group = three(self, by_hand=True)
                held = copy.deepcopy(bee.settings)
                if change == 'removed':
                    owner.call('remove', group, cee.id)
                elif change == 'forgotten':
                    bee.forget(cee)
                elif change in ('self', 'sponsor'):
                    owner.call('remove', group, cee.id)
                    state = bee.runtime.store.load()
                    event = next(iter(state['revocations'].values()))
                    event['body']['key'] = (bee if change == 'self' else owner).runtime.service.identity['key']
                    bee.runtime.store.save(state)
                bee.settings = held
                entry = bee.entry(cee)
                if change == 'key':
                    entry['group_key'] = owner.runtime.service.identity['key']
                elif change == 'token':
                    state = bee.runtime.store.load()
                    from core import group_crypto
                    state['restorations']['a' * 32] = {'replace': cee.id, 'old_token': group_crypto.digest(entry['token'])}
                    bee.runtime.store.save(state)
                elif change == 'unknown':
                    entry['group_id'] = 'f' * 32
                bee.restart(locked)
                self.assertFalse(bee.can(cee))
                self.assertFalse(bee.shares(cee))

    def test_a_removed_member_cannot_use_an_entry_without_its_group_mark(self):
        net, owner, bee, cee, group = three(self, by_hand=True)
        held = copy.deepcopy(bee.settings)
        owner.call('remove', group, cee.id)
        bee.settings = held
        for field in ('group_id', 'group_key', 'group_sponsor', 'group_existing'):
            bee.entry(cee).pop(field, None)
        bee.restart(locked)
        self.assertFalse(bee.can(cee))

    def test_forget_is_allowed_and_still_holds_after_unlocking(self):
        for by_hand in (False, True):
            with self.subTest(by_hand=by_hand):
                net, owner, bee, cee, group = three(self, by_hand)
                held = copy.deepcopy(bee.settings)
                bee.restart(locked)
                bee.forget(cee)
                self.assertIsNone(bee.entry(cee))
                bee.settings = copy.deepcopy(held)
                self.assertFalse(bee.can(cee))
                bee.unlock()
                self.assertIsNone(bee.entry(cee))
                self.assertFalse(bee.can(cee))

    def test_forget_is_refused_when_the_journal_cannot_be_saved(self):
        net, owner, bee, cee, group = three(self)
        bee.restart(locked)
        with mock.patch.object(bee.runtime.store, 'save', side_effect=OSError):
            with self.assertRaises(OSError):
                bee.forget(cee)
        self.assertIsNotNone(bee.entry(cee))

    def test_a_damaged_journal_trusts_no_group_pair(self):
        net, owner, bee, cee, group = three(self, by_hand=True)
        bee.path.write_text('damaged')
        bee.restart(locked)
        self.assertFalse(bee.can(cee))

    def test_groups_come_back_without_a_restart(self):
        net, owner, bee, cee, group = three(self)
        bee.restart(locked)
        net.relink((owner, bee), (bee, cee))
        self.assertFalse(bee.can(cee))
        bee.runtime.tick()
        self.assertFalse(bee.runtime.enabled)
        self.assertFalse(bee.runtime.take_relink())
        bee.unlock()
        self.assertTrue(bee.runtime.enabled)
        self.assertEqual('', bee.runtime.view()['reason'])
        self.assertTrue(bee.runtime.take_relink())
        self.assertFalse(bee.runtime.take_relink())
        net.relink((owner, bee), (bee, cee))
        for one in (owner, bee, cee):
            for other in (owner, bee, cee):
                if one is not other:
                    self.assertTrue(one.can(other))

    def test_a_removal_made_meanwhile_applies_when_groups_come_back(self):
        net, owner, bee, cee, group = three(self, by_hand=True)
        bee.restart(locked)
        owner.call('remove', group, cee.id)
        bee.unlock()
        self.assertFalse(bee.can(cee))
        net.relink((owner, bee))
        self.assertIsNone(bee.entry(cee))

    def test_another_key_after_unlocking_is_not_taken(self):
        net, owner, bee, cee, group = three(self)
        bee.restart(locked)
        bee.seed = b'x' * 32
        bee.unlock()
        self.assertFalse(bee.runtime.enabled)
        self.assertFalse(bee.can(cee))

    def test_the_other_end_still_asks_for_proof(self):
        net, owner, bee, cee, group = three(self, by_hand=True)
        bee.restart(locked)
        net.relink((bee, cee))
        self.assertFalse(cee.can(bee))

    def test_the_store_is_tried_again_by_itself(self):
        attempts = []

        def provider(*_):
            attempts.append(1)
            if len(attempts) < 3:
                locked()
            return b'\1' * 32
        with mock.patch.object(group_runtime, 'UNLOCK_SECONDS', .02):
            net = Net(self, timers=True)
            bee = net.node('Bee')
            bee.start(provider)
            deadline = time.monotonic() + 5
            while not bee.runtime.enabled and time.monotonic() < deadline:
                time.sleep(.01)
        self.assertTrue(bee.runtime.enabled)
        self.assertEqual(3, len(attempts))

    def test_a_wrong_identity_is_not_tried_again(self):
        net, owner, bee, cee, group = three(self)
        with mock.patch.object(group_runtime.GroupRuntime, '_start_timer') as start:
            bee.restart(lambda *_: b'x' * 32)
            start.assert_not_called()
        self.assertFalse(bee.runtime.enabled)
        self.assertFalse(bee.can(owner))

    def test_forget_during_a_slow_unlock_is_not_lost(self):
        net, owner, bee, cee, group = three(self)
        bee.restart(locked)
        entered, release = threading.Event(), threading.Event()

        def slow(*_):
            entered.set()
            release.wait(5)
            return bee.seed
        bee.runtime._seed_provider = slow
        worker = threading.Thread(target=bee.runtime.tick)
        worker.start()
        self.assertTrue(entered.wait(5))
        bee.forget(cee)
        release.set()
        worker.join(5)
        self.assertTrue(bee.runtime.enabled)
        self.assertIn(cee.id, bee.runtime.service.state['forgotten'])

    def test_a_link_opened_before_the_key_arrived_is_proved_both_ways(self):
        net, owner, bee, cee, group = three(self)
        net.down(owner, bee)
        bee.runtime._activation_ready, bee.runtime._seed_pending = False, True
        net.up(owner, bee)
        bee.runtime._activation_ready, bee.runtime._seed_pending = True, False
        bee.runtime.on_link(owner.id)
        net.drain()
        self.assertTrue(bee.can(owner))
        self.assertTrue(owner.can(bee))


if __name__ == '__main__':
    unittest.main()
