"""Installer preparation against synthetic bundles and injected native command results."""

import hashlib
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from mac_app import update_install


class MacUpdateInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.target = self.root / "Beamer.app"
        self.bundle(self.target, "1.6.0-beta.14")
        self.asset = self.root / "update.dmg"
        self.asset.write_bytes(b"synthetic disk image")
        self.digest = hashlib.sha256(self.asset.read_bytes()).hexdigest()
        self.calls = []
        self.command_options = []
        self.source_version = "1.6.0-beta.16"
        self.source_team = self.staged_team = update_install.TEAM_ID
        self.extra_bundle = self.external_resource = False
        self.fail_detach = self.fail_staged_signature = False
        self.home = self.root / "home"
        self.home.mkdir()
        self.home_patch = patch.object(update_install.Path, "home", return_value=self.home)
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)
        self.child = Mock()
        self.child.poll.return_value = None
        self.popen = Mock(side_effect=self.launch_child)

    def bundle(self, path, version):
        (path / "Contents" / "Resources").mkdir(parents=True)
        (path / "Contents" / "Resources" / "VERSION").write_text(version + "\n")
        (path / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "uk.co.kalkman.beamer",
            "CFBundleShortVersionString": version.split("-")[0],
        }))

    def runner(self, command, **kwargs):
        self.calls.append(command)
        self.command_options.append(kwargs)
        if command[0].endswith("hdiutil") and command[1] == "attach":
            mount = Path(command[command.index("-mountpoint") + 1])
            source = mount / "Beamer.app"
            self.bundle(source, self.source_version)
            if self.extra_bundle:
                self.bundle(mount / "nested" / "Beamer.app", self.source_version)
            if self.external_resource:
                (source / "Contents" / "outside").symlink_to(self.asset)
        if command[0].endswith("hdiutil") and command[1] == "detach" and self.fail_detach:
            return subprocess.CompletedProcess(command, 1, "", "busy mount")
        if command[0].endswith("ditto"):
            shutil.copytree(command[1], command[2], symlinks=True)
        if command[0].endswith("codesign"):
            stage = ".Beamer-update-" in command[-1]
            if command[1] == "--verify" and stage and self.fail_staged_signature:
                return subprocess.CompletedProcess(command, 1, "", "invalid staged signature")
            if command[1] == "-dv":
                team = (update_install.TEAM_ID if Path(command[-1]) == self.target
                        else self.staged_team if stage else self.source_team)
                return subprocess.CompletedProcess(command, 0, "", "TeamIdentifier=" + team + "\n")
        return subprocess.CompletedProcess(command, 0, "", "")

    def launch_child(self, command, **kwargs):
        helper = Path(command[1])
        (helper.parent / "ready").write_text("ready\n")
        return self.child

    def prepare(self, **kwargs):
        return update_install.prepare_update(self.asset, "1.6.0-beta.16", self.digest,
            self.target, pid=42, runner=self.runner, popen=self.popen, **kwargs)

    def test_prepare_verifies_exact_prerelease_without_starting_a_helper(self):
        prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        self.popen.assert_not_called()
        self.assertTrue(prepared.helper.is_file())
        self.assertEqual(self.calls[-1][1], "detach")
        script = prepared.helper.read_text()
        self.assertIn("/usr/bin/unzip -tq", script)
        self.assertIn("/usr/bin/ditto -c -k --keepParent", script)
        self.assertNotIn(".old-", script)
        self.assertNotIn(".Trash", script)
        self.assertIn("1.6.0-beta.16", script)
        self.assertTrue(prepared.stage.name.endswith(".noindex"))
        self.assertFalse((prepared.helper.parent / "update.dmg").exists())

    def test_rollback_relaunch_requires_ready_exited_requester_and_verified_original(self):
        prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        cleanup = prepared.helper.read_text().split("cleanup() {", 1)[1].split("\n}", 1)[0]
        self.assertIn('[ "$installed" -eq 0 ] && [ -f "$workdir/ready" ]', cleanup)
        self.assertIn('! /bin/kill -0 "$pid" 2>/dev/null', cleanup)
        self.assertIn('verify "$target" "$old_version"', cleanup)
        self.assertIn('test "$(/usr/bin/stat -f \'%d:%i\' "$target")" = "$identity"', cleanup)
        self.assertEqual(cleanup.count('/usr/bin/open -a "$target"'), 1)
        self.assertLess(cleanup.index('/bin/mv "$previous" "$target"'),
                        cleanup.index('verify "$target" "$old_version"'))

    def test_launch_waits_for_verified_ready_marker_and_is_single_use(self):
        prepared = self.prepare()
        self.assertTrue(prepared.launch())
        self.assertFalse(prepared.launch())
        self.popen.assert_called_once()
        self.assertEqual(self.popen.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(self.popen.call_args.kwargs["start_new_session"])
        prepared.cleanup()
        self.assertTrue(prepared.helper.exists(), "cleanup must not race a running helper")

    def test_prepare_rejects_bad_hash_before_mounting(self):
        self.digest = "0" * 64
        with self.assertRaisesRegex(update_install.UpdateInstallError, "checksum"):
            self.prepare()
        self.assertEqual(self.calls, [])
        self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])

    def test_metadata_and_signing_failures_detach_and_remove_private_stage(self):
        for field, value in (("source_team", "YNL35YT683-OTHER"),
                             ("staged_team", "OTHERTEAM"),
                             ("source_version", "1.6.0-beta.15"),
                             ("extra_bundle", True),
                             ("external_resource", True),
                             ("fail_staged_signature", True)):
            with self.subTest(field=field):
                old = getattr(self, field)
                setattr(self, field, value)
                try:
                    with self.assertRaises(update_install.UpdateInstallError):
                        self.prepare()
                    self.assertEqual(self.calls[-1][1], "detach")
                    self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])
                    self.popen.assert_not_called()
                finally:
                    setattr(self, field, old)

    def test_dev_run_falls_back_without_native_commands(self):
        runner = Mock()
        self.assertIsNone(update_install.prepare_update(self.asset, "1.6.0-beta.16", self.digest,
            self.root / "app.py", runner=runner))
        runner.assert_not_called()

    def test_existing_app_symlink_is_not_a_replacement_target(self):
        other = self.root / "other"
        other.mkdir()
        link = other / "Beamer.app"
        link.symlink_to(self.target)
        with self.assertRaisesRegex(update_install.UpdateInstallError, "symlink"):
            update_install.prepare_update(self.asset, "1.6.0-beta.16", self.digest, link,
                runner=self.runner)
        self.assertEqual(self.calls, [])

    def test_cleanup_is_idempotent_and_does_not_touch_the_target(self):
        prepared = self.prepare()
        directory = prepared.helper.parent
        prepared.cleanup()
        prepared.cleanup()
        self.assertFalse(prepared.stage.exists())
        self.assertFalse(directory.exists())
        self.assertTrue(self.target.is_dir())
        self.assertEqual((self.target / "Contents/Resources/VERSION").read_text().strip(), "1.6.0-beta.14")

    def test_helper_launch_failure_cleans_unlaunched_private_files(self):
        self.popen.side_effect = OSError("cannot start helper")
        prepared = self.prepare()
        with self.assertRaisesRegex(OSError, "cannot start helper"):
            prepared.launch()
        self.assertFalse(prepared.stage.exists())
        self.assertFalse(prepared.helper.parent.exists())

    def test_detach_failure_retains_mount_for_safe_later_cleanup(self):
        self.fail_detach = True
        with self.assertRaisesRegex(update_install.UpdateInstallError, "busy mount"):
            self.prepare()
        mount = Path(next(command for command in self.calls if command[1] == "attach")[-2])
        self.assertTrue(mount.exists())
        self.assertTrue((mount.parent / "update.dmg").is_file())
        self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])

    def test_launch_refuses_a_helper_that_exits_before_ready(self):
        self.popen.side_effect = None
        self.popen.return_value = self.child
        self.child.poll.return_value = 1
        prepared = self.prepare()
        with self.assertRaisesRegex(update_install.UpdateInstallError, "helper"):
            prepared.launch()
        self.assertFalse(prepared.stage.exists())

    def test_launch_refuses_ready_marker_from_an_exited_helper(self):
        self.child.poll.return_value = 1
        prepared = self.prepare()
        with self.assertRaisesRegex(update_install.UpdateInstallError, "helper"):
            prepared.launch()
        self.assertFalse(prepared.stage.exists())
        self.assertFalse(prepared.helper.parent.exists())

    def test_download_size_limit_rejects_before_mount_and_cleans_its_copy(self):
        with patch.object(update_install, "MAX_DMG_BYTES", 8):
            with self.assertRaisesRegex(update_install.UpdateInstallError, "size limit"):
                self.prepare()
        self.assertEqual(self.calls, [])
        recovery = self.home / "Library/Application Support/Beamer/UpdateRecovery"
        self.assertEqual(list(recovery.iterdir()), [])

    def test_cleanup_refuses_a_directory_without_its_ownership_marker(self):
        prepared = self.prepare()
        marker = prepared.stage / update_install._MARKER
        marker.unlink()
        retained = prepared.stage / "unrecognised.txt"
        retained.write_text("keep this synthetic file")
        with self.assertRaises(update_install.UpdateInstallError):
            prepared.cleanup()
        self.assertTrue(retained.is_file())
        marker.write_text("Beamer updater\n")
        prepared.cleanup()

    def test_ready_timeout_stops_only_its_child_before_cleaning_private_files(self):
        self.popen.side_effect = None
        self.popen.return_value = self.child
        self.child.terminate.side_effect = lambda: setattr(self.child.poll, "return_value", 1)
        prepared = self.prepare()
        with patch.object(update_install.time, "monotonic", side_effect=[0, 0, 6]), \
                patch.object(update_install.time, "sleep"):
            with self.assertRaisesRegex(update_install.UpdateInstallError, "ready"):
                prepared.launch()
        self.child.terminate.assert_called_once_with()
        self.child.wait.assert_called_once_with(timeout=5)
        self.assertFalse(prepared.stage.exists())

    def set_current_version(self, version):
        contents = self.target / "Contents"
        (contents / "Resources/VERSION").write_text(version + "\n")
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "uk.co.kalkman.beamer",
            "CFBundleShortVersionString": version.split("-")[0],
        }))

    def test_stale_equal_and_stable_to_prerelease_updates_fail_before_mounting(self):
        for current, offered in (("1.6.0-beta.16", "1.6.0-beta.16"),
                                 ("1.6.0-beta.17", "1.6.0-beta.16"),
                                 ("1.6.0-rc.1", "1.6.0-beta.16"),
                                 ("1.6.0", "1.6.0-beta.16"),
                                 ("1.6.0", "1.6.1-beta.1")):
            with self.subTest(current=current, offered=offered):
                self.set_current_version(current)
                self.calls.clear()
                with self.assertRaisesRegex(update_install.UpdateInstallError, "upgrade"):
                    update_install.prepare_update(self.asset, offered, self.digest, self.target,
                        pid=42, runner=self.runner, popen=self.popen)
                self.assertFalse(any(command[0].endswith("hdiutil") for command in self.calls))
                self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])

    def test_allowed_prerelease_and_stable_upgrades_follow_current_update_ordering(self):
        for current, offered in (("1.6.0-alpha.9", "1.6.0-beta.16"),
                                 ("1.6.0-beta.99", "1.6.0-rc.1"),
                                 ("1.6.0-rc.1", "1.6.0"),
                                 ("1.5.18", "1.6.0")):
            with self.subTest(current=current, offered=offered):
                self.set_current_version(current)
                self.source_version = offered
                prepared = update_install.prepare_update(self.asset, offered, self.digest,
                    self.target, pid=42, runner=self.runner, popen=self.popen)
                self.assertIsInstance(prepared, update_install.PreparedUpdate)
                prepared.cleanup()

    def test_native_preparation_commands_have_a_bounded_timeout(self):
        prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        self.assertTrue(self.command_options)
        self.assertTrue(all(options.get("timeout") == 45 for options in self.command_options))

    def test_timed_out_stage_verification_still_detaches_and_cleans(self):
        def timeout_staged(command, **kwargs):
            if command[0].endswith("codesign") and ".Beamer-update-" in command[-1]:
                raise subprocess.TimeoutExpired(command, 45)
            return self.runner(command, **kwargs)

        with self.assertRaisesRegex(update_install.UpdateInstallError, "timed out"):
            update_install.prepare_update(self.asset, self.source_version, self.digest,
                self.target, pid=42, runner=timeout_staged, popen=self.popen)
        self.assertEqual(self.calls[-1][1], "detach")
        self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])
        self.popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
