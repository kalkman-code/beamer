"""Administrator enrolment and encrypted trust storage use synthetic keys only."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.tests.responder_harness import B, HERE, entry
from core import protocol, feature_flags
if sys.platform == "win32":
    import secure_worker as worker
else:
    worker = None


@unittest.skipUnless(sys.platform == "win32", "Windows secure desktop worker tests")
class EnrolmentTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", True))
        self.source = {"machine_id": protocol.id_text(HERE), "name": "Test PC", "peers": [entry(B, "Peer")]}
        self.peer = protocol.id_text(B)

    def test_machine_dpapi_round_trip_and_tampering(self):
        clear = b"synthetic pairing material"
        encrypted = worker.protect(clear)
        self.assertNotIn(clear, encrypted)
        self.assertEqual(worker.unprotect(encrypted), clear)
        changed = encrypted[:-1] + bytes([encrypted[-1] ^ 1])
        with self.assertRaises(OSError):
            worker.unprotect(changed)

    def test_worker_refuses_to_run_from_user_writable_source_checkout(self):
        with self.assertRaises(PermissionError):
            worker.require_installed_binary()

    def test_service_keys_persist_with_native_dpapi_and_the_last_removal_deletes_them(self):
        import secure_service_keys as keys
        import secure_store_acl
        from core.secure_grants import Grant, Pair
        from core.tests.responder_harness import C
        other = entry(C, "Second Mac")
        with tempfile.TemporaryDirectory(prefix="q17-native-dpapi-") as directory:
            folder = Path(directory)
            source = folder / "settings.json"
            self.source["peers"].append(other)
            source.write_text(json.dumps(self.source))
            pairing_before = source.read_bytes()
            with patch.object(worker, "require_installed_binary"), \
                    patch.object(worker, "state_directory", return_value=folder), \
                    patch.object(worker.shell32, "IsUserAnAdmin", return_value=True), \
                    patch.object(secure_store_acl, "protect_file"), \
                    patch.object(secure_store_acl, "require_protected_acl"):
                for ident in (self.peer, other["id"]):
                    grant = Grant.issue(Pair.at_pc(self.source, ident))
                    keys.ProtectedApproval(source, ident).commit(grant)
                    encrypted = (folder / "grants.dat").read_bytes()
                    self.assertNotIn(grant.key, encrypted)
                    self.assertNotIn(grant.token.encode(), encrypted)
                self.assertEqual(keys.revoke(self.peer), [other["id"]])
                self.assertEqual(keys.retire_legacy(), {"kept": [other["id"]], "retired": []})
                self.assertEqual(keys.revoke(other["id"]), [])
                self.assertFalse((folder / "grants.dat").exists())
                self.assertEqual(source.read_bytes(), pairing_before)

    def test_a_store_sealed_elsewhere_is_removed_and_nobody_is_kept(self):
        import secure_service_keys as keys
        import secure_store_acl
        with tempfile.TemporaryDirectory(prefix="q17-native-dpapi-") as directory:
            (Path(directory) / "grants.dat").write_bytes(b"sealed on another computer")
            with patch.object(worker, "require_installed_binary"), \
                    patch.object(worker, "state_directory", return_value=Path(directory)), \
                    patch.object(worker.shell32, "IsUserAnAdmin", return_value=True), \
                    patch.object(secure_store_acl, "require_protected_acl"):
                self.assertEqual(keys.retire_legacy(), {"kept": [], "retired": []})
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
