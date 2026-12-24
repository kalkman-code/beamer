"""Secure worker grant and lifecycle policy with synthetic data and inert native seams."""
import ctypes as c
import copy
import importlib
import json
import io
import os
from contextlib import redirect_stdout
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from core import protocol, feature_flags
from core.secure_grants import Grant, Pair, approve

from tests import test_secure_worker as fixture


with patch.object(c, "WinDLL", side_effect=lambda *args, **kwargs: Mock(), create=True), \
        patch.object(c, "WINFUNCTYPE", c.CFUNCTYPE, create=True):
    worker = importlib.import_module("secure_worker")
    service = importlib.import_module("secure_service_host")
    acl = importlib.import_module("secure_store_acl")
    keys = importlib.import_module("secure_service_keys")


def sealed(settings, path, *idents):
    payload = None
    for ident in idents:
        payload = approve(payload, settings, path, worker.own_name(settings), Grant.issue(Pair.at_pc(settings, ident)))
    return payload


class SecureWorkerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(fixture, "worker", worker))
        self.enterContext(patch.object(worker, "known_folder", return_value=Path.cwd() / "synthetic-program-files"))
        fixture.EnrolmentTests.setUp(self)

    def test_secure_identity_uses_the_app_config_version(self):
        from app_config import PROFILE_APP_VERSION

        version_file = Path(worker.__file__).resolve().parents[1] / "VERSION"
        source_version = version_file.read_text(encoding="utf-8").strip()
        grant = sealed(self.source, Path.cwd() / "synthetic-settings.json", self.peer)
        with patch.object(keys, "_snapshot", return_value=grant), \
                patch.object(worker, "read_sealed_grant", return_value=b"sealed"), \
                patch.object(service, "is_system", return_value=True), \
                patch.object(worker, "require_installed_binary"), \
                patch.object(worker, "require_plain_path", side_effect=lambda path: path), \
                patch.object(worker, "read_json", return_value=self.source):
            app = keys.load_policy().identity()["app"]
            self.assertEqual(app, PROFILE_APP_VERSION)
            self.assertEqual(app, source_version)

        with patch.object(worker, "PROFILE_APP_VERSION", "1.6.2"), \
                patch.object(keys, "_snapshot", return_value=grant), \
                patch.object(worker, "read_sealed_grant", return_value=b"sealed"), \
                patch.object(service, "is_system", return_value=True), \
                patch.object(worker, "require_installed_binary"), \
                patch.object(worker, "require_plain_path", side_effect=lambda path: path), \
                patch.object(worker, "read_json", return_value=self.source):
            self.assertEqual(keys.load_policy().identity()["app"], "1.6.2")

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
    import secure_worker, secure_service_keys, secure_approval_win
else:
    with (
        patch.object(ctypes, 'WinDLL', side_effect=lambda *args, **kwargs: Mock(), create=True),
        patch.object(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, create=True),
    ):
        import secure_worker, secure_service_keys, secure_approval_win

unexpected = {'app_config', 'platform_parts', 'kvm_bridge_win', 'capture_win'} & sys.modules.keys()
if unexpected:
    raise AssertionError(sorted(unexpected))
