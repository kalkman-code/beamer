"""Administrator enrolment and encrypted trust storage use synthetic keys only."""

import copy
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

    def test_only_explicitly_selected_paired_desktops_are_granted(self):
        result = worker.make_grant(self.source, Path("C:/test/settings.json"), [self.peer])
        self.assertEqual([p["id"] for p in result["peers"]], [self.peer])
        self.assertEqual(set(result["peers"][0]), {"id", "token", "platform", "allow_drive", "in_use"})
        self.assertEqual(result["machine_id"], protocol.id_text(HERE))

    def test_empty_unknown_disabled_and_mobile_selection_rejected(self):
        for ids, changes in (([], {}), (["unknown"], {}), ([self.peer], {"allow_drive": False}),
                             ([self.peer], {"in_use": 1}), ([self.peer], {"platform": "ios"}),
                             ([self.peer], {"token": "unpaired"})):
            with self.subTest(ids=ids, changes=changes):
                source = copy.deepcopy(self.source)
                source["peers"][0].update(changes)
                with self.assertRaises(ValueError):
                    worker.make_grant(source, Path("C:/test/settings.json"), ids)

    def test_enrolment_does_not_modify_original_pairing(self):
        before = copy.deepcopy(self.source)
        worker.make_grant(self.source, Path("C:/test/settings.json"), [self.peer])
        self.assertEqual(self.source, before)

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

    def test_individual_changes_persist_with_native_dpapi_and_preserve_other_pins(self):
        from core.tests.responder_harness import C
        import secure_store_acl
        other = entry(C, "Second Mac")
        with tempfile.TemporaryDirectory(prefix="q17-native-dpapi-") as directory:
            folder = Path(directory)
            source = folder / "settings.json"
            self.source["peers"].append(other)
            source.write_text(json.dumps(self.source))
            with patch.object(worker, "require_installed_binary"), \
                    patch.object(worker, "state_directory", return_value=folder), \
                    patch.object(worker.shell32, "IsUserAnAdmin", return_value=True), \
                    patch.object(secure_store_acl, "require_protected_acl"):
                self.assertEqual(worker.change_grants(source, [self.peer], approve=True), [self.peer])
                encrypted = (folder / "grants.dat").read_bytes()
                self.assertNotIn(self.source["peers"][0]["token"].encode(), encrypted)
                original_pin = worker.read_grant()["peers"][0]
                self.source["peers"][0]["token"] = protocol.id_text(bytes(range(70, 102)))
                source.write_text(json.dumps(self.source))
                pairing_before = source.read_bytes()
                worker.change_grants(source, [other["id"]], approve=True)
                self.assertEqual(worker.read_grant()["peers"][0], original_pin)
                self.assertEqual([p["id"] for p in worker.load_policy().peers()], [other["id"]])
                self.assertEqual(worker.change_grants(None, [self.peer], approve=False), [other["id"]])
                self.assertEqual(worker.change_grants(None, [other["id"]], approve=False), [])
                self.assertFalse((folder / "grants.dat").exists())
                self.assertEqual(source.read_bytes(), pairing_before)


if __name__ == "__main__":
    unittest.main()
