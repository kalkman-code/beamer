import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import desk_power, feature_flags, protocol
from core.tests import made_up_time
from core.tests.responder_harness import Machine, B, entry, reset_receiver_cursor
from core.tests.test_link import Side


@made_up_time.each_test
class PowerWireTests(unittest.TestCase):
    def setUp(self):
        self.flags = patch.multiple(feature_flags, LOCK_ALL_ENABLED=True, PEER_AWAKE_ENABLED=True)
        self.flags.start()
        self.addCleanup(self.flags.stop)
        self.machine = Machine([entry(B, "Peer")])
        self.server = self.machine.responder
        self.received = []
        self.server._callbacks['desk_power'] = lambda *args: self.received.append(args)
        self.link = SimpleNamespace(peer_id=B, caps={desk_power.CAPABILITY}, own_caps={desk_power.CAPABILITY},
                                    closed=threading.Event(), _secure_endpoint=False, post=Mock(return_value=True))
        self.server._links[B] = self.link
        reset_receiver_cursor(self.link)
        self.payload = desk_power.message("lock")

    def test_receiver_dispatch_binds_deferred_action_to_current_authenticated_link(self):
        self.server._dispatch(self.link, self.payload)
        self.assertEqual(len(self.received), 1)
        peer, payload, current = self.received[0]
        self.assertEqual((peer, payload), (B, self.payload))
        self.assertTrue(current())
        self.server._links.pop(B)
        self.assertFalse(current())

    def test_receiver_rejects_stale_incapable_secure_and_group_ungranted_transports(self):
        for change in ('stale', 'cap', 'own_cap', 'secure', 'group', 'disabled'):
            with self.subTest(change=change):
                self.server._links[B] = self.link
                self.link.caps = self.link.own_caps = {desk_power.CAPABILITY}
                self.link._secure_endpoint = False
                self.received.clear()
                self.machine.settings.data['peers'][0].pop('group_id', None)
                feature_flags.LOCK_ALL_ENABLED = True
                if change == 'stale': self.server._links.pop(B)
                elif change == 'cap': self.link.caps = set()
                elif change == 'own_cap': self.link.own_caps = set()
                elif change == 'secure': self.link._secure_endpoint = True
                elif change == 'group': self.machine.settings.data['peers'][0]['group_id'] = 'new-group'
                else: feature_flags.LOCK_ALL_ENABLED = False
                self.server._dispatch(self.link, self.payload)
                self.assertEqual(self.received, [])

    def test_receiver_send_requires_both_caps_and_independent_flag(self):
        self.assertTrue(self.server.send(B, self.payload))
        self.link.own_caps = set()
        self.assertFalse(self.server.send(B, self.payload))
        self.link.own_caps = {desk_power.CAPABILITY}
        feature_flags.LOCK_ALL_ENABLED = False
        self.assertFalse(self.server.send(B, self.payload))
        self.assertTrue(self.server.send(B, desk_power.message('awake', 15)))

    def test_outbound_boundary_rejects_incapable_or_secure_transport(self):
        side = Side()
        link = side.link()
        link._live = True
        link.peer_id = side.peer()['id']
        link._own_caps = link._caps = frozenset({desk_power.CAPABILITY})
        link._enqueue = Mock(return_value=True)
        self.assertTrue(link.post(self.payload))
        link._secure_endpoint = True
        self.assertFalse(link.post(self.payload))
        link._secure_endpoint = False
        link._caps = frozenset()
        self.assertFalse(link.post(self.payload))

    def test_disabled_flags_do_not_advertise_new_capability(self):
        with patch.multiple(feature_flags, LOCK_ALL_ENABLED=False, PEER_AWAKE_ENABLED=False):
            self.assertNotIn(desk_power.CAPABILITY, feature_flags.headless_capabilities([desk_power.CAPABILITY]))
        with patch.multiple(feature_flags, LOCK_ALL_ENABLED=True, PEER_AWAKE_ENABLED=False):
            self.assertIn(desk_power.CAPABILITY, feature_flags.headless_capabilities([]))
            self.assertNotIn(desk_power.CAPABILITY,
                protocol.caps_for_peer([desk_power.CAPABILITY], 'android', extended=True))
