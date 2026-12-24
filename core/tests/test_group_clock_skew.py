import threading
import unittest
from unittest import mock

from core import group_crypto, group_runtime
from core.i18n import tr
from core.group_pairing import GroupError
from core.tests.group_net import Net, three


class InvitationClockTests(unittest.TestCase):
    def invite(self, skew):
        net = Net(self)
        owner, member = net.node('Owner'), net.node('Bee')
        member.skew = skew
        net.pair(owner, member)
        group = owner.call('create_group', 'Desk')
        owner.call('join_group', group, member.id)
        return net, owner, member, group

    def test_a_clock_up_to_two_minutes_out_either_way_can_join(self):
        for skew in (-119, -3, 0, 65, 119):
            with self.subTest(skew=skew):
                net, owner, member, group = self.invite(skew)
                self.assertEqual(['setup'], [item['kind'] for item in member.pending()])
                member.approve_all()
                self.assertTrue(owner.can(member))
                self.assertTrue(member.can(owner))

    def test_three_computers_with_different_clocks_are_introduced(self):
        net, owner, bee, cee, group = three(self, skews=(0, -100, 100))
        self.assertTrue(bee.can(cee))
        self.assertTrue(cee.can(bee))

    def test_a_clock_further_out_is_still_refused(self):
        for skew in (-125, 185):
            with self.subTest(skew=skew):
                _, _, member, _ = self.invite(skew)
                self.assertEqual([], member.pending())

    def test_a_used_refused_or_expired_invitation_is_never_taken_again(self):
        for outcome in ('approve', 'reject', 'expire'):
            for skew in (-119, 0, 119):
                with self.subTest(outcome=outcome, skew=skew):
                    net, owner, member, group = self.invite(skew)
                    offer = next(message for _, target, message in net.log
                                 if target == member.id and message['type'] == 'group_setup')
                    request = member.pending()[0]['id']
                    if outcome != 'expire':
                        member.call(outcome, request)
                        self.assertIn(request, member.runtime.service.state['used'])
                    for elapsed in range(0, 420, 7):
                        net.now += 7
                        member.call('flush')
                        if outcome == 'expire' and elapsed < 300:
                            continue
                        member.runtime.handle(owner.id, offer)
                        self.assertNotIn(request, member.runtime.service.state['offers'])
                        with self.assertRaises(GroupError):
                            member.runtime.service.approve(request)

    def test_waiting_invitation_is_sent_again_without_reconnecting(self):
        net, owner, member, group = self.invite(-125)
        self.assertEqual([], member.pending())
        member.skew = 0
        self.assertTrue(owner.runtime.service.waiting())
        owner.runtime.tick()
        net.drain()
        self.assertEqual(['setup'], [item['kind'] for item in member.pending()])
        member.approve_all()
        self.assertTrue(member.can(owner))
        self.assertFalse(owner.runtime.service.waiting())

    def test_owner_says_when_the_invitation_expired_and_retry_sends_a_new_one(self):
        net, owner, member, group = self.invite(-125)
        waiting = tr('Waiting for group approval on the new device.')
        self.assertEqual([waiting], [item['detail'] for item in owner.pending()])
        net.now += 181
        owner.runtime.tick()
        self.assertEqual([tr('Request expired. Ask again')], [item['detail'] for item in owner.pending()])
        self.assertFalse(owner.runtime.service.waiting())
        member.skew = 0
        owner.call('retry', owner.pending()[0]['id'])
        self.assertEqual([waiting], [item['detail'] for item in owner.pending()])
        member.approve_all()
        self.assertTrue(owner.can(member))

    def test_a_new_invitation_replaces_one_the_owner_let_expire(self):
        net, owner, member, group = self.invite(-119)
        old = member.pending()[0]['id']
        net.now += 181
        owner.runtime.tick()
        owner.call('retry', owner.pending()[0]['id'])
        self.assertEqual(1, len(member.pending()))
        self.assertNotEqual(old, member.pending()[0]['id'])
        member.approve_all()
        self.assertTrue(owner.can(member))

    def test_an_expired_invitation_leaves_the_new_computer(self):
        net, owner, member, group = self.invite(0)
        net.now += 181
        self.assertEqual([], member.runtime.service.pending())

    def test_the_wire_lifetime_stays_one_minute(self):
        net, owner, member, group = self.invite(0)
        body = next(message for _, target, message in net.log
                    if target == member.id and message['type'] == 'group_setup')['data']['body']
        self.assertEqual(60, body['expires'] - body['issued'])
        longer = dict(body, id='a' * 32, expires=body['expires'] + 1)
        event = {'phase': 'offer', 'body': longer, 'signature': group_crypto.sign(owner.seed, 'setup', longer)}
        self.assertFalse(member.runtime.handle(owner.id, {'type': 'group_setup', 'data': event}))


class ResendTimerTests(unittest.TestCase):
    def test_timer_runs_only_while_an_invitation_waits(self):
        started = []
        net = Net(self)
        owner, member = net.node('Owner'), net.node('Bee')
        with mock.patch.object(group_runtime.GroupRuntime, '_start_timer',
                               lambda runtime, seconds: started.append(runtime)):
            net.pair(owner, member)
            group = owner.call('create_group', 'Desk')
            self.assertEqual([], started)
            owner.call('join_group', group, member.id)
            self.assertIn(owner.runtime, started)
            member.approve_all()
            started.clear()
            owner.runtime.tick()
            self.assertEqual([], started)

    def test_the_real_timer_sends_again(self):
        with mock.patch.object(group_runtime, 'RESEND_SECONDS', .05):
            net = Net(self, timers=True)
            owner, member = net.node('Owner'), net.node('Bee')
            net.pair(owner, member)
            group = owner.call('create_group', 'Desk')
            sent = threading.Event()
            owner.call('join_group', group, member.id)
            owner.runtime._send = owner.runtime.service._send = lambda *_: sent.set() or True
            self.assertTrue(sent.wait(5))
            owner.runtime.call('reject', owner.pending()[0]['id'])


if __name__ == '__main__':
    unittest.main()
