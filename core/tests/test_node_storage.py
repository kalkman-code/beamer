import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import node_storage


class NodeStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'settings.json'

    def test_missing_settings_are_legacy_full_but_unreadable_settings_are_recovery(self):
        self.assertEqual(node_storage.startup_role(self.path), 'full')
        self.path.write_text('{')
        self.assertEqual(node_storage.startup_role(self.path), 'recovery')
        self.assertEqual(self.path.read_text(), '{')

    def test_unknown_role_is_recovery(self):
        self.path.write_text(json.dumps({'node_mode': {'role': 'future', 'schema': 2}}))
        self.assertEqual(node_storage.startup_role(self.path), 'recovery')

    def test_revocations_survive_restore_of_old_preferences(self):
        parent = 'AQEBAQEBAQEBAQEBAQEBAQ'
        node_storage.write_document(self.path, {'node_revocations': {parent: 4}})
        node_storage.write_document(self.path, {'node_revocations': {}})
        self.assertEqual(node_storage.read_document(self.path)['node_revocations'], {parent: 4})

    def test_revocation_is_durable_before_preferences_commit(self):
        parent = 'AQEBAQEBAQEBAQEBAQEBAQ'
        node_storage.write_document(self.path, {'schema': 6})
        original = node_storage._atomic_write

        def fail_preferences(path, value):
            if path == self.path:
                raise OSError('synthetic disk failure')
            return original(path, value)

        with patch.object(node_storage, '_atomic_write', side_effect=fail_preferences):
            with self.assertRaises(OSError):
                node_storage.write_document(self.path, {'node_revocations': {parent: 8}})
        self.assertEqual(node_storage.read_document(self.path)['node_revocations'], {parent: 8})

    def test_corrupt_authority_does_not_erase_revocations(self):
        self.path.write_text('{}')
        node_storage.authority_path(self.path).write_text('{')
        self.assertEqual(node_storage.startup_role(self.path), 'recovery')
        with self.assertRaises(ValueError):
            node_storage.write_document(self.path, {})

    def test_child_and_permission_revocations_survive_preference_rollback(self):
        child = 'AQEBAQEBAQEBAQEBAQEBAQ'
        node_storage.write_document(self.path, {'node_child_revocations': {child: 6},
                                               'node_revoked_permissions': ['input']})
        node_storage._atomic_write(self.path, {})
        restored = node_storage.read_document(self.path)
        self.assertEqual(restored['node_child_revocations'], {child: 6})
        self.assertEqual(restored['node_revoked_permissions'], ['input'])

    def test_only_explicit_local_grant_can_clear_permission_revocation(self):
        node_storage.write_document(self.path, {'node_revoked_permissions': ['input']})
        saved = node_storage.write_document(self.path, {'node_revoked_permissions': []})
        self.assertEqual(saved['node_revoked_permissions'], ['input'])
        node_storage.transaction(self.path, lambda value: {**value, 'node_revoked_permissions': []},
                                 local_grants=['input'])
        self.assertEqual(node_storage.read_document(self.path)['node_revoked_permissions'], [])

    def test_atomic_output_is_private_and_no_temporary_files_remain(self):
        node_storage.write_document(self.path, {'schema': 6})
        if os.name != 'nt':
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(node_storage.read_document(self.path), {'schema': 6})
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ['settings.json'])
