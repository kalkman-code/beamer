import errno
import json
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import protocol, secure_desktop
from core.secure_approval import DONE, FAILED, View
from core.secure_enrolment import DriverApproval, EnrolmentError, ServiceApproval
from core.secure_grants import Pair
from core.tests.responder_harness import B, C, HERE, TOKENS, entry, token
from core.tests.test_secure_enrolment import MemoryStore, exchange
from tests.test_secure_worker_portable import acl, service, worker
import secure_service_keys as keys


def legacy(settings, path, *idents):
    peers = [{"id": p["id"], "token": p["token"], "platform": p["platform"], "in_use": True, "allow_drive": True}
             for p in settings["peers"] if p["id"] in idents]
    return {"machine_id": settings["machine_id"], "name": "Synthetic PC", "source_settings": str(path), "peers": peers}


class ProtectedApprovalTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = root / "protected"
        self.folder.mkdir()
        self.file = self.folder / "grants.dat"
        self.source = root / "settings.json"
        self.settings = {"machine_id": protocol.id_text(HERE), "name": "Synthetic PC",
                         "peers": [entry(B, "Driver"), entry(C, "Second")]}
        self.source.write_text(json.dumps(self.settings))
        self.driver = protocol.id_text(B)
        self.other = protocol.id_text(C)
        self.store = MemoryStore()
        self.sealed = {}

        def seal(value):
            blob = f"sealed blob {len(self.sealed)}".encode()
            self.sealed[blob] = value
            return blob

        def stub(module, name, **kwargs):
            return self.enterContext(patch.object(module, name, **kwargs))

        stub(worker, "require_plain_path", side_effect=Path)
        stub(worker, "state_directory", return_value=self.folder)
        self.installed = stub(worker, "require_installed_binary")
        self.admin = stub(worker.shell32, "IsUserAnAdmin", return_value=1)
        self.system = stub(service, "is_system", return_value=True)
        self.check = stub(acl, "require_protected_acl")
        self.protect_file = stub(acl, "protect_file")
        stub(worker, "protect", side_effect=seal)
        self.open = stub(worker, "unprotect", side_effect=self.sealed.__getitem__)

    def pending(self, driver):
        approval = keys.ProtectedApproval(self.source, driver)
        pc = ServiceApproval(approval.pair)
        pair = Pair.at_pc(self.settings, driver)
        remote = DriverApproval(pair)
        left, right = pc.offer(), remote.offer()
        pc.select(right)
        remote.select(left)
        exchange(pc, remote)
        self.assertEqual(pc.comparison, remote.comparison)
        pc.confirm(*pc.comparison)
        remote.confirm(*remote.comparison)
        exchange(pc, remote)
        receipt = remote.accept(pc.issue(), self.store)
        self.saved = []
        return (SimpleNamespace(finish=lambda packet: pc.finish(packet, lambda grant: self.saved.append(approval.commit(grant)))),
                receipt, self.store.load(pair, waiting=True))

    def approve(self, driver):
        session, receipt, grant = self.pending(driver)
        session.finish(receipt)
        self.assertIn(driver, self.saved[0])
        return grant

    def test_first_approval_requires_a_protected_directory_and_checks_each_existing_file(self):
        self.check.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            keys.ProtectedApproval(self.source, self.driver)
        self.check.assert_called_once_with(self.folder)

        def folder_only(path):
            if path != self.folder:
                raise PermissionError("Cannot inspect secure store permissions")

        self.check.side_effect = folder_only
        self.approve(self.driver)
        self.assertTrue(self.file.is_file())
        with self.assertRaises(PermissionError):
            keys.ProtectedApproval(self.source, self.driver)
        self.check.assert_called_with(self.file)
        self.open.assert_not_called()

    def test_receipt_is_required_before_the_protected_write(self):
        session, receipt, grant = self.pending(self.driver)
        self.assertFalse(self.file.exists())
        session.finish(receipt)
        self.assertEqual(self.saved, [[self.driver]])
        self.protect_file.assert_called_once()
        self.assertEqual(self.file.read_bytes(), b"sealed blob 0")
        self.assertEqual(self.source.read_text(), json.dumps(self.settings))
        saved = json.loads(self.sealed[self.file.read_bytes()])
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["peers"][0]["service_key"], grant.token)
        self.assertNotIn(TOKENS[B], json.dumps(saved))
        policy = keys.load_policy()
        self.assertTrue(policy.permits(B, protocol.key_id(grant.token), "macos"))
        self.assertFalse(policy.permits(B, protocol.key_id(TOKENS[B]), "macos"))
        self.assertFalse(policy.permits(C, protocol.key_id(grant.token), "macos"))
        self.assertEqual(keys.firewall_scope(), {"source_settings": str(self.source),
                                                 "peer_ids": [self.driver], "granted_ids": [self.driver],
                                                 "granted_pairings": [f"{self.driver} {protocol.key_id(TOKENS[B]).hex()}"]})
        with self.assertRaises(EnrolmentError):
            session.finish(receipt)

    def test_renewal_preserves_other_grants_and_offline_revoke_deletes_the_last(self):
        old = self.approve(self.driver)
        other = self.approve(self.other)
        fresh = self.approve(self.driver)
        policy = keys.load_policy()
        self.assertFalse(policy.permits(B, protocol.key_id(old.token), "macos"))
        self.assertTrue(policy.permits(B, protocol.key_id(fresh.token), "macos"))
        self.assertTrue(policy.permits(C, protocol.key_id(other.token), "macos"))
        self.source.unlink()
        with patch.object(worker, "require_enabled", side_effect=PermissionError), \
                patch.object(worker, "read_json", side_effect=AssertionError):
            self.assertEqual(keys.revoke(self.driver), [self.other])
            self.assertEqual(keys.revoke(self.other), [])
        self.assertFalse(self.file.exists())

    def test_a_revoked_grant_cannot_be_restored_by_an_old_receipt(self):
        self.approve(self.driver)
        pending, receipt, _ = self.pending(self.driver)
        keys.revoke(self.driver)
        with self.assertRaises(ValueError):
            pending.finish(receipt)
        self.assertFalse(self.file.exists())

    def test_pairing_change_and_lost_privilege_abort_the_commit(self):
        changed, receipt, _ = self.pending(self.driver)
        self.settings["peers"][0]["token"] = token(107)
        self.source.write_text(json.dumps(self.settings))
        with self.assertRaises(ValueError):
            changed.finish(receipt)
        second, receipt, _ = self.pending(self.driver)
        self.admin.return_value = 0
        with self.assertRaises(PermissionError):
            second.finish(receipt)
        self.admin.return_value = 1
        with self.assertRaises(EnrolmentError):
            second.finish(receipt)
        self.assertFalse(self.file.exists())

    def test_no_in_place_upgrade_or_legacy_fallback(self):
        worker.write_grant(legacy(self.settings, self.source, self.driver))
        before = self.file.read_bytes()
        for operation in (lambda: keys.ProtectedApproval(self.source, self.driver), keys.load_policy,
                          keys.firewall_scope, lambda: keys.revoke(self.driver)):
            with self.assertRaises(ValueError):
                operation()
        self.assertEqual(self.file.read_bytes(), before)

    def test_legacy_retirement_returns_only_ids_and_never_deletes_new_grants(self):
        worker.write_grant(legacy(self.settings, self.source, self.driver))
        with patch.object(worker, "read_json", side_effect=AssertionError):
            self.assertEqual(keys.retire_legacy(), {"kept": [], "retired": [self.driver]})
            self.assertEqual(keys.retire_legacy(), {"kept": [], "retired": []})
        self.assertFalse(self.file.exists())
        self.approve(self.driver)
        before = self.file.read_bytes()
        self.assertEqual(keys.retire_legacy(), {"kept": [self.driver], "retired": []})
        self.assertEqual(self.file.read_bytes(), before)

    def test_running_policy_expires_on_replacement_deletion_or_acl_loss(self):
        with patch.object(secure_desktop, "SOURCE_RECHECK_SECONDS", 0):
            old = self.approve(self.driver)
            initial = keys.load_policy()
            self.assertTrue(initial.permits(B, protocol.key_id(old.token), "macos"))
            before = self.file.read_bytes()
            renewed = self.approve(self.driver)
            self.assertEqual(initial.peers(), [])
            self.assertEqual(initial.peers(), [])
            changed = keys.load_policy()
            self.assertTrue(changed.permits(B, protocol.key_id(renewed.token), "macos"))
            self.check.side_effect = PermissionError
            self.assertEqual(changed.peers(), [])
            self.check.side_effect = None
            self.assertEqual(changed.peers(), [])
            current = keys.load_policy()
            keys.revoke(self.driver)
            self.assertEqual(current.peers(), [])
            self.file.write_bytes(before)
            self.assertEqual(initial.peers(), [])
            self.assertEqual(current.peers(), [])

    def test_checks_share_the_settings_cache_without_repeated_decryption(self):
        self.approve(self.driver)
        self.open.reset_mock()
        with patch.object(worker, "read_sealed_grant", wraps=worker.read_sealed_grant) as read, \
                patch.object(secure_desktop, "SOURCE_RECHECK_SECONDS", 60):
            policy = keys.load_policy()
            for _ in range(30):
                self.assertEqual([p["id"] for p in policy.peers()], [self.driver])
            self.assertEqual(read.call_count, 2)
        self.open.assert_called_once()

    def test_oversized_or_empty_store_never_reaches_the_unsealer(self):
        for data in (b"", b"x" * (worker.MAX_STORE_BYTES + 1)):
            self.file.write_bytes(data)
            with self.assertRaises(ValueError):
                keys.load_policy()
            self.assertEqual(keys.retire_legacy(), {"kept": [], "retired": []})
            self.assertFalse(self.file.exists())
        self.open.assert_not_called()

    def test_no_privilege_or_installation_stops_before_access(self):
        self.admin.return_value = 0
        self.system.return_value = False
        for operation in (lambda: keys.ProtectedApproval(self.source, self.driver), keys.load_policy,
                          keys.firewall_scope, keys.retire_legacy, lambda: keys.revoke(self.driver)):
            with self.assertRaises(PermissionError):
                operation()
        self.installed.side_effect = PermissionError
        self.admin.return_value = 1
        with self.assertRaises(PermissionError):
            keys.ProtectedApproval(self.source, self.driver)
        self.check.assert_not_called()
        self.open.assert_not_called()

    def test_untrusted_file_blocks_before_unsealing_and_failed_write_keeps_prior_state(self):
        self.approve(self.driver)
        before = self.file.read_bytes()
        self.open.reset_mock()
        self.check.side_effect = [None, PermissionError]
        with self.assertRaises(PermissionError):
            keys.load_policy()
        self.open.assert_not_called()
        self.check.side_effect = None
        pending, receipt, _ = self.pending(self.driver)
        self.protect_file.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            pending.finish(receipt)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.folder.iterdir()), [self.file])

    def test_unpairing_drops_effective_scope_without_readmitting_a_replacement(self):
        self.approve(self.driver)
        self.settings["peers"][0]["token"] = token(107)
        self.source.write_text(json.dumps(self.settings))
        self.assertEqual(keys.load_policy().peers(), [])
        self.assertEqual(keys.firewall_scope(), {"source_settings": str(self.source),
                                                 "peer_ids": [], "granted_ids": [self.driver],
                                                 "granted_pairings": [f"{self.driver} {protocol.key_id(TOKENS[B]).hex()}"]})

    def side(self, outcome):
        made = []

        class Side:
            result = [self.driver]

            def __init__(self, pair, commit):
                made.append(self)
                self.pair, self.commit, self.calls = pair, commit, []

            def start(self):
                self.calls.append("start")

            def cancel(self):
                self.calls.append("cancel")

            def join(self):
                self.calls.append("join")

            def view(self):
                return View(outcome)

        self.enterContext(patch.object(keys, "ServiceSide", Side))
        return made

    def test_the_approval_is_shown_with_the_paired_name_and_reports_only_what_was_saved(self):
        made, shown = self.side(DONE), []
        self.assertEqual(keys.approve(self.source, self.driver, show=lambda *args: shown.append(args)), [self.driver])
        self.assertEqual(shown, [(made[0], "Driver")])
        self.assertEqual(made[0].pair, Pair.at_pc(self.settings, self.driver))
        self.assertEqual(made[0].calls, ["start", "cancel", "join"])

    def test_a_closed_or_failed_screen_is_not_an_approval(self):
        made = self.side(FAILED)
        with self.assertRaises(PermissionError):
            keys.approve(self.source, self.driver, show=lambda *_: None)
        with self.assertRaises(OSError):
            keys.approve(self.source, self.driver, show=lambda *_: (_ for _ in ()).throw(OSError("no desktop")))
        self.assertEqual([side.calls for side in made], [["start", "cancel", "join"]] * 2)
        self.assertFalse(self.file.exists())

    def test_nothing_is_shown_or_opened_without_an_administrator(self):
        made = self.side(DONE)
        self.admin.return_value = 0
        with self.assertRaises(PermissionError):
            keys.approve(self.source, self.driver, show=lambda *_: self.fail("shown"))
        self.assertEqual(made, [])

    def test_from_both_screens_to_a_key_press_and_then_nothing_after_removal(self):
        from functools import partial
        from core import secure_approval
        from core.secure_link import ServiceKeyLink
        from core.tests.responder_harness import FakeDesktop, FakeInjector, Initiator, silent_close, wait_for
        from core.tests.test_link import Side

        side = Side(platform="windows")
        self.settings["peers"][0]["token"] = side.peer()["token"]
        self.source.write_text(json.dumps(self.settings))
        driver_pair = Pair.at_driver(side.identity(), side.peer())
        self.enterContext(patch.object(keys, "ServiceSide", partial(
            secure_approval.ServiceSide, port=0, remote=lambda _host: True)))

        def people(pc, name):
            self.assertEqual(name, "Driver")
            remote = secure_approval.DriverSide(driver_pair, "127.0.0.1", self.store, port=pc.port)
            remote.start()
            for screen in (pc, remote):
                self.assertTrue(wait_for(lambda: screen.view().state == secure_approval.COMPARE))
            self.assertEqual(pc.view().digits, remote.view().digits)
            for screen in (pc, remote):
                screen.approve(screen.view())
            for screen in (pc, remote):
                self.assertTrue(screen.join(5))
                self.assertEqual(screen.view().state, DONE)

        self.assertEqual(keys.approve(self.source, self.driver, show=people), [self.driver])
        self.enterContext(patch.object(secure_desktop, "_remote_source", return_value=True))
        self.enterContext(patch.object(secure_desktop, "SOURCE_RECHECK_SECONDS", 0))
        injector = FakeInjector()
        receiver = secure_desktop.create_receiver(keys.load_policy(), injector=injector, desktop=FakeDesktop(),
                                                  available=lambda: True, status_callback=lambda *_: None)
        receiver.start(0)
        self.addCleanup(receiver.stop)
        self.assertTrue(wait_for(lambda: receiver.listening_port is not None))

        def dial(target, timeout):
            if target[1] != secure_desktop.SECURE_PORT:
                raise ConnectionRefusedError(errno.ECONNREFUSED, "synthetic")
            return socket.create_connection(("127.0.0.1", receiver.listening_port), timeout)

        ordinary = Initiator(SimpleNamespace(port=receiver.listening_port), B)
        self.addCleanup(ordinary.close)
        self.assertTrue(silent_close(ordinary.sock))
        link = ServiceKeyLink(side.peer()["token"], side.book, side.identity, service_keys=self.store,
                              socket_factory=dial, reconnect_seconds=60)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(link.live))
        link.post(protocol.focus_v6(1, HERE))
        self.assertTrue(wait_for(lambda: receiver.owner == B))
        link.send_input(protocol.key_msg("keydown", "shift"))
        self.assertTrue(wait_for(lambda: ("key", "shift", True) in injector.seen()))
        self.assertEqual(keys.revoke(self.driver), [])
        receiver.peers_changed()
        self.assertTrue(wait_for(lambda: ("key", "shift", False) in injector.seen()))
        self.assertTrue(wait_for(lambda: not link.live()))
        self.assertIsNone(receiver.owner)


if __name__ == "__main__":
    unittest.main()
