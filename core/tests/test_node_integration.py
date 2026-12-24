"""Production adapter exercises use synthetic paired documents and authenticated routes."""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import node_mode as node, node_overview, node_runtime
from core.tests import made_up_time
from core.tests.test_node_mode import HERE, PARENT, OTHER, settings, policy


@made_up_time.each_test
class NodeIntegrationTests(unittest.TestCase):
    def pair(self):
        documents = {HERE: settings(), PARENT: settings()}
        documents[PARENT]['machine_id'] = PARENT
        documents[PARENT]['peers'][0]['id'] = HERE
        self.documents = documents
        self.sessions = {}
        self.queue = []
        for ident in documents:
            def read(ident=ident):
                return copy.deepcopy(documents[ident])
            def change(transform, ident=ident):
                result = transform(read(ident))
                documents[ident] = copy.deepcopy(result)
                return result
            self.sessions[ident] = node_runtime.NodeSession(
                '/unused', platform='mac', supported=[node.CAPABILITY], read=read, change=change)
        for ident, peer in ((HERE, PARENT), (PARENT, HERE)):
            self.sessions[ident].connected(peer, [node.CAPABILITY],
                lambda msg, ident=ident, peer=peer: self.queue.append((peer, ident, msg)) or True,
                route=ident)
        self.drain()

    def drain(self):
        count = 0
        while self.queue:
            count += 1
            self.assertLess(count, 30, 'acknowledgement loop')
            dest, sender, message = self.queue.pop(0)
            reply = self.sessions[dest].receive(sender, message, own_caps=[node.CAPABILITY], peer_caps=[node.CAPABILITY])
            if reply:
                self.queue.append((sender, dest, reply))

    def test_offer_never_enrols_until_local_accept_and_both_acknowledge(self):
        self.pair()
        self.sessions[PARENT].request_parent(HERE, policy(), local_consent=True)
        self.drain()
        self.assertEqual(node.runtime_role(self.documents[HERE]), 'full')
        self.assertEqual(self.sessions[HERE].editor_view()['offers'][0]['peer_id'], PARENT)
        self.sessions[HERE].accept_offer(PARENT, local_consent=True)
        self.drain()
        self.assertEqual(node.load_record(self.documents[HERE])['status'], 'active')
        self.assertEqual(self.documents[PARENT]['node_children'][HERE]['status'], 'active')

    def test_overview_offer_check_does_not_build_a_local_policy(self):
        self.pair()
        session = self.sessions[HERE]
        with patch.object(node, 'policy_from_settings', side_effect=AssertionError('Built a local policy')):
            waiting = node_overview.snapshot(session, self.documents[HERE])
            self.assertTrue(waiting.manage)
            self.assertFalse(waiting.enabled)
        self.sessions[PARENT].request_parent(HERE, policy(), local_consent=True)
        self.drain()
        with patch.object(node, 'policy_from_settings', side_effect=AssertionError('Built a local policy')):
            state = node_overview.snapshot(session, self.documents[HERE], PARENT)
        self.assertTrue(state.enabled)
        self.assertEqual(state.offer['peer_id'], PARENT)
        self.assertNotIn('policy', state.offer)

    def test_policy_reconnect_resends_desired_and_duplicates_are_idempotent(self):
        self.test_offer_never_enrols_until_local_accept_and_both_acknowledge()
        changed = policy()
        changed['values']['resistance_px'] = 234
        self.sessions[PARENT].propose(HERE, changed, local_consent=True)
        sent = copy.deepcopy(self.queue)
        self.drain()
        self.queue.extend(sent)
        self.drain()
        self.assertEqual(self.documents[HERE]['crossing']['resistance_px'], 234)
        self.assertEqual(self.documents[PARENT]['node_children'][HERE]['revision'], 2)

    def test_lost_final_enrolment_ack_recovers_from_parent_retry(self):
        self.pair()
        self.sessions[PARENT].request_parent(HERE, policy(), local_consent=True)
        self.drain()
        self.sessions[HERE].accept_offer(PARENT, local_consent=True)
        dest, sender, message = self.queue.pop(0)
        reply = self.sessions[dest].receive(sender, message,
            own_caps=[node.CAPABILITY], peer_caps=[node.CAPABILITY])
        self.assertEqual(reply['action'], 'ack')
        self.assertEqual(self.documents[HERE]['node_mode']['status'], 'pending')
        self.sessions[PARENT].synchronise(HERE)
        self.drain()
        self.assertEqual(self.documents[HERE]['node_mode']['status'], 'active')

    def test_disconnected_or_unconsented_offer_cannot_be_accepted(self):
        self.pair()
        self.sessions[PARENT].request_parent(HERE, policy(), local_consent=True)
        self.drain()
        with self.assertRaises(node.PolicyRejected):
            self.sessions[HERE].accept_offer(PARENT, local_consent=False)
        self.sessions[HERE].disconnected(PARENT, route=HERE)
        with self.assertRaises(node.PolicyRejected):
            self.sessions[HERE].accept_offer(PARENT, local_consent=True)

    def test_offer_replaced_after_review_cannot_use_stale_local_consent(self):
        self.pair()
        self.sessions[PARENT].request_parent(HERE, policy(), local_consent=True)
        self.drain()
        offer = self.sessions[HERE]._offers[PARENT]
        expected = {key: offer[key] for key in ('generation', 'revision', 'digest')}
        replacement = copy.deepcopy(offer)
        replacement['policy']['values']['resistance_px'] = 999
        replacement['digest'] = node.policy_digest(replacement['policy'])
        self.sessions[HERE]._offers[PARENT] = replacement
        with self.assertRaises(node.PolicyRejected):
            self.sessions[HERE].accept_offer(PARENT, local_consent=True, expected=expected)
        self.assertEqual(node.runtime_role(self.documents[HERE]), 'full')

    def test_editor_never_exposes_pairing_tokens_and_unpaired_state_is_rejected(self):
        self.pair()
        self.assertNotIn('synthetic-pairing', repr(self.sessions[HERE].editor_view()))
        with self.assertRaises(node.PolicyRejected):
            self.sessions[HERE].receive(OTHER, dict(type='node_mode', action='state',
                data=dict(role='full', children=[])), own_caps=[node.CAPABILITY], peer_caps=[node.CAPABILITY])

    def test_parent_detach_revokes_child_locally_even_without_a_link(self):
        self.test_offer_never_enrols_until_local_accept_and_both_acknowledge()
        self.sessions[PARENT].release_child(HERE)
        self.drain()
        self.assertTrue(node.load_record(self.documents[HERE])['paused'])
        self.assertNotIn(HERE, self.documents[PARENT]['node_children'])

    def test_detach_stops_child_even_when_latest_policy_ack_was_lost(self):
        self.test_offer_never_enrols_until_local_accept_and_both_acknowledge()
        proposed = policy()
        proposed['values']['resistance_px'] = 234
        self.sessions[PARENT].propose(HERE, proposed, local_consent=True)
        dest, sender, message = self.queue.pop(0)
        self.sessions[dest].receive(sender, message, own_caps=[node.CAPABILITY], peer_caps=[node.CAPABILITY])
        self.assertEqual(self.documents[HERE]['node_mode']['revision'], 2)
        self.assertEqual(self.documents[PARENT]['node_children'][HERE]['revision'], 1)
        self.sessions[PARENT].release_child(HERE)
        self.drain()
        self.assertTrue(self.documents[HERE]['node_mode']['paused'])


