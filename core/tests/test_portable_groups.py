"""Portable group secrets stay in the passphrase vault, including interrupted exchanges."""

import base64
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from core import group_crypto, group_runtime, portable_runtime, protocol, receiver
from core.group_store import GroupStore
from core.portable_store import PortableStore
from core.tests import made_up_time


OWN = protocol.id_text(b'a' * 16)


@made_up_time.each_test
class PortableGroupTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.path = self.root / 'group-state.json'
        self.vault = PortableStore(self.root / 'settings.beamer')
        self.vault.unlock('synthetic portable passphrase')
        self.settings = {'schema': 6, 'machine_id': OWN, 'peers': [], 'zones': []}
        self.vault.write(self.settings)
        self.book = receiver.PeerBook(self.vault.read, self.vault.write, threading.RLock())
        self.addCleanup(patch.stopall)
        patch.object(portable_runtime, '_root', self.root).start()
        patch.object(portable_runtime, 'store', self.vault).start()

    def runtime(self, provider=None):
        return group_runtime.GroupRuntime(
            {'id': OWN, 'name': 'Synthetic portable', 'platform': 'windows', 'port': 24820},
            self.path, self.book, lambda *_: True, lambda: None, seed_provider=provider)

    def test_new_portable_group_identity_does_not_need_host_key_store(self):
        def unavailable(*_):
            raise OSError('Synthetic unavailable host key store')
        runtime = self.runtime(unavailable)
        self.assertTrue(runtime.enabled)
        key = runtime.service.identity['key']
        runtime.service.create_group('Synthetic portable group')
        self.vault.lock()
        self.vault.unlock('synthetic portable passphrase')
        restarted = self.runtime(unavailable)
        self.assertTrue(restarted.enabled)
        self.assertEqual(key, restarted.service.identity['key'])
        self.assertEqual(1, len(restarted.service.state['groups']))

    def test_interrupted_exchange_and_permissions_never_leave_plaintext_sidecars(self):
        runtime = self.runtime(lambda *_: b's' * 32)
        self.assertTrue(runtime.enabled)
        secret, share, nonce = group_crypto.new_ephemeral()
        state = runtime.store.load()
        state['transactions']['synthetic'] = {
            'secret': base64.b64encode(secret).decode('ascii'),
            'transcript': {'answer': {'share': share, 'nonce': nonce}},
        }
        runtime.store.save(state)
        runtime.permissions.save({'synthetic-peer': {'send': True, 'allow_drive': False}})
        for file in self.root.iterdir():
            contents = file.read_bytes()
            self.assertNotIn(state['transactions']['synthetic']['secret'].encode(), contents)
            self.assertNotIn(b'synthetic-peer', contents)
        self.assertEqual([self.vault.path], list(self.root.iterdir()))
        self.assertEqual(self.settings, self.vault.read())
        self.vault.write({**self.settings, 'name': 'Changed setting'})
        self.vault.lock()
        self.vault.unlock('synthetic portable passphrase')
        self.assertEqual(state, runtime.store.load())
        self.assertEqual({'synthetic-peer': {'send': True, 'allow_drive': False}}, runtime.permissions.load())

    def test_legacy_plaintext_journal_migrates_only_after_successful_vault_write(self):
        seed = b's' * 32
        legacy = {'protected_id': OWN, 'protected_key': group_crypto.public_key(seed),
                  'identity': {'id': OWN, 'key': group_crypto.public_key(seed)}}
        GroupStore(self.path).save(legacy)
        permissions = self.path.with_name('group-permissions.json')
        GroupStore(permissions).save({'synthetic-peer': {'send': False}})
        before = self.path.read_bytes()
        with patch.object(self.vault, '_save', side_effect=OSError('Synthetic failed vault write')):
            self.assertFalse(self.runtime(lambda *_: seed).enabled)
        self.assertEqual(before, self.path.read_bytes())
        runtime = self.runtime(lambda *_: seed)
        self.assertTrue(runtime.enabled)
        self.assertEqual(legacy['protected_key'], runtime.service.identity['key'])
        self.assertFalse(self.path.exists())
        self.assertFalse(permissions.exists())
        self.assertEqual({'synthetic-peer': {'send': False}}, runtime.permissions.load())

    def test_locked_vault_cannot_fall_back_to_plaintext_group_state(self):
        GroupStore(self.path).save({'synthetic': 'retained'})
        before = self.path.read_bytes()
        self.vault.lock()
        runtime = self.runtime(lambda *_: b's' * 32)
        self.assertFalse(runtime.enabled)
        self.assertEqual(before, self.path.read_bytes())

    def test_migration_retires_host_decryptable_identity_only_after_vault_commit(self):
        seed = b's' * 32
        GroupStore(self.path).save({'protected_id': OWN, 'protected_key': group_crypto.public_key(seed)})
        identity = self.path.with_name('group-identity.dpapi')
        identity.write_bytes(b'synthetic host-decryptable identity')
        runtime = self.runtime(lambda *_: seed)
        self.assertTrue(runtime.enabled)
        self.assertFalse(identity.exists())
        self.vault.lock()
        self.vault.unlock('synthetic portable passphrase')
        with patch('core.group_runtime.protected_seed', side_effect=OSError('Host unavailable')):
            restarted = self.runtime()
            # Linux reads the host seed on a background thread; wait for it while the host stays unavailable.
            deadline = time.monotonic() + 5
            while restarted._seed_pending and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(restarted.enabled)

    def test_group_journal_keeps_its_size_budget_without_consuming_settings_budget(self):
        state = {'protected_id': OWN, 'protected_key': group_crypto.public_key(b's' * 32),
                 'synthetic_history': 'x' * (2 * 1024 * 1024)}
        GroupStore(self.path).save(state)
        runtime = self.runtime(lambda *_: b's' * 32)
        self.assertTrue(runtime.enabled)
        settings = {**self.settings, 'synthetic_setting': 'y' * (900 * 1024)}
        self.vault.write(settings)
        self.vault.lock()
        self.vault.unlock('synthetic portable passphrase')
        self.assertEqual(settings, self.vault.read())
        self.assertEqual(state['synthetic_history'], runtime.store.load()['synthetic_history'])

    @unittest.skipIf(os.name == 'nt', 'POSIX directory durability')
    def test_failed_directory_sync_keeps_legacy_journal_for_retry(self):
        GroupStore(self.path).save({'protected_id': OWN, 'protected_key': group_crypto.public_key(b's' * 32)})
        before = self.path.read_bytes()
        real_fsync = os.fsync

        def fail_directory(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError('Synthetic directory sync failure')
            return real_fsync(fd)

        with patch('core.portable_store.os.fsync', side_effect=fail_directory):
            self.assertFalse(self.runtime(lambda *_: b's' * 32).enabled)
        self.assertEqual(before, self.path.read_bytes())


if __name__ == '__main__':
    unittest.main()
