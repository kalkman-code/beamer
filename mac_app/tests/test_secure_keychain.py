import ctypes
import sys
import unittest
from unittest import mock

from tests import tcc_guard


class Item(ctypes.Structure):
    pass


@unittest.skipUnless(sys.platform == "darwin", "macOS Security framework")
class KeychainReplacementTests(unittest.TestCase):
    def setUp(self):
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup)
        from core import secure_key_store
        self.store = secure_key_store
        self.security, self.core = mock.MagicMock(), mock.MagicMock()
        self.found, self.deleted = 0, 0
        self.security.SecKeychainGetUserInteractionAllowed.side_effect = self.allowed
        self.security.SecKeychainSetUserInteractionAllowed.return_value = 0
        self.security.SecKeychainFindGenericPassword.side_effect = self.find
        self.security.SecKeychainItemDelete.side_effect = lambda item: self.deleted
        self.enterContext(mock.patch.object(
            ctypes, "CDLL", side_effect=lambda path: self.security if "Security" in path else self.core))

    def allowed(self, pointer):
        pointer._obj.value = True
        return 0

    def find(self, *arguments):
        self.asked = arguments
        if self.found == 0:
            arguments[-1]._obj.value = 41
        return self.found

    def settings(self):
        return [call.args[0] for call in self.security.SecKeychainSetUserInteractionAllowed.call_args_list]

    def test_deletes_only_the_named_item_without_ever_asking(self):
        self.store._mac_forget(b"service", b"account")
        self.assertEqual((self.asked[2], self.asked[4]), (b"service", b"account"))
        self.security.SecKeychainItemDelete.assert_called_once()
        self.core.CFRelease.assert_called_once()
        self.assertEqual(self.settings(), [False, True])

    def test_a_missing_item_is_already_forgotten(self):
        self.found = -25300
        self.store._mac_forget(b"service", b"account")
        self.security.SecKeychainItemDelete.assert_not_called()
        self.assertEqual(self.settings(), [False, True])

    def test_a_locked_keychain_or_refused_deletion_is_an_error(self):
        for self.found, self.deleted in ((-25308, 0), (0, -25293)):
            with self.assertRaises(self.store.StoreUnavailable):
                self.store._mac_forget(b"service", b"account")


if __name__ == "__main__":
    unittest.main()
