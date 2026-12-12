import copy
import unittest

from core import node_authority as authority, node_mode as node, protocol
from core.receiver import PeerBook
from core.tests.test_node_mode import HERE, PARENT, OTHER, active, settings


class NodeAuthorityTests(unittest.TestCase):
    def test_full_keeps_existing_behaviour(self):
        self.assertTrue(authority.payload_allowed(settings(), OTHER, {'type': 'settings'}))

    def test_corrupt_role_blocks_all_application_commands(self):
        for role in ({'node_mode': None}, {'node_mode': {'schema': 9, 'role': 'node'}}):
            for kind in ('settings', 'arrangement', 'focus', 'key', 'file', 'desktop_action', 'group'):
                with self.subTest(role=role, kind=kind):
                    self.assertFalse(authority.payload_allowed(role, PARENT, {'type': kind}))

    def test_node_never_accepts_legacy_policy_or_unknown_commands_from_parent(self):
        saved = active()
        for kind in ('settings', 'arrangement', 'desktop_action', 'group', 'unknown'):
            self.assertFalse(authority.payload_allowed(saved, PARENT, {'type': kind}))

    def test_pairing_and_parent_identity_are_not_input_grants(self):
        saved = active()
        message = {'type': protocol.MSG_FOCUS}
        self.assertFalse(authority.payload_allowed(saved, PARENT, message))
        saved['node_mode']['policy']['permissions'] = ['input']
        saved['node_mode']['digest'] = node.policy_digest(saved['node_mode']['policy'])
        self.assertTrue(authority.payload_allowed(saved, PARENT, message))
        saved['peers'][0]['allow_drive'] = False
        self.assertFalse(authority.payload_allowed(saved, PARENT, message))

    def test_pause_and_revocation_take_effect_on_next_frame(self):
        saved = active()
        saved['node_mode']['policy']['permissions'] = ['input']
        saved['node_mode']['digest'] = node.policy_digest(saved['node_mode']['policy'])
        book = PeerBook(lambda: saved, lambda value: None)
        focus = {'type': protocol.MSG_FOCUS}
        self.assertTrue(book.group_payload_allowed(PARENT, focus))
        saved.update(node.emergency_release(saved))
        self.assertFalse(book.group_payload_allowed(PARENT, focus))
        self.assertFalse(book.group_input_allowed(PARENT))

    def test_parent_mesh_writes_are_suspended_but_independent_input_remains(self):
        parent = settings()
        parent['machine_id'] = PARENT
        parent['peers'][0]['id'] = HERE
        policy = node.load_record(active())['policy']
        parent = node.begin_parent(parent, HERE, 1, policy, local_consent=True, supported=[node.CAPABILITY])
        for kind in ('settings', 'arrangement', 'group_offer', 'group_commit'):
            self.assertFalse(authority.payload_allowed(parent, HERE, {'type': kind}))
        self.assertTrue(authority.payload_allowed(parent, HERE, {'type': protocol.MSG_FOCUS}))

    def test_nodes_cannot_implicitly_drive_another_paired_computer(self):
        saved = active()
        saved['peers'].append({**copy.deepcopy(saved['peers'][0]), 'id': OTHER})
        self.assertFalse(authority.payload_allowed(saved, OTHER, {'type': protocol.MSG_FOCUS}, outgoing=True))
        self.assertFalse(authority.payload_allowed(saved, OTHER, {'type': 'node_mode'}))

    def test_only_parent_lifecycle_and_link_health_work_while_paused(self):
        saved = node.emergency_release(active())
        self.assertTrue(authority.payload_allowed(saved, PARENT, {'type': 'node_mode'}))
        self.assertTrue(authority.payload_allowed(saved, PARENT, {'type': protocol.MSG_PING}))
        self.assertFalse(authority.payload_allowed(saved, OTHER, {'type': 'node_mode'}))

    def test_active_input_acceptance_and_scoped_release_survive_local_pause(self):
        saved = active()
        saved['node_mode']['policy']['permissions'] = ['input']
        saved['node_mode']['digest'] = node.policy_digest(saved['node_mode']['policy'])
        self.assertTrue(authority.payload_allowed(saved, PARENT, protocol.accept_msg(1), outgoing=True))
        saved = node.set_paused(saved, True)
        release = protocol.focus_v6(1, protocol.read_id(HERE))
        self.assertTrue(authority.payload_allowed(saved, PARENT, release, outgoing=True))
        self.assertFalse(authority.payload_allowed(saved, OTHER, release, outgoing=True))
        self.assertFalse(authority.payload_allowed(saved, PARENT,
            protocol.focus_v6(1, protocol.read_id(PARENT)), outgoing=True))
        self.assertTrue(authority.payload_allowed(saved, PARENT,
            protocol.switch_v6(1, protocol.read_id(PARENT)), outgoing=True))

    def test_full_runtime_cannot_inject_after_local_enrolment_until_restricted_start(self):
        saved = active()
        saved['node_mode']['policy']['permissions'] = ['input']
        saved['node_mode']['digest'] = node.policy_digest(saved['node_mode']['policy'])
        book = PeerBook(lambda: saved, lambda value: None)
        self.assertTrue(book.group_input_allowed(PARENT))
        book.node_local_start_required = True
        self.assertFalse(book.group_input_allowed(PARENT))
        self.assertFalse(book.group_payload_allowed(PARENT, protocol.key_msg('keydown', 'a')))
        self.assertTrue(book.group_payload_allowed(PARENT, {'type': 'node_mode', 'data': {}}))
