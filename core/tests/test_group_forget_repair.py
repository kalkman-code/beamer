import unittest

from core import group_runtime
from core.tests.group_net import three


class ForgetThenPairAgainTests(unittest.TestCase):
    def repaired(self, first, second, forgetters, by_hand=False):
        net, *nodes, group = three(self, by_hand)
        pair = nodes[first], nodes[second]
        for index in forgetters:
            pair[index].forget(pair[1 - index])
        net.pair(*pair)
        return net, nodes, pair, group

    def test_both_directions_work_at_once_whoever_forgot(self):
        for first, second in ((0, 1), (1, 2)):
            for forgetters in ((0,), (1,), (0, 1), ()):
                for by_hand in (False, True):
                    with self.subTest(pair=(first, second), forgetters=forgetters, by_hand=by_hand):
                        net, nodes, (a, b), group = self.repaired(first, second, forgetters, by_hand)
                        self.assertEqual((True, True), (a.can(b), b.can(a)))
                        self.assertEqual((True, True), (a.shares(b), b.shares(a)))

    def test_the_third_computer_keeps_its_links(self):
        for forgetters in ((0,), (1,), (0, 1)):
            with self.subTest(forgetters=forgetters):
                net, (owner, bee, cee), pair, group = self.repaired(0, 1, forgetters)
                net.relink((owner, bee), (owner, cee), (bee, cee))
                self.assertEqual((True, True), (cee.can(bee), bee.can(cee)))

    def test_a_removed_member_is_not_let_back_in_by_pairing(self):
        net, owner, bee, cee, group = three(self)
        owner.call('remove', group, cee.id)
        self.assertFalse(bee.entry(cee))
        for other in (bee, owner):
            net.pair(other, cee)
            net.relink((other, cee))
            self.assertFalse(other.can(cee))
            self.assertFalse(other.shares(cee))

    def test_a_removal_still_reaches_a_pair_made_again(self):
        for forgetters in ((0,), (1,), (0, 1)):
            with self.subTest(forgetters=forgetters):
                net, (owner, bee, cee), pair, group = self.repaired(1, 2, forgetters)
                owner.call('remove', group, cee.id)
                self.assertIsNone(bee.entry(cee))
                self.assertFalse(bee.can(cee))

    def test_a_different_key_under_the_same_name_is_not_accepted(self):
        net, owner, bee, cee, group = three(self)
        cee.seed = b'x' * 32
        cee.path.unlink()
        cee.restart()
        net.pair(bee, cee)
        self.assertFalse(bee.can(cee))
        self.assertFalse(bee.shares(cee))

    def test_a_direction_switched_off_before_stays_off(self):
        net, owner, bee, cee, group = three(self)
        settings = dict(bee.settings)
        settings['peers'] = [dict(peer, allow_drive=False) if peer['id'] == cee.id else peer
                             for peer in settings['peers']]
        bee.save(settings)
        cee.forget(bee)
        net.pair(bee, cee)
        self.assertFalse(bee.entry(cee)['allow_drive'])

    def test_a_blocked_pair_outside_the_group_record_is_reported(self):
        net, owner, bee, cee, group = three(self)
        self.assertFalse(bee.runtime.unreconciled(bee.entry(cee)))
        cee.seed = b'x' * 32
        cee.path.unlink()
        cee.restart()
        net.pair(bee, cee)
        self.assertFalse(bee.entry(cee).get('group_id'))
        self.assertTrue(bee.runtime.unreconciled(bee.entry(cee)))
        self.assertTrue(group_runtime.pending(bee.book, bee.entry(cee)))
        self.assertFalse(group_runtime.pending(owner.book, owner.entry(bee)))


if __name__ == '__main__':
    unittest.main()