@made_up_time.each_test
class NodeEncryptedLinkTests(unittest.TestCase):
    def test_enrolment_policy_ack_pause_and_reconnect_use_real_encrypted_links(self):
        from core import protocol
        from core.tests.responder_harness import B, HERE as HOST, TOKENS, Machine, entry, wait_for
        from core.tests.test_link import Side
        cap = node.CAPABILITY
        machine = Machine([entry(B, 'Parent')], caps=[cap, 'ping_rtt']).start()
        self.addCleanup(machine.stop)
        child = settings()
        child['machine_id'] = protocol.id_text(HOST)
        child['peers'] = machine.settings.data['peers']
        child['peers'][0]['in_use'] = True
        machine.settings.data = child
        side = Side(machine)
        parent = settings()
        parent['machine_id'] = protocol.id_text(B)
        parent['peers'] = side.settings.data['peers']
        side.settings.data = parent
        side.identity = lambda: dict(id=B, name='Parent', platform='macos', app='1.6.1', caps=[cap, 'ping_rtt'], port=24820)

        def session(store, book):
            def change(transform):
                with book.lock:
                    value = transform(copy.deepcopy(store.load()))
                    store.save(value)
                    return value
            result = node_runtime.NodeSession('/unused', platform='mac', supported=[cap],
                read=store.load, change=change, lock=book.lock)
            book.node_session = result
            return result

        child_session = session(machine.settings, machine.book)
        parent_session = session(side.settings, side.book)
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        child_id = protocol.id_text(HOST)
        parent_id = protocol.id_text(B)
        self.assertTrue(wait_for(lambda: parent_session._states.get(child_id, {}).get('role') == 'full'))
        parent_session.request_parent(child_id, policy(), local_consent=True)
        self.assertTrue(wait_for(lambda: parent_id in child_session._offers))
        self.assertEqual(node.runtime_role(machine.settings.data), 'full')
        child_session.accept_offer(parent_id, local_consent=True)
        self.assertTrue(wait_for(lambda: node.load_record(machine.settings.data).get('status') == 'active'))
        self.assertTrue(wait_for(lambda: side.settings.data['node_children'][child_id]['status'] == 'active'))
        from core.node_input import GuardedInjector, Runtime
        permissions = ['input']
        child_session._permissions = lambda: permissions
        backend = SimpleNamespace(start=Mock(), update=Mock(), close=Mock(), release=machine.responder.send_home,
            connected=lambda peer: cap in machine.responder.group_caps_of(protocol.read_id(peer)))
        runtime = Runtime(child_session, lambda _runtime: backend).start()
        self.addCleanup(runtime.close)
        machine.responder._book = runtime.transport_book
        machine.responder._injector = GuardedInjector(runtime, machine.injector)
        proposed = policy()
        proposed['permissions'] = ['input']
        proposed['values']['resistance_px'] = 345
        parent_session.propose(child_id, proposed, local_consent=True)
        self.assertTrue(wait_for(lambda: side.settings.data['node_children'][child_id]['revision'] == 2))
        self.assertEqual(machine.settings.data['crossing']['resistance_px'], 345)
        self.assertTrue(link.post(protocol.focus_v6(1, HOST, resistance_px=120, reach=[])))
        self.assertTrue(wait_for(lambda: machine.responder.driven))
        self.assertTrue(wait_for(lambda: any(message['type'] == protocol.MSG_ACCEPT for message in side.messages)))
        self.assertTrue(link.send_input(protocol.key_msg('keydown', 'a')))
        self.assertTrue(wait_for(lambda: ('key', 'a', True) in machine.injected()))
        permissions.clear()
        self.assertTrue(link.send_input(protocol.key_msg('keydown', 'b')))
        runtime.refresh()
        self.assertFalse(runtime.transport_book.group_input_allowed(parent_id))
        self.assertTrue(wait_for(lambda: not machine.responder.driven))
        self.assertNotIn(('key', 'b', True), machine.injected())
        permissions.append('input')
        child_session.pause()
        proposed['values']['resistance_px'] = 456
        parent_session.propose(child_id, proposed, local_consent=True)
        self.assertTrue(wait_for(lambda: machine.settings.data['node_mode']['paused']))
        self.assertEqual(machine.settings.data['node_mode']['revision'], 2)
        child_session.resume()
        link.stop()
        link.start()
        self.assertTrue(wait_for(lambda: machine.settings.data['node_mode']['revision'] == 3, 5))
        self.assertEqual(machine.settings.data['crossing']['resistance_px'], 456)
        self.assertIn(('key', 'a', True), machine.injected())
