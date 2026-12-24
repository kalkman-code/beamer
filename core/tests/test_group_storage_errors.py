"""Preserve safe keychain failure metadata and show recovery without resetting identity."""
import ctypes
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import group_runtime, group_store, protocol

OWN = protocol.id_text(b'a' * 16)


class GroupStorageErrors(unittest.TestCase):
    def security(self, read_status, save_status=0):
        api = Mock()
        def interaction(pointer):
            pointer._obj.value = True
            return 0
        api.SecKeychainGetUserInteractionAllowed.side_effect = interaction
        api.SecKeychainSetUserInteractionAllowed.return_value = 0
        api.SecKeychainFindGenericPassword.return_value = read_status
        api.SecKeychainAddGenericPassword.return_value = save_status
        return api

    def test_denied_read_preserves_status_restores_interaction_and_never_mints_identity(self):
        for status in (-25293, -25308, -34018):
            api = self.security(status)
            with self.subTest(status=status), patch.object(group_store.ctypes, 'CDLL', return_value=api), \
                    patch.object(group_store.os, 'urandom') as random:
                with self.assertRaises(group_store.ProtectedIdentityError) as raised:
                    group_store._mac_seed('synthetic')
                self.assertEqual((raised.exception.operation, raised.exception.status), ('read', status))
                self.assertNotIn(str(status), str(raised.exception))
                random.assert_not_called()
                api.SecKeychainAddGenericPassword.assert_not_called()
                self.assertEqual(api.SecKeychainSetUserInteractionAllowed.call_args_list[-1].args, (True,))

    def test_denied_save_preserves_status(self):
        api = self.security(-25300, -25293)
        with patch.object(group_store.ctypes, 'CDLL', return_value=api):
            with self.assertRaises(group_store.ProtectedIdentityError) as raised:
                group_store._mac_seed('synthetic')
        self.assertEqual((raised.exception.operation, raised.exception.status), ('save', -25293))
        self.assertEqual(api.SecKeychainSetUserInteractionAllowed.call_args_list[-1].args, (True,))

    def test_successful_read_frees_only_the_returned_content(self):
        api = self.security(0)
        buffer = ctypes.create_string_buffer(b's' * 32)
        def found(_keychain, _service_size, _service, _account_size, _account, length, address, _item):
            length._obj.value = 32
            address._obj.value = ctypes.addressof(buffer)
            return 0
        api.SecKeychainFindGenericPassword.side_effect = found
        with patch.object(group_store.ctypes, 'CDLL', return_value=api):
            self.assertEqual(group_store._mac_seed('synthetic'), b's' * 32)
        api.SecKeychainItemFreeContent.assert_called_once()
        api.SecKeychainAddGenericPassword.assert_not_called()

    def test_overlapping_reads_never_look_up_with_interaction_allowed(self):
        state = {'allowed': True}
        first_inside, first_done = threading.Event(), threading.Event()
        seen, calls = [], []
        api = Mock()

        def get(pointer):
            pointer._obj.value = state['allowed']
            return 0

        def set_allowed(value):
            state['allowed'] = bool(value)
            return 0

        def find(*_arguments):
            seen.append(state['allowed'])
            calls.append(None)
            if len(calls) == 1:
                first_inside.set()
                time.sleep(.3)
            else:
                first_done.wait(1)
            seen.append(state['allowed'])
            return -25293

        api.SecKeychainGetUserInteractionAllowed.side_effect = get
        api.SecKeychainSetUserInteractionAllowed.side_effect = set_allowed
        api.SecKeychainFindGenericPassword.side_effect = find

        def read(done=None):
            try:
                group_store._mac_seed('synthetic')
            except group_store.ProtectedIdentityError:
                pass
            if done is not None:
                done.set()

        with patch.object(group_store.ctypes, 'CDLL', return_value=api):
            first = threading.Thread(target=read, args=(first_done,))
            first.start()
            self.assertTrue(first_inside.wait(2))
            second = threading.Thread(target=read)
            second.start()
            first.join(4)
            second.join(4)
        self.assertEqual(len(calls), 2)
        self.assertEqual(seen, [False] * 4)
        self.assertTrue(state['allowed'])

    def runtime(self, path, provider, service_factory=None):
        return group_runtime.GroupRuntime(dict(id=OWN, name='Synthetic computer', platform='macos', port=24820),
            path, SimpleNamespace(peers=lambda: []), lambda *_: None, lambda: None,
            seed_provider=provider, service_factory=service_factory)

    def test_service_start_failure_does_not_blame_a_successful_journal_write(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'group-state.json'
            service = Mock(side_effect=RuntimeError('synthetic private service detail'))
            runtime = self.runtime(path, lambda *_: b's' * 32, service)
            service.assert_called_once()
            self.assertFalse(runtime.enabled)
            self.assertEqual(runtime.view()['reason'], group_runtime.GROUP_STORAGE_UNAVAILABLE)
            self.assertNotIn('settings folder is writable', runtime.view()['reason'])
            self.assertNotIn('synthetic private service detail', runtime.view()['reason'])
            self.assertEqual(group_store.GroupStore(path).load()['protected_id'], OWN)

    def test_locked_portable_storage_does_not_claim_the_journal_is_unwritable(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(group_runtime.portable_runtime, 'enabled', return_value=True), \
                patch.object(group_runtime.portable_runtime, 'store', None):
            path = Path(folder) / 'group-state.json'
            provider = Mock()
            runtime = self.runtime(path, provider)
            provider.assert_not_called()
            self.assertFalse(runtime.enabled)
            self.assertEqual(runtime.view()['reason'], group_runtime.GROUP_STORAGE_UNAVAILABLE)
            self.assertFalse(path.exists())

    def test_keychain_failure_has_conditional_signed_build_recovery_and_keeps_journal(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'group-state.json'
            path.write_text('{"protected_id":"' + OWN + '"}')
            before = path.read_bytes()
            for status in (-25293, -25308, -34018):
                with self.subTest(status=status):
                    runtime = self.runtime(path, Mock(side_effect=group_store.ProtectedIdentityError('read', status)))
                    self.assertFalse(runtime.enabled)
                    self.assertFalse(runtime.capability_available)
                    reason = runtime.view()['reason']
                    self.assertIn('Keychain Access', reason)
                    self.assertIn('If this started after a test build', reason)
                    self.assertIn('Developer ID signed', reason)
                    self.assertIn('Keep your existing settings', reason)
                    self.assertEqual(before, path.read_bytes())

    def test_bad_journal_is_distinguished_without_reading_keychain_or_leaking_exception(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'group-state.json'
            path.write_text('synthetic invalid journal')
            provider = Mock()
            runtime = self.runtime(path, provider)
            self.assertFalse(runtime.enabled)
            provider.assert_not_called()
            self.assertIn('settings folder is writable', runtime.view()['reason'])
            self.assertNotIn('Developer ID', runtime.view()['reason'])
            self.assertEqual(path.read_text(), 'synthetic invalid journal')