"""
        root = Path(worker.__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, "-B", "-c", probe], cwd=root / "win_app",
                                env=dict(os.environ, PYTHONPATH=os.pathsep.join((str(root / "win_app"), str(root)))),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    test_worker_refuses_to_run_from_user_writable_source_checkout = fixture.EnrolmentTests.test_worker_refuses_to_run_from_user_writable_source_checkout

    def test_firewall_scope_reads_protected_grants_without_exposing_tokens(self):
        grant = sealed(self.source, Path.cwd() / "synthetic-settings.json", self.peer)
        output = io.StringIO()
        with patch.object(worker, "require_installed_binary"), \
                patch.object(worker.shell32, "IsUserAnAdmin", return_value=True), \
                patch.object(worker, "require_plain_path", side_effect=lambda path: path), \
                patch.object(worker, "read_json", return_value=self.source), \
                patch.object(keys, "_snapshot", return_value=grant), \
                patch.object(worker, "read_sealed_grant", return_value=b"sealed"), \
                patch.object(service, "is_system", return_value=True), \
                patch.object(worker, "require_installed_binary"), redirect_stdout(output):
            self.assertEqual(worker.main(["--firewall-scope"]), 0)
        self.assertEqual(json.loads(output.getvalue()), {
            "source_settings": grant["source_settings"], "peer_ids": [self.peer], "granted_ids": [self.peer],
            "granted_pairings": [f"{self.peer} {protocol.key_id(self.source['peers'][0]['token']).hex()}"]})
        self.assertNotIn(grant["peers"][0]["service_key"], output.getvalue())
        self.assertNotIn(self.source["peers"][0]["token"], output.getvalue())

    def test_firewall_scope_requires_enabled_installed_admin_worker(self):
        with patch.object(worker, "require_installed_binary"), \
                patch.object(worker.shell32, "IsUserAnAdmin", return_value=False), \
                patch.object(worker, "read_sealed_grant") as read:
            self.assertEqual(worker.main(["--firewall-scope"]), 1)
            read.assert_not_called()
        with patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False), \
                patch.object(worker, "read_sealed_grant") as read:
            self.assertEqual(worker.main(["--firewall-scope"]), 1)
            read.assert_not_called()

    def test_grant_source_comes_only_from_protected_storage(self):
        grant = sealed(self.source, Path.cwd() / "synthetic-settings.json", self.peer)
        output = io.StringIO()
        with patch.object(worker, "require_installed_binary"), \
                patch.object(worker.shell32, "IsUserAnAdmin", return_value=True), \
                patch.object(worker, "require_plain_path", side_effect=PermissionError("redirected")), \
                patch.object(worker, "read_json", side_effect=OSError("unreadable")) as read, \
                patch.object(worker, "unprotect", side_effect=bytes), \
                patch.object(worker, "read_sealed_grant", return_value=json.dumps(grant).encode()), redirect_stdout(output):
            self.assertEqual(worker.main(["--grant-source"]), 0)
            self.assertEqual(worker.main(["--firewall-scope"]), 1)
        read.assert_not_called()
        self.assertEqual(json.loads(output.getvalue().splitlines()[0]), {"source_settings": grant["source_settings"]})
        with patch.object(worker, "require_installed_binary"), \
                patch.object(worker.shell32, "IsUserAnAdmin", return_value=False), \
                patch.object(worker, "read_sealed_grant") as protected:
            self.assertEqual(worker.main(["--grant-source"]), 1)
            protected.assert_not_called()

    def test_disabled_worker_never_reaches_privileged_dependencies(self):
        with patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", False):
            dependencies = [self.enterContext(patch.object(module, name)) for module, name in (
                (service, "is_system"), (service, "open_worker_stop_event"),
                (worker, "require_installed_binary"), (keys, "load_policy"),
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
                patch.object(worker, "read_sealed_grant") as read, \
                patch.object(service, "run_service") as start:
            for value, expected in ((False, 1), (True, 0), (1, 1), (None, 1)):
                with self.subTest(value=value), patch.object(feature_flags, "SECURE_DESKTOP_SERVICE_ENABLED", value):
                    self.assertEqual(worker.main(["--can-start"]), expected)
                    self.assertEqual(worker.main(["--check"]), 0)
            installed.assert_not_called()
            read.assert_not_called()
            start.assert_not_called()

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
                    patch.object(acl, "protect_file"), \
                    patch.object(worker, "protect", return_value=b"replacement"), \
                    patch.object(worker.os, "replace", side_effect=OSError("refused")):
                with self.assertRaises(OSError):
                    worker.write_grant(sealed(self.source, folder / "settings.json", self.peer))
            self.assertEqual((folder / "grants.dat").read_bytes(), b"previous synthetic grant")
            self.assertEqual([path.name for path in folder.iterdir()], ["grants.dat"])

    def test_policy_reload_checks_acl_and_reloads_source_when_it_changes(self):
        from core import secure_desktop
        stamp = [1]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "settings.json"
            grant = sealed(self.source, source, self.peer)
            (folder / "grants.dat").write_bytes(b"synthetic ciphertext")
            with patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(service, "is_system", return_value=True), \
                    patch.object(worker, "require_installed_binary"), \
                    patch.object(worker, "state_directory", return_value=folder), \
                    patch.object(acl, "require_protected_acl") as inspect, \
                    patch.object(worker, "unprotect", return_value=json.dumps(grant).encode()), \
                    patch.object(worker, "source_stamp", side_effect=lambda path: stamp[0]), \
                    patch.object(secure_desktop, "SOURCE_RECHECK_SECONDS", 0), \
                    patch.object(worker, "read_json", side_effect=lambda path: copy.deepcopy(self.source)) as read_source:
                policy = keys.load_policy()
                self.assertEqual(read_source.call_count, 1)  # this PC's name, at start
                for _ in range(20):
                    self.assertEqual([entry["id"] for entry in policy.peers()], [self.peer])
                self.assertEqual(read_source.call_count, 1)
                self.source["peers"][0]["allow_drive"] = False
                stamp[0] = 2
                self.assertEqual(policy.peers(), [])
                self.assertEqual(read_source.call_count, 2)
            self.assertGreaterEqual(inspect.call_count, 2)

    def test_the_secure_listener_answers_with_this_pcs_own_name(self):
        with patch.object(worker.socket, "gethostname", return_value="EDISON.lan"):
            self.assertEqual(worker.own_name({"name": ""}), "EDISON")
            self.assertEqual(worker.own_name({}), "EDISON")
            self.assertEqual(worker.own_name({"name": "Studio PC"}), "Studio PC")
        with patch.object(worker.socket, "gethostname", return_value=""):
            self.assertEqual(worker.own_name({}), "Windows")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            grant = dict(sealed(self.source, folder / "settings.json", self.peer), name="Windows")
            with patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(keys, "_snapshot", return_value=grant), \
                patch.object(worker, "read_sealed_grant", return_value=b"sealed"), \
                patch.object(service, "is_system", return_value=True), \
                patch.object(worker, "require_installed_binary"), \
                    patch.object(worker, "source_stamp", return_value=1), \
                    patch.object(worker, "read_json", return_value={**self.source, "name": "Edison"}):
                self.assertEqual(keys.load_policy().identity()["name"], "Edison")
            with patch.object(worker, "require_plain_path", side_effect=Path), \
                    patch.object(keys, "_snapshot", return_value=grant), \
                patch.object(worker, "read_sealed_grant", return_value=b"sealed"), \
                patch.object(service, "is_system", return_value=True), \
                patch.object(worker, "require_installed_binary"), \
                    patch.object(worker, "source_stamp", side_effect=OSError("synthetic")):
                self.assertEqual(keys.load_policy().identity()["name"], "Windows")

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
                patch.object(keys, "load_policy", return_value=Mock()), \
                patch.object(worker, "create_receiver", return_value=receiver):
            with self.assertRaises(RuntimeError):
                worker.run_worker("synthetic-stop")
        receiver.start.assert_called_once_with(worker.native.SECURE_PORT)
        receiver.stop.assert_called_once()
        injector.release_all.assert_called_once()
        stop.close.assert_called_once()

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
        grant = sealed(self.source, Path.cwd() / "synthetic-settings.json", self.peer)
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

    def test_input_needs_the_secure_desktop_and_someone_signed_in(self):
        for desktop, person, flag, allowed in ((True, True, False, True), (True, False, False, False),
                                               (False, True, False, False), (True, False, True, True)):
            with patch.object(worker.native, "secure_desktop_available", return_value=desktop), \
                    patch.object(worker.native, "someone_signed_in", return_value=person), \
                    patch.object(feature_flags, "SECURE_SIGN_IN_TYPING_ENABLED", flag):
                self.assertIs(worker.input_available(), allowed)
        self.assertIs(feature_flags.SECURE_SIGN_IN_TYPING_ENABLED, True)

    def test_the_receiver_is_given_the_signed_in_check(self):
        stop = Mock()
        stop.is_set.return_value = True
        with patch.object(service, "is_system", return_value=True), \
                patch.object(service, "open_worker_stop_event", return_value=stop), \
                patch.object(worker, "require_installed_binary"), \
                patch.object(worker.native, "current_session", return_value=1), \
                patch.object(worker.native, "active_console_session", return_value=1), \
                patch.object(worker.native, "desktop_name", return_value="Winlogon"), \
                patch.object(keys, "load_policy", return_value=Mock()), \
                patch.object(worker, "create_receiver") as create:
            self.assertEqual(worker.run_worker("synthetic-stop"), 0)
        self.assertIs(create.call_args.kwargs["available"], worker.input_available)

    def test_the_ordinary_key_cannot_be_enrolled_from_the_command_line(self):
        for arguments in (["--enrol", "--settings", "x", "--peer-id", self.peer],):
            with patch.object(sys, "stderr", io.StringIO()), self.assertRaises(SystemExit):
                worker.main(arguments)
        for name in ("make_grant", "enrol", "update_grants", "change_grants", "load_policy", "GrantPolicy"):
            self.assertFalse(hasattr(worker, name), name)

    def test_the_users_environment_cannot_supply_the_wording(self):
        from core import i18n
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, RESOURCEPATH=folder), \
                redirect_stdout(io.StringIO()):
            (Path(folder) / "locales").mkdir()
            self.assertEqual(i18n.locales_dir(), Path(folder) / "locales")
            worker.main(["--check"])
            self.assertNotEqual(i18n.locales_dir(), Path(folder) / "locales")

    def test_a_briefly_open_store_does_not_stop_a_change_but_a_refusal_does(self):
        def busy(code, times):
            left = [times]

            def change():
                if left[0]:
                    left[0] -= 1
                    error = OSError("synthetic")
                    error.winerror = code
                    raise error
                return "changed"
            return change

        with patch.object(worker.time, "sleep") as wait:
            self.assertEqual(worker._when_free(busy(32, 3)), "changed")
            self.assertEqual(wait.call_count, 3)
            for change in (busy(32, 99), busy(1307, 1)):
                with self.assertRaises(OSError):
                    worker._when_free(change)

    def test_approve_and_revoke_take_one_computer(self):
        with patch.object(keys, "approve", return_value=[self.peer]) as approve_one, \
                patch.object(keys, "revoke", return_value=[]) as revoke, \
                patch.object(sys, "stderr", io.StringIO()), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(worker.main(["--approve", "--settings", "s.json", "--peer-id", self.peer]), 0)
            self.assertEqual(worker.main(["--revoke", "--peer-id", self.peer]), 0)
            self.assertEqual(worker.main(["--approve", "--peer-id", self.peer]), 1)
            self.assertEqual(worker.main(["--revoke", "--peer-id", self.peer, "other"]), 1)
            approve_one.assert_called_once_with(Path("s.json"), self.peer)
            revoke.assert_called_once_with(self.peer)
        self.assertEqual(output.getvalue().split(), [json.dumps([self.peer]), "[]"])


if __name__ == "__main__":
    unittest.main()
