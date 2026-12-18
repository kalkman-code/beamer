"""Secure worker grant and lifecycle policy with synthetic data and inert native seams."""
import ctypes as c
import copy
import importlib
import json
import io
from contextlib import redirect_stdout
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from core import protocol, feature_flags

from tests import test_secure_worker as fixture


with patch.object(c, "WinDLL", side_effect=lambda *args, **kwargs: Mock(), create=True), \
        patch.object(c, "WINFUNCTYPE", c.CFUNCTYPE, create=True):
    worker = importlib.import_module("secure_worker")
    service = importlib.import_module("secure_service_host")
    acl = importlib.import_module("secure_store_acl")


class SecureWorkerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(fixture, "worker", worker))
        self.enterContext(patch.object(worker, "known_folder", return_value=Path.cwd() / "synthetic-program-files"))
        fixture.EnrolmentTests.setUp(self)

    def test_secure_identity_uses_the_app_config_version(self):
        from app_config import PROFILE_APP_VERSION

        version_file = Path(worker.__file__).resolve().parents[1] / "VERSION"
        source_version = version_file.read_text(encoding="utf-8").strip()
        grant = worker.make_grant(self.source, Path.cwd() / "synthetic-settings.json", [self.peer])
        with patch.object(worker, "read_grant", return_value=grant), \
                patch.object(worker, "require_plain_path", side_effect=lambda path: path), \
                patch.object(worker, "read_json", return_value=self.source):
            app = worker.load_policy().identity()["app"]
            self.assertEqual(app, PROFILE_APP_VERSION)
            self.assertEqual(app, source_version)

        with patch.object(worker, "PROFILE_APP_VERSION", "1.6.2"), \
                patch.object(worker, "read_grant", return_value=grant), \
                patch.object(worker, "require_plain_path", side_effect=lambda path: path), \
                patch.object(worker, "read_json", return_value=self.source):
            self.assertEqual(worker.load_policy().identity()["app"], "1.6.2")

    def test_missing_and_empty_bundled_version_report_unknown(self):
        for contents in (None, "", " \n"):
            with self.subTest(contents=contents), tempfile.TemporaryDirectory() as bundle:
                if contents is not None:
                    (Path(bundle) / "VERSION").write_text(contents, encoding="utf-8")
                with patch.object(sys, "_MEIPASS", bundle, create=True), \
                        patch.object(c, "WinDLL", side_effect=lambda *args, **kwargs: Mock(), create=True):
                    loaded_worker = runpy.run_path(worker.__file__)
                self.assertEqual(loaded_worker["PROFILE_APP_VERSION"], "unknown")

    def test_secure_worker_import_closure_excludes_tray_and_platform_modules(self):
        probe = """
import ctypes
import sys
from unittest.mock import Mock, patch

if sys.platform == 'win32':
    import secure_worker
else:
    with (
        patch.object(ctypes, 'WinDLL', side_effect=lambda *args, **kwargs: Mock(), create=True),
        patch.object(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, create=True),
    ):
        import secure_worker

unexpected = {'app_config', 'platform_parts', 'kvm_bridge_win', 'capture_win'} & sys.modules.keys()
if unexpected:
    raise AssertionError(sorted(unexpected))
"""
        result = subprocess.run([sys.executable, "-B", "-c", probe],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    test_empty_unknown_disabled_and_mobile_selection_rejected = fixture.EnrolmentTests.test_empty_unknown_disabled_and_mobile_selection_rejected
    test_worker_refuses_to_run_from_user_writable_source_checkout = fixture.EnrolmentTests.test_worker_refuses_to_run_from_user_writable_source_checkout

    def test_firewall_scope_reads_protected_grants_without_exposing_tokens(self):
        grant = worker.make_grant(self.source, Path.cwd() / "synthetic-settings.json", [self.peer])
        output = io.StringIO()
        with patch.object(worker, "require_installed_binary"), \
                patch.object(worker.shell32, "IsUserAnAdmin", return_value=True), \
                patch.object(worker, "require_plain_path", side_effect=lambda path: path), \
                patch.object(worker, "read_json", return_value=self.source), \
                patch.object(worker, "read_grant", return_value=grant), redirect_stdout(output):
            self.assertEqual(worker.main(["--firewall-scope"]), 0)
        self.assertEqual(json.loads(output.getvalue()), {
            "source_settings": grant["source_settings"], "peer_ids": [self.peer], "granted_ids": [self.peer]})
        self.assertNotIn(grant["peers"][0]["token"], output.getvalue())

    def test_firewall_scope_ignores_dormant_pins_during_other_peer_changes(self):
        from core.tests.responder_harness import C, D, entry
        source_path = Path.cwd() / "synthetic-settings.json"
        self.source["peers"].append(entry(C, "Second peer"))
        grant = worker.make_grant(self.source, source_path, [self.peer, protocol.id_text(C)])
        # Removing A from ordinary pairing must not break approval of D or revocation of C.
        self.source["peers"] = [entry(C, "Second peer"), entry(D, "New peer")]
        grant = worker.update_grants(grant, self.source, source_path, [protocol.id_text(D)], approve=True)
        with patch.object(worker, "read_grant", side_effect=lambda: grant), \
                patch.object(worker, "require_plain_path", side_effect=lambda path: path), \
                patch.object(worker, "read_json", side_effect=lambda path: self.source):
            self.assertEqual(worker.firewall_scope()["peer_ids"], [protocol.id_text(C), protocol.id_text(D)])
            grant = worker.update_grants(grant, None, None, [protocol.id_text(C)], approve=False)
            self.assertEqual(worker.firewall_scope()["peer_ids"], [protocol.id_text(D)])
            self.source["peers"] = []
            self.assertEqual(worker.firewall_scope()["peer_ids"], [])
            # An upgrade restores the approval list from every pin, dormant ones included.
            self.assertEqual(worker.firewall_scope()["granted_ids"], [self.peer, protocol.id_text(D)])

    def test_firewall_scope_requires_enabled_installed_admin_worker(self):
        with patch.object(worker, "require_installed_binary"), \
                patch.object(worker.shell32, "IsUserAnAdmin", return_value=False), \
                patch.object(worker, "read_grant") as read:
            self.assertEqual(worker.main(["--firewall-scope"]), 1)
            read.assert_not_called()
        with patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False), \
                patch.object(worker, "read_grant") as read:
            self.assertEqual(worker.main(["--firewall-scope"]), 1)
            read.assert_not_called()

    def test_disabled_worker_never_reaches_privileged_dependencies(self):
        with patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False):
            dependencies = [self.enterContext(patch.object(module, name)) for module, name in (
                (service, "is_system"), (service, "open_worker_stop_event"),
                (worker, "require_installed_binary"), (worker, "load_policy"),
                (worker, "create_receiver"), (worker.native, "current_session"),
                (worker.native, "SecureInjector"))]
            with self.assertRaises(PermissionError):
                worker.run_worker("synthetic-stop")
            for dependency in dependencies:
                dependency.assert_not_called()

    def test_disabled_service_entry_does_not_register_with_scm(self):
        with patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False), \
                patch.object(worker, "require_installed_binary") as installed, \
                patch.object(service, "run_service", return_value=0) as start:
            self.assertEqual(worker.main(["--service"]), 1)
            installed.assert_not_called()
            start.assert_not_called()

    def test_activation_query_and_load_check_never_touch_privileged_state(self):
        with patch.object(worker, "require_installed_binary") as installed, \
                patch.object(worker, "read_grant") as read, \
                patch.object(service, "run_service") as start:
            for value, expected in ((False, 1), (True, 0), (1, 1), (None, 1)):
                with self.subTest(value=value), patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", value):
                    self.assertEqual(worker.main(["--can-start"]), expected)
                    self.assertEqual(worker.main(["--check"]), 0)
            installed.assert_not_called()
            read.assert_not_called()
            start.assert_not_called()

    def test_disabled_enrolment_and_approval_do_not_access_pairing_or_storage(self):
        with patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False):
            dependencies = [self.enterContext(patch.object(worker, name)) for name in (
                "require_installed_binary", "require_plain_path", "read_grant", "read_json", "write_grant")]
            for operation in (lambda: worker.enrol(Path("synthetic-settings.json"), [self.peer]),
                              lambda: worker.change_grants(Path("synthetic-settings.json"), [self.peer], approve=True)):
                with self.assertRaises(PermissionError):
                    operation()
            for dependency in dependencies:
                dependency.assert_not_called()

    def test_grants_contain_only_selected_permissions_without_modifying_pairing(self):
        before = copy.deepcopy(self.source)
        grant = worker.make_grant(self.source, Path.cwd() / "synthetic-settings.json", [self.peer])
        self.assertEqual(self.source, before)
        self.assertEqual([peer["id"] for peer in grant["peers"]], [self.peer])
        self.assertEqual(set(grant["peers"][0]), {"id", "token", "platform", "allow_drive", "in_use"})

    def test_dpapi_boundary_uses_machine_scope_and_wipes_temporary_buffers(self):
        output = c.create_string_buffer(b"encrypted synthetic bytes")
        observed = []
        def encrypt(source, description, entropy, reserved, prompt, flags, target):
            observed.append((source._obj.data, source._obj.size, flags))
            target._obj.data = c.cast(output, c.POINTER(c.c_ubyte))
            target._obj.size = len(output) - 1
            return 1
        with patch.object(worker.crypt32, "CryptProtectData", side_effect=encrypt), \
                patch.object(worker.native.k32, "LocalFree") as free:
            self.assertEqual(worker.protect(b"synthetic cleartext"), b"encrypted synthetic bytes")
        self.assertEqual(observed[0][2], 5)
        self.assertEqual(c.string_at(observed[0][0], observed[0][1]), b"\0" * observed[0][1])
        self.assertEqual(output.raw, b"\0" * len(output))
        free.assert_called_once()
        for value in (b"", "not bytes", b"x" * (worker.MAX_STORE_BYTES + 1)):
            with self.assertRaises(ValueError):
                worker.protect(value)

    def test_enrolment_replaces_only_synthetic_grant_after_all_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.object(worker, "require_installed_binary"), \
                    patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(worker, "state_directory", return_value=folder), \
                    patch.object(worker, "read_json", return_value=self.source), \
                    patch.object(worker.shell32, "IsUserAnAdmin", return_value=1), \
                    patch.object(acl, "require_protected_acl"), \
                    patch.object(worker, "protect", return_value=b"synthetic encrypted bytes"):
                worker.enrol(folder / "settings.json", [self.peer])
            self.assertEqual((folder / "grants.dat").read_bytes(), b"synthetic encrypted bytes")
            self.assertEqual([path.name for path in folder.iterdir()], ["grants.dat"])

    def test_failed_atomic_replace_preserves_old_grant_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "grants.dat").write_bytes(b"previous synthetic grant")
            with patch.object(worker, "require_installed_binary"), \
                    patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(worker, "state_directory", return_value=folder), \
                    patch.object(worker, "read_json", return_value=self.source), \
                    patch.object(worker.shell32, "IsUserAnAdmin", return_value=1), \
                    patch.object(acl, "require_protected_acl"), \
                    patch.object(worker, "protect", return_value=b"replacement"), \
                    patch.object(worker.os, "replace", side_effect=OSError("refused")):
                with self.assertRaises(OSError):
                    worker.enrol(folder / "settings.json", [self.peer])
            self.assertEqual((folder / "grants.dat").read_bytes(), b"previous synthetic grant")
            self.assertEqual([path.name for path in folder.iterdir()], ["grants.dat"])

    def test_policy_reload_checks_acl_and_reloads_source_when_it_changes(self):
        from core import secure_desktop
        stamp = [1]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "settings.json"
            grant = worker.make_grant(self.source, source, [self.peer])
            (folder / "grants.dat").write_bytes(b"synthetic ciphertext")
            with patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(worker, "state_directory", return_value=folder), \
                    patch.object(acl, "require_protected_acl") as inspect, \
                    patch.object(worker, "unprotect", return_value=json.dumps(grant).encode()), \
                    patch.object(worker, "source_stamp", side_effect=lambda path: stamp[0]), \
                    patch.object(secure_desktop, "SOURCE_RECHECK_SECONDS", 0), \
                    patch.object(worker, "read_json", side_effect=lambda path: copy.deepcopy(self.source)) as read_source:
                policy = worker.load_policy()
                self.assertEqual(read_source.call_count, 1)  # this PC's name, at start
                for _ in range(20):
                    self.assertEqual([entry["id"] for entry in policy.peers()], [self.peer])
                self.assertEqual(read_source.call_count, 1)
                self.source["peers"][0]["allow_drive"] = False
                stamp[0] = 2
                self.assertEqual(policy.peers(), [])
                self.assertEqual(read_source.call_count, 2)
            self.assertEqual(inspect.call_count, 2)

    def test_the_secure_listener_answers_with_this_pcs_own_name(self):
        with patch.object(worker.socket, "gethostname", return_value="EDISON.lan"):
            self.assertEqual(worker.own_name({"name": ""}), "EDISON")
            self.assertEqual(worker.own_name({}), "EDISON")
            self.assertEqual(worker.own_name({"name": "Studio PC"}), "Studio PC")
            self.assertEqual(worker.make_grant(self.source, Path.cwd() / "synthetic-settings.json",
                                               [self.peer])["name"], worker.own_name(self.source))
        with patch.object(worker.socket, "gethostname", return_value=""):
            self.assertEqual(worker.own_name({}), "Windows")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            grant = dict(worker.make_grant(self.source, folder / "settings.json", [self.peer]), name="Windows")
            with patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(worker, "read_grant", return_value=grant), \
                    patch.object(worker, "source_stamp", return_value=1), \
                    patch.object(worker, "read_json", return_value={**self.source, "name": "Edison"}):
                self.assertEqual(worker.load_policy().identity()["name"], "Edison")
            with patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(worker, "read_grant", return_value=grant), \
                    patch.object(worker, "source_stamp", side_effect=OSError("synthetic")):
                self.assertEqual(worker.load_policy().identity()["name"], "Windows")

    def test_source_stamp_follows_the_file_and_its_path_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text("{}")
            with patch.object(worker, "require_plain_path", side_effect=Path) as checked:
                first = worker.source_stamp(path)
                checked.assert_called_once_with(path)
                path.write_text('{"changed": true}')
                self.assertNotEqual(worker.source_stamp(path), first)
            with patch.object(worker, "require_plain_path", side_effect=PermissionError("reparse")):
                with self.assertRaises(PermissionError):
                    worker.source_stamp(path)

    def test_worker_releases_resources_when_receiver_fails(self):
        stop, receiver, injector = Mock(), Mock(), Mock()
        stop.is_set.return_value = False
        receiver.peers_changed.side_effect = RuntimeError("receiver stopped")
        with patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", True), \
                patch.object(service, "is_system", return_value=True), \
                patch.object(service, "open_worker_stop_event", return_value=stop), \
                patch.object(worker, "require_installed_binary"), \
                patch.object(worker.native, "current_session", return_value=1), \
                patch.object(worker.native, "active_console_session", return_value=1), \
                patch.object(worker.native, "desktop_name", return_value="Winlogon"), \
                patch.object(worker.native, "SecureInjector", return_value=injector), \
                patch.object(worker, "load_policy", return_value=Mock()), \
                patch.object(worker, "create_receiver", return_value=receiver):
            with self.assertRaises(RuntimeError):
                worker.run_worker("synthetic-stop")
        receiver.start.assert_called_once_with(worker.native.SECURE_PORT)
        receiver.stop.assert_called_once()
        injector.release_all.assert_called_once()
        stop.close.assert_called_once()

    def test_individual_approval_preserves_other_pins_and_revocation_preserves_pairing(self):
        from core.tests.responder_harness import C, entry
        other = entry(C, "Other Mac")
        self.source["peers"].append(other)
        before = copy.deepcopy(self.source)
        first = worker.make_grant(self.source, Path.cwd() / "settings.json", [self.peer])
        result = worker.update_grants(first, self.source, Path.cwd() / "settings.json", [other["id"]], approve=True)
        self.assertEqual(result["peers"][0], first["peers"][0])
        self.assertEqual([p["id"] for p in result["peers"]], [self.peer, other["id"]])
        removed = worker.update_grants(result, None, None, [self.peer], approve=False)
        self.assertEqual([p["id"] for p in removed["peers"]], [other["id"]])
        self.assertIsNone(worker.update_grants(removed, None, None, [other["id"]], approve=False))
        self.assertEqual(self.source, before)

    def test_approval_never_refreshes_an_existing_peers_rotated_token(self):
        from core.tests.responder_harness import C, entry
        other = entry(C, "Other Mac")
        first = worker.make_grant(self.source, Path.cwd() / "settings.json", [self.peer])
        self.source["peers"][0]["token"] = protocol.id_text(bytes(range(70, 102)))
        self.source["peers"].append(other)
        result = worker.update_grants(first, self.source, Path.cwd() / "settings.json", [other["id"]], approve=True)
        self.assertEqual(result["peers"][0]["token"], first["peers"][0]["token"])
        policy = worker.GrantPolicy(result, lambda: self.source,
                                    app_version=worker.PROFILE_APP_VERSION)
        self.assertEqual([p["id"] for p in policy.peers()], [other["id"]])

    def test_approval_refuses_a_different_source_or_machine_and_invalid_ids(self):
        first = worker.make_grant(self.source, Path.cwd() / "settings.json", [self.peer])
        for path, machine in ((Path.cwd() / "other.json", first["machine_id"]),
                              (Path.cwd() / "settings.json", protocol.id_text(bytes(range(80, 96))))):
            source = {**self.source, "machine_id": machine}
            with self.assertRaises(ValueError):
                worker.update_grants(first, source, path, [self.peer], approve=True)
        for ids in ([], ["invalid"], [self.peer, self.peer]):
            with self.assertRaises(ValueError):
                worker.update_grants(first, None, None, ids, approve=False)

    def test_revoke_last_grant_deletes_only_protected_store_without_reading_pairing(self):
        first = worker.make_grant(self.source, Path.cwd() / "settings.json", [self.peer])
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "grants.dat").write_bytes(b"synthetic ciphertext")
            with patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False), \
                    patch.object(worker, "require_installed_binary"), \
                    patch.object(worker.shell32, "IsUserAnAdmin", return_value=True), \
                    patch.object(worker, "read_grant", return_value=first), \
                    patch.object(worker, "read_json") as read, \
                    patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(worker, "state_directory", return_value=folder), \
                    patch.object(acl, "require_protected_acl"):
                self.assertEqual(worker.change_grants(None, [self.peer], approve=False), [])
                read.assert_not_called()
            self.assertEqual(list(folder.iterdir()), [])

    def test_corrupt_previous_store_and_non_admin_never_write_grants(self):
        for admin, error in ((False, None), (True, ValueError("synthetic invalid store"))):
            with patch.object(worker, "require_installed_binary"), \
                    patch.object(worker.shell32, "IsUserAnAdmin", return_value=admin), \
                    patch.object(worker, "read_grant", side_effect=error) as read, \
                    patch.object(worker, "write_grant") as write:
                with self.assertRaises((PermissionError, ValueError)):
                    worker.change_grants(None, [self.peer], approve=False)
                write.assert_not_called()
                if not admin:
                    read.assert_not_called()

    def test_wrong_identity_or_console_never_starts_receiver(self):
        for system, session, console in ((False, 1, 1), (True, 0, 0), (True, 1, 2)):
            with self.subTest(system=system, session=session, console=console), \
                    patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", True), \
                    patch.object(service, "is_system", return_value=system), \
                    patch.object(worker, "require_installed_binary"), \
                    patch.object(worker.native, "current_session", return_value=session), \
                    patch.object(worker.native, "active_console_session", return_value=console), \
                    patch.object(worker, "create_receiver") as create:
                with self.assertRaises(PermissionError):
                    worker.run_worker("synthetic-stop")
                create.assert_not_called()

    def test_write_grant_protects_temporary_file_before_replacing_grants_dat(self):
        grant = worker.make_grant(self.source, Path.cwd() / "synthetic-settings.json", [self.peer])
        events = []
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            real_replace = worker.os.replace

            def record_protect(path):
                events.append(("protect", Path(path).parent, Path(path).name))

            def record_replace(src, dst):
                events.append(("replace", Path(src).name, Path(dst).name))
                return real_replace(src, dst)

            with patch.object(worker, "state_directory", return_value=folder), \
                    patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(worker, "protect", return_value=b"synthetic ciphertext"), \
                    patch.object(acl, "require_protected_acl"), \
                    patch.object(acl, "protect_file", side_effect=record_protect), \
                    patch.object(worker.os, "replace", side_effect=record_replace):
                worker.write_grant(grant)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[0][0], "protect")
            self.assertEqual(events[0][1], folder)
            self.assertEqual(events[1], ("replace", events[0][2], "grants.dat"))
            self.assertEqual((folder / "grants.dat").read_bytes(), b"synthetic ciphertext")
