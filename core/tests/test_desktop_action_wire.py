"""Symbolic desktop requests stay consent-bound and compatible with old handshakes."""

import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace as NS

from core import protocol, receiver
from core import feature_flags
from core.link import OutboundLink
from core.tests import made_up_time
from core.tests.responder_harness import B, Initiator, Machine, entry, wait_for, reset_receiver_cursor
from core.tests.test_link import Side


@made_up_time.each_test
class DesktopWire(unittest.TestCase):
    @patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_paired_phone_cannot_claim_desktop_role_in_authenticated_hello(self):
        cap = protocol.DESKTOP_ACTION_CAPABILITY
        for platform in ('ios', 'android'):
            with self.subTest(platform=platform):
                machine = Machine([entry(B, 'Phone', platform=platform, port=0)], caps=[cap]).start()
                self.addCleanup(machine.stop)
                calls = []
                machine.responder._callbacks['desktop_action'] = lambda *args: calls.append(args)
                peer = Initiator(machine)
                self.addCleanup(peer.close)
                with self.assertRaises(protocol.HelloRefused):
                    peer.handshake(peer.hello(platform='windows', port=24820, caps=[cap]))
                self.assertEqual([], calls)
                self.assertNotIn(B, machine.responder._links)
                stored = machine.book.peers()[0]
                self.assertEqual((platform, 0), (stored['platform'], stored['port']))
                peer.close()
                machine.stop()

    def test_paired_desktop_cannot_claim_phone_role_in_authenticated_hello(self):
        for platform in ('macos', 'windows', 'linux'):
            with self.subTest(platform=platform):
                machine = Machine([entry(B, 'Desktop', platform=platform, port=24820)],
                                  caps=['desktop_context_v1']).start()
                self.addCleanup(machine.stop)
                peer = Initiator(machine)
                self.addCleanup(peer.close)
                with self.assertRaises(protocol.HelloRefused):
                    peer.handshake(peer.hello(platform='ios', port=0, caps=['desktop_context_v1']))
                self.assertNotIn(B, machine.responder._links)
                self.assertEqual([], machine.responder.context_targets())
                stored = machine.book.peers()[0]
                self.assertEqual((platform, 24820), (stored['platform'], stored['port']))
                peer.close()
                machine.stop()

    def test_outgoing_request_requires_both_capabilities_and_valid_payload(self):
        cap = protocol.DESKTOP_ACTION_CAPABILITY
        messages = []
        book = receiver.PeerBook(lambda: {'peers': [{'id': protocol.id_text(B)}]}, lambda _: None)
        link = NS(_live=True, _secure_endpoint=False, _caps={cap}, _own_caps={cap},
                  _book=book, peer_id=B,
                  _enqueue=lambda message, **_: messages.append(message) or True)
        message = protocol.desktop_action_msg('next')
        self.assertTrue(OutboundLink.post(link, message))
        link._locked = True
        self.assertFalse(OutboundLink.post(link, message))
        link._locked = False
        link._caps = set()
        self.assertFalse(OutboundLink.post(link, message))
        link._caps = {cap}
        link._own_caps = set()
        self.assertFalse(OutboundLink.post(link, message))
        link._own_caps = {cap}
        self.assertFalse(OutboundLink.post(link, {'type': 'desktop_action', 'data': {'action': 'wrap'}}))
        self.assertEqual(messages, [message])

    def test_unlock_does_not_restore_the_session_for_a_waiting_hotkey(self):
        link = Side().link()
        link._reset_link_state()
        link._caps = link._own_caps = {protocol.DESKTOP_ACTION_CAPABILITY}
        link._live = True
        original = link.desktop_action_session()
        self.assertIsNotNone(original)
        link._ack(dict(seq=0, held_us=0, locked=True))
        self.assertIsNone(link.desktop_action_session())
        link._ack(dict(seq=0, held_us=0, locked=False))
        self.assertIsNotNone(link.desktop_action_session())
        self.assertIsNot(link.desktop_action_session(), original)

    def test_authenticated_round_trip_negotiates_without_expanding_legacy_limit(self):
        caps = ['cap'+str(i) for i in range(15)] + ['desktop_context_v1', 'desktop_actions_v1']
        machine = Machine([entry(B, 'Peer')], caps=caps).start()
        self.addCleanup(machine.stop)
        calls = []
        machine.responder._callbacks['desktop_action'] = lambda *args: calls.append(args)
        side = Side(machine)
        identity = side.identity
        side.identity = lambda: identity(caps=caps)
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: bool(side.ups)), side.states)
        self.assertEqual(len(side.ups[0]['caps']), protocol.MAX_CAPS)
        self.assertIsNotNone(link.desktop_action_session())
        self.assertIsNotNone(machine.responder.desktop_action_session(B))
        message = protocol.desktop_action_msg('desktop', 3)
        self.assertTrue(link.post(message))
        self.assertTrue(wait_for(lambda: bool(calls)))
        self.assertEqual(calls[0], (B, message))

    def test_symbolic_commands_round_trip_without_chords(self):
        self.assertTrue(hasattr(protocol, 'desktop_action_msg'))
        for action, number in (('next', None), ('previous', None), ('desktop', 3)):
            message = protocol.desktop_action_msg(action, number)
            expected = {'action': action}
            if number is not None:
                expected['desktop'] = number
            self.assertEqual(protocol.read_desktop_action(message), expected)

    def test_rejects_extra_fields_invalid_numbers_and_forwarding(self):
        self.assertTrue(hasattr(protocol, 'read_desktop_action'))
        for data in ({'action': 'wrap'}, {'action': 'desktop', 'desktop': True},
                     {'action': 'desktop', 'desktop': 0}, {'action': 'desktop', 'desktop': 17},
                     {'action': 'next', 'desktop': 1}, {'action': 'next', 'peer': 'b'*32},
                     {'action': 'next', 'chord': 'ctrl+left'}):
            self.assertIsNone(protocol.read_desktop_action({'type': 'desktop_action', 'data': data}))

    def test_platform_specific_capabilities_keep_old_handshake_limit(self):
        self.assertTrue(hasattr(protocol, 'caps_for_peer'))
        caps = ['cap'+str(i) for i in range(15)] + ['desktop_context_v1', 'desktop_actions_v1']
        for platform in ('macos', 'windows', 'linux', '', 'ios', 'android'):
            selected = protocol.caps_for_peer(caps, platform)
            self.assertLessEqual(len(selected), protocol.MAX_CAPS)
            self.assertIn('desktop_context_v1' if platform in ('ios', 'android') else 'desktop_actions_v1', selected)
            self.assertEqual(caps[-2:], ['desktop_context_v1', 'desktop_actions_v1'])

    def test_responder_requires_both_capabilities_live_link_and_drive_permission(self):
        self.assertTrue(hasattr(protocol, 'desktop_action_msg'))
        peer = bytes.fromhex('b'*32)
        entry = {'id': protocol.id_text(peer), 'in_use': True, 'allow_drive': True, 'port': 24800,
                 'token': protocol.id_text(b't' * 32)}
        calls = []
        cap = protocol.DESKTOP_ACTION_CAPABILITY
        link = NS(peer_id=peer, key_id=protocol.key_id(entry['token']), caps={cap}, own_caps={cap}, allow_drive=True,
                  platform='windows', port=24800, closed=threading.Event(), name='test peer')
        reset_receiver_cursor(link)
        responder = receiver.LinkResponder.__new__(receiver.LinkResponder)
        responder.server_endpoint = None
        responder._lock = threading.RLock()
        responder._links = {peer: link}
        responder._book = receiver.PeerBook(lambda: {'peers': [entry]}, lambda _: None)
        responder._check_available = lambda: True
        responder._callbacks = {'desktop_action': lambda *args: calls.append(args)}
        message = protocol.desktop_action_msg('next')
        responder._dispatch(link, message)
        self.assertEqual(len(calls), 1)
        for attr, bad in (('caps', set()), ('own_caps', set()), ('allow_drive', False), ('port', 0)):
            before = getattr(link, attr)
            setattr(link, attr, bad)
            responder._dispatch(link, message)
            setattr(link, attr, before)
        for key in ('in_use', 'allow_drive'):
            entry[key] = False
            responder._dispatch(link, message)
            entry[key] = True
        responder._links.clear()
        responder._dispatch(link, message)
        self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
