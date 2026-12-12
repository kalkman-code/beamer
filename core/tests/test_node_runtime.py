import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from core import node_mode as node, node_runtime as runtime, node_storage as storage
from core.tests.test_node_mode import HERE, PARENT, OTHER, active, pending, settings, policy


class NodeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'settings.json'
        self.release = Mock()
        self.session = runtime.NodeSession(self.path, platform='mac', supported=[node.CAPABILITY], release=self.release)

    def save(self, value):
        storage.write_document(self.path, value)

    def message(self, action, data):
        return dict(type=runtime.MESSAGE, action=action, data=data)

    def receive(self, message, peer=PARENT):
        return self.session.receive(peer, message, own_caps=[node.CAPABILITY], peer_caps=[node.CAPABILITY])

    def test_dispatch_never_runs_full_runtime_for_node_or_corrupt_settings(self):
        called = Mock()
        self.assertFalse(runtime.dispatch(self.path, platform='mac', run=called))
        self.save(active())
        self.assertTrue(runtime.dispatch(self.path, platform='mac', run=called, hidden=True))
        called.assert_called_once()
        self.assertTrue(called.call_args.kwargs['hidden'])
        self.path.write_text('{')
        called.reset_mock()
        self.assertTrue(runtime.dispatch(self.path, platform='mac', run=called))
        self.assertEqual(called.call_args.args[0].view()['role'], 'recovery')

    def test_complete_policy_commit_is_acknowledged_only_after_durable_write(self):
        self.save(active())
        record = node.load_record(active())
        proposed = policy()
        proposed['values']['resistance_px'] = 222
        envelope = node.policy_envelope(record, proposed, 2)
        reply = self.receive(self.message('policy', envelope))
        self.assertEqual(reply['data']['revision'], 2)
        saved = storage.read_document(self.path)
        self.assertEqual(saved['node_mode']['revision'], 2)
        self.assertEqual(saved['crossing']['resistance_px'], 222)
        for key in ('id', 'token', 'send', 'allow_drive', 'in_use'):
            self.assertEqual(saved['peers'][0][key], active()['peers'][0][key])

    def test_failed_write_sends_no_ack_and_keeps_last_applied_revision(self):
        self.save(active())
        before = self.path.read_bytes()
        envelope = node.policy_envelope(node.load_record(active()), policy(), 2)
        with patch.object(storage, '_atomic_write', side_effect=OSError('synthetic full disk')):
            with self.assertRaises(OSError):
                self.receive(self.message('policy', envelope))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(storage.read_document(self.path)['node_mode']['revision'], 1)

    def test_preference_write_failure_keeps_previous_durable_checkpoint(self):
        self.save(active())
        envelope = node.policy_envelope(node.load_record(active()), policy(), 2)
        original = storage._atomic_write
        def fail_preferences(path, value):
            if path == self.path:
                raise OSError('synthetic preference failure')
            return original(path, value)
        with patch.object(storage, '_atomic_write', side_effect=fail_preferences):
            with self.assertRaises(OSError):
                self.receive(self.message('policy', envelope))
        self.assertEqual(storage.read_document(self.path)['node_mode']['revision'], 1)

    def test_unsupported_peer_and_spoofed_sender_cannot_update_settings(self):
        self.save(active())
        before = self.path.read_bytes()
        message = self.message('policy', node.policy_envelope(node.load_record(active()), policy(), 2))
        with self.assertRaises(node.PolicyRejected):
            self.session.receive(PARENT, message, own_caps=[], peer_caps=[node.CAPABILITY])
        with self.assertRaises(node.PolicyRejected):
            self.receive(message, OTHER)
        self.assertEqual(self.path.read_bytes(), before)

    def test_pending_ack_activates_exact_saved_revision(self):
        value = pending()
        self.save(value)
        self.receive(self.message('ack', node.acknowledgement(value)))
        self.assertEqual(storage.read_document(self.path)['node_mode']['status'], 'active')

    def test_older_runtime_cannot_activate_or_resume_unknown_policy_capabilities(self):
        proposed = policy()
        proposed['capabilities'].append('future_engine')
        value = node.begin_enrolment(settings(), PARENT, 1, proposed, local_consent=True,
                                     supported=[node.CAPABILITY, 'future_engine'])
        self.save(value)
        with self.assertRaises(node.PolicyRejected):
            self.receive(self.message('ack', node.acknowledgement(value)))
        value = node.acknowledge(value, PARENT, node.acknowledgement(value))
        value = node.set_paused(value, True)
        self.save(value)
        with self.assertRaises(node.PolicyRejected):
            self.session.resume()
        self.assertTrue(storage.read_document(self.path)['node_mode']['paused'])

    def test_offline_leave_releases_input_and_preserves_revocation_across_rollback(self):
        original = active()
        self.save(original)
        self.session.leave()
        self.release.assert_called_once()
        self.assertEqual(storage.startup_role(self.path), 'full')
        storage._atomic_write(self.path, original)
        self.assertEqual(storage.startup_role(self.path), 'recovery')

    def test_corrupt_preferences_can_leave_with_local_safe_defaults_and_retain_original(self):
        self.path.write_text('{broken')
        self.session.leave(choice='defaults')
        self.assertEqual(storage.startup_role(self.path), 'full')
        recovered = storage.read_document(self.path)
        self.assertEqual(recovered['peers'], [])
        self.assertEqual(recovered['zones'], [])
        self.assertEqual(len(list(self.path.parent.glob('settings.node-recovery-*.json'))), 1)

    def test_parent_cannot_call_local_consent_or_recovery_actions(self):
        self.save(active())
        before = self.path.read_bytes()
        for action in ('enrol', 'resume', 'leave', 'defaults'):
            with self.subTest(action=action), self.assertRaises(node.PolicyRejected):
                self.receive(self.message(action, {}))
        self.assertEqual(self.path.read_bytes(), before)

    def test_old_preferences_cannot_revive_local_pause_or_older_policy_revision(self):
        original = active()
        self.save(original)
        self.session.pause()
        storage._atomic_write(self.path, original)
        self.assertEqual(storage.startup_role(self.path), 'recovery')
        self.assertEqual(self.session.view()['role'], 'recovery')

    def test_old_preferences_cannot_restore_superseded_revision(self):
        original = active()
        self.save(original)
        envelope = node.policy_envelope(node.load_record(original), policy(), 2)
        self.receive(self.message('policy', envelope))
        storage._atomic_write(self.path, original)
        self.assertEqual(storage.startup_role(self.path), 'recovery')

    def test_corrupt_authority_marker_can_recover_locally_without_reviving_old_identity(self):
        original = active()
        self.save(original)
        storage.authority_path(self.path).write_text('{broken')
        self.session.leave(choice='defaults')
        self.assertEqual(storage.startup_role(self.path), 'full')
        recovered = storage.read_document(self.path)
        self.assertNotEqual(recovered['machine_id'], original['machine_id'])
        self.assertEqual(recovered['peers'], [])
        self.assertEqual(len(list(self.path.parent.glob('node-authority.node-recovery-*.json'))), 1)

    def test_safe_parent_recovery_records_all_child_generation_tombstones(self):
        parent = settings()
        parent['machine_id'] = PARENT
        parent['peers'][0]['id'] = HERE
        value = node.begin_parent(parent, HERE, 5, policy(), local_consent=True, supported=[node.CAPABILITY])
        recovered = node.recover_full(value, local_consent=True)
        self.assertEqual(recovered['node_child_revocations'][HERE], 5)

    def test_parent_ack_updates_desired_without_acknowledgement_loop(self):
        parent = settings()
        parent['machine_id'] = PARENT
        parent['peers'][0]['id'] = HERE
        value = node.begin_parent(parent, HERE, 1, policy(), local_consent=True, supported=[node.CAPABILITY])
        self.save(value)
        reply = self.receive(self.message('ack', node.acknowledgement(pending())), HERE)
        self.assertEqual(reply, self.message('ack', node.acknowledgement(pending())))
        self.assertEqual(self.receive(self.message('ack', node.acknowledgement(pending())), HERE), reply)
        self.assertEqual(storage.read_document(self.path)['node_children'][HERE]['status'], 'active')
