from dataclasses import replace
import sys
import unittest
from unittest import mock

from core import group_store, protocol, secure_key_store
from core.secure_grants import Grant, Pair
from core.secure_key_store import DriverStore, StoreUnavailable
from core.tests.responder_harness import B, C
from core.tests.test_secure_desktop import source


class DriverStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = DriverStore()
        self.pair = Pair.at_pc(source(), protocol.id_text(B))

    def test_keys_are_bound_to_the_pair_and_cannot_move_between_records(self):
        other = replace(self.pair, driver=protocol.id_text(C))
        grant = Grant.issue(self.pair)
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(secure_key_store, "_keychain") as backend:
            self.store.save(grant)
            _, slot, value = backend.call_args.args
            backend.return_value = value
            self.assertEqual(self.store.load(self.pair), grant)
            with self.assertRaises(StoreUnavailable):
                self.store.load(other)
            self.assertNotEqual(backend.call_args.args[1], slot)
            for data in (b"", value + b"x", grant.key, value[:32] + bytes(32), "invalid"):
                backend.return_value = data
                with self.assertRaises(StoreUnavailable):
                    self.store.load(self.pair)
            backend.side_effect = RuntimeError(grant.token)
            with self.assertRaises(StoreUnavailable) as caught:
                self.store.save(grant)
            self.assertNotIn(grant.token, str(caught.exception))
            self.assertTrue(caught.exception.__suppress_context__)

    def test_unsupported_or_wrong_system_never_falls_back(self):
        with mock.patch.object(secure_key_store, "_keychain") as mac, \
                mock.patch.object(secure_key_store, "_dpapi") as windows, \
                mock.patch.object(secure_key_store, "_secret_service") as linux:
            for system in ("unknown", "win32", "linux"):
                with mock.patch.object(sys, "platform", system), self.assertRaises(StoreUnavailable):
                    self.store.load(self.pair)
            mac.assert_not_called()
            windows.assert_not_called()
            linux.assert_not_called()

    def test_dpapi_is_current_user_scoped_and_only_ciphertext_is_persisted(self):
        pair = replace(self.pair, platform="windows")
        grant = Grant.issue(pair)
        registry, crypt = mock.MagicMock(), mock.Mock()
        crypt.CryptProtectData.return_value = b"synthetic-sealed"
        with mock.patch.dict(sys.modules, winreg=registry, win32crypt=crypt), \
                mock.patch.object(sys, "platform", "win32"):
            self.store.save(grant)
            plain, _, entropy, reserved, prompt, flags = crypt.CryptProtectData.call_args.args
            self.assertTrue(plain.endswith(grant.key))
            self.assertEqual((reserved, prompt, flags), (None, None, 1))
            self.assertIs(registry.CreateKeyEx.call_args.args[0], registry.HKEY_CURRENT_USER)
            self.assertEqual(registry.SetValueEx.call_args.args[1:],
                             (entropy.decode("ascii"), 0, registry.REG_BINARY, b"synthetic-sealed"))
            registry.QueryValueEx.return_value = (b"synthetic-sealed", registry.REG_BINARY)
            crypt.CryptUnprotectData.return_value = ("", plain)
            self.assertEqual(self.store.load(pair), grant)
            crypt.CryptUnprotectData.assert_called_once_with(b"synthetic-sealed", entropy, None, None, 1)
            self.store.forget(pair)
            self.assertEqual([call.args[1] for call in registry.DeleteValue.call_args_list],
                             [entropy.decode("ascii"), entropy.decode("ascii") + "-waiting"])
            self.assertIs(registry.OpenKey.call_args.args[0], registry.HKEY_CURRENT_USER)
            registry.OpenKey.side_effect = FileNotFoundError()
            self.assertIsNone(self.store.load(pair))
            self.store.forget(pair)

    def test_dpapi_errors_do_not_overwrite_or_use_unsealed_keys(self):
        pair = replace(self.pair, platform="windows")
        registry, crypt = mock.MagicMock(), mock.Mock()
        crypt.CryptProtectData.side_effect = OSError()
        with mock.patch.dict(sys.modules, winreg=registry, win32crypt=crypt), \
                mock.patch.object(sys, "platform", "win32"):
            with self.assertRaises(StoreUnavailable):
                self.store.save(Grant.issue(pair))
            for blob, kind in ((b"x", registry.REG_SZ), (b"", registry.REG_BINARY),
                               (bytes(4097), registry.REG_BINARY)):
                registry.QueryValueEx.return_value = blob, kind
                with self.assertRaises(StoreUnavailable):
                    self.store.load(pair)
            crypt.CryptUnprotectData.assert_not_called()
            registry.QueryValueEx.return_value = b"bad", registry.REG_BINARY
            crypt.CryptUnprotectData.side_effect = OSError()
            with self.assertRaises(StoreUnavailable):
                self.store.load(pair)
            registry.SetValueEx.assert_not_called()

    def test_secret_service_uses_a_unique_existing_unlocked_collection(self):
        pair = replace(self.pair, platform="linux")
        grant = Grant.issue(pair)
        module, collection, item = mock.Mock(), mock.Mock(), mock.Mock()
        module.Collection.return_value = collection
        collection.is_locked.return_value = item.is_locked.return_value = False
        collection.search_items.return_value = []
        with mock.patch.dict(sys.modules, secretstorage=module), mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(self.store.load(pair))
            collection.create_item.assert_not_called()
            self.store.save(grant)
            _, attrs, blob = collection.create_item.call_args.args
            self.assertEqual(attrs["purpose"], "secure-input-v2")
            self.assertNotIn(grant.token, repr(attrs))
            self.assertFalse(collection.create_item.call_args.kwargs["replace"])
            collection.search_items.return_value = [item]
            item.get_secret.return_value = blob
            self.assertEqual(self.store.load(pair), grant)
            self.store.save(Grant.issue(pair))
            item.set_secret.assert_called_once()
            self.store.forget(pair)
            self.assertEqual(item.delete.call_count, 2)
            self.assertEqual([call.args[0]["account"] for call in collection.search_items.call_args_list[-2:]],
                             [attrs["account"], attrs["account"] + "-waiting"])
            module.get_default_collection.assert_not_called()
            self.assertEqual(module.dbus_init.return_value.close.call_count, 6)

    def test_missing_locked_or_ambiguous_secrets_never_create_or_unlock(self):
        pair = replace(self.pair, platform="linux")
        module, collection, item = mock.Mock(), mock.Mock(), mock.Mock()
        module.Collection.return_value = collection
        with mock.patch.dict(sys.modules, secretstorage=module), mock.patch.object(sys, "platform", "linux"):
            for mode in ("locked", "locked_item", "duplicate", "missing"):
                collection.is_locked.return_value = mode == "locked"
                item.is_locked.return_value = mode == "locked_item"
                collection.search_items.return_value = [item, item] if mode == "duplicate" else [item]
                if mode == "missing":
                    module.Collection.side_effect = OSError()
                with self.assertRaises(StoreUnavailable):
                    self.store.save(Grant.issue(pair))
            collection.create_item.assert_not_called()
            collection.unlock.assert_not_called()
            item.set_secret.assert_not_called()
            self.assertEqual(module.dbus_init.return_value.close.call_count, 4)

    def mac(self, status=0, unlocked=True, team="synthetic", frozen=True):
        kept = {}

        def secret(service, account, make=None):
            if (service, account) not in kept and make is not None:
                kept[service, account] = make()
            return kept.get((service, account))

        def forget(service, account):
            if status:
                raise StoreUnavailable()
            kept.pop((service, account), None)

        for patch in (mock.patch.object(sys, "platform", "darwin"),
                      mock.patch.object(sys, "frozen", frozen, create=True),
                      mock.patch.object(group_store, "mac_signing_team", return_value=team),
                      mock.patch.object(group_store, "mac_keychain_unlocked", return_value=unlocked)):
            self.enterContext(patch)
        self.secret = self.enterContext(mock.patch.object(group_store, "mac_secret", side_effect=secret))
        self.forget = self.enterContext(mock.patch.object(secure_key_store, "_mac_forget", side_effect=forget))
        return kept

    def test_mac_keeps_one_replaceable_item_per_pair_in_the_login_keychain(self):
        kept = self.mac()
        self.assertIsNone(self.store.load(self.pair))
        first, second = Grant.issue(self.pair), Grant.issue(self.pair)
        for grant in (first, second):
            self.store.save(grant)
            self.assertEqual(self.store.load(self.pair), grant)
        self.assertEqual([service for service, _ in kept], [b"uk.co.kalkman.beamer.secure-input.v2"])
        self.store.forget(self.pair)
        self.assertEqual(kept, {})
        self.assertIsNone(self.store.load(self.pair))

    def test_a_waiting_key_never_replaces_the_working_one(self):
        kept = self.mac()
        working, waiting = Grant.issue(self.pair), Grant.issue(self.pair)
        self.store.save(working)
        self.store.save(waiting, waiting=True)
        self.assertEqual(len(kept), 2)
        self.assertEqual(self.store.load(self.pair), working)
        self.assertEqual(self.store.load(self.pair, waiting=True), waiting)
        self.store.forget_waiting(self.pair)
        self.assertEqual(self.store.load(self.pair), working)
        self.store.save(waiting, waiting=True)
        self.store.forget(self.pair)
        self.assertEqual(kept, {})

    def test_mac_refuses_without_a_signed_app_an_unlocked_keychain_or_a_clean_replacement(self):
        for options in ({"team": ""}, {"unlocked": False}, {"frozen": False}, {"status": -25308}):
            with self.subTest(options=options):
                kept = self.mac(**options)
                with self.assertRaises(StoreUnavailable):
                    self.store.save(Grant.issue(self.pair))
                self.assertEqual(kept, {})
                self.secret.assert_not_called()


if __name__ == "__main__":
    unittest.main()
