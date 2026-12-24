import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from core import node_receiver_runtime as node_mode, protocol


PARENT = protocol.id_text(b'p' * 16)
CHILD = protocol.id_text(b'c' * 16)
OTHER = protocol.id_text(b'o' * 16)


class NodeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'settings.json'
        self.settings = {'machine_id': CHILD, 'name': 'Test node', 'port': 24821,
                         'peers': [{'id': PARENT, 'name': 'Approved parent', 'platform': 'macos',
                                    'token': base64.urlsafe_b64encode(b't' * 32).decode().rstrip('='), 'host': '127.0.0.1',
                                    'port': 24821, 'send': True, 'allow_drive': True, 'in_use': True}],
                         'pointer_speed': 1.0, 'scroll_speed': 1.0, 'reverse_scroll': False}
        self.path.write_text(json.dumps(self.settings))

    def runtime(self):
        return node_mode.NodeRuntime(self.path, platform='macos', app_version='test')

    def test_explicit_full_and_managed_records_reach_their_own_startup(self):
        from core.tests.test_node_mode import active
        for settings in ({'node_mode': node_mode.FULL_RECORD}, active(),
                         {'node_mode': {'schema': 999, 'role': 'node'}}):
            self.path.write_text(json.dumps(settings))
            self.assertEqual(node_mode.startup_role(self.path), node_mode.FULL_RECORD)
        self.path.write_text(json.dumps({'node_mode': node_mode.FULL_RECORD}))
        self.assertEqual(node_mode.preflight(self.path), node_mode.FULL_RECORD)

    def test_a_packaged_restart_unpacks_its_own_copy(self):
        for frozen in (True, False):
            with self.subTest(frozen=frozen), mock.patch.object(sys, 'platform', 'win32'), \
                    mock.patch.object(sys, 'frozen', frozen, create=True), \
                    mock.patch.dict(os.environ, {'KEPT': 'yes'}), mock.patch('subprocess.Popen') as start:
                os.environ.pop('PYINSTALLER_RESET_ENVIRONMENT', None)
                node_mode.launch_again(self.path)
            environment = start.call_args.kwargs['env']
            self.assertEqual(environment['KEPT'], 'yes')
            self.assertEqual(environment.get('PYINSTALLER_RESET_ENVIRONMENT'), '1' if frozen else None)

    def test_boolean_full_schema_requires_recovery(self):
        self.path.write_text(json.dumps({'node_mode': {'schema': True, 'role': 'full'}}))
        with self.assertRaises(node_mode.RecoveryRequired):
            node_mode.preflight(self.path)

    def test_parent_discards_previous_node_state_after_full_or_invalid_announcement(self):
        runtime = self.enrol()
        parent = node_mode.ParentState(PARENT)
        for changed in (node_mode.FULL_RECORD, {'schema': 999, 'role': 'node'},
                        dict(runtime.state(), parent_id=OTHER)):
            with self.subTest(announcement=changed):
                self.assertTrue(parent.receive(CHILD, runtime.announcement()))
                self.assertIn(CHILD, parent.nodes)
                self.assertTrue(parent.receive(CHILD, {node_mode.STATE: changed}))
                self.assertNotIn(CHILD, parent.nodes)
                with self.assertRaises(ValueError):
                    parent.policy(CHILD, ['input'])

    def test_legacy_snapshot_cannot_bypass_managed_authority_or_interrupted_recovery(self):
        self.enrol()
        for name in ('node-authority.json', 'node-recovery-pending.json'):
            marker = self.path.with_name(name)
            marker.write_text('{}')
            self.assertEqual(node_mode.startup_role(self.path), node_mode.FULL_RECORD)
            with self.assertRaises(node_mode.RecoveryRequired):
                self.runtime()
            marker.unlink()

    def enrol(self):
        runtime = self.runtime()
        runtime.enrol(PARENT, consent=True)
        return runtime

    def test_saved_node_selects_receiver_runtime_without_changing_full_settings(self):
        runtime = self.enrol()
        self.assertEqual(node_mode.preflight(self.path)['role'], 'node')
        self.assertEqual(runtime.local_settings(), {'pointer_speed': 1.0, 'scroll_speed': 1.0,
                                                   'reverse_scroll': False})
        self.assertEqual(runtime.state()['policy'], {'capabilities': []})
        self.assertEqual(json.loads(self.path.read_text())['peers'], self.settings['peers'])

    def test_only_authenticated_approved_parent_can_change_newer_policy(self):
        runtime = self.enrol()
        state = runtime.state()
        envelope = {'parent_id': PARENT, 'generation': state['generation'], 'revision': 1,
                    'policy': {'capabilities': ['input', 'clipboard']}}
        self.assertFalse(runtime.receive(OTHER, {node_mode.MESSAGE: envelope}))
        self.assertFalse(runtime.book.peers()[0]['allow_drive'])
        self.assertTrue(runtime.receive(PARENT, {node_mode.MESSAGE: envelope}))
        self.assertTrue(runtime.book.peers()[0]['allow_drive'])
        self.assertTrue(runtime.clipboard_settings()['receive_enabled'])
        self.assertFalse(runtime.receive(PARENT, {node_mode.MESSAGE: envelope}))
        envelope['revision'] = 2
        envelope['policy'] = {'capabilities': ['unknown']}
        self.assertFalse(runtime.receive(PARENT, {node_mode.MESSAGE: envelope}))
        self.assertEqual(runtime.state()['revision'], 1)

    def test_local_settings_cannot_change_parent_policy_and_pause_preserves_saved_grants(self):
        runtime = self.enrol()
        state = runtime.state()
        runtime.receive(PARENT, {node_mode.MESSAGE: {'parent_id': PARENT,
                        'generation': state['generation'], 'revision': 1,
                        'policy': {'capabilities': ['input']}}})
        with self.assertRaises(ValueError):
            runtime.set_local(policy={'capabilities': ['clipboard']})
        runtime.set_local(pointer_speed=2.0, reverse_scroll=True)
        self.assertEqual(runtime.local_settings()['pointer_speed'], 2.0)
        runtime.pause(True)
        self.assertFalse(runtime.book.peers()[0]['allow_drive'])
        self.assertEqual(runtime.state()['policy'], {'capabilities': []})
        self.assertEqual(json.loads(self.path.read_text())['node_mode']['policy'],
                         {'capabilities': ['input']})
        runtime.pause(False)
        self.assertTrue(runtime.book.peers()[0]['allow_drive'])

    def test_node_follows_only_its_approved_parents_pointer_and_scroll_values(self):
        from types import SimpleNamespace
        runtime = self.enrol()
        runtime.set_local(pointer_speed=0.5, scroll_speed=0.75, reverse_scroll=False)
        runtime.server = SimpleNamespace(peers_changed=lambda: None, input_scale=None)
        self.assertIsNone(runtime.parent_values)
        shared = node_mode.parent_preferences({'pointer_speed': 2.5, 'scroll_speed': 9.0, 'reverse_scroll': True})
        self.assertEqual(shared[node_mode.PREFERENCES],
                         {'pointer_speed': 2.5, 'scroll_speed': 4.0, 'reverse_scroll': True})
        self.assertFalse(runtime.receive(OTHER, shared))
        self.assertFalse(runtime.receive(PARENT, {node_mode.PREFERENCES: {'pointer_speed': 2.5}}))
        self.assertFalse(runtime.receive(PARENT, {node_mode.PREFERENCES: dict(
            shared[node_mode.PREFERENCES], scroll_speed=float('nan'))}))
        self.assertIsNone(runtime.parent_values)
        self.assertTrue(runtime.receive(PARENT, shared))
        self.assertEqual(runtime.parent_values, shared[node_mode.PREFERENCES])
        scale = runtime.server.input_scale
        self.assertEqual((scale.pointer, scale.scroll, scale.reverse), (2.5, 4.0, True))
        self.assertEqual(runtime.local_settings()['pointer_speed'], 0.5)
        self.assertNotIn(node_mode.PREFERENCES, json.loads(self.path.read_text()))

    def test_enrolment_requires_local_consent_and_a_paired_desktop(self):
        runtime = self.runtime()
        for parent, consent in ((PARENT, False), (OTHER, True)):
            with self.subTest(parent=parent, consent=consent):
                with self.assertRaises(ValueError):
                    runtime.enrol(parent, consent=consent)
        self.assertNotIn('node_mode', json.loads(self.path.read_text()))

    def test_corrupt_role_and_removed_parent_fail_closed_without_rewriting_file(self):
        runtime = self.enrol()
        settings = json.loads(self.path.read_text())
        settings['peers'] = []
        self.path.write_text(json.dumps(settings))
        before = self.path.read_bytes()
        with self.assertRaises(node_mode.RecoveryRequired):
            node_mode.preflight(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.path.write_text('{')
        with self.assertRaises(node_mode.RecoveryRequired):
            node_mode.preflight(self.path)
        self.assertEqual(self.path.read_text(), '{')

    def test_leave_retains_full_configuration_and_new_membership_rejects_old_policy(self):
        runtime = self.enrol()
        first = runtime.state()
        runtime.leave()
        self.assertEqual(node_mode.preflight(self.path), node_mode.FULL_RECORD)
        runtime.enrol(PARENT, consent=True)
        self.assertGreater(runtime.state()['generation'], first['generation'])
        self.assertFalse(runtime.receive(PARENT, {node_mode.MESSAGE: {'parent_id': PARENT,
                         'generation': first['generation'], 'revision': 10,
                         'policy': {'capabilities': ['input']}}}))
        self.assertEqual(json.loads(self.path.read_text())['peers'], self.settings['peers'])


if __name__ == '__main__':
    unittest.main()
